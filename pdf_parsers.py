"""Leitores de extratos em PDF (um por banco)."""
import io
import re
from datetime import date

NUM = r"\d{1,3}(?: \d{3})*\.\d{2}"
ACTIVO_LINE = re.compile(rf"^(\d{{1,2}})\.(\d{{1,2}}) (\d{{1,2}})\.(\d{{1,2}}) (.+?) ({NUM}) ({NUM})$")
ACTIVO_START = re.compile(rf"^SALDO INICIAL ({NUM})$")
ACTIVO_PERIOD = re.compile(r"EXTRATO DE (\d{4})/(\d{2})/(\d{2}) A")


def _cents(text: str) -> int:
    return round(float(text.replace(" ", "")) * 100)


def pdf_text(raw: bytes) -> str:
    import pdfplumber
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


def parse_activobank(text: str) -> list[dict]:
    """O extrato mostra débito OU crédito mais o saldo; o sinal vem da variação do saldo
    e o valor impresso serve de verificação."""
    period = ACTIVO_PERIOD.search(text)
    if not period:
        raise ValueError("Não encontrei o período do extrato ActivoBank.")
    year = int(period.group(1))
    lines = [l.strip() for l in text.splitlines()]
    balance = None
    rows = []
    for line in lines:
        m = ACTIVO_START.match(line)
        if m:
            balance = _cents(m.group(1))
            continue
        m = ACTIVO_LINE.match(line)
        if not m or balance is None:
            continue
        month, day, desc = int(m.group(1)), int(m.group(2)), m.group(5)
        printed, new_balance = _cents(m.group(6)), _cents(m.group(7))
        amount = new_balance - balance
        if abs(amount) != printed:
            raise ValueError(f"Valores inconsistentes na linha: {line!r}")
        rows.append({"date": date(year, month, day).isoformat(), "amount_cents": amount, "description": desc})
        balance = new_balance
    if not rows:
        raise ValueError("Não encontrei movimentos no extrato ActivoBank.")
    return rows


def parse_pdf(raw: bytes) -> list[dict]:
    text = pdf_text(raw)
    if "ActivoBank" in text or "ACTVPTPL" in text or "EXTRATO COMBINADO" in text:
        return parse_activobank(text)
    raise ValueError("Formato de PDF ainda não suportado (só ActivoBank por agora).")
