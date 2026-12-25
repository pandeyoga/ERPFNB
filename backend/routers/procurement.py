"""/api/procurement router."""
from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import Response

from core.exceptions import ForbiddenError, ValidationError, ok_envelope
from core.scope import narrow_to_brand
from core.security import (
    get_user_permissions,
    enforce_outlet_scope,
    ensure_doc_scope,
    load_scoped,
    require_any_perm,
    require_perm,
    scoped_outlet_ids,
)
from models.money_in import GoodsReceiptIn  # P1-10: body bermodel (validasi di batas)
from models.procurement_in import (GrReverseIn, NoteIn, PoEmailIn, PurchaseOrderIn,  # G9 (P3)
                                   PrUpdateIn, PurchaseRequestIn, ReasonIn)
from services._inventory.units import load_items, units_of
from services._procurement import receiving
from services._procurement.line_prices import estimate_prices
from services import (
    approval_service,
    kdo_bdo_service,
    po_pdf_service,
    procurement_service,
    procurement_workboard_service,
    vendor_comparison_service,
)

router = APIRouter(prefix="/api/procurement", tags=["procurement"])

# Izin baca satu dokumen + `approval-state`-nya (R6-01/S-11): pembaca, atau penyetuju salah satu tahapnya (M-110: Finance
# Manager & pimpinan memutus PR/PO tanpa memegang izin baca modul Pembelian).
_PR_READER = approval_service.require_reader_or_approver("purchase_request", "procurement.pr.read", "procurement.pr.approve")
_PO_READER = approval_service.require_reader_or_approver("purchase_order", "procurement.po.create", "procurement.po.approve")
# M-163: penyetuju selisih harga & pembatal GR harus bisa membaca daftar yang diputuskannya (dulu hanya pencatat GR).
_GR_READ = ("procurement.gr.create", "procurement.gr.post", "procurement.gr.reverse", "procurement.gr.match_approve",
            "procurement.gr.receive")
# M-160: penerima barang di lokasi (gudang, manajer toko) — hanya barang dari PO lokasinya; bagian pembelian seperti semula.
_GR_POST = ("procurement.gr.post", "procurement.gr.receive")
_RECEIVE_READ = (*_GR_POST, "procurement.gr.create")


def _list_scope(user: dict, outlet_id: Optional[str]) -> Optional[list[str]]:
    """Lingkup toko untuk daftar/ekspor PR-PO-GR (S-09/S-23): pengguna terbatas hanya tokonya — juga pemegang izin
    approve (dulu lolos semua toko); toko yang diminta di luar lingkup → 403. None = tingkat Group."""
    if outlet_id:
        enforce_outlet_scope(user, outlet_id)  # SEC-06: no arbitrary outlet_id for restricted users
        return narrow_to_brand([outlet_id])
    return narrow_to_brand(scoped_outlet_ids(user))  # konteks brand (core/scope.py)


async def _pr_in_scope(id_: str, user: dict) -> dict:
    return await load_scoped("purchase_requests", id_, user, label="PR")


async def _po_in_scope(id_: str, user: dict) -> dict:
    return await load_scoped("purchase_orders", id_, user, label="PO")


@router.get("/item-units")
async def item_units(item_ids: str = Query(..., max_length=8000, description="id item dipisah koma"),
                     user: dict = Depends(require_any_perm("procurement.pr.create", "procurement.po.create",
                                                           "procurement.rfq.create", "procurement.gr.create",
                                                           "outlet.kdo.create", "outlet.bdo.create",
                                                           "outlet.fdo.create"))):
    """M-162: satuan yang boleh dipakai per item (1 `unit` = `factor` satuan dasar) untuk pilihan satuan di form."""
    items = await load_items(s.strip() for s in item_ids.split(","))
    return ok_envelope({id_: units_of(it) for id_, it in items.items()})


@router.get("/line-prices")
async def line_prices(item_ids: str = Query(..., max_length=8000, description="id item dipisah koma"),
                      units: str = Query("", max_length=4000, description="satuan tiap item, urutan sama, dipisah koma"),
                      outlet_id: Optional[str] = None,
                      user: dict = Depends(require_perm("procurement.pr.create"))):
    """M-126: harga perkiraan baris PR, hitungan yang sama dengan saat PR disimpan (pembelian terakhir toko itu dulu)."""
    if outlet_id:
        enforce_outlet_scope(user, outlet_id)
    ids, us = [s.strip() for s in item_ids.split(",")], [s.strip() for s in units.split(",")] if units else []
    pairs = [(i, us[n] if n < len(us) else "") for n, i in enumerate(ids) if i]
    return ok_envelope(await estimate_prices(pairs, outlet_id=outlet_id))


# Purchase Requests
@router.get("/prs")
async def list_prs(
    outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    source: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("procurement.pr.read")),
):
    outlet_ids = _list_scope(user, outlet_id)
    items, meta = await procurement_service.list_prs(
        outlet_ids=outlet_ids, status=status, source=source,
        page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.get("/prs/export/xlsx")
async def export_prs_xlsx(
    status: Optional[str] = None,
    outlet_id: Optional[str] = None,
    source: Optional[str] = None,
    user: dict = Depends(require_perm("procurement.pr.read")),
):
    """Export PR list as Excel (.xlsx)."""
    from fastapi.responses import Response
    from services.excel_reports_service import generate_pr_xlsx
    file_bytes = await generate_pr_xlsx(status=status, source=source,
                                        outlet_ids=_list_scope(user, outlet_id))  # S-23/A2-06
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=purchase_requests.xlsx"},
    )


@router.post("/prs")
async def create_pr(body: PurchaseRequestIn,
                    user: dict = Depends(require_perm("procurement.pr.create"))):
    payload = body.to_payload()
    enforce_outlet_scope(user, payload.get("outlet_id"))
    return ok_envelope(await procurement_service.create_pr(payload, user=user))


@router.post("/prs/{id_}/submit")
async def submit_pr(id_: str, user: dict = Depends(require_perm("procurement.pr.create"))):
    """R2-06: ajukan PR draft (draft → submitted, cek anggaran outlet)."""
    await _pr_in_scope(id_, user)
    return ok_envelope(await procurement_service.submit_pr(id_, user=user))


@router.put("/prs/{id_}")
async def update_pr(id_: str, body: PrUpdateIn, user: dict = Depends(require_perm("procurement.pr.create"))):
    """M-127: ubah PR draft (`status: submitted` = simpan lalu ajukan)."""
    pr, payload = await _pr_in_scope(id_, user), body.to_payload()
    if payload.get("outlet_id"):
        enforce_outlet_scope(user, payload["outlet_id"])
    if pr.get("source") in kdo_bdo_service.KINDS:
        raise ValidationError("Pesanan dapur/bar/floor diubah lewat menu Outlet > Daily Orders.")
    return ok_envelope(await procurement_service.update_pr(id_, payload, user=user))


@router.post("/prs/{id_}/cancel")
async def cancel_pr(id_: str, body: Optional[ReasonIn] = Body(None),
                    user: dict = Depends(require_perm("procurement.pr.create"))):
    """M-127: batalkan PR yang belum disetujui siapa pun."""
    await _pr_in_scope(id_, user)
    return ok_envelope(await procurement_service.cancel_pr(id_, user=user, reason=body.reason if body else None))


@router.post("/prs/{id_}/approve")
async def approve_pr(id_: str, body: Optional[NoteIn] = Body(None),
                      user: dict = Depends(approval_service.require_approver("purchase_request"))):
    # Permission enforced by approval engine (multi-tier); lingkup toko di sini (S-09)
    await _pr_in_scope(id_, user)
    payload = body.to_payload() if body else {}   # body opsional (aksi Workboard tanpa isi)
    return ok_envelope(await procurement_service.approve_pr(id_, user=user, note=payload.get("note")))


@router.post("/prs/{id_}/reject")
async def reject_pr(id_: str, body: ReasonIn,
                     user: dict = Depends(approval_service.require_approver("purchase_request"))):
    # Permission enforced by approval engine; lingkup toko di sini (S-09)
    await _pr_in_scope(id_, user)
    return ok_envelope(await procurement_service.reject_pr(
        id_, user=user, reason=body.reason or ""))


@router.post("/prs/{id_}/close")
async def close_pr_remainder(id_: str, payload: ReasonIn,
                             user: dict = Depends(require_perm("procurement.po.create"))):
    """M-135: tutup sisa PR yang tidak jadi dibeli (PR sudah dipesan sebagian). Body: {reason} wajib."""
    await _pr_in_scope(id_, user)
    return ok_envelope(await procurement_service.close_pr_remainder(id_, user=user, reason=payload.reason or ""))


@router.get("/prs/{id_}/approval-state")
async def pr_approval_state(id_: str,
                             user: dict = Depends(_PR_READER)):
    await _pr_in_scope(id_, user)  # R6-01: dulu cukup login
    return ok_envelope(await procurement_service.get_pr_approval_state(id_, user=user))


@router.get("/prs/{id_}")
async def get_pr(id_: str, user: dict = Depends(_PR_READER)):
    """Get single PR by id."""
    from core.exceptions import AuroraException
    doc = await procurement_service.pr_detail(id_)
    if not doc:
        raise AuroraException("PR tidak ditemukan", status_code=404)
    ensure_doc_scope(user, doc, label="PR")  # SEC-06/S-09: juga penyetuju yang dibatasi toko
    return ok_envelope(doc)


# Purchase Orders
@router.get("/pos")
async def list_pos(
    status: Optional[str] = None, vendor_id: Optional[str] = None,
    outlet_id: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    # Approver PO (procurement.po.approve, mis. Owner) harus bisa membaca PO yang ia setujui — cabang di bawah
    # memang sudah menangani mereka (lintas toko), tetapi dependency lama hanya menerima po.create.
    user: dict = Depends(require_any_perm("procurement.po.create", "procurement.po.approve")),
):
    outlet_ids = _list_scope(user, outlet_id)
    items, meta = await procurement_service.list_pos(
        status=status, vendor_id=vendor_id, outlet_id=outlet_id, outlet_ids=outlet_ids,
        page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.get("/pos/export/xlsx")
async def export_pos_xlsx(
    status: Optional[str] = None,
    vendor_id: Optional[str] = None,
    outlet_id: Optional[str] = None,
    user: dict = Depends(require_perm("procurement.po.create")),
):
    """Export PO list as Excel (.xlsx) — delegates to reports_excel_procurement_service."""
    from io import BytesIO
    from fastapi.responses import Response
    from services.reports_excel_service import generate_po_summary_excel
    result = await generate_po_summary_excel(
        status=status,
        vendor_ids=[vendor_id] if vendor_id else None,
        outlet_ids=_list_scope(user, outlet_id),  # S-23
    )
    # generate_po_summary_excel may return Workbook or bytes
    if isinstance(result, bytes):
        file_bytes = result
    else:
        buf = BytesIO()
        result.save(buf)
        file_bytes = buf.getvalue()
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=purchase_orders.xlsx"},
    )


@router.post("/pos")
async def create_po(body: PurchaseOrderIn,
                    user: dict = Depends(require_perm("procurement.po.create"))):
    payload = body.to_payload()
    if payload.get("outlet_id"):  # wajib & divalidasi di servis
        enforce_outlet_scope(user, payload["outlet_id"])  # S-09
    return ok_envelope(await procurement_service.create_po(payload, user=user))


@router.post("/pos/{id_}/submit")
async def submit_po(id_: str, user: dict = Depends(require_perm("procurement.po.create"))):
    await _po_in_scope(id_, user)
    return ok_envelope(await procurement_service.submit_po_for_approval(id_, user=user))


@router.get("/pos/{id_}/budget-check")
async def po_budget_check(id_: str, user: dict = Depends(require_any_perm("procurement.po.create", "procurement.po.send"))):
    """M-082: sisa & kekurangan anggaran toko untuk PO draf ini, sebelum atau sesudah pengajuannya ditahan."""
    await _po_in_scope(id_, user)
    return ok_envelope(await procurement_service.po_budget_check(id_))


@router.post("/pos/{id_}/approve")
async def approve_po(id_: str, body: Optional[NoteIn] = Body(None),
                      user: dict = Depends(approval_service.require_approver("purchase_order"))):
    # Permission enforced by approval engine; lingkup toko di sini (S-09)
    await _po_in_scope(id_, user)
    payload = body.to_payload() if body else {}   # body opsional (aksi Workboard tanpa isi)
    return ok_envelope(await procurement_service.approve_po(id_, user=user, note=payload.get("note")))


@router.post("/pos/{id_}/reject")
async def reject_po(id_: str, body: ReasonIn,
                     user: dict = Depends(approval_service.require_approver("purchase_order"))):
    # Permission enforced by approval engine; lingkup toko di sini (S-09)
    await _po_in_scope(id_, user)
    return ok_envelope(await procurement_service.reject_po(
        id_, user=user, reason=body.reason or ""))


@router.get("/pos/{id_}/approval-state")
async def po_approval_state(id_: str,
                             user: dict = Depends(_PO_READER)):
    await _po_in_scope(id_, user)  # R6-01: dulu cukup login
    return ok_envelope(await procurement_service.get_po_approval_state(id_, user=user))


@router.get("/pos/{id_}")
async def get_po(id_: str, user: dict = Depends(_PO_READER)):
    """Get single PO by id."""
    from core.exceptions import AuroraException
    doc = await procurement_service.po_detail(id_)
    if not doc:
        raise AuroraException("PO tidak ditemukan", status_code=404)
    ensure_doc_scope(user, doc, label="PO")  # SEC-06/S-09: juga penyetuju yang dibatasi toko
    return ok_envelope(doc)


@router.post("/pos/{id_}/send")
async def send_po(id_: str, user: dict = Depends(require_perm("procurement.po.send"))):
    await _po_in_scope(id_, user)
    return ok_envelope(await procurement_service.send_po(id_, user=user))


@router.post("/pos/{id_}/cancel")
async def cancel_po(id_: str, body: ReasonIn,
                     user: dict = Depends(require_any_perm("procurement.po.cancel", "procurement.po.create"))):
    """Izin Cancel PO: PO mana pun yang belum ada penerimaan. Pembuat PO tanpa izin itu: hanya draft buatannya sendiri
    (sama dengan PR draft) — salah ketik di draft tidak perlu menunggu atasan."""
    await _po_in_scope(id_, user)
    own_draft_only = not {"*", "procurement.po.cancel"} & set(await get_user_permissions(user))
    return ok_envelope(await procurement_service.cancel_po(
        id_, user=user, reason=body.reason or "", own_draft_only=own_draft_only))


@router.post("/pos/{id_}/close")
async def close_po_remainder(id_: str, body: Optional[ReasonIn] = Body(None),
                             user: dict = Depends(require_perm("procurement.po.cancel"))):
    """P1-17 / R2-07: tutup sisa PO yang sudah diterima sebagian (partial → closed). Body: {reason}."""
    await _po_in_scope(id_, user)
    return ok_envelope(await procurement_service.close_po_remainder(
        id_, user=user, reason=(body.reason if body else None) or ""))


# Goods Receipts
async def _gr_in_scope(id_: str, user: dict) -> dict:
    return await load_scoped("goods_receipts", id_, user, label="GR")


@router.post("/grs/{id_}/reverse")
async def reverse_gr(id_: str, body: Optional[GrReverseIn] = Body(None),
                     user: dict = Depends(require_perm("procurement.gr.reverse"))):
    """P1-17: batalkan GR terposting (stok, hutang, jurnal dibalik atomik) — hanya bila hutangnya belum dibayar.
    Body: {reason, reverse_date?}."""
    await _gr_in_scope(id_, user)
    payload = body.to_payload() if body else {}
    return ok_envelope(await procurement_service.reverse_gr(id_, user=user, reason=payload.get("reason", ""),
                                                           reverse_date=payload.get("reverse_date")))


@router.post("/grs/{id_}/approve-match")
async def approve_match_variance(id_: str, body: Optional[NoteIn] = Body(None),
                                 user: dict = Depends(require_perm("procurement.gr.match_approve"))):
    """P1-17 / R2-09: setujui selisih three-way match (harga invoice vs PO) agar hutang GR bisa dibayar. Body: {note}."""
    await _gr_in_scope(id_, user)
    return ok_envelope(await procurement_service.approve_match_variance(
        id_, user=user, note=(body.note if body else None) or ""))


@router.get("/grs")
async def list_grs(
    status: Optional[str] = None,
    outlet_id: Optional[str] = None,
    vendor_id: Optional[str] = None,
    po_id: Optional[str] = None,
    gr_id: Optional[str] = None,
    match_status: Optional[Literal["matched", "no_po", "variance", "variance_approved"]] = None,
    date_from: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    search: Optional[str] = Query(None, max_length=60),
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_any_perm(*_GR_READ)),
):
    outlet_ids = _list_scope(user, outlet_id)
    items, meta = await procurement_service.list_grs(
        status=status, outlet_id=outlet_id, outlet_ids=outlet_ids, vendor_id=vendor_id, po_id=po_id,
        gr_id=gr_id, match_status=match_status,
        date_from=date_from, date_to=date_to, search=search, page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.get("/receivable-pos")
async def list_receivable_pos(outlet_id: Optional[str] = None, search: Optional[str] = Query(None, max_length=60),
                              page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
                              user: dict = Depends(require_any_perm(*_RECEIVE_READ))):
    """M-160: PO lokasi pengguna yang barangnya masih ditunggu (layar Barang Datang) — tanpa nominal."""
    items, meta = await receiving.list_receivable(outlet_ids=_list_scope(user, outlet_id), search=search, page=page, per_page=per_page)
    return ok_envelope(items, meta)


@router.get("/receivable-pos/{id_}")
async def receivable_po(id_: str, user: dict = Depends(require_any_perm(*_RECEIVE_READ))):
    """M-160: isi formulir penerimaan satu PO (baris yang masih ditunggu + sisanya)."""
    return ok_envelope(await receiving.receivable_detail(await _po_in_scope(id_, user)))


@router.post("/grs")
async def post_gr(body: GoodsReceiptIn,
                   user: dict = Depends(require_any_perm(*_GR_POST))):
    payload = body.to_payload()  # P1-10: body bermodel (qty, nominal, tanggal, field daftar-putih)
    if not {"*", "procurement.gr.post"} & set(await get_user_permissions(user)):
        if not payload.get("po_id"):
            raise ForbiddenError("Anda hanya bisa menerima barang yang ada PO-nya. Buka Barang Datang lalu pilih PO-nya; barang "
                                 "tanpa PO dicatat bagian pembelian", code="GR_NEEDS_PO")
        payload.pop("payment_terms_days", None)      # termin hutang ikut PO, bukan isian penerima barang
    if payload.get("outlet_id"):  # wajib & divalidasi di servis
        enforce_outlet_scope(user, payload["outlet_id"])
    return ok_envelope(await procurement_service.post_gr(payload, user=user))


# =================== PHASE 9B - VENDOR COMPARISON ===================

@router.get("/vendor-comparison")
async def vendor_comparison(
    item_ids: str = Query(..., description="Comma-separated item IDs"),
    days: int = Query(180, ge=1, le=730),
    top_vendors_per_item: int = Query(5, ge=1, le=20),
    user: dict = Depends(require_perm("procurement.vendor.read")),
):
    """Side-by-side vendor pricing for a set of items, sourced from posted GRs."""
    ids = [s.strip() for s in item_ids.split(",") if s.strip()]
    return ok_envelope(await vendor_comparison_service.compare(
        ids, days=days, top_vendors_per_item=top_vendors_per_item,
    ))


@router.get("/vendors/{vendor_id}/scorecard")
async def vendor_scorecard(
    vendor_id: str,
    days: int = Query(180, ge=1, le=730),
    user: dict = Depends(require_perm("procurement.vendor.read")),
):
    """Vendor performance scorecard — satu implementasi dengan Finance/Procurement list (reports_service)."""
    from datetime import timedelta as _td

    from core.clock import today_local  # L-37: WIB
    from services import reports_service
    res = await reports_service.vendor_scorecard(
        vendor_id=vendor_id, date_from=(today_local() - _td(days=days)).isoformat(), date_to=today_local().isoformat())
    row = next(iter(res.get("vendors") or res.get("rows") or res.get("items") or []), None) if isinstance(res, dict) else None
    return ok_envelope({"vendor_id": vendor_id, "period_days": days, **(row or {})})


# =================== PHASE 9B - KANBAN WORKBOARD ===================

@router.get("/workboard")
async def workboard(
    outlet_id: Optional[str] = None,
    vendor_id: Optional[str] = None,
    days: int = Query(60, ge=1, le=365),
    limit_per_column: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_perm("procurement.pr.read")),
):
    """Kanban-style aggregated workboard. Returns columns + cards (PR + PO)."""
    outlet_ids = _list_scope(user, outlet_id)
    return ok_envelope(await procurement_workboard_service.get_workboard(
        outlet_ids=outlet_ids, vendor_id=vendor_id, days=days,
        limit_per_column=limit_per_column,
    ))


@router.get("/workboard/transitions")
async def workboard_transitions(user: dict = Depends(require_perm("procurement.pr.read"))):  # S-33: sama dengan /workboard
    """Allowed kanban drag-and-drop transitions (UI uses this to know which moves are valid)."""
    return ok_envelope({"transitions": procurement_workboard_service.ALLOWED_TRANSITIONS})


# =================== PHASE 9B - PO PDF + EMAIL ===================

@router.get("/pos/{id_}/pdf")
async def download_po_pdf(id_: str,
                            user: dict = Depends(require_perm("procurement.po.create"))):
    """Generate + download PO as PDF (reportlab)."""
    po = await _po_in_scope(id_, user)  # S-09 (G8: dokumen yang sama dipakai untuk nama berkas)
    pdf_bytes = await po_pdf_service.build_po_pdf(id_, user=user)
    fname = f"PO-{po.get('doc_no', id_[:8])}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-cache",
        },
    )


@router.post("/pos/{id_}/email")
async def email_po(id_: str, body: Optional[PoEmailIn] = Body(None),
                    user: dict = Depends(require_perm("procurement.po.send"))):
    """Send PO via real email (Resend) with PDF attachment — `po_pdf_service.email_po` (PDF, kirim/mock, log di PO,
    notifikasi tim procurement). Body: {to[], subject, message}; kosong = email supplier."""
    po = await _po_in_scope(id_, user)  # S-09/R6-02: PO toko lain tidak boleh dikirim ke supplier
    payload = body.to_payload() if body else {}
    return ok_envelope(await po_pdf_service.email_po(
        po, user=user, to=payload.get("to"), subject=payload.get("subject"), message=payload.get("message")))
