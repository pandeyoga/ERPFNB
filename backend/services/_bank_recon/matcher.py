"""Bank recon match algorithm and candidate building."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from core.db import get_db
from core.money import HALF_UP, cents_to_float, read_cents, to_cents
from services._bank_recon._common import DEFAULT_DATE_TOL_DAYS, DEFAULT_AMOUNT_TOL


def match_score(
    stmt_row: dict, candidate: dict, *,
    date_tol_days: int = DEFAULT_DATE_TOL_DAYS,
    amount_tol: float = DEFAULT_AMOUNT_TOL,
) -> float:
    """Return 0..1 match score, or -1 if not a candidate. Nominal & toleransi (rupiah) dibandingkan dalam sen."""
    if not stmt_row.get("date") or not candidate.get("date"):
        return -1.0
    try:
        d_stmt = datetime.strptime(stmt_row["date"], "%Y-%m-%d").date()
        d_cand = datetime.strptime(candidate["date"], "%Y-%m-%d").date()
    except Exception:  # noqa: BLE001
        return -1.0
    dd = abs((d_stmt - d_cand).days)
    if dd > date_tol_days:
        return -1.0
    # FIN-15: direction must match (inflow vs outflow); compare signed amounts
    a_stmt = read_cents(stmt_row, "amount")
    a_cand = read_cents(candidate, "amount")
    if a_stmt and a_cand and (a_stmt > 0) != (a_cand > 0):
        return -1.0
    da = abs(a_stmt - a_cand)
    tol = to_cents(amount_tol, rounding=HALF_UP)
    if da > tol:
        return -1.0
    date_score = 1 - (dd / max(date_tol_days, 1)) * 0.4
    amount_score = 1 - (da / max(tol, 100)) * 0.3   # skor (rasio), bukan nominal
    ref_score = 0.0
    desc = (stmt_row.get("description") or "").lower()
    for token in (candidate.get("doc_no"), candidate.get("reference"), candidate.get("payee_name")):
        if token and str(token).lower() in desc:
            ref_score = 0.15
            break
    return max(0.0, min(1.0, date_score * 0.5 + amount_score * 0.5 + ref_score))


async def _build_candidates(
    *, start_date: str, end_date: str,
    bank_account_id: Optional[str] = None,
    gl_account_id: Optional[str] = None,
) -> list[dict]:
    """Build match candidates from two sources:

    1. payment_requests  — status='paid', filtered by bank_account_id
    2. journal_entries   — posted entries where a line hits the bank GL account
                           (identified by gl_account_id from bank_accounts.gl_account_id)
    """
    db = get_db()
    d_from = (datetime.strptime(start_date, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
    d_to = (datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=7)).strftime("%Y-%m-%d")

    # ── 1. Payment Requests ────────────────────────────────────────────────
    q: dict = {"deleted_at": None, "status": "paid", "payment_date": {"$gte": d_from, "$lte": d_to}}
    if bank_account_id:
        q["bank_account_id"] = bank_account_id
    vendors: dict = {}
    async for v in db.vendors.find({}):
        vendors[v["id"]] = v
    cands: list[dict] = []
    pay_je_ids: set[str] = set()
    async for p in db.payment_requests.find(q).sort("payment_date", 1):
        if p.get("journal_entry_id"):
            pay_je_ids.add(p["journal_entry_id"])
        payee_name = None
        if p.get("payee_type") == "vendor" and p.get("payee_id"):
            payee_name = vendors.get(p["payee_id"], {}).get("name")
        elif p.get("payee_text"):
            payee_name = p["payee_text"]
        cands.append({
            "target_type": "payment_request", "target_id": p["id"],
            "doc_no": p.get("doc_no"), "reference": p.get("payment_ref"),
            # outflow, NET of withholding (bank only moves amount − wh_amount)
            "date": p.get("payment_date"),
            "amount": cents_to_float(-(read_cents(p, "amount") - read_cents(p, "wh_amount"))),
            "payee_name": payee_name, "description": p.get("description"),
            "reconciled": bool(p.get("reconciled_at")),
        })

    # ── 2. Journal Entries (bank GL lines) ─────────────────────────────────
    if gl_account_id:
        je_q: dict = {
            "deleted_at": None,
            "status": "posted",
            "entry_date": {"$gte": d_from, "$lte": d_to},
            "lines.coa_id": gl_account_id,
        }
        seen_je_ids: set[str] = set()
        async for je in db.journal_entries.find(je_q).sort("entry_date", 1):
            je_id = je["id"]
            if je_id in seen_je_ids or je_id in pay_je_ids:  # FIN-15: PAY and its JE are one event
                continue
            seen_je_ids.add(je_id)
            # Sum all lines that hit the bank GL account
            bank_lines = [l for l in je.get("lines", []) if l.get("coa_id") == gl_account_id]
            net_amount = sum(read_cents(l, "dr") - read_cents(l, "cr") for l in bank_lines)   # integer sen
            if net_amount == 0:
                continue  # zero-net lines don't affect the bank balance
            cands.append({
                "target_type": "journal_entry", "target_id": je_id,
                "doc_no": je.get("doc_no"), "reference": je.get("doc_no"),
                "date": je.get("entry_date"),
                "amount": cents_to_float(net_amount),  # positive=inflow, negative=outflow
                "payee_name": None,
                "description": je.get("description"),
                "reconciled": bool(je.get("reconciled_at")),
            })

    return cands
