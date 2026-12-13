"""Balance Sheet report — cumulative balances up to as_of date.

Assets (Dr-normal) = opening + Σ dr − Σ cr   (since beginning of time)
Liabilities/Equity (Cr-normal) = opening + Σ cr − Σ dr

Assets must equal Liabilities + Equity (accounting identity).
"""
import logging
from datetime import datetime
from typing import Optional

from core.db import get_db
from core.money import cents_to_float
from core.clock import today_str
from core.exceptions import ValidationError

logger = logging.getLogger("aurora.balance_sheet")


def _parse_date(s: str) -> str:
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return s
    except Exception as e:  # noqa: BLE001
        raise ValidationError(f"as_of harus YYYY-MM-DD: {e}")


async def balance_sheet(*, as_of: Optional[str] = None, dim_outlet: Optional[str] = None, scope=None) -> dict:
    """Generate BS grouped by type/sub-type. Dipotong ke brand/toko = parsial (bank & utang milik pusat)."""
    from services._finance.scope import coerce_scope

    line_match = coerce_scope(scope, dim_outlet).line_match()
    as_of = _parse_date(as_of) if as_of else today_str()  # L-37 / A1-27: tanggal WIB, bukan jam server
    db = get_db()

    base_match: dict = {
        "deleted_at": None,
        "status": "posted",
        "entry_date": {"$lte": as_of},
    }

    pipeline: list[dict] = [
        {"$match": base_match},
        {"$unwind": "$lines"},
    ]
    if line_match:
        pipeline.append({"$match": line_match})
    pipeline.append({
        "$group": {
            "_id": "$lines.coa_id",
            "dr": {"$sum": {"$ifNull": ["$lines.dr_sen", 0]}},
            "cr": {"$sum": {"$ifNull": ["$lines.cr_sen", 0]}},
        },
    })
    by_coa: dict = {}
    async for d in db.journal_entries.aggregate(pipeline):
        coa_id = d["_id"]
        if not coa_id:
            continue
        by_coa[coa_id] = {"dr": cents_to_float(d["dr"]), "cr": cents_to_float(d["cr"])}  # P3/F1: Σ sen

    # Load COAs (asset/liability/equity only)
    coas: list[dict] = []
    async for c in db.chart_of_accounts.find({
        "deleted_at": None,
        "type": {"$in": ["asset", "liability", "equity"]},
    }):
        coas.append(c)

    # Net income — must be added to equity (current period retained earnings)
    ni_dr = ni_cr = 0.0
    async for d in db.journal_entries.aggregate([
        {"$match": {**base_match}},
        {"$unwind": "$lines"},
        *([{"$match": line_match}] if line_match else []),
        {"$lookup": {
            "from": "chart_of_accounts", "localField": "lines.coa_id",
            "foreignField": "id", "as": "coa",
        }},
        {"$unwind": "$coa"},
        {"$match": {"coa.type": {"$in": ["revenue", "cogs", "expense"]}}},
        {"$group": {
            "_id": "$coa.type",
            "dr": {"$sum": {"$ifNull": ["$lines.dr_sen", 0]}},
            "cr": {"$sum": {"$ifNull": ["$lines.cr_sen", 0]}},
        }},
    ]):
        t = d["_id"]
        dr, cr = cents_to_float(d["dr"]), cents_to_float(d["cr"])
        if t == "revenue":
            ni_cr += cr - dr
        else:  # cogs, expense (Dr-normal)
            ni_dr += dr - cr
    net_income = round(ni_cr - ni_dr, 2)  # Revenue - (COGS + Expense)

    sections: dict = {"asset": [], "liability": [], "equity": []}
    totals: dict = {"asset": 0.0, "liability": 0.0, "equity": 0.0}
    for coa in coas:
        t = coa["type"]
        bal = by_coa.get(coa["id"], {"dr": 0.0, "cr": 0.0})
        normal = coa.get("normal_balance", "Dr" if t == "asset" else "Cr")
        from services._finance.balances import is_debit_normal
        if is_debit_normal(normal):
            amount = bal["dr"] - bal["cr"]
        else:
            amount = bal["cr"] - bal["dr"]
        amount = round(amount, 2)
        if amount == 0:
            continue
        sections[t].append({
            "coa_id": coa["id"],
            "code": coa["code"],
            "name": coa["name"],
            "amount": amount,
        })
        totals[t] += amount
    for k in sections:
        sections[k].sort(key=lambda r: r["code"])

    # Add current-period net income under Equity (pseudo-row)
    if net_income != 0:
        sections["equity"].append({
            "coa_id": "__ni__",
            "code": "NI",
            "name": "Net Income (current period)",
            "amount": net_income,
            "pseudo": True,
        })
        totals["equity"] += net_income

    total_assets = round(totals["asset"], 2)
    total_liab_equity = round(totals["liability"] + totals["equity"], 2)
    diff = round(total_assets - total_liab_equity, 2)

    return {
        "as_of": as_of,
        "dim_outlet": dim_outlet,
        "sections": sections,
        "totals": {
            "assets": total_assets,
            "liabilities": round(totals["liability"], 2),
            "equity": round(totals["equity"], 2),
            "liabilities_plus_equity": total_liab_equity,
            "net_income": net_income,
            "diff": diff,
            "is_balanced": abs(diff) < 0.01,
        },
    }
