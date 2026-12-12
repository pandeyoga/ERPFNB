"""Procurement portal services: PR, PO, GR."""
import re
import uuid
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime, timezone
from typing import Optional

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.exceptions import ConflictError, NotFoundError, ValidationError, AuroraException
from core.tx import run_in_transaction, tx_active
from pymongo.errors import DuplicateKeyError
from services import approval_service, journal_service, outlet_budget_service
from services._inventory import movement_types as MT
from services._inventory import valuation as inv_valuation
from services._inventory.units import validate_line_units
from utils.invoice_no import AP_ACTIVE_STATUSES, GR_ACTIVE_STATUSES, normalize_invoice_no
from utils.number_series import next_doc_no

# Alasan barang ditolak saat GR (Tahap 2 sourcing: kualitas terukur). Label tampil di UI (GRForm / GRList).
GR_REJECT_REASONS: dict[str, str] = {
    "busuk": "Busuk / tidak segar",
    "rusak": "Rusak / cacat",
    "spesifikasi": "Tidak sesuai spesifikasi",
    "kedaluwarsa": "Kedaluwarsa / tanggal pendek",
    "suhu": "Suhu tidak sesuai",
    "kemasan": "Kemasan rusak",
    "salah_item": "Salah item",
    "lainnya": "Lainnya",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# =================== PURCHASE REQUEST ===================

async def get_pr_by_id(id_: str) -> dict | None:
    """Fetch a single PR by id."""
    db = get_db()
    doc = await db.purchase_requests.find_one({"id": id_, "deleted_at": None})
    return serialize(doc) if doc else None


async def list_prs(
    *, outlet_ids: Optional[list[str]] = None, status: Optional[str] = None,
    source: Optional[str] = None, page: int = 1, per_page: int = 20,
):
    db = get_db()
    q: dict = {"deleted_at": None}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": outlet_ids}
    if status:
        q["status"] = status
    if source:
        q["source"] = source
    skip = (page - 1) * per_page
    items = await db.purchase_requests.find(q).sort([("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.purchase_requests.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


async def create_pr(payload: dict, *, user: dict) -> dict:
    db = get_db()
    if not payload.get("lines"):
        raise ValidationError("Minimal 1 line item")
    # AUDIT FIX: Validate all line quantities > 0
    for idx, line in enumerate(payload["lines"]):
        qty = float(line.get("qty", 0) or 0)
        if qty <= 0:
            raise ValidationError(f"Line {idx+1}: Quantity harus lebih dari 0", field="qty")

    # Outlet Operational Budget guard (KDO/FDO/BDO only; non-draft PRs only)
    # Block over-budget or no-budget PRs unless caller explicitly skips.
    # P0-11: status is server-controlled (draft|submitted only); skip_budget_check is not client-settable
    status = "draft" if payload.get("status") == "draft" else "submitted"
    if status == "submitted":
        verdict = await outlet_budget_service.check_pr_against_budget(payload)
        if verdict.get("block"):
            # Carry full verdict via AuroraException 'extra' (field surfaces in envelope)
            raise AuroraException(
                verdict.get("message", "PR diblokir oleh Outlet Operational Budget"),
                code="OUTLET_BUDGET_BLOCK",
                status_code=422,
                field=str(verdict.get("reason", "")),
            )
    doc_no = await next_doc_no("PR")
    doc = {
        "id": str(uuid.uuid4()),
        "doc_no": doc_no,
        "requester_user_id": user["id"],
        "outlet_id": payload.get("outlet_id"),
        "brand_id": payload.get("brand_id"),
        "request_date": payload.get("request_date")
            or _biz_today(),
        "needed_by": payload.get("needed_by"),
        "source": payload.get("source", "manual"),
        "lines": payload["lines"],
        "notes": payload.get("notes"),
        "status": status,
        "approval_chain": [],
        "submitted_at": _now() if status != "draft" else None,
        "converted_to_po_ids": [],
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"],
    }
    await db.purchase_requests.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="purchase_request",
                    entity_id=doc["id"], action="create")
    # Notify approvers if PR is submitted
    if doc["status"] in ("submitted", "awaiting_approval"):
        try:
            state = await approval_service.evaluate("purchase_request", serialize(doc))
            await approval_service.notify_pending_approvers(
                "purchase_request", serialize(doc), state=state, triggered_by=user,
            )
        except Exception:  # noqa: BLE001
            pass
    return serialize(doc)


async def approve_pr(id_: str, *, user: dict, note: str | None = None) -> dict:
    """Approve a PR step via the multi-tier approval engine.
    Returns the updated PR doc.
    """
    res = await approval_service.approve("purchase_request", id_, user=user, note=note)
    return res["entity"]


async def reject_pr(id_: str, *, user: dict, reason: str) -> dict:
    res = await approval_service.reject("purchase_request", id_, user=user, reason=reason)
    return res["entity"]


async def get_pr_approval_state(id_: str) -> dict:
    """Return the approval state (current step, tier, completion) for a PR."""
    db = get_db()
    pr = await db.purchase_requests.find_one({"id": id_, "deleted_at": None})
    if not pr:
        raise NotFoundError("PR")
    return await approval_service.evaluate("purchase_request", serialize(pr))


# =================== PURCHASE ORDER ===================

async def get_po_by_id(id_: str) -> dict | None:
    """Fetch a single PO by id."""
    db = get_db()
    doc = await db.purchase_orders.find_one({"id": id_, "deleted_at": None})
    return serialize(doc) if doc else None


async def list_pos(
    *, status: Optional[str] = None, vendor_id: Optional[str] = None,
    outlet_id: Optional[str] = None, outlet_ids: Optional[list[str]] = None,
    page: int = 1, per_page: int = 20,
):
    db = get_db()
    q: dict = {"deleted_at": None}
    if status:
        q["status"] = status
    if vendor_id:
        q["vendor_id"] = vendor_id
    if outlet_id:
        q["outlet_id"] = outlet_id
    elif outlet_ids is not None:
        q["outlet_id"] = {"$in": outlet_ids}
    skip = (page - 1) * per_page
    items = await db.purchase_orders.find(q).sort([("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.purchase_orders.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


async def create_po(payload: dict, *, user: dict) -> dict:
    db = get_db()
    if not payload.get("lines"):
        raise ValidationError("Minimal 1 line item")
    if not payload.get("vendor_id"):
        raise ValidationError("Vendor wajib", field="vendor_id")
    if not payload.get("outlet_id"):
        raise ValidationError("Outlet wajib untuk PO", field="outlet_id")
    pr_ids = payload.get("pr_ids") or []
    if pr_ids:
        bad = await db.purchase_requests.count_documents(
            {"id": {"$in": pr_ids}, "$or": [{"status": {"$ne": "approved"}}, {"deleted_at": {"$ne": None}}]})
        if bad or await db.purchase_requests.count_documents({"id": {"$in": pr_ids}}) != len(set(pr_ids)):
            raise ValidationError("Hanya PR berstatus approved yang bisa dikonversi ke PO", field="pr_ids")
    doc_no = await next_doc_no("PO")
    lines = []
    subtotal = 0.0
    tax_total = 0.0
    for i, ln in enumerate(payload["lines"]):
        qty = float(ln.get("qty", 0) or 0)
        unit_cost = float(ln.get("unit_cost", 0) or 0)
        discount = float(ln.get("discount", 0) or 0)
        tax_rate = float(ln.get("tax_rate", 0) or 0)
        # FIN-14: PO lines must be economically valid (qty>0, no negative price/discount, sane tax)
        if qty <= 0:
            raise ValidationError(f"Baris {i + 1}: qty harus > 0", field=f"lines[{i}].qty")
        if unit_cost < 0 or discount < 0:
            raise ValidationError(f"Baris {i + 1}: harga/diskon tidak boleh negatif", field=f"lines[{i}]")
        if discount > qty * unit_cost:
            raise ValidationError(f"Baris {i + 1}: diskon melebihi nilai baris", field=f"lines[{i}].discount")
        if tax_rate > 1:
            tax_rate = tax_rate / 100  # "11" (percent) → 0.11 fraction, like payments do
        if not 0 <= tax_rate <= 0.5:
            raise ValidationError(f"Baris {i + 1}: tarif pajak tidak wajar", field=f"lines[{i}].tax_rate")
        line_subtotal = qty * unit_cost - discount
        line_tax = line_subtotal * tax_rate
        total = line_subtotal + line_tax
        lines.append({**ln, "qty": qty, "unit_cost": unit_cost,
                      "discount": discount, "tax_rate": tax_rate, "total": total})
        subtotal += line_subtotal
        tax_total += line_tax
    grand = subtotal + tax_total
    doc = {
        "id": str(uuid.uuid4()),
        "doc_no": doc_no,
        "vendor_id": payload["vendor_id"],
        "outlet_id": payload["outlet_id"],
        "pr_ids": payload.get("pr_ids", []),
        "order_date": payload.get("order_date")
            or _biz_today(),
        "expected_delivery_date": payload.get("expected_delivery_date"),
        "lines": lines,
        "subtotal": round(subtotal, 2),
        "tax_total": round(tax_total, 2),
        "discount_total": round(sum(ln["discount"] for ln in lines), 2),
        "grand_total": round(grand, 2),
        "payment_terms_days": int(payload.get("payment_terms_days", 30)),
        "status": "draft",
        "approval_chain": [],
        "notes": payload.get("notes"),
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"],
    }
    await db.purchase_orders.insert_one(doc)
    # Mark PRs as converted if any
    if doc["pr_ids"]:
        await db.purchase_requests.update_many(
            {"id": {"$in": doc["pr_ids"]}},
            {"$addToSet": {"converted_to_po_ids": doc["id"]}, "$set": {"status": "converted"}},
        )
    await audit_log(user_id=user["id"], entity_type="purchase_order",
                    entity_id=doc["id"], action="create")
    # Hook: update vendor item catalog (best-effort)
    try:
        from services import vendor_item_service
        await vendor_item_service.upsert_from_po(serialize(doc), user_id=user["id"])
    except Exception as _e:
        import logging as _log
        _log.getLogger("aurora.procurement").warning("vendor_item hook from PO failed: %s", _e)
    return serialize(doc)


async def send_po(id_: str, *, user: dict) -> dict:
    db = get_db()
    po = await db.purchase_orders.find_one({"id": id_, "deleted_at": None})
    if not po:
        raise NotFoundError("PO")
    if po["status"] not in ("draft", "awaiting_approval", "approved"):
        raise ValidationError(f"Status saat ini: {po['status']}")
    # Gate by approval engine: PO must be approved before send (if a workflow is configured)
    state = await approval_service.evaluate("purchase_order", serialize(po))
    if state.get("has_workflow") and not state.get("is_complete"):
        raise ValidationError(
            "PO belum selesai approval. Selesaikan approval chain terlebih dahulu.",
            code="PO_APPROVAL_INCOMPLETE",
        )
    await db.purchase_orders.update_one(
        {"id": id_},
        {"$set": {"status": "sent", "sent_at": _now(), "updated_at": _now(), "updated_by": user["id"]}},
    )
    await audit_log(user_id=user["id"], entity_type="purchase_order",
                    entity_id=id_, action="send")
    return serialize(await db.purchase_orders.find_one({"id": id_}))


async def approve_po(id_: str, *, user: dict, note: str | None = None) -> dict:
    """Multi-tier approve via approval engine."""
    res = await approval_service.approve("purchase_order", id_, user=user, note=note)
    return res["entity"]


async def reject_po(id_: str, *, user: dict, reason: str) -> dict:
    res = await approval_service.reject("purchase_order", id_, user=user, reason=reason)
    return res["entity"]


async def submit_po_for_approval(id_: str, *, user: dict) -> dict:
    """Move PO from draft → awaiting_approval (so engine flow starts)."""
    db = get_db()
    po = await db.purchase_orders.find_one({"id": id_, "deleted_at": None})
    if not po:
        raise NotFoundError("PO")
    if po["status"] != "draft":
        raise ValidationError(f"Hanya PO draft yang dapat di-submit. Status saat ini: {po['status']}")
    await db.purchase_orders.update_one(
        {"id": id_},
        {"$set": {"status": "awaiting_approval", "submitted_at": _now(), "updated_at": _now(), "updated_by": user["id"]}},
    )
    await audit_log(user_id=user["id"], entity_type="purchase_order",
                    entity_id=id_, action="submit")
    fresh = await db.purchase_orders.find_one({"id": id_})
    fresh_s = serialize(fresh)
    try:
        state = await approval_service.evaluate("purchase_order", fresh_s)
        await approval_service.notify_pending_approvers(
            "purchase_order", fresh_s, state=state, triggered_by=user,
        )
    except Exception:  # noqa: BLE001
        pass
    return fresh_s


async def get_po_approval_state(id_: str) -> dict:
    db = get_db()
    po = await db.purchase_orders.find_one({"id": id_, "deleted_at": None})
    if not po:
        raise NotFoundError("PO")
    return await approval_service.evaluate("purchase_order", serialize(po))


async def cancel_po(id_: str, *, user: dict, reason: str) -> dict:
    db = get_db()
    po = await db.purchase_orders.find_one({"id": id_, "deleted_at": None})
    if not po:
        raise NotFoundError("PO")
    if po["status"] in ("received", "closed", "cancelled"):
        raise ValidationError(f"PO sudah {po['status']}, tidak bisa dibatalkan")
    await db.purchase_orders.update_one(
        {"id": id_},
        {"$set": {"status": "cancelled", "cancelled_at": _now(),
                 "cancelled_reason": reason, "updated_at": _now(), "updated_by": user["id"]}},
    )
    await audit_log(user_id=user["id"], entity_type="purchase_order",
                    entity_id=id_, action="cancel", reason=reason)
    return serialize(await db.purchase_orders.find_one({"id": id_}))


# =================== GOODS RECEIPT ===================

async def list_grs(
    *, status: Optional[str] = None, outlet_id: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None, vendor_id: Optional[str] = None,
    date_from: Optional[str] = None, date_to: Optional[str] = None, search: Optional[str] = None,
    page: int = 1, per_page: int = 20,
):
    db = get_db()
    q: dict = {"deleted_at": None}
    if status:
        q["status"] = status
    if outlet_id:
        q["outlet_id"] = outlet_id
    elif outlet_ids is not None:
        q["outlet_id"] = {"$in": outlet_ids}
    if vendor_id:
        q["vendor_id"] = vendor_id
    if date_from or date_to:
        q["receive_date"] = {**({"$gte": date_from} if date_from else {}), **({"$lte": date_to} if date_to else {})}
    if search:
        rx = {"$regex": re.escape(search), "$options": "i"}
        q["$or"] = [{"doc_no": rx}, {"invoice_no": rx}]
    skip = (page - 1) * per_page
    items = await db.goods_receipts.find(q).sort([("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.goods_receipts.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


async def assert_vendor_invoice_unique(vendor_id: str, invoice_no: str, norm: str) -> None:
    """L-12/E-15: satu invoice vendor hanya boleh tercatat sekali (GR terposting & hutang aktif), dibandingkan lewat
    `invoice_no_norm` (huruf kecil, tanpa spasi/tanda baca/zero-width). Duplikat → 409 dengan rujukan dokumen lama."""
    db = get_db()
    gr = await db.goods_receipts.find_one({"vendor_id": vendor_id, "invoice_no_norm": norm,
                                           "status": {"$in": GR_ACTIVE_STATUSES}, "deleted_at": None}, {"doc_no": 1, "id": 1})
    if gr:
        raise ConflictError(f"Invoice vendor {invoice_no} sudah pernah diterima: GR {gr.get('doc_no') or gr['id']}",
                            field="invoice_no")
    ap = await db.ap_ledgers.find_one({"vendor_id": vendor_id, "invoice_no_norm": norm,
                                       "status": {"$in": AP_ACTIVE_STATUSES}, "deleted_at": None}, {"id": 1, "invoice_no": 1})
    if ap:
        raise ConflictError(f"Invoice vendor {invoice_no} sudah tercatat sebagai hutang (AP {ap['id'][:8]}, "
                            f"no. {ap.get('invoice_no')})", field="invoice_no")


async def post_gr(payload: dict, *, user: dict) -> dict:
    """FIN-02: serialise receipts against the same PO — the remaining-qty check below is a
    read-then-insert, so parallel GRs for one PO used to receive the full quantity N times."""
    if payload.get("po_id"):
        from services.inventory_service import stock_lock
        async with stock_lock(get_db(), "po", [payload["po_id"]]):
            return await _post_gr_unlocked(payload, user=user)
    return await _post_gr_unlocked(payload, user=user)


async def _post_gr_unlocked(payload: dict, *, user: dict) -> dict:
    """Post goods receipt:
    - Create GR doc with status=posted
    - Create inventory_movements (receipt) per line
    - Create AP ledger (KB) entry
    - Post journal entry (Dr Inv, Dr Input VAT, Cr AP)
    """
    db = get_db()
    if not payload.get("lines"):
        raise ValidationError("Minimal 1 line item")
    if not payload.get("vendor_id"):
        raise ValidationError("Vendor wajib", field="vendor_id")
    if not payload.get("outlet_id"):
        raise ValidationError("Outlet wajib", field="outlet_id")

    receive_date = payload.get("receive_date") or _biz_today()
    outlet_id = payload["outlet_id"]
    vendor_id = payload["vendor_id"]
    # FIN-14: vendor must exist; one vendor invoice can only be received once (duplicate AP)
    if not await db.vendors.find_one({"id": vendor_id, "deleted_at": None}, {"_id": 1}):
        raise ValidationError("Vendor tidak ditemukan", field="vendor_id")
    inv_no = (payload.get("invoice_no") or "").strip()
    inv_norm = normalize_invoice_no(inv_no)
    if inv_norm:
        await assert_vendor_invoice_unique(vendor_id, inv_no, inv_norm)

    # Phase 3 hardening — block if target period locked
    from services._period import derive_period_from_date, assert_period_unlocked
    target_period = derive_period_from_date(receive_date)
    if target_period:
        await assert_period_unlocked(target_period, action="post Goods Receipt")

    # P0-07: validate against PO (status, vendor, outlet, per-line remaining qty, PO price/tax/discount)
    po = None
    received_before: dict[int, float] = {}
    if payload.get("po_id"):
        po = await db.purchase_orders.find_one({"id": payload["po_id"], "deleted_at": None})
        if not po:
            raise NotFoundError("PO")
        if po.get("status") not in ("approved", "sent", "partial"):
            raise ValidationError(f"GR tidak bisa dibuat untuk PO berstatus {po.get('status')}", field="po_id")
        if po.get("vendor_id") != vendor_id or po.get("outlet_id") != outlet_id:
            raise ValidationError("Vendor/outlet GR harus sama dengan PO", field="po_id")
        async for g in db.goods_receipts.find(
            {"po_id": po["id"], "status": "posted", "deleted_at": None}, {"lines": 1},
        ):
            for gl in g.get("lines", []):
                idx = gl.get("po_line_index")
                if idx is not None:
                    received_before[int(idx)] = received_before.get(int(idx), 0.0) + float(gl.get("qty_received", 0) or 0)

    def _po_line_for(ln: dict) -> tuple[Optional[int], Optional[dict]]:
        if not po:
            return None, None
        po_lines = po.get("lines", [])
        idx = ln.get("po_line_index")
        if idx is not None and 0 <= int(idx) < len(po_lines):
            return int(idx), po_lines[int(idx)]
        for i, pl in enumerate(po_lines):
            if pl.get("item_id") and pl.get("item_id") == ln.get("item_id"):
                return i, pl
        raise ValidationError(f"Item {ln.get('item_name') or ln.get('item_id')} tidak ada di PO", field="lines")

    lines: list[dict] = []
    subtotal = 0.0
    tax_total = 0.0
    discount_total = 0.0
    header_tax_rate = float(payload.get("tax_rate", 0) or 0)
    for ln in payload["lines"]:
        qty = float(ln.get("qty_received", 0) or 0)
        rejected = float(ln.get("qty_rejected", 0) or 0)
        if qty < 0 or rejected < 0:
            raise ValidationError("Qty tidak boleh negatif", field="qty_received")
        if qty <= 0 and rejected <= 0:
            raise ValidationError("qty_received harus > 0", field="qty_received")
        reject_reason = (ln.get("reject_reason") or "").strip() or None
        if rejected > 0 and reject_reason not in GR_REJECT_REASONS:
            raise ValidationError(f"Pilih alasan barang ditolak untuk {ln.get('item_name') or 'item'}",
                                  field="reject_reason")
        idx, pl = _po_line_for(ln)
        if pl is not None:
            ordered = float(pl.get("qty", 0) or 0)
            remaining = ordered - received_before.get(idx, 0.0)
            if qty > remaining + 1e-6:
                raise ValidationError(
                    f"Over-receipt {pl.get('item_name') or pl.get('item_id')}: sisa {remaining}, diterima {qty}",
                    field="qty_received")
            received_before[idx] = received_before.get(idx, 0.0) + qty
            unit_cost = float(pl.get("unit_cost", 0) or 0)
            tax_rate = float(pl.get("tax_rate", 0) or 0)
            discount = float(pl.get("discount", 0) or 0) * (qty / ordered if ordered else 0)
            item_id, item_name, unit = pl.get("item_id"), pl.get("item_name", ln.get("item_name", "")), pl.get("unit", ln.get("unit", "pcs"))
        else:
            ordered = float(ln.get("qty_ordered", 0) or 0)
            unit_cost = float(ln.get("unit_cost", 0) or 0)
            if unit_cost < 0:
                raise ValidationError("unit_cost tidak boleh negatif", field="unit_cost")
            tax_rate = header_tax_rate
            discount = 0.0
            item_id, item_name, unit = ln.get("item_id"), ln.get("item_name", ""), ln.get("unit", "pcs")
        line_net = qty * unit_cost - discount
        line_tax = line_net * tax_rate
        lines.append({
            "po_line_index": idx if idx is not None else ln.get("po_line_index"),
            "item_id": item_id,
            "item_name": item_name,
            "qty_ordered": ordered,
            "qty_received": qty,
            "qty_variance": ordered - qty,
            "unit": unit,
            "unit_cost": unit_cost,
            "invoice_unit_cost": float(ln.get("unit_cost", unit_cost) or unit_cost),
            "discount": round(discount, 2),
            "tax_rate": tax_rate,
            "tax_amount": round(line_tax, 2),
            "total_cost": round(line_net, 2),
            "condition_note": ln.get("condition_note"),
            # Kualitas: qty ditolak di tempat (tidak masuk stok/AP, tidak mengurangi sisa PO) + alasan + foto bukti.
            # `inspected` = form mengirim data kualitas → baris ini dihitung di skor kualitas supplier.
            "inspected": "qty_rejected" in ln,
            "qty_rejected": rejected,
            "reject_reason": reject_reason if rejected > 0 else None,
            "photo_id": (ln.get("photo_id") or None) if rejected > 0 else None,
        })
        subtotal += line_net
        tax_total += line_tax
        discount_total += discount
    grand = subtotal + tax_total

    payment_terms_days = int(payload.get("payment_terms_days", (po or {}).get("payment_terms_days", 30)))
    doc_no = await next_doc_no("GR")

    gr_id = str(uuid.uuid4())
    gr_doc = {
        "id": gr_id, "doc_no": doc_no,
        "po_id": payload.get("po_id"),
        "vendor_id": vendor_id,
        "outlet_id": outlet_id,
        "receive_date": receive_date,
        "payment_terms_days": payment_terms_days,
        "invoice_no": payload.get("invoice_no"),
        **({"invoice_no_norm": inv_norm} if inv_norm else {}),
        "invoice_date": payload.get("invoice_date"),
        "invoice_url": payload.get("invoice_url"),
        "lines": lines,
        "subtotal": round(subtotal, 2),
        "discount_total": round(discount_total, 2),
        "tax_total": round(tax_total, 2),
        "grand_total": round(grand, 2),
        "notes": payload.get("notes"),
        "status": "posted",
        "posted_at": _now(),
        "received_by": user["id"],
        "inventory_movement_ids": [],
        "ap_id": None, "journal_entry_id": None,
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"],
    }

    if not any(ln["qty_received"] > 0 for ln in lines):
        # Seluruh kiriman ditolak: dicatat untuk skor kualitas, tanpa stok, jurnal, maupun hutang; sisa PO tetap terbuka.
        gr_doc.update({"status": "rejected", "posted_at": None})
        await db.goods_receipts.insert_one(gr_doc)
        await audit_log(user_id=user["id"], entity_type="goods_receipt", entity_id=gr_id, action="reject")
        return serialize(await db.goods_receipts.find_one({"id": gr_id}))

    # L-16/R4-28: satuan baris yang tidak bisa dikonversi ke satuan dasar item ditolak SEBELUM jurnal/transaksi.
    await validate_line_units([ln for ln in lines if ln["qty_received"] > 0])

    # L-19/R4-13 (audit data 2026-12-12): JE → GR → mutasi stok → AP → status PO → audit = SATU transaksi (core/tx.py).
    # Replica set: galat atau proses mati di tengah → tidak ada yang tersimpan; WriteConflict → `_write` diulang utuh.
    # Fallback standalone (instalasi lama): perilaku lama — JE dulu, tulisan berikutnya dikompensasi bila galat.
    async def _write() -> None:
        je = await journal_service.post_for_gr(gr_doc, user_id=user["id"])
        ap_id = str(uuid.uuid4())
        movement_ids: list[str] = []
        try:
            # L-15/L-16 (P1-3): mutasi stok lewat satu pintu valuasi — qty dikonversi ke satuan dasar item, nilai = nilai
            # baris GR, rata-rata tertimbang bergerak diperbarui atomik (services/_inventory/valuation.py).
            from datetime import timedelta
            movements = await inv_valuation.record_movements([{
                "item_id": ln["item_id"], "item_name": ln["item_name"],
                "outlet_id": outlet_id, "movement_date": receive_date,
                "movement_type": MT.RECEIPT,
                "qty": ln["qty_received"], "unit": ln["unit"], "total_cost": ln["total_cost"],
                "ref_type": "goods_receipt", "ref_id": gr_id, "journal_entry_id": je["id"], "created_by": user["id"],
            } for ln in lines if ln["qty_received"] > 0])  # baris ditolak seluruhnya: tidak ada pergerakan stok
            movement_ids = [m["id"] for m in movements]
            gr_doc.update({"inventory_movement_ids": movement_ids, "ap_id": ap_id, "journal_entry_id": je["id"]})
            gr_doc.pop("_id", None)  # percobaan ulang transaksi: _id dari insert yang dibatalkan tidak dipakai lagi
            await db.goods_receipts.insert_one(gr_doc)
            due_date = (datetime.fromisoformat(receive_date)
                        + timedelta(days=payment_terms_days)).strftime("%Y-%m-%d")
            await db.ap_ledgers.insert_one({
                "id": ap_id, "vendor_id": vendor_id,
                "gr_id": gr_id,
                "outlet_id": outlet_id,
                "invoice_no": payload.get("invoice_no"),
                **({"invoice_no_norm": inv_norm} if inv_norm else {}),
                "invoice_date": payload.get("invoice_date") or receive_date,
                "period": receive_date[:7],
                "due_date": due_date,
                "amount": round(grand, 2),
                "dpp_amount": round(subtotal, 2),
                "ppn_amount": round(tax_total, 2),
                "balance": round(grand, 2),
                "currency": "IDR",
                "status": "open",
                "payments": [],
                "posted_at": _now(),
                "created_at": _now(), "updated_at": _now(), "deleted_at": None,
                "created_by": user["id"],
            })
        except Exception:
            if tx_active():
                raise  # transaksi dibatalkan utuh oleh run_in_transaction — kompensasi tidak perlu
            await db.goods_receipts.delete_one({"id": gr_id})
            await inv_valuation.reverse_movements(ref_type="goods_receipt", ref_id=gr_id, hard=True)
            await db.ap_ledgers.delete_one({"id": ap_id})
            await db.journal_entries.update_one({"id": je["id"]}, {"$set": {"deleted_at": _now(), "status": "void"}})
            raise

        # PO status per line (A2): received only when every line fully received
        if po:
            fully = all(
                received_before.get(i, 0.0) >= float(pl.get("qty", 0) or 0) - 0.01
                for i, pl in enumerate(po.get("lines", []))
            )
            await db.purchase_orders.update_one(
                {"id": po["id"], "status": {"$in": ["approved", "sent", "partial"]}},
                {"$set": {"status": "received" if fully else "partial", "updated_at": _now(),
                          "updated_by": user["id"]}},
            )

        await audit_log(user_id=user["id"], entity_type="goods_receipt",
                        entity_id=gr_id, action="post")

    try:
        await run_in_transaction(_write)
    except DuplicateKeyError as exc:
        # Balapan: GR lain menang di index unik invoice vendor (L-12). Dicek SETELAH transaksi batal (di dalam transaksi
        # yang gagal tidak bisa membaca) — fallback standalone sudah mengompensasi tulisannya di `_write`.
        if not inv_norm:
            raise
        await assert_vendor_invoice_unique(vendor_id, inv_no, inv_norm)
        raise ConflictError(f"Invoice vendor {inv_no} sudah tercatat", field="invoice_no") from exc
    # Setelah commit: hook best-effort (di luar transaksi — gagal tidak membatalkan GR, dan tidak diulang saat retry)
    fresh = await db.goods_receipts.find_one({"id": gr_id})
    # Phase 7D — Real-time vendor anomaly check (best-effort)
    try:
        from services import anomaly_service
        await anomaly_service.check_gr_live(serialize(fresh), user_id=user["id"])
    except Exception as e:  # noqa: BLE001
        import logging as _logging
        _logging.getLogger("aurora.procurement").warning("vendor anomaly check failed: %s", e)
    # Hook: update vendor item catalog with ACTUAL received price (best-effort)
    try:
        from services import vendor_item_service
        await vendor_item_service.upsert_from_gr(serialize(fresh), user_id=user["id"])
    except Exception as _e:
        import logging as _logging2
        _logging2.getLogger("aurora.procurement").warning("vendor_item hook from GR failed: %s", _e)
    return serialize(fresh)
