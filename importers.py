"""Leitura de extratos CSV e OFX para uma lista de movimentos normalizados."""
import csv
import hashlib
import io
import re
from datetime import date, datetime

HEADER_ALIASES = {
    "date": ("data", "data mov.", "data mov", "data movimento", "data valor", "data operação",
             "data operacao", "date", "booking date"),
    "description": ("descrição", "descricao", "descritivo", "movimento", "description", "details"),
    "amount": ("valor", "montante", "amount", "quantia"),
    "debit": ("débito", "debito", "debit"),
    "credit": ("crédito", "credito", "credit"),
}
DATE_FORMATS = ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d.%m.%Y", "%Y/%m/%d", "%d-%m-%y", "%d/%m/%y")


def parse_amount(text) -> int:
    """'1.234,56' / '1,234.56' / '-12,5' / '(12.00)' -> cêntimos (int)."""
    s = str(text).strip().replace("€", "").replace("EUR", "").replace("\xa0", "").replace(" ", "")
    if not s:
        raise ValueError("valor vazio")
    negative = s.startswith("-") or (s.startswith("(") and s.endswith(")"))
    s = s.strip("()+-")
    if "," in s and "." in s:
        # o último separador é o decimal
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    cents = round(float(s) * 100)
    return -cents if negative else cents


def parse_date(text) -> str:
    s = str(text).strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    if re.fullmatch(r"\d{8}.*", s):  # OFX: 20260131...
        return datetime.strptime(s[:8], "%Y%m%d").date().isoformat()
    raise ValueError(f"data inválida: {text!r}")


def _column(header, key):
    for i, h in enumerate(header):
        if h.strip().lower() in HEADER_ALIASES[key]:
            return i
    return None


def parse_csv(content: str) -> list[dict]:
    content = content.lstrip("﻿")
    lines = content.splitlines()
    # extratos de bancos têm muitas vezes linhas de cabeçalho antes da tabela
    delim = max(";,\t", key=lambda d: content.count(d))
    start = None
    for i, line in enumerate(lines):
        cells = next(csv.reader([line], delimiter=delim), [])
        if _column(cells, "date") is not None and (
            _column(cells, "amount") is not None or _column(cells, "debit") is not None
        ):
            start = i
            break
    if start is None:
        raise ValueError("Não encontrei o cabeçalho (data / descrição / valor) no CSV.")
    reader = csv.reader(io.StringIO("\n".join(lines[start:])), delimiter=delim)
    header = next(reader)
    c_date, c_desc = _column(header, "date"), _column(header, "description")
    c_amt, c_deb, c_cred = (_column(header, k) for k in ("amount", "debit", "credit"))
    rows = []
    for cells in reader:
        if not any(x.strip() for x in cells) or len(cells) <= c_date or not cells[c_date].strip():
            continue
        try:
            d = parse_date(cells[c_date])
        except ValueError:
            continue  # linha de saldo / rodapé
        if c_amt is not None and cells[c_amt].strip():
            amount = parse_amount(cells[c_amt])
        else:
            deb = parse_amount(cells[c_deb]) if c_deb is not None and cells[c_deb].strip() else 0
            cred = parse_amount(cells[c_cred]) if c_cred is not None and cells[c_cred].strip() else 0
            amount = abs(cred) - abs(deb)
        desc = cells[c_desc].strip() if c_desc is not None and c_desc < len(cells) else ""
        rows.append({"date": d, "amount_cents": amount, "description": desc})
    return rows


def parse_ofx(content: str) -> list[dict]:
    rows = []
    for block in re.findall(r"<STMTTRN>(.*?)(?:</STMTTRN>|(?=<STMTTRN>)|$)", content, re.S | re.I):
        def tag(name):
            m = re.search(rf"<{name}>([^<\r\n]*)", block, re.I)
            return m.group(1).strip() if m else ""
        rows.append({
            "date": parse_date(tag("DTPOSTED")),
            "amount_cents": parse_amount(tag("TRNAMT")),
            "description": " ".join(x for x in (tag("NAME"), tag("MEMO")) if x),
        })
    return rows


def parse_statement(filename: str, raw: bytes) -> list[dict]:
    if filename.lower().endswith(".pdf") or raw[:5] == b"%PDF-":
        from pdf_parsers import parse_pdf
        return parse_pdf(raw)
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if filename.lower().endswith((".ofx", ".qfx")) or "<OFX>" in text.upper()[:2000]:
        return parse_ofx(text)
    return parse_csv(text)


def with_fingerprints(account_id: int, kind: str, rows: list[dict]) -> list[dict]:
    """Identificador estável: reimportar o mesmo extrato não duplica, mas dois movimentos
    iguais no mesmo dia (ex.: dois cafés) continuam distintos pela ordem de ocorrência."""
    seen: dict[tuple, int] = {}
    for r in rows:
        key = (account_id, kind, r["date"], r["amount_cents"], r["description"])
        n = seen.get(key, 0)
        seen[key] = n + 1
        r["fingerprint"] = hashlib.sha1(f"{key}|{n}".encode()).hexdigest()
    return rows
