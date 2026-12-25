"""Bacaan domain pengadaan untuk modul lain — purchase request, purchase order, goods receipt.

"Satu angka, satu fungsi" (audit skema 11 Des 2026, AK1–AK3; `tests/collection_access_baseline.json`): laporan,
scorecard vendor, anomali, AI, tutup buku & dashboard memanggil fungsi di sini dengan kriteria bertipe; nama field,
dokumen terhapus dan bentuk baris GR diurus modul ini. Penulis tetap `services/procurement_service.py` (+ jalur
Finance/nota untuk GR). Uang di dokumen = rupiah + cermin `*_sen` (ADR-0012); dokumen dihidrasi `core/money_guard`.

Tanggal bisnis: PR `request_date`, PO `order_date`, GR `receive_date` (teks `YYYY-MM-DD` WIB).
"""
from __future__ import annotations

from typing import Any, Optional

from core.db import get_db
from core.enums import GrStatus, PoStatus
from services.master_refs import item_labels
from utils.query_parts import put, put_budget_range, put_not, put_range


def _date(q: dict, field: str, *, on=None, date_from=None, date_to=None, date_before=None, prefix=None) -> dict:
    return put_range(q, field, on=on, gte=date_from, lte=date_to, lt=date_before, prefix=prefix)


async def _page(cur, sort: Optional[list], limit: int) -> list[dict]:
    if sort:
        cur = cur.sort(sort)
    if limit:
        cur = cur.limit(limit)
    return await cur.to_list(limit or None)


# ───────────────────────────── purchase request ─────────────────────────────

def _pr_q(*, pr_id: Optional[str] = None, status: Any = None, outlet: Any = None, source: Any = None, on=None,
          date_from=None, date_to=None, date_before=None, budget_from=None, budget_to=None) -> dict:
    """`source` = asal PR (mis. "kdo"/"bdo"/"fdo" untuk order dapur/bar/floor); `budget_from`/`budget_to` = hari anggarannya."""
    q: dict = {"deleted_at": None}
    put(q, "id", pr_id)
    put(q, "status", status)
    put(q, "outlet_id", outlet)
    put(q, "source", source)
    put_budget_range(q, "request_date", budget_from, budget_to)
    return _date(q, "request_date", on=on, date_from=date_from, date_to=date_to, date_before=date_before)


async def with_item_names(docs: list[dict]) -> list[dict]:
    """M-125: setiap baris PR punya nama barang (`item_name` = `name`) dan satuan. Pesanan dapur/bar/floor lama hanya
    menyimpan `name` (atau hanya `item_id`) → dilengkapi dari master barang saat dibaca; dokumen di DB tidak diubah."""
    lines = [ln for d in docs for ln in (d.get("lines") or []) if isinstance(ln, dict)]
    labels = await item_labels(ln.get("item_id") for ln in lines
                               if not ((ln.get("item_name") or ln.get("name")) and ln.get("unit")))
    for ln in lines:
        master = labels.get(ln.get("item_id")) or {}
        name = ln.get("item_name") or ln.get("name") or master.get("name")
        if name:
            ln["item_name"] = ln["name"] = name
        if not ln.get("unit") and master.get("unit"):
            ln["unit"] = master["unit"]
    return docs


async def find_prs(*, projection: Optional[dict] = None, sort: Optional[list] = None, limit: int = 0,
                   **crit) -> list[dict]:
    return await with_item_names(await _page(get_db().purchase_requests.find(_pr_q(**crit), projection), sort, limit))


async def prs_by_ids(ids: list[str]) -> list[dict]:
    """PR (belum dihapus) untuk id-id ini, urut sesuai `ids` — sumber RFQ/PO dari beberapa PR."""
    docs = {d["id"]: d for d in await get_db().purchase_requests.find(
        {"id": {"$in": list(ids)}, "deleted_at": None}, {"_id": 0}).to_list(None)} if ids else {}
    return [docs[i] for i in dict.fromkeys(ids or []) if i in docs]


async def get_pr(**crit) -> Optional[dict]:
    doc = await get_db().purchase_requests.find_one(_pr_q(**crit))
    return (await with_item_names([doc]))[0] if doc else None


async def count_prs(**crit) -> int:
    return await get_db().purchase_requests.count_documents(_pr_q(**crit))


# ───────────────────────────── purchase order ─────────────────────────────

def _po_q(*, po_id: Optional[str] = None, ids: Optional[list] = None, status: Any = None, status_not: Any = None,
          vendor: Any = None, outlet: Any = None, on=None, date_from=None, date_to=None, date_before=None,
          budget_from=None, budget_to=None, include_deleted: bool = False) -> dict:
    q: dict = {} if include_deleted else {"deleted_at": None}
    put(q, "id", po_id)
    if ids is not None:
        q["id"] = {"$in": list(ids)}
    put(q, "status", status)
    put_not(q, "status", status_not)
    put(q, "vendor_id", vendor)
    put(q, "outlet_id", outlet)
    put_budget_range(q, "order_date", budget_from, budget_to)
    return _date(q, "order_date", on=on, date_from=date_from, date_to=date_to, date_before=date_before)


async def find_pos(*, projection: Optional[dict] = None, sort: Optional[list] = None, limit: int = 0,
                   **crit) -> list[dict]:
    return await _page(get_db().purchase_orders.find(_po_q(**crit), projection), sort, limit)


async def get_po(**crit) -> Optional[dict]:
    return await get_db().purchase_orders.find_one(_po_q(**crit))


async def count_pos(**crit) -> int:
    return await get_db().purchase_orders.count_documents(_po_q(**crit))


async def po_map(ids, projection: Optional[dict] = None, *, include_deleted: bool = True) -> dict[str, dict]:
    """{id: PO} untuk id yang diberikan (bawaan termasuk yang terhapus — rujukan GR lama tetap terbaca)."""
    ids = [i for i in ids if i]
    if not ids:
        return {}
    return {p["id"]: p for p in await find_pos(ids=ids, projection=projection, include_deleted=include_deleted)}


# ───────────────────────────── goods receipt ─────────────────────────────

def _gr_q(*, gr_id: Optional[str] = None, ids: Optional[list] = None, status: Any = None, status_not: Any = None,
          payment_status_not: Any = None, vendor: Any = None,
          outlet: Any = None, po: Any = None, item: Any = None, on=None, date_from=None, date_to=None,
          date_before=None, prefix=None) -> dict:
    """`item` = item di baris GR (`lines.item_id`); `po` = PO sumber. Tanggal = `receive_date`."""
    q: dict = {"deleted_at": None}
    put(q, "id", gr_id)
    if ids is not None:
        q["id"] = {"$in": list(ids)}
    put(q, "status", status)
    put_not(q, "status", status_not)
    put_not(q, "payment_status", payment_status_not)
    put(q, "vendor_id", vendor)
    put(q, "outlet_id", outlet)
    put(q, "po_id", po)
    put(q, "lines.item_id", item)
    return _date(q, "receive_date", on=on, date_from=date_from, date_to=date_to, date_before=date_before, prefix=prefix)


async def find_grs(*, projection: Optional[dict] = None, sort: Optional[list] = None, limit: int = 0,
                   **crit) -> list[dict]:
    return await _page(get_db().goods_receipts.find(_gr_q(**crit), projection), sort, limit)


async def get_gr(**crit) -> Optional[dict]:
    return await get_db().goods_receipts.find_one(_gr_q(**crit))


async def posted_gr_lines(item_id: str) -> list[dict]:
    """Baris GR posted untuk satu item: `{vendor_id, po_id, receive_date, unit_cost, qty}` (riwayat harga/lead time)."""
    return await get_db().goods_receipts.aggregate([
        {"$match": {"deleted_at": None, "status": GrStatus.POSTED, "lines.item_id": item_id}},
        {"$unwind": "$lines"},
        {"$match": {"lines.item_id": item_id}},
        {"$project": {"_id": 0, "vendor_id": 1, "po_id": 1, "receive_date": 1, "unit_cost": "$lines.unit_cost",
                      "qty": "$lines.qty_received"}},
    ]).to_list(None)


async def last_posted_gr_line_by_item(item_ids: list[str], *, outlet: Optional[str] = None) -> dict[str, dict]:
    """GR posted terakhir per item (urut `receive_date`, lalu `created_at`, menurun):
    `{item_id: {vendor_id, unit_cost, unit, qty, received_date, po_id}}`. `unit_cost` per `unit` baris GR (bukan satuan
    dasar) → bandingkan/tampilkan lewat `_inventory.units.convert_price`."""
    match: dict = {"deleted_at": None, "status": GrStatus.POSTED, "lines.item_id": {"$in": item_ids}}
    if outlet:
        match["outlet_id"] = outlet
    rows = await get_db().goods_receipts.aggregate([
        {"$match": match},
        {"$unwind": "$lines"},
        {"$match": {"lines.item_id": {"$in": item_ids}}},
        {"$sort": {"receive_date": -1, "created_at": -1}},
        {"$group": {"_id": "$lines.item_id", "vendor_id": {"$first": "$vendor_id"},
                    "unit_cost": {"$first": "$lines.unit_cost"}, "unit": {"$first": "$lines.unit"}, "qty": {"$first": "$lines.qty_received"},
                    "received_date": {"$first": "$receive_date"}, "po_id": {"$first": "$po_id"}}},
    ]).to_list(None)
    return {r["_id"]: r for r in rows}


async def last_sent_po_line_by_item(item_ids: list[str]) -> dict[str, dict]:
    """PO terakhir yang sudah dikirim ke supplier per item (urut `order_date`, lalu `created_at`, menurun) — barangnya
    mungkin belum datang: `{item_id: {vendor_id, unit_cost, unit, order_date}}`. `unit_cost` per `unit` baris PO."""
    rows = await get_db().purchase_orders.aggregate([
        {"$match": {"deleted_at": None, "lines.item_id": {"$in": item_ids},
                    "status": {"$in": [PoStatus.SENT, PoStatus.PARTIAL, PoStatus.RECEIVED, PoStatus.CLOSED]}}},
        {"$unwind": "$lines"},
        {"$match": {"lines.item_id": {"$in": item_ids}}},
        {"$sort": {"order_date": -1, "created_at": -1}},
        {"$group": {"_id": "$lines.item_id", "vendor_id": {"$first": "$vendor_id"}, "unit_cost": {"$first": "$lines.unit_cost"},
                    "unit": {"$first": "$lines.unit"}, "order_date": {"$first": "$order_date"}}},
    ]).to_list(None)
    return {r["_id"]: r for r in rows}


async def gr_spend_by_vendor(*, prefix: Optional[str] = None, limit: int = 10) -> list[dict]:
    """Belanja GR posted per vendor (Σ grand_total sen, terbesar dulu): `[{"_id": vendor_id, "spend", "count"}]`."""
    match: dict = {"deleted_at": None, "status": GrStatus.POSTED}
    if prefix:
        _date(match, "receive_date", prefix=prefix)
    return await get_db().goods_receipts.aggregate([
        {"$match": match},
        {"$group": {"_id": "$vendor_id", "spend": {"$sum": "$grand_total_sen"},   # ADR-0012: Σ integer sen
                    "count": {"$sum": 1}}},
        {"$sort": {"spend": -1}},
        {"$limit": limit},
    ]).to_list(None)
