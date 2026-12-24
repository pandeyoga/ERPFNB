"""Vendor Item Service — manage vendor's actual item catalog.

Vendor Item = harga aktual yang dibayar ke vendor.
Auto-updated dari PO (saat DIKIRIM — L-47, bukan draft; dibatalkan → `revert_po`) dan GR (saat posting/receiving).
Beda dari Market List Reference Price yang adalah benchmark kuartalan.
"""
import re
import logging
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from typing import Optional

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.db import get_db, serialize
from core.exceptions import NotFoundError
from models.market_list import make_price_history
from core.clock import now_iso as _now

logger = logging.getLogger("aurora.vendor_item")


async def upsert_vendor_item(
    vendor_id: str,
    item_id: str,
    unit: str,
    new_price: float,
    *,
    source: str,  # "po" | "gr" | "manual"
    source_doc_id: Optional[str] = None,
    source_doc_no: Optional[str] = None,
    date: Optional[str] = None,
    qty: float = 0,
    user_id: str = "system",
    notes: Optional[str] = None,
    skip_if_same_price: bool = True,
) -> dict:
    """Upsert vendor item record and write price history if price changed.

    L-47 / A2-21 (E-51, audit data 2026-12-12): satu baris per (vendor, item, satuan) lewat upsert atomik + index unik
    `vendor_items_key_unique` (dulu cari-lalu-sisip → baris ganda bila bersamaan); hitungan qty `$inc`; asal harga
    ditandai (`price_source`, `price_source_doc_id/_no`) agar harga dari PO bisa dibedakan & dibatalkan (`revert_po`).
    Harga dari PO hanya masuk saat PO dikirim (procurement_service.send_po), bukan saat draft."""
    db = get_db()
    today = date or _biz_today()
    if source == "manual":  # P2-3: rujukan master harus ada & aktif (PO/GR sudah divalidasi di dokumennya)
        from services import master_refs
        await master_refs.require_ref("vendors", vendor_id, field="vendor_id")
        await master_refs.require_ref("items", item_id, field="item_id")
    key = {"vendor_id": vendor_id, "item_id": item_id, "unit": unit}
    base = {
        "id": _new_id(), "vendor_id": vendor_id, "item_id": item_id, "unit": unit, "current_price": 0.0,
        "min_order_qty": 0.0, "lead_time_days": 0, "is_preferred": False, "availability_status": "available",
        "unavailable_since": None, "unavailable_count": 0, "last_available_date": today,
        "last_po_date": None, "last_po_no": None, "last_gr_date": None, "last_gr_no": None,
        "total_po_qty": 0.0, "total_gr_qty": 0.0, "notes": notes, "created_at": _now(), "created_by": user_id,
        "created_from": {"source": source, "doc_id": source_doc_id},
    }
    try:
        existing = await db.vendor_items.find_one_and_update(key, {"$setOnInsert": base}, upsert=True,
                                                             return_document=ReturnDocument.BEFORE)
    except DuplicateKeyError:  # dibuat bersamaan oleh proses lain — index unik menjamin satu baris; pakai baris itu
        existing = await db.vendor_items.find_one(key)
    row = existing or await db.vendor_items.find_one(key)
    # money-ok: harga satuan katalog vendor (ADR-0004), bukan nominal
    old_price = float((existing or {}).get("current_price") or 0.0)

    updates: dict = {"updated_at": _now()}
    inc: dict = {}
    if source == "po":
        updates.update(last_po_date=today, last_po_no=source_doc_no)
        inc["total_po_qty"] = float(qty or 0)
    elif source == "gr":
        updates.update(last_gr_date=today, last_gr_no=source_doc_no)
        inc["total_gr_qty"] = float(qty or 0)
    # GR = harga aktual (selalu); PO hanya bila belum ada harga GR; manual selalu
    if new_price > 0 and (source in ("gr", "manual") or (source == "po" and not row.get("last_gr_date"))):
        updates.update(current_price=new_price, price_source=source, price_source_doc_id=source_doc_id,
                       price_source_doc_no=source_doc_no, price_date=today)
        if source == "gr":
            updates.update(availability_status="available", last_available_date=today)
    await db.vendor_items.update_one({"id": row["id"]}, {"$set": updates, **({"$inc": inc} if inc else {})})

    # Write price history if price actually changed
    final_new_price = updates.get("current_price", old_price)
    if abs(final_new_price - old_price) > 0.01:
        ph = make_price_history(
            vendor_item_id=row["id"],
            vendor_id=vendor_id,
            item_id=item_id,
            unit=unit,
            old_price=old_price,
            new_price=final_new_price,
            effective_date=today,
            source=source,
            source_doc_id=source_doc_id,
            source_doc_no=source_doc_no,
            notes=notes or (f"Pertama kali tercatat dari {source.upper()} {source_doc_no or ''}" if not existing else None),
            changed_by=user_id,
        )
        await db.vendor_item_price_history.insert_one(ph)
        logger.info(f"Price history: {vendor_id}/{item_id} {old_price}→{final_new_price} ({source})")

    fresh = await db.vendor_items.find_one({"id": row["id"]})
    return serialize(fresh)


async def revert_po(po_doc: dict, *, user_id: str = "system") -> dict:
    """L-47: PO yang dibatalkan tidak meninggalkan harga palsu di katalog vendor.

    Riwayat harga dari PO itu ditandai `voided` (tidak lagi dipakai `latest_prices`); harga baris yang masih berasal
    dari PO itu dikembalikan ke harga sebelum PO; qty PO dikurangi; baris yang lahir dari PO itu tanpa dasar lain
    (belum ada GR/PO lain) dihapus. Dipanggil sesudah pembatalan (best-effort, katalog bukan data uang)."""
    db = get_db()
    po_id, vendor_id = po_doc.get("id"), po_doc.get("vendor_id")
    if not po_id or not vendor_id:
        return {"reverted": 0, "removed": 0}
    qty_by_key: dict[tuple, float] = {}
    for ln in po_doc.get("lines") or []:
        if ln.get("item_id"):
            k = (ln["item_id"], ln.get("unit", "pcs"))
            qty_by_key[k] = qty_by_key.get(k, 0.0) + float(ln.get("qty", 0) or 0)
    reverted = removed = 0
    for (item_id, unit), qty in qty_by_key.items():
        row = await db.vendor_items.find_one({"vendor_id": vendor_id, "item_id": item_id, "unit": unit})
        if not row:
            continue
        mine = {"vendor_item_id": row["id"], "source_doc_id": po_id}
        first = await db.vendor_item_price_history.find_one({**mine, "voided": {"$ne": True}}, sort=[("created_at", 1)])
        await db.vendor_item_price_history.update_many(mine, {"$set": {"voided": True, "voided_at": _now(),
                                                                       "void_reason": "PO dibatalkan"}})
        gone = await db.vendor_items.delete_one({"id": row["id"], "created_from.doc_id": po_id,
                                                 "total_gr_qty": {"$in": [0, 0.0, None]},
                                                 "total_po_qty": {"$lte": qty + 1e-6},
                                                 "price_source_doc_id": {"$in": [po_id, None]}})
        if gone.deleted_count:
            removed += 1
            continue
        live = {"vendor_item_id": row["id"], "voided": {"$ne": True}}
        updates: dict = {"updated_at": _now()}
        if row.get("price_source") == "po" and row.get("price_source_doc_id") == po_id:
            prev = await db.vendor_item_price_history.find_one(live, sort=[("effective_date", -1), ("created_at", -1)])
            # money-ok: harga satuan katalog vendor (ADR-0004), bukan nominal
            updates.update(current_price=float(first["old_price"]) if first else float(row.get("current_price") or 0),
                           price_source=(prev or {}).get("source"), price_source_doc_id=(prev or {}).get("source_doc_id"),
                           price_source_doc_no=(prev or {}).get("source_doc_no"))
            reverted += 1
        if po_doc.get("doc_no") and row.get("last_po_no") == po_doc.get("doc_no"):
            prev_po = await db.vendor_item_price_history.find_one({**live, "source": "po"},
                                                                  sort=[("effective_date", -1), ("created_at", -1)])
            updates.update(last_po_no=(prev_po or {}).get("source_doc_no"),
                           last_po_date=(prev_po or {}).get("effective_date"))
        await db.vendor_items.update_one({"id": row["id"]}, {"$set": updates, "$inc": {"total_po_qty": -qty}})
    if reverted or removed:
        logger.info("vendor_items: PO %s dibatalkan — %d harga dikembalikan, %d baris dihapus (oleh %s)",
                    po_doc.get("doc_no") or po_id, reverted, removed, user_id)
    return {"reverted": reverted, "removed": removed}


def _new_id() -> str:
    import uuid
    return str(uuid.uuid4())


async def upsert_from_po(po_doc: dict, *, user_id: str = "system") -> None:
    """Hook: dipanggil saat PO DIKIRIM (L-47 — bukan saat draft dibuat). Updates vendor_items for each PO line."""
    vendor_id = po_doc.get("vendor_id")
    if not vendor_id:
        return
    po_date = po_doc.get("order_date") or _biz_today()  # L-37: WIB
    doc_no = po_doc.get("doc_no", "")
    doc_id = po_doc.get("id", "")
    for ln in po_doc.get("lines") or []:
        item_id = ln.get("item_id")
        if not item_id:
            continue
        unit = ln.get("unit", "pcs")
        # money-ok: harga satuan katalog vendor (ADR-0004), bukan nominal
        unit_cost = float(ln.get("unit_cost", 0) or 0)
        qty = float(ln.get("qty", 0) or 0)
        try:
            await upsert_vendor_item(
                vendor_id=vendor_id,
                item_id=item_id,
                unit=unit,
                new_price=unit_cost,
                source="po",
                source_doc_id=doc_id,
                source_doc_no=doc_no,
                date=po_date,
                qty=qty,
                user_id=user_id,
            )
        except Exception as e:
            logger.warning(f"vendor_item upsert from PO failed for item {item_id}: {e}")


async def upsert_from_gr(gr_doc: dict, *, user_id: str = "system") -> None:
    """Hook: called after GR is posted. Updates vendor_items with ACTUAL received price."""
    vendor_id = gr_doc.get("vendor_id")
    if not vendor_id:
        return
    gr_date = gr_doc.get("receive_date") or _biz_today()  # L-37: WIB
    doc_no = gr_doc.get("doc_no", "")
    doc_id = gr_doc.get("id", "")
    for ln in gr_doc.get("lines") or []:
        item_id = ln.get("item_id")
        if not item_id:
            continue
        unit = ln.get("unit", "pcs")
        # money-ok: harga satuan katalog vendor (ADR-0004), bukan nominal
        unit_cost = float(ln.get("unit_cost", 0) or 0)
        qty_received = float(ln.get("qty_received", 0) or 0)
        if qty_received <= 0:
            continue  # ditolak seluruhnya — harga tidak dibayar, jangan jadi "harga terakhir"
        try:
            await upsert_vendor_item(
                vendor_id=vendor_id,
                item_id=item_id,
                unit=unit,
                new_price=unit_cost,
                source="gr",
                source_doc_id=doc_id,
                source_doc_no=doc_no,
                date=gr_date,
                qty=qty_received,
                user_id=user_id,
            )
        except Exception as e:
            logger.warning(f"vendor_item upsert from GR failed for item {item_id}: {e}")


# =================== QUERIES ===================

async def get_vendor_catalog(
    vendor_id: str,
    *,
    page: int = 1,
    per_page: int = 50,
    search: Optional[str] = None,
) -> tuple[list[dict], dict]:
    """Get all items in vendor's catalog with enrichment."""
    db = get_db()
    q: dict = {"vendor_id": vendor_id}
    if search:
        # Search by item name requires a join — fetch item ids first
        item_docs = await db.items.find(
            {"name": {"$regex": re.escape(search), "$options": "i"}, "deleted_at": None}
        ).to_list(200)
        item_ids = [d["id"] for d in item_docs]
        q["item_id"] = {"$in": item_ids}

    skip = (page - 1) * per_page
    docs = await db.vendor_items.find(q).sort([
        ("last_gr_date", -1), ("last_po_date", -1)
    ]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.vendor_items.count_documents(q)

    # Enrich with item details + market ref price
    item_ids = [d["item_id"] for d in docs]
    items = await db.items.find({"id": {"$in": item_ids}, "deleted_at": None}).to_list(per_page)
    item_map = {i["id"]: i for i in items}

    from services.market_list_service import get_ref_prices_bulk
    ref_prices = await get_ref_prices_bulk(item_ids)

    cat_ids = list({i.get("category_id") for i in items if i.get("category_id")})
    cats = await db.categories.find({"id": {"$in": cat_ids}}).to_list(100)
    cat_map = {c["id"]: c["name"] for c in cats}

    enriched = []
    for d in docs:
        item = item_map.get(d["item_id"], {})
        ref = ref_prices.get(d["item_id"])
        result = serialize(d)
        result["item_name"] = item.get("name", "")
        result["item_code"] = item.get("code", "")
        result["item_unit"] = item.get("unit_default", "")
        result["category_name"] = cat_map.get(item.get("category_id", ""), "")
        result["ref_price"] = ref["ref_price"] if ref else None
        result["ref_quarter_label"] = ref["quarter_label"] if ref else None
        # Deviation from market reference
        if ref and ref.get("ref_price") and d.get("current_price"):
            deviation = ((d["current_price"] - ref["ref_price"]) / ref["ref_price"]) * 100
            result["deviation_pct"] = round(deviation, 2)
        else:
            result["deviation_pct"] = None
        enriched.append(result)

    return enriched, {"page": page, "per_page": per_page, "total": total}


async def get_item_vendors(
    item_id: str,
    *,
    include_unavailable: bool = False,
) -> list[dict]:
    """Get all vendors that supply an item, sorted by price."""
    db = get_db()
    q: dict = {"item_id": item_id}
    if not include_unavailable:
        q["availability_status"] = {"$ne": "discontinued"}

    docs = await db.vendor_items.find(q).sort([("current_price", 1)]).to_list(50)

    vendor_ids = [d["vendor_id"] for d in docs]
    vendors = await db.vendors.find({"id": {"$in": vendor_ids}, "deleted_at": None}).to_list(50)
    vendor_map = {v["id"]: v for v in vendors}

    from services.market_list_service import get_ref_price
    ref = await get_ref_price(item_id)
    ref_price_val = ref.get("ref_price") if ref else None

    result = []
    for d in docs:
        vendor = vendor_map.get(d["vendor_id"], {})
        enriched = serialize(d)
        enriched["vendor_name"] = vendor.get("name", "")
        enriched["vendor_code"] = vendor.get("code", "")
        enriched["vendor_phone"] = vendor.get("phone", "")
        enriched["ref_price"] = ref_price_val
        if ref_price_val and d.get("current_price"):
            # money-ok: persentase deviasi harga (rasio), bukan nominal
            enriched["deviation_pct"] = round(((d["current_price"] - ref_price_val) / ref_price_val) * 100, 2)
        else:
            enriched["deviation_pct"] = None
        result.append(enriched)

    return result


async def get_price_history(
    vendor_id: str,
    item_id: str,
    *,
    unit: Optional[str] = None,
    limit: int = 20,
) -> list[dict]:
    """Get price change history for a vendor-item pair."""
    db = get_db()
    q: dict = {"vendor_id": vendor_id, "item_id": item_id}
    if unit:
        q["unit"] = unit
    docs = await db.vendor_item_price_history.find(q).sort(
        [("effective_date", -1), ("created_at", -1)]
    ).limit(limit).to_list(limit)
    return [serialize(d) for d in docs]


async def latest_prices(item_ids: list[str]) -> dict[str, dict]:
    """Harga vendor terakhir per item (semua vendor), dari riwayat harga vendor item (PO, GR, manual).

    Fungsi baca resmi domain vendor item untuk modul lain — satu query untuk banyak item (bukan N+1).
    Returns {item_id: {"price", "vendor_id", "unit", "valid_from", "source"}}; item tanpa harga > 0 tidak ada
    di hasil. `unit` ikut dikembalikan: jangan membandingkan harga beda satuan.
    """
    ids = [i for i in dict.fromkeys(item_ids or []) if i]
    if not ids:
        return {}
    db = get_db()
    pipeline = [
        {"$match": {"item_id": {"$in": ids}, "new_price": {"$gt": 0}, "voided": {"$ne": True}}},  # L-47: PO batal
        {"$sort": {"effective_date": -1, "created_at": -1}},
        {"$group": {
            "_id": "$item_id",
            "price": {"$first": "$new_price"},
            "vendor_id": {"$first": "$vendor_id"},
            "unit": {"$first": "$unit"},
            "valid_from": {"$first": "$effective_date"},
            "source": {"$first": "$source"},
        }},
    ]
    out: dict[str, dict] = {}
    async for row in db.vendor_item_price_history.aggregate(pipeline):
        out[row["_id"]] = {k: row.get(k) for k in ("price", "vendor_id", "unit", "valid_from", "source")}
    return out


async def _set_availability(vendor_id: str, item_id: str, unit: Optional[str], update: dict) -> dict:
    """A2-21: tanpa `unit` berlaku untuk SEMUA satuan vendor-item itu (dulu hanya satu baris acak yang berubah)."""
    db = get_db()
    q = {"vendor_id": vendor_id, "item_id": item_id, **({"unit": unit} if unit else {})}
    res = await db.vendor_items.update_many(q, update)
    if not res.matched_count:
        raise NotFoundError("Barang ini belum ada di katalog vendor tersebut. Tambahkan dulu di Katalog Vendor, "
                            "atau pilih vendor lain untuk barang ini")
    return serialize(await db.vendor_items.find_one(q, sort=[("updated_at", -1)]))


async def mark_unavailable(vendor_id: str, item_id: str, *, user: dict, unit: Optional[str] = None) -> dict:
    """Mark item as unavailable from a vendor."""
    return await _set_availability(vendor_id, item_id, unit, {
        "$set": {"availability_status": "unavailable", "unavailable_since": _biz_today(), "updated_at": _now()},
        "$inc": {"unavailable_count": 1}})


async def mark_available(vendor_id: str, item_id: str, *, user: dict, unit: Optional[str] = None) -> dict:
    """Mark item as available again from a vendor."""
    return await _set_availability(vendor_id, item_id, unit, {
        "$set": {"availability_status": "available", "last_available_date": _biz_today(), "unavailable_since": None,
                 "updated_at": _now()}})
