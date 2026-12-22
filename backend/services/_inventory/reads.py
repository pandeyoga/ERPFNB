"""Bacaan persediaan untuk modul lain — mutasi stok (`inventory_movements`) dan sesi opname (`opname_sessions`).

"Satu angka, satu fungsi" (audit skema AK1–AK3; `tests/collection_access_baseline.json`): tutup buku, dashboard,
briefing, matriks persediaan, laporan & AI memanggil fungsi di sini. Penulis mutasi tetap HANYA
`valuation.record_movements`/`reverse_movements` (ADR-0004); opname ditulis `inventory_service`. Qty = satuan dasar.
"""
from __future__ import annotations

from typing import Any, Optional

from core.db import get_db
from utils.query_parts import put, put_range


# ───────────────────────────── mutasi stok ─────────────────────────────

def _mv_q(*, outlet: Any = None, item: Any = None, movement_type: Any = None, date_from=None, date_to=None,
          date_after=None, qty_lt: Optional[float] = None) -> dict:
    """Filter mutasi non-hapus. Tanggal = `movement_date`; `date_after` = `$gt`; `qty_lt` = qty < nilai (keluar)."""
    q: dict = {"deleted_at": None}
    put(q, "outlet_id", outlet)
    put(q, "item_id", item)
    put(q, "movement_type", movement_type)
    put_range(q, "movement_date", gte=date_from, lte=date_to, gt=date_after)
    if qty_lt is not None:
        q["qty"] = {"$lt": qty_lt}
    return q


async def find_movements(*, projection: Optional[dict] = None, sort: Optional[list] = None, limit: int = 0,
                         **crit) -> list[dict]:
    cur = get_db().inventory_movements.find(_mv_q(**crit), projection)
    if sort:
        cur = cur.sort(sort)
    if limit:
        cur = cur.limit(limit)
    return await cur.to_list(limit or None)


async def stock_qty(item_id: str, outlet_id: str) -> float:
    """Saldo qty (satuan dasar) satu item di satu toko = Σ qty mutasi."""
    rows = await get_db().inventory_movements.aggregate([
        {"$match": _mv_q(item=item_id, outlet=outlet_id)},
        {"$group": {"_id": None, "balance": {"$sum": "$qty"}}},
    ]).to_list(1)
    return float(rows[0]["balance"]) if rows else 0  # money-ok: Σ qty stok (kuantitas), bukan nominal


async def outflow_since(item_id: str, outlet_id: str, since: str) -> Optional[float]:
    """Σ qty keluar (nilai negatif) sejak tanggal `since`; None bila tidak ada mutasi keluar."""
    rows = await get_db().inventory_movements.aggregate([
        {"$match": _mv_q(item=item_id, outlet=outlet_id, qty_lt=0, date_from=since)},
        {"$group": {"_id": None, "total_outflow": {"$sum": "$qty"}, "count": {"$sum": 1}}},
    ]).to_list(1)
    return rows[0].get("total_outflow") if rows else None


async def negative_stock_pair_count() -> int:
    """Jumlah pasangan (item × toko) bersaldo qty negatif."""
    rows = await get_db().inventory_movements.aggregate([
        {"$match": {"deleted_at": None}},
        {"$group": {"_id": {"item_id": "$item_id", "outlet_id": "$outlet_id"}, "qty": {"$sum": "$qty"}}},
        {"$match": {"qty": {"$lt": 0}}},
        {"$count": "n"},
    ]).to_list(1)
    return int(rows[0].get("n", 0)) if rows else 0


# ───────────────────────────── opname ─────────────────────────────

def _op_q(*, status: Any = None, outlet: Any = None, date_from=None, date_to=None) -> dict:
    q: dict = {"deleted_at": None}
    put(q, "status", status)
    put(q, "outlet_id", outlet)
    return put_range(q, "opname_date", gte=date_from, lte=date_to)


async def count_opname(**crit) -> int:
    return await get_db().opname_sessions.count_documents(_op_q(**crit))


async def find_opname(*, projection: Optional[dict] = None, sort: Optional[list] = None, **crit) -> list[dict]:
    cur = get_db().opname_sessions.find(_op_q(**crit), projection)
    if sort:
        cur = cur.sort(sort)
    return await cur.to_list(None)
