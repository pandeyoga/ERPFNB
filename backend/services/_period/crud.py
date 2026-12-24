"""Accounting period CRUD."""
from __future__ import annotations

from typing import Optional

from core.clock import today_local
from core.db import get_db, serialize
from services._period._common import (
    assert_period, assert_year, gap_reason, latest_closed_period, new_period_doc, status_below,
)


def _unregistered(period: str, last_closed: Optional[str]) -> dict:
    """Baris periode yang belum terdaftar (belum pernah dipakai) — hanya untuk dilihat, tidak disimpan (M-504).

    Status mengikuti `status_below` (L-31): bulan yang lebih lama dari periode tertutup terakhir tampil `closed`."""
    status = status_below(period, last_closed)
    row = {"id": None, "period": period, "fiscal_year": int(period[:4]), "status": status, "registered": False}
    if status == "closed":
        row.update({"gap_closed": True, "close_reason": gap_reason(last_closed)})
    return row


async def register_period(period: str) -> dict:
    """Dokumen periode untuk ditulis (tutup/kunci/buka) — dibuat bila belum ada (idempoten: upsert `$setOnInsert`)."""
    db = get_db()
    p = await db.accounting_periods.find_one({"period": period})
    if not p:
        assert_period(period)
        last_closed = await latest_closed_period(db)
        doc = new_period_doc(period, status_below(period, last_closed), last_closed)
        await db.accounting_periods.update_one({"period": period}, {"$setOnInsert": doc}, upsert=True)
        p = await db.accounting_periods.find_one({"period": period}) or doc
    return serialize(p)


async def list_periods(*, year: Optional[int] = None) -> list[dict]:
    """12 bulan dari satu tahun (bawaan: tahun berjalan WIB, L-37), terbaru dulu.

    M-504: melihat tidak menulis — dulu tiap tahun yang diketik di layar (juga 0002, 0202) menyimpan 12 periode."""
    db = get_db()
    target = year if year is not None else today_local().year
    assert_year(target)
    items = await db.accounting_periods.find({"fiscal_year": year} if year is not None else {}).sort(
        [("period", -1)]).to_list(None)
    existing = {p["period"] for p in items}
    last_closed = await latest_closed_period(db)
    items += [_unregistered(p, last_closed) for p in (f"{target:04d}-{m:02d}" for m in range(1, 13))
              if p not in existing]
    items.sort(key=lambda p: p.get("period", ""), reverse=True)
    return [serialize(p) for p in items]


async def get_period(period: str) -> dict:
    """Satu periode untuk dilihat (yang belum terdaftar tidak disimpan)."""
    db = get_db()
    p = await db.accounting_periods.find_one({"period": period})
    if not p:
        assert_period(period)
        p = _unregistered(period, await latest_closed_period(db))
    return serialize(p)
