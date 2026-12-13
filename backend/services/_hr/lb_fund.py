"""HR sub-module: LB Fund Ledger.

Auto-extracted from former monolithic hr_service.py for maintainability.

P3/F6 (ADR-0012): `amount` & `balance_after` ditulis ganda (`*_sen` integer + cermin rupiah); saldo = Σ `amount_sen`
bertanda arah (masuk +, keluar −) → rupiah sekali di akhir (dulu Σ float).
"""
import uuid
from typing import Optional

from core.db import get_db, serialize
from core.money import HALF_UP, cents_to_float, dual, to_cents
from services._money.spec import mark
from services.hr_constants import _now


async def _balance_sen(match: dict) -> int:
    """Σ mutasi LB (sen) untuk filter `match`: masuk +, keluar −."""
    rows = await get_db().lb_fund_ledger.aggregate([
        {"$match": match},
        {"$group": {
            "_id": None,
            "balance": {"$sum": {"$cond": [
                {"$eq": ["$direction", "in"]}, "$amount_sen", {"$multiply": ["$amount_sen", -1]},
            ]}},
        }},
    ]).to_list(1)
    return rows[0]["balance"] if rows else 0


async def lb_fund_balance(*, outlet_ids: Optional[list[str]] = None) -> float:
    """Saldo LB Fund (rupiah) — satu angka untuk daftar LB & dasbor HR. `outlet_ids` = lingkup toko (None = Group)."""
    q: dict = {"deleted_at": None}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    return cents_to_float(await _balance_sen(q))


async def _lb_ledger_add(
    *, entry_date: str, direction: str, amount: float,
    source_type: str, source_id: Optional[str] = None,
    outlet_id: Optional[str] = None, description: Optional[str] = None,
) -> dict:
    """Catat mutasi LB. `amount` = rupiah (≥ 0; arah lewat `direction`), dibulatkan ke sen HALF_UP sekali."""
    db = get_db()
    amt = to_cents(amount, rounding=HALF_UP)
    # Compute new running balance
    cur = await _balance_sen({"deleted_at": None})
    delta = amt if direction == "in" else -amt
    doc = {
        "id": str(uuid.uuid4()),
        "entry_date": entry_date,
        "direction": direction,
        **dual("amount", amt),
        "source_type": source_type,
        "source_id": source_id,
        "outlet_id": outlet_id,
        "description": description,
        **dual("balance_after", cur + delta),
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        **mark("lb_fund_ledger"),
    }
    await db.lb_fund_ledger.insert_one(doc)
    return serialize(doc)


async def list_lb_fund(*, page: int = 1, per_page: int = 50, outlet_ids: Optional[list[str]] = None):
    db = get_db()
    q: dict = {"deleted_at": None}
    if outlet_ids is not None:  # P1-16: lingkup toko pemanggil (None = Group)
        q["outlet_id"] = {"$in": list(outlet_ids)}
    skip = (page - 1) * per_page
    items = await db.lb_fund_ledger.find(q).sort([("entry_date", -1), ("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.lb_fund_ledger.count_documents(q)
    balance = await lb_fund_balance(outlet_ids=outlet_ids)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total, "balance": balance}
