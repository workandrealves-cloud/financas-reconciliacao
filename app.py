import sqlite3
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import db
import service

STATIC = Path(__file__).parent / "static"


class AccountIn(BaseModel):
    name: str
    iban: str | None = None


class LedgerIn(BaseModel):
    account_id: int
    date: str
    amount_cents: int
    description: str
    category: str | None = None


class RuleIn(BaseModel):
    pattern: str
    category: str


class MatchIn(BaseModel):
    bank_id: int
    ledger_id: int


def create_app(db_path=None) -> FastAPI:
    app = FastAPI(title="Finanças Pessoais")
    conn = db.connect(db_path)

    def get_conn():
        return conn

    @app.get("/api/accounts")
    def accounts(c=Depends(get_conn)):
        return [dict(r) for r in c.execute("SELECT * FROM accounts ORDER BY name")]

    @app.post("/api/accounts")
    def new_account(a: AccountIn, c=Depends(get_conn)):
        try:
            return {"id": service.add_account(c, a.name.strip(), a.iban)}
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Já existe uma conta com esse nome.")

    @app.post("/api/accounts/{account_id}/import")
    async def import_file(account_id: int, file: UploadFile = File(...), c=Depends(get_conn)):
        if not c.execute("SELECT 1 FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Conta não encontrada.")
        try:
            result = service.import_statement(c, account_id, file.filename or "", await file.read())
        except ValueError as e:
            raise HTTPException(422, str(e))
        result["matched"] = service.reconcile(c, account_id)
        return result

    @app.get("/api/transactions")
    def transactions(account_id: int | None = None, kind: str | None = None,
                     unmatched: bool = False, c=Depends(get_conn)):
        sql = "SELECT t.*, a.name AS account FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE 1=1"
        args = []
        if account_id:
            sql += " AND t.account_id=?"
            args.append(account_id)
        if kind:
            sql += " AND t.kind=?"
            args.append(kind)
        if unmatched:
            sql += " AND t.match_id IS NULL"
        sql += " ORDER BY t.date DESC, t.id DESC LIMIT 2000"
        return [dict(r) for r in c.execute(sql, args)]

    @app.post("/api/ledger")
    def add_ledger(e: LedgerIn, c=Depends(get_conn)):
        r = service.add_ledger_entry(c, e.account_id, e.date, e.amount_cents, e.description, e.category)
        r["matched"] = service.reconcile(c, e.account_id)
        return r

    @app.post("/api/reconcile")
    def run_reconcile(account_id: int | None = None, c=Depends(get_conn)):
        return {"matched": service.reconcile(c, account_id)}

    @app.post("/api/match")
    def match(m: MatchIn, c=Depends(get_conn)):
        try:
            service.manual_match(c, m.bank_id, m.ledger_id)
        except ValueError as e:
            raise HTTPException(422, str(e))
        return {"ok": True}

    @app.post("/api/transactions/{tx_id}/unmatch")
    def unmatch(tx_id: int, c=Depends(get_conn)):
        service.unmatch(c, tx_id)
        return {"ok": True}

    @app.get("/api/rules")
    def rules(c=Depends(get_conn)):
        return [dict(r) for r in c.execute("SELECT * FROM rules ORDER BY id")]

    @app.post("/api/rules")
    def add_rule(r: RuleIn, c=Depends(get_conn)):
        c.execute("INSERT INTO rules(pattern, category) VALUES (?,?)", (r.pattern, r.category))
        c.commit()
        return {"categorized": service.apply_rules(c)}

    @app.get("/api/summary")
    def summary(account_id: int | None = None, c=Depends(get_conn)):
        return service.summary(c, account_id)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
