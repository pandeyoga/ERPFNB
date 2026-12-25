"""Procurement portal services: PR, PO, GR."""
import logging
import re
import uuid
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition, release_claim
from core.db import get_db, serialize
from core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from core import outbox
from core.money import HALF_UP, allocate, apply_rate, cents_to_float, dual, legacy_to_cents, prorate, read_cents, to_cents
from core.status_labels import moved_on, status_label
from core.tx import run_in_transaction, tx_active
from pymongo.errors import DuplicateKeyError
from services import approval_service, journal_service, outlet_budget_service, procurement_reads, tax_profile_service
from services._inventory import batches as inv_batches
from services._inventory import movement_types as MT
from services._inventory import valuation as inv_valuation
from services._inventory.units import checked_lines, validate_line_units
from services._money.spec import mark
from services._procurement import line_prices, pr_progress
from utils.invoice_no import AP_ACTIVE_STATUSES, GR_ACTIVE_STATUSES, normalize_invoice_no
from utils.number_series import next_doc_no
from core.clock import now_iso as _now
from utils.rupiah import angka

logger = logging.getLogger("aurora.procurement")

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


# =================== PURCHASE REQUEST ===================

async def get_pr_by_id(id_: str) -> dict | None:
    """Fetch a single PR by id."""
    db = get_db()
    doc = await db.purchase_requests.find_one({"id": id_, "deleted_at": None})
    return pr_progress.with_progress((await procurement_reads.with_item_names([serialize(doc)]))[0]) if doc else None


async def _doc_numbers(coll: str, ids: list[str]) -> dict[str, str]:
    """{id: nomor dokumen} — layar menampilkan nomor, bukan potongan id."""
    ids = [i for i in ids if i]
    if not ids:
        return {}
    return {d["id"]: d["doc_no"] async for d in get_db()[coll].find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "doc_no": 1})
            if d.get("doc_no")}


async def pr_detail(id_: str) -> dict | None:
    """PR untuk layar detail: + `po_docs` {id PO: nomor}, juga untuk PR lama tanpa `po_allocations`."""
    pr = await get_pr_by_id(id_)
    return pr and {**pr, "po_docs": await _doc_numbers("purchase_orders", pr.get("converted_to_po_ids") or [])}


async def po_detail(id_: str) -> dict | None:
    """PO untuk layar detail: + `pr_docs` {id PR: nomor} PR sumbernya."""
    po = await get_po_by_id(id_)
    return po and {**po, "pr_docs": await _doc_numbers("purchase_requests", po.get("pr_ids") or [])}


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
    if source:  # pesanan harian tersimpan "kdo"/"bdo"/"fdo", PR manual lama "KDO"/"BDO" — saringan menemukan keduanya
        q["source"] = {"$in": list({source, source.lower(), source.upper()})}
    skip = (page - 1) * per_page
    items = await db.purchase_requests.find(q).sort([("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.purchase_requests.count_documents(q)
    items = await procurement_reads.with_item_names([serialize(d) for d in items])
    return [pr_progress.with_progress(d) for d in items], {"page": page, "per_page": per_page, "total": total}


async def _checked_pr_lines(payload: dict) -> list[dict]:
    """Baris PR siap simpan: jumlah > 0 (M-216: galat menyebut barisnya), barang rujukan ada & aktif, satuan sah, dan nama +
    satuan ikut tersimpan (M-125) — `item_name` & `name` sama karena layar PR/PO membaca yang pertama, layar dapur yang kedua."""
    if not payload.get("lines"):
        raise ValidationError("Minimal 1 barang", field="lines")
    from services import master_refs  # P2-3: item rujukan (bila diisi) harus ada dan aktif
    lines = [dict(ln) for ln in payload["lines"]]
    await master_refs.require_refs("items", [ln.get("item_id") for ln in lines], field="lines.item_id")
    await procurement_reads.with_item_names([{"lines": lines}])
    for i, ln in enumerate(lines):
        # AUDIT FIX: Validate all line quantities > 0
        if float(ln.get("qty", 0) or 0) <= 0:
            nama = f" ({ln['item_name']})" if ln.get("item_name") else ""
            raise ValidationError(f"Baris {i + 1}{nama}: jumlah harus lebih dari 0. Isi jumlahnya atau hapus barisnya.",
                                  field=f"lines.{i}.qty")
    lines = (await checked_lines(lines))[0]     # M-162: satuan yang bisa diterima gudang
    return await line_prices.fill_prices(lines, outlet_id=payload.get("outlet_id"))     # M-126: harga pembelian terakhir


async def _check_pr_budget(pr: dict) -> str:
    """Anggaran toko (M-082: PR semua sumber; hanya saat diajukan, bukan draf). Panggil di dalam `spend_lock`.
    → hari anggarannya, untuk disimpan sebagai `budget_date`."""
    day = outlet_budget_service.budget_day(pr.get("request_date"), pr.get("needed_by"))
    outlet_budget_service.ensure_allowed(await outlet_budget_service.check_pr_against_budget(pr, on_date=day))
    return day


async def _check_po_budget(po: dict, *, user: dict) -> str:
    """Seperti `_check_pr_budget`, untuk PO yang diajukan/dikirim. Bagian pembelian biasanya tidak boleh meminta tambahan
    budget toko, jadi saat ditahan tokonya diberi tahu."""
    day = outlet_budget_service.budget_day(po.get("order_date"), po.get("expected_delivery_date"))
    verdict = await outlet_budget_service.check_po_against_budget(po, on_date=day)
    if verdict.get("block"):
        await outlet_budget_service.tell_store_held(po["outlet_id"], title=f"{po['doc_no']} ditahan budget toko",
                                                    body=verdict["message"], key=f"{po['id']}:{day}", user=user)
    outlet_budget_service.ensure_allowed(verdict)
    return day


async def po_budget_check(id_: str) -> dict:
    """Vonis anggaran PO draf (sisa & kekurangannya) untuk dialog minta tambahan budget. PO yang sudah diajukan sudah
    memakai anggarannya, jadi tidak diperiksa lagi."""
    po = await get_db().purchase_orders.find_one({"id": id_, "deleted_at": None})
    if not po:
        raise NotFoundError("PO")
    if po["status"] != "draft":
        return {"ok": True, "block": False, "applicable": False}
    return await outlet_budget_service.check_po_against_budget(po)


async def _notify_pr_approvers(pr: dict, *, user: dict) -> None:
    try:
        state = await approval_service.evaluate("purchase_request", pr)
        await approval_service.notify_pending_approvers("purchase_request", pr, state=state, triggered_by=user)
    except Exception:  # noqa: BLE001 — notifikasi tidak boleh menggagalkan pengajuan
        logger.exception("notify PR approvers failed")


async def create_pr(payload: dict, *, user: dict) -> dict:
    db = get_db()
    # P0-11: status is server-controlled (draft|submitted only); skip_budget_check is not client-settable
    status = "draft" if payload.get("status") == "draft" else "submitted"
    from services import master_refs  # P2-3: toko rujukan (bila diisi) harus ada dan aktif
    await master_refs.require_ref("outlets", payload.get("outlet_id"), field="outlet_id")
    payload = {**payload, "lines": await _checked_pr_lines(payload)}
    doc = {
        "id": str(uuid.uuid4()),
        "doc_no": None,         # diisi sesudah lolos cek anggaran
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
    async with outlet_budget_service.spend_lock(doc["outlet_id"] if status == "submitted" else None):
        if status == "submitted":
            doc["budget_date"] = await _check_pr_budget(doc)
        doc["doc_no"] = await next_doc_no("PR")
        await db.purchase_requests.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="purchase_request",
                    entity_id=doc["id"], action="create")
    if doc["status"] == "submitted":
        await _notify_pr_approvers(serialize(doc), user=user)
    return serialize(doc)


async def update_pr(id_: str, payload: dict, *, user: dict) -> dict:
    """M-127: ubah isi PR yang masih draf; `status: "submitted"` = simpan lalu ajukan sekaligus (satu klaim atomik, anggaran
    diperiksa terhadap isi yang BARU). Dulu draf hanya bisa dibuat, tidak bisa dibuka lagi."""
    pr = await get_pr_by_id(id_)
    if not pr:
        raise NotFoundError("PR")
    sudah = "Pesanan ini sudah diajukan atau dibatalkan, jadi isinya tidak bisa diubah lagi. Muat ulang halaman."
    if pr.get("status") != "draft":
        raise ConflictError(sudah)
    from services import master_refs
    outlet_id = payload.get("outlet_id") or pr.get("outlet_id")
    await master_refs.require_ref("outlets", outlet_id, field="outlet_id")
    fields = {
        "outlet_id": outlet_id, "brand_id": payload.get("brand_id") or pr.get("brand_id"),
        "request_date": payload.get("request_date") or pr.get("request_date"),
        "needed_by": payload.get("needed_by"), "notes": payload.get("notes"),
        "lines": await _checked_pr_lines({**payload, "outlet_id": outlet_id}), "updated_by": user["id"],
    }
    to = "submitted" if payload.get("status") == "submitted" else "draft"
    async with outlet_budget_service.spend_lock(outlet_id if to == "submitted" else None):
        if to == "submitted":
            fields["budget_date"] = await _check_pr_budget({**pr, **fields})
            fields["submitted_at"] = _now()
        after = serialize(await claim_transition("purchase_requests", id_, "draft", to, set_fields=fields, message=sudah))
    await audit_log(user_id=user["id"], entity_type="purchase_request", entity_id=id_, action="update",
                    before={"lines": pr.get("lines"), "status": "draft"}, after={"lines": after["lines"], "status": to})
    if to == "submitted":
        await _notify_pr_approvers(after, user=user)
    return after


async def cancel_pr(id_: str, *, user: dict, reason: str | None = None) -> dict:
    """M-127/M-217: batalkan PR yang BELUM disetujui siapa pun (draf atau baru diajukan). Dokumennya tetap ada sebagai
    riwayat berstatus `cancelled`; yang sudah masuk persetujuan hanya bisa ditolak penyetujunya."""
    pr = await get_db().purchase_requests.find_one({"id": id_, "deleted_at": None})
    if not pr:
        raise NotFoundError("PR")
    if pr.get("status") in ("awaiting_approval", "approved", "converted"):
        raise ConflictError("Pesanan ini sudah disetujui, jadi tidak bisa dibatalkan dari sini. Hubungi bagian pembelian bila "
                            "barangnya tidak jadi dipesan.")
    after = await claim_transition(
        "purchase_requests", id_, ["draft", "submitted"], "cancelled",
        set_fields={"cancelled_at": _now(), "cancelled_by": user["id"], "cancelled_reason": (reason or "").strip() or None,
                    "updated_by": user["id"]},
        message="Pesanan ini baru saja diproses orang lain (disetujui, ditolak, atau sudah dibatalkan). Muat ulang halaman.")
    await audit_log(user_id=user["id"], entity_type="purchase_request", entity_id=id_, action="cancel",
                    before={"status": pr.get("status")}, after={"status": "cancelled"}, reason=(reason or "").strip() or None)
    return serialize(after)


async def approve_pr(id_: str, *, user: dict, note: str | None = None) -> dict:
    """Approve a PR step via the multi-tier approval engine.
    Returns the updated PR doc.
    """
    res = await approval_service.approve("purchase_request", id_, user=user, note=note)
    return res["entity"]


async def reject_pr(id_: str, *, user: dict, reason: str) -> dict:
    res = await approval_service.reject("purchase_request", id_, user=user, reason=reason)
    return res["entity"]


async def get_pr_approval_state(id_: str, *, user: dict | None = None) -> dict:
    """Return the approval state (current step, tier, completion) for a PR; `user` → + `viewer` (bisa apa pengguna ini)."""
    db = get_db()
    pr = await db.purchase_requests.find_one({"id": id_, "deleted_at": None})
    if not pr:
        raise NotFoundError("PR")
    return await approval_service.with_viewer("purchase_request", serialize(pr), user)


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


async def _check_prs_for_po(pr_ids: list[str], outlet_id: str) -> None:
    """PR sumber harus approved dan milik toko tujuan PO (M-133: dulu barang PR toko lain ikut dikirim & dibebankan ke
    toko PO tanpa peringatan). PR tanpa toko (pusat) boleh untuk toko mana pun."""
    db = get_db()
    prs = await db.purchase_requests.find({"id": {"$in": pr_ids}, "deleted_at": None}).to_list(None) if pr_ids else []
    ordered = [p for p in prs if p.get("status") == "converted"]
    if ordered:     # mis. dua tab membuka PR yang sama: yang kedua perlu tahu barangnya sudah dipesan, dan di PO mana
        pos = await _doc_numbers("purchase_orders", [i for p in ordered for i in p.get("converted_to_po_ids") or []])
        which = ", ".join(f"{p.get('doc_no')}" + (f" (di {', '.join(nos)})" if (nos := [
            pos[i] for i in p.get("converted_to_po_ids") or [] if i in pos]) else "") for p in ordered)
        raise ValidationError(f"Barang {which} sudah dipesan semua, atau sisanya sudah ditutup. Buka PR-nya untuk mengecek, atau "
                              "buat PO tanpa PR bila memang mau memesan lagi", field="pr_ids", code="PR_ALREADY_ORDERED")
    waiting = [p for p in prs if p.get("status") != "approved"]
    if waiting or len(prs) != len(pr_ids):
        which = ", ".join(str(p.get("doc_no")) for p in waiting) or "PR yang dipilih"
        raise ValidationError(f"{which} belum disetujui, sudah dibatalkan, atau tidak ada lagi. Hanya PR yang sudah disetujui "
                              "yang bisa dibuatkan PO", field="pr_ids")
    other = [p for p in prs if p.get("outlet_id") and p["outlet_id"] != outlet_id]
    if other:
        names = {o["id"]: o.get("name") async for o in db.outlets.find(
            {"id": {"$in": [outlet_id, *(p["outlet_id"] for p in other)]}}, {"_id": 0, "id": 1, "name": 1})}
        which = ", ".join(f"{p.get('doc_no')} ({names.get(p['outlet_id']) or 'toko lain'})" for p in other)
        raise ValidationError(f"PO ini untuk {names.get(outlet_id)}, tetapi {which} milik toko lain — buat PO terpisah "
                              "untuk tiap toko", field="pr_ids", code="PR_OUTLET_MISMATCH")


async def _link_pr(pr: dict, po: dict, parts: Optional[list[dict]]) -> None:
    """Catat bagian PR yang dipesan PO ini & tetapkan status akhirnya (klaim create_po sudah memegang `converted`)."""
    allocs = [{"po_id": po["id"], "po_no": po["doc_no"], **a} for a in parts or []]
    full = bool(allocs) and pr_progress.is_full({**pr, "po_allocations": [*(pr.get("po_allocations") or []), *allocs]})
    upd: dict = {"$set": {"status": "converted" if full else "approved", "updated_at": _now(),
                          **({} if full else {"converted_at": None})}}
    if allocs:
        upd |= {"$addToSet": {"converted_to_po_ids": po["id"]}, "$push": {"po_allocations": {"$each": allocs}}}
    res = await get_db().purchase_requests.update_one({"id": pr["id"], "status": "converted"}, upd)
    if not res.matched_count:       # klaim lepas (mis. PO lain dari PR ini dibatalkan bersamaan) → jangan ada PO tanpa tautan
        raise ConflictError(f"{pr.get('doc_no')} berubah bersamaan — muat ulang lalu simpan lagi")


async def _unlink_po(po_id: str, pr_ids: list[str]) -> None:
    await get_db().purchase_requests.update_many({"id": {"$in": pr_ids}}, {
        "$pull": {"converted_to_po_ids": po_id, "po_allocations": {"po_id": po_id}}})


async def create_po(payload: dict, *, user: dict) -> dict:
    db = get_db()
    if not payload.get("lines"):
        raise ValidationError("Minimal 1 line item")
    if not payload.get("vendor_id"):
        raise ValidationError("Vendor wajib", field="vendor_id")
    if not payload.get("outlet_id"):
        raise ValidationError("Outlet wajib untuk PO", field="outlet_id")
    # P2-3: vendor, toko & item rujukan harus ada dan aktif (dulu id apa pun diterima)
    from services import master_refs
    await master_refs.require_ref("vendors", payload["vendor_id"], field="vendor_id")
    await master_refs.require_ref("outlets", payload["outlet_id"], field="outlet_id")
    await master_refs.require_refs("items", [ln.get("item_id") for ln in payload["lines"] if isinstance(ln, dict)],
                                   field="lines.item_id")
    pr_ids = list(dict.fromkeys(payload.get("pr_ids") or []))
    await _check_prs_for_po(pr_ids, payload["outlet_id"])
    line_prices.require_po_prices(payload["lines"])
    po_lines, items = await checked_lines(payload["lines"])     # M-162: satuan
    doc_no = await next_doc_no("PO")
    rows = []          # sen (P3/F4, ADR-0012): nominal baris dibulatkan sekali, total = Σ baris
    for i, ln in enumerate(po_lines):
        qty = float(ln.get("qty", 0) or 0)
        # money-ok: harga satuan (ADR-0004), bukan nominal
        unit_cost = float(ln.get("unit_cost", 0) or 0)   # tarif per satuan (desimal), bukan nominal
        discount = to_cents(ln.get("discount") or 0, rounding=HALF_UP)
        tax_rate = tax_fraction(ln.get("tax_rate"), f"Baris {i + 1}: ", field=f"lines[{i}].tax_rate")
        # FIN-14: PO lines must be economically valid (qty>0, no negative price/discount, sane tax)
        if qty <= 0:
            raise ValidationError(f"Baris {i + 1}: qty harus > 0", field=f"lines[{i}].qty")
        if unit_cost < 0 or discount < 0:
            raise ValidationError(f"Baris {i + 1}: harga/diskon tidak boleh negatif", field=f"lines[{i}]")
        gross = inv_valuation.amount_sen(qty, unit_cost)
        if discount > gross:
            raise ValidationError(f"Baris {i + 1}: diskon melebihi nilai baris", field=f"lines[{i}].discount")
        rows.append((ln, qty, unit_cost, discount, tax_rate, gross - discount))
    taxes = doc_tax([r[5] for r in rows], [r[4] for r in rows])
    lines = [{**ln, "qty": qty, "unit_cost": unit_cost, **dual("discount", discount), "tax_rate": tax_rate,
              **dual("total", net + tax)}
             for (ln, qty, unit_cost, discount, tax_rate, net), tax in zip(rows, taxes)]
    subtotal, tax_total = sum(r[5] for r in rows), sum(taxes)
    doc = {
        "id": str(uuid.uuid4()),
        "doc_no": doc_no,
        "vendor_id": payload["vendor_id"],
        "outlet_id": payload["outlet_id"],
        "pr_ids": pr_ids,
        "order_date": payload.get("order_date")
            or _biz_today(),
        "expected_delivery_date": payload.get("expected_delivery_date"),
        "lines": lines,
        **dual("subtotal", subtotal),
        **dual("tax_total", tax_total),
        **dual("discount_total", sum(ln["discount_sen"] for ln in lines)),
        **dual("grand_total", subtotal + tax_total),
        "payment_terms_days": int(payload.get("payment_terms_days", 30)),
        "status": "draft",
        "approval_chain": [],
        "notes": payload.get("notes"),
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"], **mark("purchase_orders"),
    }
    # R2-06 (audit 2026-12-12): PR approved → converted lewat klaim atomik (CAS) — dua PO dari PR yang sama bersamaan:
    # satu menang, sisanya 409 (dulu keduanya lolos cek lalu sama-sama mengonversi). PO + tautan PR satu transaksi.
    # M-135: sesudah klaim, qty PO dibagi ke baris PR; PR yang masih bersisa kembali `approved` dengan sisanya.
    claimed_prs: list[dict] = []
    links: dict[str, list[dict]] = {}

    async def _write() -> None:
        doc.pop("_id", None)  # percobaan ulang transaksi
        await db.purchase_orders.insert_one(doc)
        try:
            for pr in claimed_prs:
                await _link_pr(pr, doc, links.get(pr["id"]))
        except Exception:
            if not tx_active():
                await db.purchase_orders.delete_one({"id": doc["id"]})
                await _unlink_po(doc["id"], pr_ids)
            raise

    try:
        for pid in pr_ids:
            pr = await claim_transition("purchase_requests", pid, "approved", "converted",
                                        set_fields={"converted_at": _now(), "updated_by": user["id"]},
                                        message="PR sudah dikonversi ke PO lain / tidak lagi approved — muat ulang halaman")
            claimed_prs.append({**pr, "po_allocations": pr.get("po_allocations") or []})
        if pr_ids:
            links = pr_progress.allocate(claimed_prs, lines, items)
            if not links:
                raise ConflictError("Tidak ada baris PO yang cocok dengan sisa PR — barangnya mungkin sudah dipesan di PO "
                                    "lain. Muat ulang, atau buat PO tanpa PR", code="PR_LINE_ALREADY_ORDERED")
            doc["pr_ids"] = [pid for pid in pr_ids if pid in links]     # PR yang semua barangnya dicoret: tidak tertaut
        await run_in_transaction(_write)
    except BaseException:
        for pr in claimed_prs:
            await release_claim("purchase_requests", pr["id"], "converted", "approved")
        raise
    await audit_log(user_id=user["id"], entity_type="purchase_order",
                    entity_id=doc["id"], action="create")
    # L-47 (audit 2026-12-12): katalog harga vendor TIDAK diubah oleh PO draft — diperbarui saat PO dikirim (send_po).
    return serialize(doc)


async def record_po_email(id_: str, log_entry: dict) -> None:
    """P3/G8: catat satu pengiriman email PO (`po_pdf_service.email_po`; dulu ditulis router) — `email_log[]` +
    `last_emailed_at`."""
    await get_db().purchase_orders.update_one(
        {"id": id_},
        {"$push": {"email_log": log_entry},
         "$set": {"last_emailed_at": log_entry["sent_at"], "updated_at": log_entry["sent_at"]}},
    )


async def send_po(id_: str, *, user: dict) -> dict:
    db = get_db()
    po = await db.purchase_orders.find_one({"id": id_, "deleted_at": None})
    if not po:
        raise NotFoundError("PO")
    if po["status"] not in ("draft", "awaiting_approval", "approved"):
        raise ValidationError(moved_on("PO ini", po["status"], "tidak bisa dikirim lagi"))
    if po["status"] == "draft":     # yang sudah disetujui penyetuju tetap bisa dikirim
        line_prices.require_po_prices(po.get("lines"), saved=True)
    # Gate by approval engine: PO must be approved before send (if a workflow is configured)
    state = await approval_service.evaluate("purchase_order", serialize(po))
    if state.get("has_workflow") and not state.get("is_complete"):
        raise ValidationError(
            "PO belum selesai approval. Selesaikan approval chain terlebih dahulu.",
            code="PO_APPROVAL_INCOMPLETE",
        )
    draft = po["status"] == "draft"        # tanpa alur persetujuan: baru di sini PO memakai anggaran toko (M-082)
    async with outlet_budget_service.spend_lock(po["outlet_id"] if draft else None):
        spent = {"budget_date": await _check_po_budget(po, user=user)} if draft else {}
        after = await claim_transition("purchase_orders", id_, ["draft", "awaiting_approval", "approved"], "sent",
                                       set_fields={"sent_at": _now(), "updated_by": user["id"], **spent},
                                       message="PO sudah dikirim/dibatalkan (mungkin klik ganda) — muat ulang halaman")
    await audit_log(user_id=user["id"], entity_type="purchase_order",
                    entity_id=id_, action="send")
    # L-47: harga PO masuk katalog vendor saat PO berkomitmen (dikirim), bukan saat draft (best-effort)
    try:
        from services import vendor_item_service
        await vendor_item_service.upsert_from_po(serialize(after), user_id=user["id"])
    except Exception as _e:  # noqa: BLE001
        import logging as _log
        _log.getLogger("aurora.procurement").warning("vendor_item hook from PO failed: %s", _e)
    return serialize(await db.purchase_orders.find_one({"id": id_}))


async def approve_po(id_: str, *, user: dict, note: str | None = None) -> dict:
    """Multi-tier approve via approval engine."""
    res = await approval_service.approve("purchase_order", id_, user=user, note=note)
    return res["entity"]


async def reject_po(id_: str, *, user: dict, reason: str) -> dict:
    res = await approval_service.reject("purchase_order", id_, user=user, reason=reason)
    if res["entity"].get("status") == "rejected":
        await _release_prs(res["entity"], user=user)     # M-135: barangnya tidak jadi dipesan → PR terbuka lagi
    return res["entity"]


async def submit_po_for_approval(id_: str, *, user: dict) -> dict:
    """Move PO from draft → awaiting_approval (so engine flow starts)."""
    db = get_db()
    po = await db.purchase_orders.find_one({"id": id_, "deleted_at": None})
    if not po:
        raise NotFoundError("PO")
    if po["status"] != "draft":
        raise ValidationError(moved_on("PO ini", po["status"], "tidak bisa diajukan lagi"))
    line_prices.require_po_prices(po.get("lines"), saved=True)      # draf lama; yang baru ditahan saat disimpan
    async with outlet_budget_service.spend_lock(po["outlet_id"]):        # M-082
        day = await _check_po_budget(po, user=user)
        await claim_transition("purchase_orders", id_, "draft", "awaiting_approval",
                               set_fields={"submitted_at": _now(), "budget_date": day, "updated_by": user["id"]},
                               message="PO sudah di-submit (mungkin klik ganda) — muat ulang halaman")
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


async def get_po_approval_state(id_: str, *, user: dict | None = None) -> dict:
    db = get_db()
    po = await db.purchase_orders.find_one({"id": id_, "deleted_at": None})
    if not po:
        raise NotFoundError("PO")
    return await approval_service.with_viewer("purchase_order", serialize(po), user)


_PO_CANCELLABLE = ("draft", "awaiting_approval", "approved", "sent")


async def _posted_gr_count(po_id: str) -> int:
    return await get_db().goods_receipts.count_documents(
        {"po_id": po_id, "status": {"$in": ["posted", "reversing"]}, "deleted_at": None})


async def _release_prs(po: dict, *, user: dict) -> None:
    """R2-06/M-135: baris PR yang dipesan PO batal/ditolak ini terbuka lagi → PR kembali `approved` dengan sisanya
    (sisa yang pernah ditutup ikut terbuka). PR konversi versi lama: terbuka bila tidak dipakai PO aktif lain."""
    db = get_db()
    pr_ids = po.get("pr_ids") or []
    if not pr_ids:
        return
    await _unlink_po(po["id"], pr_ids)
    for pr in await db.purchase_requests.find({"id": {"$in": pr_ids}, "status": "converted"}).to_list(None):
        if "po_allocations" in pr:
            reopen = not pr_progress.is_full({**pr, "remainder_closed_at": None})
        else:
            reopen = not pr.get("converted_to_po_ids")
        if reopen:
            await db.purchase_requests.update_one({"id": pr["id"], "status": "converted"}, {
                "$set": {"status": "approved", "converted_at": None, "updated_at": _now(), "updated_by": user["id"]},
                "$unset": {"remainder_closed_at": "", "remainder_closed_reason": "", "remainder_closed_by": ""}})


async def cancel_po(id_: str, *, user: dict, reason: str, own_draft_only: bool = False) -> dict:
    """Batalkan PO yang BELUM ada penerimaan barang. R2-07 (audit 2026-12-12): dulu PO `partial` bisa dibatalkan
    sehingga GR `posted` + AP `open` tertinggal pada PO batal — kini ditolak (pakai Tutup sisa PO / reverse GR dulu).
    Klaim atomik + kunci PO yang sama dengan posting GR (tidak ada GR yang lolos di antara cek dan batal)."""
    db = get_db()
    po = await db.purchase_orders.find_one({"id": id_, "deleted_at": None})
    if not po:
        raise NotFoundError("PO")
    if own_draft_only and (po["status"] != "draft" or po.get("created_by") != user["id"]):
        raise ForbiddenError("Anda hanya bisa membatalkan PO draft buatan sendiri. Untuk PO ini, minta atasan pembelian "
                             "yang punya izin Cancel PO")
    from services.inventory_service import stock_lock
    async with stock_lock(db, "po", [id_]):
        if po["status"] == "partial" or await _posted_gr_count(id_):
            raise ConflictError("PO sudah ada penerimaan barang (GR) — gunakan Tutup sisa PO, atau batalkan GR dulu",
                                code="PO_HAS_RECEIPTS")
        if po["status"] not in _PO_CANCELLABLE:
            raise ValidationError(moved_on("PO ini", po["status"], "tidak bisa dibatalkan"))
        after = await claim_transition(
            "purchase_orders", id_, ["draft"] if own_draft_only else list(_PO_CANCELLABLE), "cancelled",
            set_fields={"cancelled_at": _now(), "cancelled_reason": reason, "updated_by": user["id"]},
            message="Status PO sudah berubah (mungkin diproses pengguna lain) — muat ulang halaman")
    await _release_prs(after, user=user)
    await audit_log(user_id=user["id"], entity_type="purchase_order",
                    entity_id=id_, action="cancel", reason=reason)
    try:  # L-47: harga dari PO yang batal dikeluarkan dari katalog vendor (best-effort, bukan data uang)
        from services import vendor_item_service
        await vendor_item_service.revert_po(serialize(after), user_id=user["id"])
    except Exception as _e:  # noqa: BLE001
        import logging as _log
        _log.getLogger("aurora.procurement").warning("vendor_item revert for cancelled PO failed: %s", _e)
    return serialize(await db.purchase_orders.find_one({"id": id_}))


async def close_po_remainder(id_: str, *, user: dict, reason: str) -> dict:
    """P1-17 / R2-07: tutup sisa PO yang sudah diterima sebagian (`partial` → `closed`). GR & hutang yang sudah
    terposting tetap; sisa qty tidak bisa diterima lagi. PO tanpa penerimaan → pakai Batal."""
    db = get_db()
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Alasan menutup sisa PO wajib diisi", field="reason")
    po = await db.purchase_orders.find_one({"id": id_, "deleted_at": None})
    if not po:
        raise NotFoundError("PO")
    from services.inventory_service import stock_lock
    async with stock_lock(db, "po", [id_]):
        if po.get("status") != "partial":
            raise ValidationError(f"Hanya PO berstatus {status_label('partial')} yang bisa ditutup sisanya (sekarang {status_label(po.get('status'))})",
                                  field="status")
        await claim_transition("purchase_orders", id_, "partial", "closed",
                               set_fields={"closed_at": _now(), "closed_reason": reason, "updated_by": user["id"]},
                               message="Status PO sudah berubah — muat ulang halaman")
    await audit_log(user_id=user["id"], entity_type="purchase_order", entity_id=id_, action="close_remainder",
                    reason=reason)
    return serialize(await db.purchase_orders.find_one({"id": id_}))


async def submit_pr(id_: str, *, user: dict) -> dict:
    """R2-06: PR draft diajukan (draft → submitted), dengan cek anggaran outlet seperti PR yang langsung diajukan.
    Dulu PR draft jalan buntu (tidak ada endpoint submit)."""
    db = get_db()
    pr = await db.purchase_requests.find_one({"id": id_, "deleted_at": None})
    if not pr:
        raise NotFoundError("PR")
    if pr.get("status") != "draft":
        raise ValidationError(f"Hanya PR draft yang bisa diajukan (sekarang {status_label(pr.get('status'))})", field="status")
    lines = await _checked_pr_lines(pr)  # M-216: draf lama berjumlah 0/kosong ikut ditolak saat diajukan
    async with outlet_budget_service.spend_lock(pr.get("outlet_id")):
        day = await _check_pr_budget({**serialize(pr), "lines": lines})
        # M-127: draf kini bisa diubah — isi yang diubah orang lain sesudah cek anggaran di atas tidak ikut terkirim (409)
        after = await claim_transition(
            "purchase_requests", id_, "draft", "submitted",
            set_fields={"lines": lines, "budget_date": day, "submitted_at": _now(), "updated_by": user["id"]},
            extra_filter={"updated_at": pr.get("updated_at")},
            message="Pesanan ini baru saja diajukan atau diubah (mungkin klik ganda). Muat ulang halaman.")
    await audit_log(user_id=user["id"], entity_type="purchase_request", entity_id=id_, action="submit")
    await _notify_pr_approvers(serialize(after), user=user)
    return serialize(await db.purchase_requests.find_one({"id": id_}))


async def close_pr_remainder(id_: str, *, user: dict, reason: str) -> dict:
    """M-135: sisa PR yang memang tidak jadi dibeli ditutup dengan alasan (`approved` sebagian dipesan → `converted`),
    supaya hilang dari daftar kerja karena keputusan orang, bukan diam-diam."""
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Alasan menutup sisa PR wajib diisi", field="reason")
    pr = await get_pr_by_id(id_)
    if not pr:
        raise NotFoundError("PR")
    if pr.get("status") != "approved" or pr["order_progress"] != "partial":
        raise ValidationError("Hanya PR yang sudah dipesan sebagian yang bisa ditutup sisanya", field="status")
    await claim_transition("purchase_requests", id_, "approved", "converted",
                           set_fields={"converted_at": _now(), "remainder_closed_at": _now(), "updated_by": user["id"],
                                       "remainder_closed_reason": reason, "remainder_closed_by": user["id"]},
                           message="Status PR sudah berubah — muat ulang halaman")
    await audit_log(user_id=user["id"], entity_type="purchase_request", entity_id=id_, action="close_remainder",
                    reason=reason)
    return await get_pr_by_id(id_)


async def vendor_open_obligations(vendor_id: str) -> dict:
    """R2-04 (audit 2026-12-12): hutang terbuka & PO aktif milik vendor — vendor tidak boleh dihapus selama masih ada
    (dulu vendor dengan AP terbuka terhapus; hutang kehilangan pemilik)."""
    db = get_db()
    ap = await db.ap_ledgers.count_documents({"vendor_id": vendor_id, "deleted_at": None,
                                              "status": {"$in": ["open", "partial"]}, "balance_sen": {"$gt": 0}})
    po = await db.purchase_orders.count_documents({"vendor_id": vendor_id, "deleted_at": None,
                                                   "status": {"$in": ["draft", "awaiting_approval", "approved",
                                                                      "sent", "partial"]}})
    return {"open_ap": ap, "open_po": po}


async def open_documents_for(*, item_id: str | None = None, outlet_id: str | None = None) -> dict:
    """P2-3 (RESTRICT hapus master): jumlah PR terbuka & PO aktif yang memakai item / toko ini."""
    db = get_db()
    q: dict = {"deleted_at": None}
    if item_id:
        q["lines.item_id"] = item_id
    if outlet_id:
        q["outlet_id"] = outlet_id
    pr = await db.purchase_requests.count_documents({**q, "status": {"$in": ["draft", "submitted", "awaiting_approval",
                                                                             "approved"]}})
    po = await db.purchase_orders.count_documents({**q, "status": {"$in": ["draft", "awaiting_approval", "approved",
                                                                           "sent", "partial"]}})
    return {"pr": pr, "po": po}


# =================== GOODS RECEIPT ===================

async def list_grs(
    *, status: Optional[str] = None, outlet_id: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None, vendor_id: Optional[str] = None, po_id: Optional[str] = None,
    gr_id: Optional[str] = None, match_status: Optional[str] = None,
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
    if po_id:
        q["po_id"] = po_id
    if gr_id:
        q["id"] = gr_id
    if match_status:
        q |= {"match_status": match_status, "status": "posted"}
    if date_from or date_to:
        q["receive_date"] = {**({"$gte": date_from} if date_from else {}), **({"$lte": date_to} if date_to else {})}
    if search:
        rx = {"$regex": re.escape(search), "$options": "i"}
        q["$or"] = [{"doc_no": rx}, {"invoice_no": rx}]
    skip = (page - 1) * per_page
    items = await db.goods_receipts.find(q).sort([("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.goods_receipts.count_documents(q)
    po_no = await _doc_numbers("purchase_orders", [d.get("po_id") for d in items])
    return [{**serialize(d), "po_doc_no": po_no.get(d.get("po_id"))} for d in items], {
        "page": page, "per_page": per_page, "total": total}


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
        raise ConflictError(f"Invoice vendor {invoice_no} sudah tercatat sebagai hutang vendor ini "
                            f"(no. {ap.get('invoice_no')}). Lihat di Finance › AP Aging", field="invoice_no")


# =================== THREE-WAY MATCH (P1-17 / R2-09) ===================

MATCH_TOLERANCE_PCT_DEFAULT = 2.0   # % selisih nilai invoice vs PO per baris / total (setelan PROCUREMENT_MATCH_TOLERANCE_PCT)
MATCH_TOLERANCE_ABS = 100.0         # Rp — selisih pembulatan selalu dianggap cocok


async def _match_tolerance_pct() -> float:
    from core.runtime_config import get_setting
    raw = await get_setting("PROCUREMENT_MATCH_TOLERANCE_PCT", default=str(MATCH_TOLERANCE_PCT_DEFAULT))
    try:
        v = float(raw)
    except (TypeError, ValueError):
        v = MATCH_TOLERANCE_PCT_DEFAULT
    return max(0.0, min(v, 50.0)) if v == v else MATCH_TOLERANCE_PCT_DEFAULT


def _invoice_total(payload: dict) -> Optional[float]:
    raw = payload.get("invoice_total")
    if raw in (None, ""):
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        raise ValidationError("Total invoice vendor harus angka", field="invoice_total")
    if v != v or v < 0 or v == float("inf"):
        raise ValidationError("Total invoice vendor tidak valid", field="invoice_total")
    return round(v, 2)


def _over(diff: float, base: float, tol_pct: float) -> bool:
    return abs(diff) > max(abs(base) * tol_pct / 100.0, MATCH_TOLERANCE_ABS)


def _three_way_match(po: Optional[dict], lines: list[dict], invoice_total: Optional[float], grand: float,
                     tol_pct: float) -> dict:
    """Bandingkan nilai invoice vendor dengan nilai PO untuk qty yang diterima (GR). Hutang tetap dibukukan dengan
    harga PO; selisih di luar toleransi → `variance` (AP belum bisa dibayar sampai selisih disetujui).
    Tanpa PO → `no_po` (tidak ada harga acuan; dua arah GR–invoice saja)."""
    if not po:
        return {"status": "no_po", "tolerance_pct": tol_pct}
    variances = []
    for ln in lines:
        q = float(ln.get("qty_received") or 0)
        if q <= 0:
            continue
        # money-ok: three-way match per baris: qty × harga satuan (ADR-0004) sebagai pembanding toleransi
        po_amt = q * float(ln.get("unit_cost") or 0)
        # money-ok: three-way match per baris: qty × harga satuan (ADR-0004) sebagai pembanding toleransi
        inv_amt = q * float(ln.get("invoice_unit_cost") or 0)
        if _over(inv_amt - po_amt, po_amt, tol_pct):
            variances.append({"po_line_index": ln.get("po_line_index"), "item_id": ln.get("item_id"),
                              "item_name": ln.get("item_name"), "qty": q, "po_unit_cost": ln.get("unit_cost"),
                              "invoice_unit_cost": ln.get("invoice_unit_cost"), "diff": round(inv_amt - po_amt, 2)})
    out: dict = {"tolerance_pct": tol_pct, "lines": variances}
    if invoice_total is not None:
        diff_sen = to_cents(invoice_total, rounding=HALF_UP) - to_cents(grand, rounding=HALF_UP)
        out.update({"invoice_total": invoice_total, "gr_total": grand, "diff_total": cents_to_float(diff_sen),
                    "total_variance": _over(invoice_total - grand, grand, tol_pct)})
    out["status"] = "variance" if variances or out.get("total_variance") else "matched"
    return out


async def _variance_approvers(outlet_id: str, poster_id: str) -> list[str]:
    """M-163: siapa yang perlu dikabari saat GR berselisih harga — pemegang izin di toko itu, selain pencatatnya."""
    from core.security import outlet_in_scope, users_with_any_perm
    users = await users_with_any_perm(["procurement.gr.match_approve"], projection={"_id": 0, "id": 1, "outlet_ids": 1})
    return [u["id"] for u in users if u["id"] != poster_id and outlet_in_scope(u, outlet_id)]


async def approve_match_variance(gr_id: str, *, user: dict, note: str) -> dict:
    """Setujui selisih three-way match → hutang GR bisa dibayar (nominal tetap harga PO; selisih ke vendor ditagih /
    dikoreksi lewat nota debit/kredit). Klaim atomik di AP (dokumen yang dibayar) + GR dalam satu transaksi."""
    db = get_db()
    note = (note or "").strip()
    if not note:
        raise ValidationError("Catatan persetujuan selisih wajib diisi", field="note")
    gr = await db.goods_receipts.find_one({"id": gr_id, "deleted_at": None})
    if not gr:
        raise NotFoundError("GR")
    if gr.get("match_status") != "variance":
        raise ValidationError("Selisih harga GR ini sudah disetujui. Muat ulang halaman." if gr.get("match_status") == "variance_approved"
                              else "GR ini tidak punya selisih harga yang menunggu persetujuan.", field="match_status")
    ap = await db.ap_ledgers.find_one({"gr_id": gr_id, "deleted_at": None}, {"id": 1, "created_by": 1})
    if not ap:
        raise NotFoundError("AP GR")
    # P2-5 / L-42: pencatat GR/invoice vendor (pembuat AP) tidak menyetujui selisih invoicenya sendiri (SoD;
    # izin eksplisit finance.sod.override → audit log)
    from services.approval_service import enforce_sod, log_sod_override
    ap_doc = {"id": gr_id, "doc_no": gr.get("doc_no"), "created_by": ap.get("created_by") or gr.get("created_by")}
    sod_override = await enforce_sod("ap_invoice", ap_doc, user, log=False)
    fields = {"match_approved_by": user["id"], "match_approved_at": _now(), "match_approval_note": note}
    told = f"goods_receipt:{gr_id}:variance_approved"
    await claim_transition("ap_ledgers", ap["id"], "variance", "variance_approved", field="match_status",
                           set_fields=fields, message="Selisih sudah disetujui pengguna lain — muat ulang halaman")

    async def _write() -> None:
        await db.goods_receipts.update_one({"id": gr_id, "match_status": "variance"},
                                           {"$set": {"match_status": "variance_approved", **fields,
                                                     "updated_at": _now()}})
        if gr.get("created_by") not in (None, user["id"]):        # pencatat GR tahu hutangnya sudah bisa dibayar
            await outbox.enqueue("notification.push", {
                "user_id": gr["created_by"], "type": "success", "title": f"Selisih harga di {gr.get('doc_no')} disetujui",
                "body": f"Hutangnya sudah bisa dibayar. Catatan: {note}", "link": f"/procurement/gr/{gr_id}",
                "source_type": "goods_receipt", "source_id": gr_id}, key=told, source_type="goods_receipt", source_id=gr_id)

    try:
        await run_in_transaction(_write)
    except BaseException:
        await release_claim("ap_ledgers", ap["id"], "variance_approved", "variance", field="match_status",
                            unset=list(fields))
        raise
    await outbox.flush([told])
    await audit_log(user_id=user["id"], entity_type="goods_receipt", entity_id=gr_id, action="approve_match_variance",
                    reason=note)
    if sod_override:
        await log_sod_override("ap_invoice", ap_doc, user, action="approve")
    return serialize(await db.goods_receipts.find_one({"id": gr_id}))


# =================== GR REVERSAL (P1-17) ===================

async def reverse_gr(gr_id: str, *, user: dict, reason: str, reverse_date: Optional[str] = None) -> dict:
    """Batalkan GR terposting: mutasi terima dibatalkan lewat `valuation.reverse_movements` (saldo biaya dikembalikan
    tepat sebesar nilai terima), hutang dibatalkan, jurnal GR dibalik,
    status PO dihitung ulang — SATU transaksi (`core/tx`), klaim GR `posted → reversing` di luar transaksi.
    Hanya bila hutangnya belum dibayar/dipotong (tanpa payment, Payment Request terbuka, atau nota debit) dan stok
    hasil terima masih ada. P1-17 (audit 2026-12-12; R2-03 butir 4: GR terposting tidak punya jalur pembalikan)."""
    from services._finance.journals import reverse_journal
    from services.inventory_service import _assert_can_decrement, stock_lock
    db = get_db()
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Alasan pembatalan GR wajib diisi", field="reason")
    gr = await db.goods_receipts.find_one({"id": gr_id, "deleted_at": None})
    if not gr:
        raise NotFoundError("GR")
    if gr.get("status") != "posted":
        raise ValidationError(f"Hanya GR berstatus {status_label('posted')} yang bisa dibatalkan (sekarang {status_label(gr.get('status'))})",
                              field="status")
    date = (reverse_date or _biz_today())[:10]
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        raise ValidationError("Format tanggal harus YYYY-MM-DD", field="reverse_date")
    if date < (gr.get("receive_date") or "")[:10]:
        raise ValidationError("Tanggal pembatalan tidak boleh sebelum tanggal terima GR", field="reverse_date")
    from services._period import assert_period_unlocked, derive_period_from_date
    period = derive_period_from_date(date)
    if period:
        await assert_period_unlocked(period, action="reverse Goods Receipt")
    outlet_id = gr["outlet_id"]
    recv = [ln for ln in gr.get("lines", []) if float(ln.get("qty_received") or 0) > 0]
    item_ids = [ln.get("item_id") for ln in recv if ln.get("item_id")]
    from services._inventory.units import load_items, to_base
    units_items = await load_items(item_ids)

    async with stock_lock(db, "po", [gr["po_id"]] if gr.get("po_id") else []), stock_lock(db, outlet_id, item_ids):
        await claim_transition("goods_receipts", gr_id, "posted", "reversing",
                               set_fields={"reversal_claimed_at": _now()},
                               message="GR sedang/sudah dibatalkan pengguna lain — muat ulang halaman")
        try:
            ap = await db.ap_ledgers.find_one({"gr_id": gr_id, "deleted_at": None})
            # paid_amount/credited_amount GR = field lama rupiah (tidak di MONEY_SPEC) → sen HALF_UP
            if (legacy_to_cents(gr.get("paid_amount")) or 0) > 0 or (legacy_to_cents(gr.get("credited_amount")) or 0) > 0 or (
                    ap and (ap.get("payments") or ap.get("status") not in ("open",))):
                raise ConflictError("Hutang GR sudah dibayar / dipotong nota debit — batalkan pembayaran/nota dulu",
                                    code="GR_AP_SETTLED")
            from services import credit_note_service, payment_service
            if await payment_service.open_payments_for(gr_id=gr_id):
                raise ConflictError("Ada Payment Request terbuka untuk GR ini — batalkan dulu", code="GR_AP_SETTLED")
            if await credit_note_service.active_notes_for_gr(gr_id):
                raise ConflictError("Ada nota debit/kredit untuk GR ini — batalkan dulu", code="GR_AP_SETTLED")
            # stok hasil terima masih ada (qty dalam satuan dasar item — sama dengan mutasi yang dicatat post_gr)
            need: dict[str, list] = {}
            for ln in recv:
                q = to_base(units_items.get(ln.get("item_id")), float(ln["qty_received"]), ln.get("unit") or None)[0]
                need.setdefault(ln.get("item_id"), [ln.get("item_id"), ln.get("item_name"), 0.0])[2] += q
            await _assert_can_decrement(db, outlet_id, [tuple(v) for v in need.values()])

            async def _write() -> None:
                if ap:
                    res = await db.ap_ledgers.update_one(
                        {"id": ap["id"], "status": "open", "payments": {"$size": 0}},
                        {"$set": {"status": "cancelled", **dual("balance", 0), "cancelled_at": _now(),
                                  "cancel_reason": f"GR dibatalkan: {reason}", "updated_at": _now()}})
                    if not res.modified_count:
                        raise ConflictError("Hutang GR berubah saat diproses (mungkin dibayar) — muat ulang halaman",
                                            code="GR_AP_SETTLED")
                mov_done = False
                try:
                    # satu pintu valuasi (L-15): mutasi terima GR dibatalkan, saldo biaya dikembalikan tepat sebesar nilainya
                    n_mov = await inv_valuation.reverse_movements(ref_type="goods_receipt", ref_id=gr_id)
                    mov_done = True
                    rev = None
                    if gr.get("journal_entry_id"):
                        rev = await reverse_journal(gr["journal_entry_id"], user=user, reason=f"Batal GR: {reason}",
                                                    allow_sources=("goods_receipt",), entry_date=date)
                    res = await db.goods_receipts.update_one(
                        {"id": gr_id, "status": "reversing"},
                        {"$set": {"status": "reversed", "reversed_at": _now(), "reversed_by": user["id"],
                                  "reversal_reason": reason, "reversal_date": date,
                                  "reversal_journal_entry_id": (rev or {}).get("id"),
                                  "reversed_movements": n_mov, "updated_at": _now()},
                         "$unset": {"reversal_claimed_at": ""}})
                    if not res.modified_count:
                        raise ConflictError("Status GR berubah saat diproses — muat ulang halaman")
                    if gr.get("po_id"):
                        await _recompute_po_status(gr["po_id"], user=user)
                except Exception:
                    if not tx_active():  # fallback standalone: kompensasi tulisan sebelumnya
                        if mov_done:  # catat ulang mutasi terima lewat jalur valuasi (nilai = nilai baris GR)
                            again = await inv_valuation.record_movements(_gr_receipt_movements(gr, recv))
                            await db.goods_receipts.update_one({"id": gr_id}, {"$set": {
                                "inventory_movement_ids": [m["id"] for m in again]}})
                        if ap:
                            await db.ap_ledgers.update_one({"id": ap["id"], "status": "cancelled"},
                                                           {"$set": {"status": "open",
                                                                     **dual("balance", read_cents(ap, "balance"))},
                                                            "$unset": {"cancelled_at": "", "cancel_reason": ""}})
                    raise

            await run_in_transaction(_write)
        except BaseException:
            await release_claim("goods_receipts", gr_id, "reversing", "posted", unset=["reversal_claimed_at"])
            raise
    await audit_log(user_id=user["id"], entity_type="goods_receipt", entity_id=gr_id, action="reverse", reason=reason)
    return serialize(await db.goods_receipts.find_one({"id": gr_id}))


def _gr_receipt_movements(gr: dict, lines: list[dict]) -> list[dict]:
    """Spesifikasi mutasi terima GR untuk `valuation.record_movements` — sama dengan yang dicatat post_gr; dipakai
    kompensasi reverse_gr (mode tanpa transaksi)."""
    return [{"item_id": ln["item_id"], "item_name": ln.get("item_name"), "outlet_id": gr["outlet_id"],
             "movement_date": gr.get("receive_date"), "movement_type": MT.RECEIPT, "qty": float(ln["qty_received"]),
             "unit": ln.get("unit"), "total_cost_sen": _receipt_cost(gr, ln), "ref_type": "goods_receipt",
             "ref_id": gr["id"],
             "journal_entry_id": gr.get("journal_entry_id"), "created_by": gr.get("created_by"),
             **inv_batches.line_fields(ln)}
            for ln in lines if float(ln.get("qty_received") or 0) > 0]


def tax_fraction(rate, where: str = "", *, field: str = "tax_rate") -> float:
    """Tarif pajak dokumen pembelian → pecahan. Diterima sebagai persen (11) atau pecahan (0.11); satu aturan untuk PO dan
    GR (dulu GR menolak 11 dengan "Maksimal 1.0"). Di atas 50% = salah satuan."""
    r = float(rate or 0)
    if r > 1:
        r = round(r / 100, 6)
    if not 0 <= r <= 0.5:
        raise ValidationError(f"{where}Tarif pajak tidak wajar. Isi dalam persen, mis. 11 untuk 11%", field=field)
    return r


def doc_tax(nets: list[int], rates: list[float]) -> list[int]:
    """PPN dokumen pembelian per tarif (ADR-0012 §3 "PPN tingkat dokumen lalu dibagi"): Σ DPP baris bertarif sama ×
    tarif, dibulatkan SEKALI ke sen (HALF_UP, sama dengan header PO/GR sebelumnya), lalu dibagi ke baris sebanding DPP
    (`allocate`) — Σ PPN baris = PPN dokumen = PPN jurnal/hutang persis. Pembulatan sen (bukan rupiah penuh) tidak
    berubah dari perilaku lama; faktur pajak vendor tetap acuan (perlu verifikasi konsultan pajak)."""
    out = [0] * len(nets)
    for rate in sorted({r for r in rates if r}):
        idx = [i for i, r in enumerate(rates) if r == rate]
        total = apply_rate(sum(nets[i] for i in idx), rate)
        for i, v in zip(idx, allocate(total, [nets[i] for i in idx])):
            out[i] = v
    return out


def _receipt_cost(gr: dict, ln: dict) -> int:
    """Nilai persediaan baris GR (sen): DPP baris; + PPN baris bila PPN masukan dikapitalisasi (entitas non-PKP, L-48).
    Σ baris = debit persediaan jurnal GR (`post_for_gr`) persis."""
    tax = read_cents(ln, "tax_amount") if gr.get("input_vat_capitalized") else 0
    return read_cents(ln, "total_cost") + tax


async def _recompute_po_status(po_id: str, *, user: dict) -> None:
    """Status PO dari GR terposting yang tersisa (setelah GR dibatalkan): tanpa GR → sent, sebagian → partial."""
    db = get_db()
    po = await db.purchase_orders.find_one({"id": po_id, "deleted_at": None})
    if not po or po.get("status") not in ("partial", "received"):
        return  # closed/cancelled: dibiarkan (sisa PO sudah ditutup)
    received: dict[int, float] = {}
    async for g in db.goods_receipts.find({"po_id": po_id, "status": "posted", "deleted_at": None}, {"lines": 1}):
        for gl in g.get("lines", []):
            if gl.get("po_line_index") is not None:
                i = int(gl["po_line_index"])
                received[i] = received.get(i, 0.0) + float(gl.get("qty_received") or 0)
    if not any(v > 0 for v in received.values()):
        new = "sent"
    elif all(received.get(i, 0.0) >= float(pl.get("qty") or 0) - 0.01 for i, pl in enumerate(po.get("lines", []))):
        new = "received"
    else:
        new = "partial"
    if new != po["status"]:
        await db.purchase_orders.update_one({"id": po_id, "status": po["status"]},
                                            {"$set": {"status": new, "updated_at": _now(), "updated_by": user["id"]}})


async def _reverse_compensated_journal(je: Optional[dict], *, user: dict, doc_no: str) -> None:
    """Kompensasi mode fallback (tanpa replica set): jurnal GR yang sudah terposting DIBALIK dengan jurnal pembalik
    bertanggal sama (`_finance.journals.reverse_journal`), bukan di-void diam-diam — nomor jurnal tetap berurutan dan
    jejak audit lengkap (JE asli `reversed` + JE pembalik `source_type=reversal`). Audit data 2026-12-12 L-51 / E-66 /
    A1-32 (invarian I3: JE terposting tidak berubah). Gagal membalik tidak menutupi galat asli (dicatat; selisih hutang
    vs GL terlihat di kontrol harian `data_invariants`)."""
    if not (je or {}).get("id"):
        return  # jurnal dilewati (nilai nol) — tidak ada yang perlu dibalik
    from services._finance.journals import reverse_journal
    try:
        await reverse_journal(je["id"], user=user, reason=f"Kompensasi posting GR {doc_no} gagal",
                              allow_sources=("goods_receipt",), entry_date=je.get("entry_date"))
    except Exception:  # noqa: BLE001 — galat asli posting GR yang diteruskan pemanggil
        logger.exception("jurnal pembalik kompensasi GR %s (JE %s) gagal dibuat", doc_no, je.get("doc_no"))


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
            raise ValidationError(f"GR tidak bisa dibuat untuk PO berstatus {status_label(po.get('status'))}", field="po_id")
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
    header_tax_rate = tax_fraction(payload.get("tax_rate"))
    for ln in payload["lines"]:
        qty = float(ln.get("qty_received", 0) or 0)
        rejected = float(ln.get("qty_rejected", 0) or 0)
        if qty < 0 or rejected < 0:
            raise ValidationError("Qty tidak boleh negatif", field="qty_received")
        if qty <= 0 and rejected <= 0:
            if po:
                continue        # M-161: barang PO yang belum datang — tidak dicatat, sisanya tetap terbuka
            raise ValidationError("Qty diterima harus lebih dari 0", field="qty_received")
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
                    f"{pl.get('item_name') or 'Barang ini'}: sisa pesanan {angka(remaining, 3)} {pl.get('unit') or ''}, tetapi diterima "
                    f"{angka(qty, 3)}. Terima paling banyak sisanya; kelebihannya butuh PO baru.",
                    field="qty_received")
            received_before[idx] = received_before.get(idx, 0.0) + qty
            # money-ok: harga satuan (ADR-0004), bukan nominal
            unit_cost = float(pl.get("unit_cost", 0) or 0)
            tax_rate = tax_fraction(pl.get("tax_rate"))
            discount = prorate(read_cents(pl, "discount"), qty, ordered) if ordered else 0   # sen, sebanding qty
            item_id, item_name, unit = pl.get("item_id"), pl.get("item_name", ln.get("item_name", "")), pl.get("unit", ln.get("unit", "pcs"))
        else:
            ordered = float(ln.get("qty_ordered", 0) or 0)
            # money-ok: harga satuan (ADR-0004), bukan nominal
            unit_cost = float(ln.get("unit_cost", 0) or 0)
            if unit_cost < 0:
                raise ValidationError("unit_cost tidak boleh negatif", field="unit_cost")
            tax_rate = header_tax_rate
            discount = 0
            item_id, item_name, unit = ln.get("item_id"), ln.get("item_name", ""), ln.get("unit", "pcs")
        # P3/F4 (ADR-0012): nominal baris dalam sen, dibulatkan sekali; PPN tingkat dokumen dibagi ke baris (di bawah)
        line_net = inv_valuation.amount_sen(qty, unit_cost) - discount
        lines.append({
            "po_line_index": idx if idx is not None else ln.get("po_line_index"),
            "item_id": item_id,
            "item_name": item_name,
            "qty_ordered": ordered,
            "qty_received": qty,
            "qty_variance": ordered - qty,
            "unit": unit,
            "unit_cost": unit_cost,
            # harga di invoice vendor (form GR mengirim `unit_cost`; `invoice_unit_cost` eksplisit didahulukan) —
            # dibandingkan dengan harga PO pada three-way match (P1-17); hutang tetap dibukukan dengan harga PO
            # money-ok: harga satuan (ADR-0004), bukan nominal
            "invoice_unit_cost": float(ln.get("invoice_unit_cost", ln.get("unit_cost", unit_cost)) or unit_cost),
            **dual("discount", discount),
            "tax_rate": tax_rate,
            **dual("total_cost", line_net),
            "condition_note": ln.get("condition_note"),
            # Kualitas: qty ditolak di tempat (tidak masuk stok/AP, tidak mengurangi sisa PO) + alasan + foto bukti.
            # `inspected` = form mengirim data kualitas → baris ini dihitung di skor kualitas supplier.
            "inspected": "qty_rejected" in ln,
            "qty_rejected": rejected,
            "reject_reason": reject_reason if rejected > 0 else None,
            "photo_id": (ln.get("photo_id") or None) if rejected > 0 else None,
            **inv_batches.gr_line_fields(ln),  # L-48 / ADR-0013: nomor batch & tanggal kedaluwarsa
        })
    if not lines:
        raise ValidationError("Isi qty diterima atau qty ditolak minimal untuk satu barang", field="qty_received")
    for ln, tax in zip(lines, doc_tax([ln["total_cost_sen"] for ln in lines], [ln["tax_rate"] for ln in lines])):
        ln.update(dual("tax_amount", tax))
    # total dokumen = Σ nominal baris (sen); cermin rupiah untuk pembaca lama di bawah (match, hutang)
    subtotal_sen = sum(ln["total_cost_sen"] for ln in lines)
    tax_sen = sum(ln["tax_amount_sen"] for ln in lines)
    grand_sen = subtotal_sen + tax_sen
    subtotal, tax_total, grand = cents_to_float(subtotal_sen), cents_to_float(tax_sen), cents_to_float(grand_sen)
    # P1-17 / R2-09: three-way match PO–GR–invoice vendor (harga invoice per baris & total invoice bila dikirim)
    match = _three_way_match(po, lines, _invoice_total(payload), round(grand, 2), await _match_tolerance_pct())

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
        **dual("subtotal", subtotal_sen),
        **dual("discount_total", sum(ln["discount_sen"] for ln in lines)),
        **dual("tax_total", tax_sen),
        **dual("grand_total", grand_sen),
        "notes": payload.get("notes"),
        "match": match,
        "match_status": match["status"],
        "status": "posted",
        "posted_at": _now(),
        "received_by": user["id"],
        "inventory_movement_ids": [],
        "ap_id": None, "journal_entry_id": None,
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"], **mark("goods_receipts"),
    }

    if not any(ln["qty_received"] > 0 for ln in lines):
        # Seluruh kiriman ditolak: dicatat untuk skor kualitas, tanpa stok, jurnal, maupun hutang; sisa PO tetap terbuka.
        gr_doc.update({"status": "rejected", "posted_at": None})
        await db.goods_receipts.insert_one(gr_doc)
        await audit_log(user_id=user["id"], entity_type="goods_receipt", entity_id=gr_id, action="reject")
        return serialize(await db.goods_receipts.find_one({"id": gr_id}))

    # L-16/R4-28: satuan baris yang tidak bisa dikonversi ke satuan dasar item ditolak SEBELUM jurnal/transaksi.
    await validate_line_units([ln for ln in lines if ln["qty_received"] > 0], number_rows=False)
    # L-48 (ADR-0013): item terlacak wajib batch/kedaluwarsa; entitas non-PKP → PPN masukan = biaya perolehan
    await inv_batches.validate_receipt_lines([ln for ln in lines if ln["qty_received"] > 0], receive_date=receive_date)
    if tax_total and not await tax_profile_service.input_vat_creditable(receive_date):
        gr_doc["input_vat_capitalized"] = True

    approvers = await _variance_approvers(outlet_id, user["id"]) if match["status"] == "variance" else []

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
                "qty": ln["qty_received"], "unit": ln["unit"], "total_cost_sen": _receipt_cost(gr_doc, ln),
                "ref_type": "goods_receipt", "ref_id": gr_id, "journal_entry_id": je["id"], "created_by": user["id"],
                **inv_batches.line_fields(ln),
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
                # P3/F2 (ADR-0012): hutang dalam integer sen + cermin rupiah; saldo nol yang di-`$inc` hanya `_sen`
                **dual("amount", to_cents(grand, rounding=HALF_UP)),
                **dual("dpp_amount", to_cents(subtotal, rounding=HALF_UP)),
                **dual("ppn_amount", to_cents(tax_total, rounding=HALF_UP)),
                **dual("balance", to_cents(grand, rounding=HALF_UP)),
                "debit_note_amount_sen": 0, "refunded_amount_sen": 0, **mark("ap_ledgers"),
                "currency": "IDR",
                "status": "open",
                # P1-17: "variance" = selisih harga invoice vs PO di luar toleransi → belum bisa dibayar sampai disetujui
                "match_status": match["status"],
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
            await _reverse_compensated_journal(je, user=user, doc_no=doc_no)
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
        # L-33 / P1-13: hook setelah GR dicatat ATOMIK bersama GR (outbox) — dikirim setelah commit; proses mati/galat
        # → diulang job outbox_dispatch (dulu best-effort: hilang tanpa jejak)
        snap = {"gr": serialize(gr_doc), "user_id": user["id"]}
        for kind, key in outbox_keys:
            await outbox.enqueue(kind, snap, key=key, source_type="goods_receipt", source_id=gr_id)
        for uid, key in notify_keys.items():
            await outbox.enqueue("notification.push", {
                "user_id": uid, "type": "warn", "title": f"Selisih harga di {doc_no} menunggu persetujuan",
                "body": "Harga invoice vendor berbeda dari PO. Hutangnya belum bisa dibayar sampai selisih disetujui.",
                "link": f"/procurement/gr/{gr_id}", "source_type": "goods_receipt", "source_id": gr_id,
            }, key=key, source_type="goods_receipt", source_id=gr_id)

    outbox_keys = [("anomaly.gr_live", f"goods_receipt:{gr_id}:anomaly"),
                   ("vendor_item.gr_price", f"goods_receipt:{gr_id}:vendor_item")]
    notify_keys = {uid: f"goods_receipt:{gr_id}:variance:{uid}" for uid in approvers}
    try:
        await run_in_transaction(_write)
    except DuplicateKeyError as exc:
        # Balapan: GR lain menang di index unik invoice vendor (L-12). Dicek SETELAH transaksi batal (di dalam transaksi
        # yang gagal tidak bisa membaca) — fallback standalone sudah mengompensasi tulisannya di `_write`.
        if not inv_norm:
            raise
        await assert_vendor_invoice_unique(vendor_id, inv_no, inv_norm)
        raise ConflictError(f"Invoice vendor {inv_no} sudah tercatat", field="invoice_no") from exc
    # Setelah commit: cek anomali vendor (Phase 7D) + harga aktual ke katalog vendor item — lewat outbox (L-33)
    await outbox.flush([*(key for _, key in outbox_keys), *notify_keys.values()])
    fresh = await db.goods_receipts.find_one({"id": gr_id})
    return serialize(fresh)
