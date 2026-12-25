"""RFQ (Request for Quotation) Service — Sprint E Phase 2.

Workflow: Create RFQ → vendors submit quotes → compare side-by-side → accept best → PO draft.
Pencocokan baris barang ↔ penawaran: `services/_procurement/rfq_lines.py` (kunci `line_id`).
"""
from __future__ import annotations

import re
import logging
import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional

from core.claims import claim_transition, claimed
from core.db import get_db, serialize
from core.clock import today_local, today_str
from core.exceptions import ConflictError, ValidationError
from core.status_labels import moved_on, status_label
from services._inventory.units import checked_lines
from services._procurement import pr_progress, rfq_lines

logger = logging.getLogger("aurora.rfq")

RFQ_STATUSES = ["draft", "sent", "quotes_received", "accepted", "cancelled"]
_OPEN = ["draft", "sent", "quotes_received"]
# P1-7 (G1): transisi status lewat PUT/kirim/batal — asal yang sah (diterima hanya lewat accept_quote, yang membuat PO)
_STATUS_FROM = {"sent": ["draft"], "cancelled": _OPEN}


async def _target_outlet(data: dict, prs: list[dict], user: dict) -> str:
    """M-149: toko tujuan RFQ — PO hasilnya dikirim & dibebankan ke toko ini. Tanpa isian hanya dipakai sumber yang
    tidak ambigu (toko PR sumber, atau satu-satunya toko pengguna); dulu diam-diam toko pertama pengguna."""
    from core.security import enforce_outlet_scope
    from services import master_refs
    pr_outlets = list(dict.fromkeys(p.get("outlet_id") for p in prs if p.get("outlet_id")))
    mine = user.get("outlet_ids") or []
    outlet_id = data.get("outlet_id") or (pr_outlets[0] if len(pr_outlets) == 1 else None) \
        or (mine[0] if len(mine) == 1 and mine[0] != "*" and not pr_outlets else None)
    if not outlet_id:
        raise ValidationError("Pilih toko tujuan — PO hasil RFQ dikirim dan dibebankan ke toko itu", field="outlet_id")
    await master_refs.require_ref("outlets", outlet_id, field="outlet_id")
    enforce_outlet_scope(user, outlet_id)
    if any(o != outlet_id for o in pr_outlets):
        raise ValidationError("PR sumber milik toko lain — buat RFQ terpisah untuk tiap toko", field="pr_ids")
    return outlet_id


async def create_rfq(data: dict, user: dict) -> dict:
    if not data.get("items") and not data.get("pr_ids"):
        raise ValidationError("RFQ butuh minimal 1 item (items) atau PR sumber (pr_ids)", field="items")
    from services import procurement_reads
    pr_ids = list(dict.fromkeys(data.get("pr_ids") or []))
    prs = await procurement_reads.prs_by_ids(pr_ids)
    if len(prs) != len(pr_ids):
        raise ValidationError("PR sumber tidak ditemukan — muat ulang lalu pilih lagi", field="pr_ids")
    outlet_id = await _target_outlet(data, prs, user)
    rows = data.get("items") or [
        {"item_id": ln.get("item_id"), "item_name": pr_progress.line_name(ln), "qty": ln["qty_remaining"], "uom": ln.get("unit")}
        for pr in prs for ln in pr_progress.with_progress(pr)["lines"] if ln["qty_remaining"] > 0]
    if not rows:
        raise ValidationError("Semua barang PR ini sudah dipesan", field="pr_ids")
    db = get_db()
    now = datetime.now(timezone.utc).isoformat()
    rfq = {
        "id": str(uuid.uuid4()),
        "rfq_no": await _next_rfq_no(),
        "title": data.get("title", f"RFQ {today_local().isoformat()}"),
        "outlet_id": outlet_id,
        "brand_id": data.get("brand_id"),
        "pr_ids": pr_ids,   # linked PR docs
        "items": rfq_lines.new_items((await checked_lines(rows, unit_field="uom"))[0]),     # M-162: satuan
        "vendor_ids": data.get("vendor_ids", []),
        "deadline": data.get("deadline") or (today_local() + timedelta(days=7)).isoformat(),
        "notes": data.get("notes", ""),
        "status": "draft",
        "quotes": [],   # embedded: [{vendor_id, vendor_name, lines:[{line_id,item_id,unit_price|null,moq,lead_time_days}], …}]
        "accepted_vendor_id": None,
        "po_id": None,
        "created_by": user["id"],
        "created_at": now,
        "updated_at": now,
    }
    await db.rfqs.insert_one(rfq)
    return serialize(rfq)


async def _next_rfq_no() -> str:
    db = get_db()
    from core.clock import now_local
    yr = now_local().strftime("%y")  # L-37: tahun bisnis WIB (31 Des 17:30Z = 1 Jan WIB → RFQ-<tahun baru>)
    key = f"RFQ_SEQ_{yr}"
    res = await db.system_settings.find_one_and_update(
        {"key": key},
        {"$inc": {"seq": 1}},
        upsert=True,
        return_document=True,
    )
    seq = res.get("seq", 1) if res else 1
    return f"RFQ-{yr}-{str(seq).zfill(4)}"


async def list_rfqs(
    status: Optional[str] = None,
    outlet_id: Optional[str] = None,
    outlet_ids: Optional[list] = None,
    search: Optional[str] = None,
    page: int = 1,
    per_page: int = 20,
) -> tuple[list, dict]:
    db = get_db()
    q: dict = {"deleted_at": None}
    if status:
        q["status"] = status
    if outlet_id:
        q["outlet_id"] = outlet_id
    elif outlet_ids is not None:
        q["outlet_id"] = {"$in": outlet_ids}
    if search:
        q["$or"] = [
            {"rfq_no": {"$regex": re.escape(search), "$options": "i"}},
            {"title": {"$regex": re.escape(search), "$options": "i"}},
        ]
    skip = (page - 1) * per_page
    items = await db.rfqs.find(q).sort("created_at", -1).skip(skip).limit(per_page).to_list(per_page)
    total = await db.rfqs.count_documents(q)
    return [rfq_lines.read_rfq(serialize(i)) for i in items], {"page": page, "per_page": per_page, "total": total}


async def get_rfq(rfq_id: str) -> Optional[dict]:
    db = get_db()
    doc = await db.rfqs.find_one({"id": rfq_id})
    if not doc:
        return None
    rfq = serialize(doc)
    # B10 fix: batch-lookup vendor names (was N+1 find_one per vendor_id)
    vendor_ids = rfq.get("vendor_ids", [])
    vendors_raw = await db.vendors.find(
        {"id": {"$in": vendor_ids}},
        {"id": 1, "name": 1, "pkp": 1, "is_pkp": 1, "_id": 0}
    ).to_list(len(vendor_ids) + 1) if vendor_ids else []
    vendor_map: dict = {v["id"]: v["name"] for v in vendors_raw}
    # vendor yang sudah dihapus: label terbaca, bukan UUID mentah di UI
    for vid in vendor_ids:
        vendor_map.setdefault(vid, "(supplier tidak ditemukan)")
    rfq["vendor_map"] = vendor_map
    # status PKP menentukan PPN di PO hasilnya; layar menyebutnya sebelum penawaran diterima
    rfq["vendor_pkp"] = {v["id"]: "pkp" if vendor_is_pkp(v) else "non_pkp" if vendor_non_pkp(v) else None for v in vendors_raw}
    rfq["ppn_rate"] = await purchase_ppn_rate(today_str())
    return rfq_lines.read_rfq(rfq)


async def update_rfq(rfq_id: str, data: dict) -> Optional[dict]:
    """Ubah RFQ terbuka. Perubahan status atomik dari status asal yang sah (P1-7/G1): dulu `status` dari payload ditulis
    apa adanya — kirim/batal ∥ terima penawaran bisa membatalkan RFQ yang sudah punya PO, atau membuka lagi RFQ diterima."""
    db = get_db()
    allowed = {"title", "items", "vendor_ids", "deadline", "notes", "status", "pr_ids", "outlet_id", "brand_id"}
    updates = {k: v for k, v in data.items() if k in allowed}
    updates["updated_at"] = datetime.now(timezone.utc).isoformat()
    if "items" in updates:
        updates["items"] = rfq_lines.new_items((await checked_lines(updates["items"] or [], unit_field="uom"))[0])
    if "outlet_id" in updates:
        from services import master_refs
        if not updates["outlet_id"]:
            raise ValidationError("Toko tujuan RFQ wajib diisi", field="outlet_id")
        await master_refs.require_ref("outlets", updates["outlet_id"], field="outlet_id")
    cur = await db.rfqs.find_one({"id": rfq_id}, {"_id": 0, "status": 1})
    if not cur:
        return None
    target = updates.pop("status", None)
    if target is not None and target != cur.get("status"):
        if target not in _STATUS_FROM:
            raise ValidationError(f"Status RFQ '{target}' tidak bisa diatur langsung", field="status")
        res = await claim_transition("rfqs", rfq_id, _STATUS_FROM[target], target, set_fields=updates,
                                     message=moved_on("RFQ ini", cur.get("status"), f"tidak bisa diubah ke {status_label(target)}"),
                                     code="INVALID_STATE")
        return rfq_lines.read_rfq(serialize(res))
    res = await db.rfqs.find_one_and_update(
        {"id": rfq_id, "status": {"$nin": ["accepted", "cancelled"]}},
        {"$set": updates},
        return_document=True,
    )
    if not res:
        raise ConflictError(moved_on("RFQ ini", cur.get("status"), "tidak bisa diubah"), code="INVALID_STATE")
    return rfq_lines.read_rfq(serialize(res))


async def upsert_quote(rfq_id: str, vendor_id: str, quote_data: dict) -> Optional[dict]:
    """Upsert a vendor's quote into the RFQ. Replaces existing quote for same vendor."""
    db = get_db()
    rfq = await db.rfqs.find_one({"id": rfq_id})
    if not rfq:
        return None

    vendor = await db.vendors.find_one({"id": vendor_id})
    vendor_name = (vendor or {}).get("name") or "(supplier tidak ditemukan)"

    # M-147: baris penawaran dicocokkan ke BARIS RFQ (line_id), bukan item_id yang bisa kosong/kembar
    items = rfq_lines.items_with_ids(rfq.get("items") or [])
    found, stray = rfq_lines.match_lines(items, quote_data.get("lines") or [])
    if stray:
        raise ValidationError(f"Baris penawaran '{stray[0].get('item_name') or stray[0].get('item_id') or '-'}' tidak cocok "
                              "dengan satu barang di RFQ ini — muat ulang RFQ lalu isi harga pada barisnya", field="lines")
    lines = [{
        "line_id": it["line_id"], "item_id": it.get("item_id"), "item_name": it.get("item_name") or "",
        "unit_price": rfq_lines.price_of(ln),       # M-148: kosong/0 = tidak menawar (None)
        "moq": float(ln.get("moq") or 1), "lead_time_days": int(ln.get("lead_time_days") or 3),
        "validity_date": ln.get("validity_date"), "notes": ln.get("notes", ""),
    } for it in items for ln in [found.get(it["line_id"])] if ln]
    # RFQ lama: kunci baris ikut tersimpan supaya tetap sama saat dibaca lagi
    keyed = {} if all(it.get("line_id") for it in rfq.get("items") or []) else {"items": items}
    new_quote = {
        "vendor_id": vendor_id,
        "vendor_name": vendor_name,
        "lines": lines,
        "total_est": rfq_lines.read_quote(items, {"lines": lines})["total_est"],
        "notes": quote_data.get("notes", ""),
        "submitted_at": datetime.now(timezone.utc).isoformat(),
    }

    # Remove existing quote for this vendor
    existing_quotes = [q for q in (rfq.get("quotes") or []) if q.get("vendor_id") != vendor_id]
    existing_quotes.append(new_quote)

    # P1-7 (G1): hanya RFQ terbuka, dan daftar penawaran belum berubah sejak dibaca — dulu `$set` dari snapshot:
    # dua supplier yang menawar bersamaan saling menimpa (satu penawaran hilang), dan penawaran yang masuk setelah
    # RFQ diterima/dibatalkan mengembalikan status ke "quotes_received".
    if rfq.get("status") not in _OPEN:
        raise ConflictError(moved_on("RFQ ini", rfq.get("status"), "penawarannya tidak bisa diubah"), code="INVALID_STATE")
    await claim_transition("rfqs", rfq_id, rfq.get("status"), "quotes_received",
                           set_fields={"quotes": existing_quotes, **keyed},
                           extra_filter={"quotes": rfq.get("quotes")},
                           message="Penawaran RFQ berubah bersamaan — muat ulang lalu simpan lagi")
    return rfq_lines.read_rfq(serialize(await db.rfqs.find_one({"id": rfq_id})))


def _check_quote_acceptable(rfq: dict, quote: dict, allow_incomplete: bool) -> None:
    """M-148/M-149: penawaran tanpa harga tidak bisa menang; yang belum lengkap hanya bila pemakai menyetujuinya."""
    if not quote["quoted_items"]:
        raise ValidationError(f"{quote.get('vendor_name')} belum mengisi harga satu barang pun — isi harganya dulu",
                              field="vendor_id")
    if not quote["complete"] and not allow_incomplete:
        raise ConflictError(
            f"{quote.get('vendor_name')} tidak menawar {len(quote['missing_items'])} barang: "
            f"{', '.join(quote['missing_items'])}. Barang itu tidak ikut ke PO — lengkapi harganya, pilih supplier lain, "
            "atau terima tanpa barang itu", code="QUOTE_INCOMPLETE")
    if not rfq.get("outlet_id"):
        raise ValidationError("Toko tujuan RFQ belum diisi — pilih toko tujuan di halaman RFQ, lalu terima lagi",
                              field="outlet_id")


async def accept_quote(rfq_id: str, vendor_id: str, user: dict, allow_incomplete: bool = False) -> Optional[dict]:
    """Accept a vendor quote → auto-generate PO draft."""
    db = get_db()
    rfq = await db.rfqs.find_one({"id": rfq_id})
    if not rfq:
        return None
    rfq = rfq_lines.read_rfq(rfq)

    quote = next((q for q in rfq.get("quotes", []) if q.get("vendor_id") == vendor_id), None)
    if not quote:
        return None
    if rfq.get("status") not in _OPEN:
        raise ConflictError(f"RFQ sudah berstatus {rfq.get('status')}", code=f"ALREADY_{str(rfq.get('status')).upper()}")
    _check_quote_acceptable(rfq, quote, allow_incomplete)

    # P1-7 (G1): klaim dua fase — dulu dua klik "Terima" sama-sama membuat PO (PO kembar dari satu RFQ)
    done: dict = {"accepted_vendor_id": vendor_id}
    async with claimed("rfqs", rfq_id, _OPEN, "accepting", "accepted", done_fields=done,
                       message="RFQ sedang/sudah diterima atau berubah — muat ulang halaman",
                       code="ALREADY_ACCEPTED") as rfq:
        rfq = rfq_lines.read_rfq(rfq)
        quote = next((q for q in rfq.get("quotes", []) if q.get("vendor_id") == vendor_id), None)
        if not quote:
            raise ValidationError("Penawaran supplier ini sudah tidak ada", field="vendor_id")
        _check_quote_acceptable(rfq, quote, allow_incomplete)
        po = await _po_from_quote(rfq, rfq_id, vendor_id, quote, user)
        done["po_id"] = po.get("id")
    return {"rfq": rfq_lines.read_rfq(serialize(await db.rfqs.find_one({"id": rfq_id}))), "po": po}


_NON_PKP = {"non_pkp", "non-pkp", "nonpkp", "bukan_pkp", "tidak", "no", "false", "0"}


def vendor_is_pkp(vendor: Optional[dict]) -> bool:
    """True hanya bila master vendor menyatakan tegas PKP — baru saat itu PPN dihitung otomatis."""
    v = vendor or {}
    return any(v.get(k) not in (None, "") for k in ("pkp", "is_pkp")) and not vendor_non_pkp(v)


async def purchase_ppn_rate(on_date: str) -> float:
    """Tarif PPN efektif pembelian = tarif × DPP nilai lain pada tanggal itu, ketentuan yang sama dengan
    `tax_rules_id.compute_ppn_document` (sejak 2025: 12% × 11/12 = 11%) dan dengan 11 yang diketik di PO biasa. Dulu 12% dari
    harga penuh. Setelan "Tarif PPN pembelian" yang diisi selain tarif undang-undang = tarif efektif pilihan admin."""
    from services import tax_rules_id as rules
    from services.tax_service import get_ppn_rate
    rate = await get_ppn_rate()
    statutory = rules.statutory_ppn_rate(on_date)
    if statutory is None or abs(rate - float(statutory)) > 1e-9:
        return rate
    terms = rules.ppn_terms(on_date)
    return round(float(terms["rate"] * terms["factor"].numerator / terms["factor"].denominator), 6)


def vendor_non_pkp(vendor: Optional[dict]) -> bool:
    """True bila master vendor menyatakan tegas BUKAN PKP (`pkp` "non_pkp" / `is_pkp` false).

    Pengusaha non-PKP tidak boleh memungut PPN (UU PPN ps. 14 — perlu verifikasi konsultan pajak), jadi PO dari
    penawarannya tanpa PPN. Status tak diisi = tidak diketahui → False di sini; PO-nya juga tanpa PPN (`_po_from_quote`)."""
    v = vendor or {}
    for key in ("pkp", "is_pkp"):   # `pkp` = isian form Master Vendor, `is_pkp` = impor/API lama
        val = v.get(key)
        if val is None or val == "":
            continue
        if isinstance(val, bool):
            return not val
        return str(val).strip().lower() in _NON_PKP
    return False


async def _po_from_quote(rfq: dict, rfq_id: str, vendor_id: str, quote: dict, user: dict) -> dict:
    # Build PO doc (rfq & quote dari rfq_lines.read_rfq: baris penawaran sudah membawa qty & satuan barisnya sendiri)
    from services.procurement_service import create_po
    # F4-C: vendor non-PKP → PO tanpa PPN. Status PKP belum diisi: sama dengan PO biasa, PPN tidak dihitung sendiri — catatan
    # di PO memberi tahu penyetuju supaya statusnya dilengkapi (dulu dianggap PKP, jadi PPN masukan bisa fiktif).
    vendor = await get_db().vendors.find_one({"id": vendor_id}, {"_id": 0, "is_pkp": 1, "pkp": 1})
    pkp = vendor_is_pkp(vendor)
    ppn_rate = await purchase_ppn_rate(today_str()) if pkp else 0.0
    ppn_note = "" if pkp or vendor_non_pkp(vendor) else (
        "\nPPN belum dihitung: status PKP vendor ini belum diisi di Master Data › Vendors.")
    quoted = [ln for ln in quote["lines"] if ln["unit_price"] is not None]
    # FIN-20: field names match create_po (qty / unit_cost / unit), else the PO is zero-valued
    po_lines = [{"item_id": ln["item_id"], "item_name": ln["item_name"], "qty": ln.get("qty") or 1,
                 "unit": ln.get("uom") or "pcs", "unit_cost": ln["unit_price"], "tax_rate": ppn_rate} for ln in quoted]

    po_data = {
        "vendor_id": vendor_id,
        "outlet_id": rfq.get("outlet_id"),
        "brand_id": rfq.get("brand_id"),
        "pr_ids": rfq.get("pr_ids", []),
        "rfq_id": rfq_id,
        "lines": po_lines,
        "notes": f"Dari RFQ {rfq.get('rfq_no')}, penawaran {quote.get('vendor_name')}{ppn_note}",
        "expected_delivery_date": (today_local() + timedelta(days=max(ln.get("lead_time_days") or 3 for ln in quoted))).isoformat(),
    }
    return await create_po(po_data, user=user)


async def get_compare_matrix(rfq_id: str) -> Optional[dict]:
    """Tabel banding penawaran (barang × supplier) — lihat `rfq_lines.compare`."""
    rfq = await get_rfq(rfq_id)
    if not rfq:
        return None

    return {"rfq_id": rfq_id, "rfq_no": rfq.get("rfq_no"), "accepted_vendor_id": rfq.get("accepted_vendor_id"),
            **rfq_lines.compare(rfq, rfq.get("vendor_map") or {})}
