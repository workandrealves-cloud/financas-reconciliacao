import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from fastapi.testclient import TestClient

import db
import service
from app import create_app
from importers import parse_amount, parse_csv, parse_ofx


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    service.add_account(c, "BEST")
    return c


def test_parse_amount_formats():
    assert parse_amount("1.234,56") == 123456
    assert parse_amount("-12,5") == -1250
    assert parse_amount("1,234.56") == 123456
    assert parse_amount("(12.00)") == -1200
    assert parse_amount("45,90 €") == 4590


def test_csv_with_preamble_and_debit_credit_columns():
    csv_text = (
        "Conta;PT50...\nExtrato de janeiro\n\n"
        "Data mov.;Descrição;Débito;Crédito\n"
        "02-01-2026;COMPRA CONTINENTE;45,90;\n"
        "03-01-2026;SALARIO;;1.500,00\n"
        "Saldo final;;;\n"
    )
    rows = parse_csv(csv_text)
    assert [(r["date"], r["amount_cents"]) for r in rows] == [("2026-01-02", -4590), ("2026-01-03", 150000)]


def test_ofx():
    ofx = ("<OFX><STMTTRN><DTPOSTED>20260105120000<TRNAMT>-10.50<NAME>CAFE<MEMO>BICA</STMTTRN>"
           "<STMTTRN><DTPOSTED>20260106<TRNAMT>20.00<NAME>MBWAY</STMTTRN></OFX>")
    rows = parse_ofx(ofx)
    assert rows[0] == {"date": "2026-01-05", "amount_cents": -1050, "description": "CAFE BICA"}
    assert rows[1]["amount_cents"] == 2000


def test_reimport_is_idempotent_but_keeps_same_day_twins(conn):
    raw = b"Data;Descricao;Valor\n01-02-2026;CAFE;-1,20\n01-02-2026;CAFE;-1,20\n"
    assert service.import_statement(conn, 1, "a.csv", raw) == {"inserted": 2, "duplicates": 0}
    assert service.import_statement(conn, 1, "a.csv", raw) == {"inserted": 0, "duplicates": 2}


def test_reconcile_one_to_one_prefers_closest(conn):
    service.import_statement(conn, 1, "a.csv", b"Data;Descricao;Valor\n10-03-2026;LUZ EDP;-60,00\n12-03-2026;LUZ EDP;-60,00\n")
    service.add_ledger_entry(conn, 1, "2026-03-12", -6000, "EDP")
    assert service.reconcile(conn, 1) == 1
    matched = conn.execute("SELECT date FROM transactions WHERE kind='bank' AND match_id IS NOT NULL").fetchone()
    assert matched["date"] == "2026-03-12"
    assert service.summary(conn)["bank_unmatched"] == 1


def test_reconcile_respects_tolerance_and_amount(conn):
    service.import_statement(conn, 1, "a.csv", b"Data;Descricao;Valor\n10-03-2026;X;-10,00\n")
    service.add_ledger_entry(conn, 1, "2026-03-20", -1000, "X")
    service.add_ledger_entry(conn, 1, "2026-03-10", -1001, "X")
    assert service.reconcile(conn, 1) == 0


def test_rules_categorize_on_import_and_retroactively(conn):
    service.import_statement(conn, 1, "a.csv", b"Data;Descricao;Valor\n10-03-2026;COMPRA CONTINENTE;-30,00\n")
    conn.execute("INSERT INTO rules(pattern, category) VALUES ('continente', 'Supermercado')")
    assert service.apply_rules(conn) == 1
    assert service.summary(conn)["by_category"][0]["category"] == "Supermercado"


def test_api_end_to_end(tmp_path):
    client = TestClient(create_app(tmp_path / "t.db"))
    acc = client.post("/api/accounts", json={"name": "BEST"}).json()["id"]
    assert client.post("/api/accounts", json={"name": "BEST"}).status_code == 409
    client.post("/api/ledger", json={"account_id": acc, "date": "2026-03-10", "amount_cents": -3000, "description": "super"})
    r = client.post(f"/api/accounts/{acc}/import", files={"file": ("e.csv", b"Data;Descricao;Valor\n11-03-2026;SUPER;-30,00\n")})
    assert r.json() == {"inserted": 1, "duplicates": 0, "matched": 1}
    assert client.get("/api/summary").json()["bank_unmatched"] == 0
    bad = client.post(f"/api/accounts/{acc}/import", files={"file": ("e.csv", b"lixo")})
    assert bad.status_code == 422
    assert client.get("/").status_code == 200


ACTIVO_SAMPLE = """EXTRATO COMBINADO
EXTRATO DE 2026/09/01 A 2026/09/30
SALDO INICIAL 3 588.38
9.14 9.12 TRF P/ Conta 588.38 3 000.00
A TRANSPORTAR 3 000.00
TRANSPORTE 3 000.00
9.23 9.23 COMPRA 6731 Loja Teste 59.99 2 940.01
9.29 9.29 DEPOSITO Salario 1 000.00 3 940.01
SALDO FINAL 3 940.01
"""


def test_activobank_pdf_text_uses_balance_for_sign():
    from pdf_parsers import parse_activobank
    rows = parse_activobank(ACTIVO_SAMPLE)
    assert [(r["date"], r["amount_cents"]) for r in rows] == [
        ("2026-09-14", -58838), ("2026-09-23", -5999), ("2026-09-29", 100000)]
    assert rows[0]["description"] == "TRF P/ Conta"


def test_activobank_inconsistent_line_is_rejected():
    from pdf_parsers import parse_activobank
    with pytest.raises(ValueError):
        parse_activobank(ACTIVO_SAMPLE.replace("2 940.01", "2 900.00"))
