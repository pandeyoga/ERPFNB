"""Accounting period CRUD."""
from __future__ import annotations

from typing import Optional

from core.clock import today_local
from core.db import get_db, serialize
from core.exceptions import ValidationError
from services._period._common import _valid_period, latest_closed_period, new_period_doc, status_below


async def _materialize(period: str, db, last_closed: Optional[str]) -> dict:
    """Buat dokumen periode yang belum ada (idempoten, aman bila bersamaan: upsert `$setOnInsert`).

    Status awal mengikuti `status_below` (L-31): bulan yang lebih lama dari periode tertutup terakhir dibuat `closed`,
    bukan `open` — dulu membuka 12 bulan tahun lama di layar Periode membuka celah posting ke bulan yang sudah dilaporkan.
    """
    doc = new_period_doc(period, status_below(period, last_closed), last_closed)
    await db.accounting_periods.update_one({"period": period}, {"$setOnInsert": doc}, upsert=True)
    return await db.accounting_periods.find_one({"period": period}) or doc


async def list_periods(*, year: Optional[int] = None) -> list[dict]:
    """List all accounting periods, sorted by period DESC.
    Auto-fills missing months for the requested year (default: tahun berjalan WIB, L-37).
    """
    db = get_db()
    q: dict = {}
    if year is not None:
        q["fiscal_year"] = year
    items = await db.accounting_periods.find(q).sort([("period", -1)]).to_list(None)
    existing = {p["period"] for p in items}

    target_year = year if year is not None else today_local().year
    missing = [f"{target_year:04d}-{m:02d}" for m in range(1, 13)] if 1 <= target_year <= 9999 else []
    missing = [p for p in missing if p not in existing]
    if missing:
        last_closed = await latest_closed_period(db)
        for period in missing:
            items.append(await _materialize(period, db, last_closed))
    items.sort(key=lambda p: p.get("period", ""), reverse=True)
    return [serialize(p) for p in items]


async def get_period(period: str) -> dict:
    db = get_db()
    p = await db.accounting_periods.find_one({"period": period})
    if not p:
        if not _valid_period(period):
            raise ValidationError("period harus YYYY-MM")
        p = await _materialize(period, db, await latest_closed_period(db))
    return serialize(p)
