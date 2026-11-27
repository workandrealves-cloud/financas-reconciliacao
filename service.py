"""Lógica de negócio: importação, categorização e reconciliação."""
import sqlite3
from datetime import date
from difflib import SequenceMatcher

from importers import parse_statement, with_fingerprints

DATE_TOLERANCE_DAYS = 3


def add_account(conn, name, iban=None, currency="EUR") -> int:
    cur = conn.execute("INSERT INTO accounts(name, iban, currency) VALUES (?,?,?)", (name, iban, currency))
    conn.commit()
    return cur.lastrowid


def categorize(conn, description: str):
    desc = description.lower()
    for r in conn.execute("SELECT pattern, category FROM rules ORDER BY id"):
        if r["pattern"].lower() in desc:
            return r["category"]
    return None


def apply_rules(conn, account_id=None) -> int:
    """Categoriza movimentos ainda sem categoria; devolve quantos foram atualizados."""
    q = "SELECT id, description FROM transactions WHERE category IS NULL"
    args = ()
    if account_id:
        q += " AND account_id = ?"
        args = (account_id,)
    n = 0
    for row in conn.execute(q, args).fetchall():
        cat = categorize(conn, row["description"])
        if cat:
            conn.execute("UPDATE transactions SET category=? WHERE id=?", (cat, row["id"]))
            n += 1
    conn.commit()
    return n


def insert_rows(conn, account_id, kind, rows) -> dict:
    inserted = duplicates = 0
    for r in with_fingerprints(account_id, kind, rows):
        try:
            conn.execute(
                "INSERT INTO transactions(account_id, kind, date, amount_cents, description, category, fingerprint)"
                " VALUES (?,?,?,?,?,?,?)",
                (account_id, kind, r["date"], r["amount_cents"], r["description"],
                 r.get("category") or categorize(conn, r["description"]), r["fingerprint"]),
            )
            inserted += 1
        except sqlite3.IntegrityError:
            duplicates += 1
    conn.commit()
    return {"inserted": inserted, "duplicates": duplicates}


def import_statement(conn, account_id, filename, raw: bytes) -> dict:
    return insert_rows(conn, account_id, "bank", parse_statement(filename, raw))


def add_ledger_entry(conn, account_id, date_iso, amount_cents, description, category=None) -> dict:
    return insert_rows(conn, account_id, "ledger", [{
        "date": date_iso, "amount_cents": amount_cents, "description": description, "category": category}])


def _days(a: str, b: str) -> int:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def reconcile(conn, account_id=None, tolerance=DATE_TOLERANCE_DAYS) -> int:
    """Emparelha movimentos bancários com lançamentos (mesmo valor, datas próximas),
    um-para-um, pelos melhores pares primeiro. Devolve o número de pares criados."""
    flt, args = (" AND account_id = ?", (account_id,)) if account_id else ("", ())
    bank = conn.execute(f"SELECT * FROM transactions WHERE kind='bank' AND match_id IS NULL{flt}", args).fetchall()
    ledger = conn.execute(f"SELECT * FROM transactions WHERE kind='ledger' AND match_id IS NULL{flt}", args).fetchall()
    pairs = []
    for b in bank:
        for l in ledger:
            if b["account_id"] != l["account_id"] or b["amount_cents"] != l["amount_cents"]:
                continue
            d = _days(b["date"], l["date"])
            if d > tolerance:
                continue
            sim = SequenceMatcher(None, b["description"].lower(), l["description"].lower()).ratio()
            pairs.append((d - sim, b["id"], l["id"]))  # menor = melhor
    pairs.sort()
    used, count = set(), 0
    for _, bid, lid in pairs:
        if bid in used or lid in used:
            continue
        used.update((bid, lid))
        conn.execute("UPDATE transactions SET match_id=? WHERE id=?", (lid, bid))
        conn.execute("UPDATE transactions SET match_id=? WHERE id=?", (bid, lid))
        count += 1
    conn.commit()
    return count


def unmatch(conn, tx_id) -> None:
    row = conn.execute("SELECT match_id FROM transactions WHERE id=?", (tx_id,)).fetchone()
    if row and row["match_id"]:
        conn.execute("UPDATE transactions SET match_id=NULL WHERE id IN (?,?)", (tx_id, row["match_id"]))
        conn.commit()


def manual_match(conn, bank_id, ledger_id) -> None:
    b = conn.execute("SELECT kind FROM transactions WHERE id=?", (bank_id,)).fetchone()
    l = conn.execute("SELECT kind FROM transactions WHERE id=?", (ledger_id,)).fetchone()
    if not b or not l or b["kind"] != "bank" or l["kind"] != "ledger":
        raise ValueError("É preciso um movimento bancário e um lançamento.")
    unmatch(conn, bank_id)
    unmatch(conn, ledger_id)
    conn.execute("UPDATE transactions SET match_id=? WHERE id=?", (ledger_id, bank_id))
    conn.execute("UPDATE transactions SET match_id=? WHERE id=?", (bank_id, ledger_id))
    conn.commit()


def summary(conn, account_id=None) -> dict:
    flt, args = (" AND account_id = ?", (account_id,)) if account_id else ("", ())
    q = lambda sql: conn.execute(sql + flt, args).fetchone()[0]
    return {
        "balance_cents": q("SELECT COALESCE(SUM(amount_cents),0) FROM transactions WHERE kind='bank'"),
        "bank_total": q("SELECT COUNT(*) FROM transactions WHERE kind='bank'"),
        "bank_unmatched": q("SELECT COUNT(*) FROM transactions WHERE kind='bank' AND match_id IS NULL"),
        "ledger_unmatched": q("SELECT COUNT(*) FROM transactions WHERE kind='ledger' AND match_id IS NULL"),
        "by_category": [dict(r) for r in conn.execute(
            "SELECT COALESCE(category,'Sem categoria') AS category, SUM(amount_cents) AS total_cents "
            f"FROM transactions WHERE kind='bank'{flt} GROUP BY 1 ORDER BY total_cents", args)],
    }
