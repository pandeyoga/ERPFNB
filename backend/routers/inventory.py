"""/api/inventory router."""
from typing import Literal, Optional
from fastapi import APIRouter, Body, Depends, Query

from core.exceptions import NotFoundError, ok_envelope, require_fields
from core.scope import narrow_to_brand
from core.security import (
    enforce_outlet_scope,
    ensure_doc_scope,
    load_scoped,
    require_any_perm,
    require_perm,
    resolve_outlet_filter,
)
from models.inventory_in import AdjustmentIn, OpnameCancelIn, OpnameLinesIn, OpnamePeriodIn, OpnameStartIn, OpnameSubmitIn, WasteIn  # G9 (P3)
from models.money_in import ShortageFixIn, StockTransferIn, StockTransferReceiveIn  # P1-10: body bermodel (validasi di batas)
from models.procurement_in import NoteIn, ReasonIn
from services import approval_service, inventory_service, inventory_matrix_service
from services._inventory import batches as inv_batches
from services._inventory import opname_approval, opname_booking, store_waste, transfer_shortage

router = APIRouter(prefix="/api/inventory", tags=["inventory"])

# S-07 / A2-05 (audit 2026-12-12): setiap tulis persediaan memeriksa lingkup toko yang stoknya berubah —
# transfer: buat & kirim = toko ASAL, terima = toko TUJUAN; adjustment & opname = tokonya. Dokumen di luar lingkup = 404.
_TRANSFER_SIDES = ("from_outlet_id", "to_outlet_id")


async def _transfer(id_: str, user: dict, side: tuple[str, ...] = _TRANSFER_SIDES) -> dict:
    return await load_scoped("transfers", id_, user, fields=side, label="Transfer")


async def _adjustment(id_: str, user: dict, *, waste: bool = False) -> dict:
    """Penyesuaian stok dalam lingkup; catatan bahan terbuang (M-194) punya route & penyetuju sendiri (`/waste`)."""
    doc = await load_scoped("adjustments", id_, user, label="Catatan bahan terbuang" if waste else "Adjustment")
    if bool(doc.get("waste_report")) != waste:
        raise NotFoundError("Catatan bahan terbuang" if waste else "Adjustment")
    return doc


async def _opname(id_: str, user: dict) -> dict:
    return await load_scoped("opname_sessions", id_, user, label="Opname")


def _scope_list(user: dict, outlet_ids: Optional[list[str]]) -> Optional[list[str]]:
    """Daftar toko diminta ∩ lingkup pengguna (kosong = tidak ada; dulu daftar kosong = tanpa batas)."""
    scope = resolve_outlet_filter(user)
    if scope is None:
        return outlet_ids
    return [o for o in (outlet_ids or scope) if o in scope] or ["__none__"]


@router.get("/balance")
async def stock_balance(
    outlet_id: Optional[str] = None, item_id: Optional[str] = None,
    search: Optional[str] = Query(None, max_length=60),
    page: int = Query(1, ge=1), per_page: int = Query(100, ge=1, le=500),
    user: dict = Depends(require_perm("inventory.balance.read")),
):
    scope = resolve_outlet_filter(user, outlet_id)  # SEC: no cross-outlet stock reads
    items, meta = await inventory_service.stock_balance(
        outlet_ids=scope, item_id=item_id, search=search, page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.get("/stock-check")
async def stock_check(
    outlet_id: Optional[str] = None,
    search: Optional[str] = Query(None, max_length=60),
    status: Optional[Literal["below", "critical", "low", "ok"]] = Query(
        None, description="below = habis + rendah; critical = habis; low = di bawah batas minimum; ok = cukup"),
    page: int = Query(1, ge=1), per_page: int = Query(100, ge=1, le=500),
    user: dict = Depends(require_perm("inventory.balance.read")),
):
    """Cek stok toko: semua barang (juga yang habis) dengan batas minimum & status yang sama dengan `/low-stock`."""
    res = await inventory_matrix_service.stock_check(
        outlet_ids=resolve_outlet_filter(user, outlet_id), search=search, status=status, page=page, per_page=per_page)
    return ok_envelope(res["items"], {"page": page, "per_page": per_page, "total": res["total"], "summary": res["summary"]})


@router.get("/movements")
async def list_mov(
    outlet_id: Optional[str] = None, item_id: Optional[str] = None,
    movement_type: Optional[str] = None, date_from: Optional[str] = None,
    usage_only: bool = Query(False, description="Hanya pemakaian/keluar + meta.summary (Usage Log)"),
    search: Optional[str] = Query(None, max_length=60, description="Cari nama item"),
    page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_perm("inventory.movement.read")),
):
    outlet_ids = resolve_outlet_filter(user, outlet_id)  # requested outlet must be in scope
    items, meta = await inventory_service.list_movements(
        outlet_ids=outlet_ids, item_id=item_id, movement_type=movement_type,
        date_from=date_from, usage_only=usage_only, search=search, page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.get("/valuation")
async def get_valuation(outlet_id: Optional[str] = None,
                         user: dict = Depends(require_perm("inventory.valuation.read"))):
    return ok_envelope(await inventory_service.valuation(outlet_ids=resolve_outlet_filter(user, outlet_id)))


# Transfer
@router.get("/transfers")
async def list_t(
    outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("inventory.balance.read")),
):
    outlet_ids = resolve_outlet_filter(user, outlet_id)
    items, meta = await inventory_service.list_transfers(
        outlet_ids=outlet_ids, status=status, page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.get("/transfers/{id_}")
async def get_t(id_: str, user: dict = Depends(approval_service.require_reader_or_approver(
        "transfer_shortage", "inventory.balance.read"))):
    t = await inventory_service.get_transfer(id_, user=user)
    ensure_doc_scope(user, t, _TRANSFER_SIDES, label="Transfer")  # baca: toko asal ATAU tujuan
    return ok_envelope(t)


@router.post("/transfers")
async def create_t(body: StockTransferIn,
                    user: dict = Depends(require_perm("inventory.transfer.create"))):
    payload = body.to_payload()
    require_fields(payload, "from_outlet_id", "to_outlet_id")
    enforce_outlet_scope(user, payload["from_outlet_id"])  # stok toko asal yang akan berkurang
    return ok_envelope(await inventory_service.create_transfer(payload, user=user))


@router.post("/transfers/{id_}/send")
async def send_t(id_: str, user: dict = Depends(require_perm("inventory.transfer.send"))):
    await _transfer(id_, user, ("from_outlet_id",))
    return ok_envelope(await inventory_service.send_transfer(id_, user=user))


@router.post("/transfers/{id_}/receive")
async def receive_t(id_: str, body: Optional[StockTransferReceiveIn] = Body(None),
                    user: dict = Depends(require_perm("inventory.transfer.receive"))):
    """Terima transfer dalam perjalanan, bukan oleh pembuat/pengirimnya. Body opsional: {"lines": [{"line_index"|"item_id",
    "qty_received"}], "notes", "shortage_reason"} — diterima < dikirim: alasan wajib; di atas batas menunggu manajer gudang."""
    await _transfer(id_, user, ("to_outlet_id",))
    payload = body.to_payload() if body else {}
    return ok_envelope(await inventory_service.receive_transfer(
        id_, user=user, lines=payload.get("lines") or None, notes=payload.get("notes"), reason=payload.get("shortage_reason")))


@router.post("/transfers/{id_}/shortage/approve")
async def approve_short(id_: str, body: Optional[NoteIn] = Body(None),
                        user: dict = Depends(require_perm("inventory.transfer.approve_loss"))):
    """Setujui barang kurang di atas batas (M-197): dibukukan rugi. Bukan oleh pembuat, pengirim, atau penerimanya."""
    await _transfer(id_, user)
    return ok_envelope(await transfer_shortage.approve_shortage(id_, user=user, note=body.note if body else None))


@router.post("/transfers/{id_}/shortage/reject")
async def reject_short(id_: str, body: ReasonIn, user: dict = Depends(require_perm("inventory.transfer.approve_loss"))):
    """Tolak dengan alasan: pengirim atau penerima mencari barangnya lalu memperbaiki jumlahnya."""
    await _transfer(id_, user)
    return ok_envelope(await transfer_shortage.reject_shortage(id_, user=user, reason=body.reason))


@router.post("/transfers/{id_}/shortage/fix")
async def fix_short(id_: str, body: ShortageFixIn,
                    user: dict = Depends(require_any_perm("inventory.transfer.receive", "inventory.transfer.send"))):
    """Perbaiki barang kurang yang ditolak: ketemu di toko tujuan (`destination`, orang toko tujuan) atau masih di toko asal
    (`origin`, orang toko asal). Sisa kurang kembali diputus manajer gudang."""
    await _transfer(id_, user, (transfer_shortage.SIDES[body.side],))
    return ok_envelope(await transfer_shortage.fix_shortage(
        id_, user=user, side=body.side, lines=[ln.model_dump() for ln in body.lines], reason=body.reason))


@router.post("/transfers/{id_}/cancel")
async def cancel_t(id_: str, body: Optional[ReasonIn] = Body(None),
                   user: dict = Depends(require_any_perm("inventory.transfer.create", "inventory.transfer.send"))):
    """Batalkan transfer (L-35 / R2-15): draft → batal; dalam perjalanan → barang kembali ke toko asal."""
    await _transfer(id_, user, ("from_outlet_id",))
    return ok_envelope(await inventory_service.cancel_transfer(id_, user=user, reason=body.reason if body else None))


# Adjustment
@router.get("/adjustments")
async def list_a(
    outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("inventory.movement.read")),
):
    outlet_ids = resolve_outlet_filter(user, outlet_id)
    items, meta = await inventory_service.list_adjustments(
        outlet_ids=outlet_ids, status=status, page=page, per_page=per_page,
    )
    for kind, waste in (("stock_adjustment", False), ("stock_waste", True)):
        await approval_service.attach_viewer(kind, [a for a in items if bool(a.get("waste_report")) == waste], user)
    return ok_envelope(items, meta)


@router.post("/adjustments")
async def create_a(body: AdjustmentIn,
                    user: dict = Depends(require_perm("inventory.adjustment.create"))):
    payload = body.to_payload()
    enforce_outlet_scope(user, payload["outlet_id"])
    return ok_envelope(await inventory_service.create_adjustment(payload, user=user))


@router.post("/adjustments/{id_}/approve")
async def approve_a(id_: str, body: Optional[NoteIn] = Body(None),
                     user: dict = Depends(approval_service.require_approver("stock_adjustment"))):
    # Permission enforced by approval engine (multi-tier) — fall back to legacy check if no workflow
    await _adjustment(id_, user)
    payload = body.to_payload() if body else {}
    return ok_envelope(await inventory_service.approve_adjustment(id_, user=user, note=payload.get("note")))


@router.post("/adjustments/{id_}/reject")
async def reject_a(id_: str, body: ReasonIn,
                    user: dict = Depends(approval_service.require_approver("stock_adjustment"))):
    await _adjustment(id_, user)
    return ok_envelope(await inventory_service.reject_adjustment(
        id_, user=user, reason=body.reason or ""))


@router.get("/adjustments/{id_}/approval-state")
async def adjustment_approval_state(id_: str, user: dict = Depends(approval_service.require_reader_or_approver(
        "stock_adjustment", "inventory.movement.read", "inventory.adjustment.create", "inventory.adjustment.approve"))):
    await _adjustment(id_, user)  # R6-01: dulu cukup login
    return ok_envelope(await inventory_service.get_adjustment_approval_state(id_, user=user))


# Bahan terbuang (M-194): semua staf toko mencatat untuk tokonya; stok berkurang setelah manajer toko/gudang (orang lain) mengesahkan
_WASTE_READERS = (store_waste.CREATE, store_waste.APPROVE)


@router.get("/waste")
async def list_w(outlet_id: Optional[str] = None, status: Optional[Literal["submitted", "approved", "rejected"]] = None,
                 page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
                 user: dict = Depends(require_any_perm(*_WASTE_READERS))):
    items, meta = await store_waste.list_waste(user, outlet_ids=resolve_outlet_filter(user, outlet_id), status=status,
                                               page=page, per_page=per_page)
    return ok_envelope(items, meta)


@router.get("/waste/{id_}")
async def get_w(id_: str, user: dict = Depends(approval_service.require_reader_or_approver("stock_waste", *_WASTE_READERS))):
    await _adjustment(id_, user, waste=True)
    return ok_envelope(await store_waste.get_waste(id_, user))


@router.post("/waste")
async def create_w(body: WasteIn, user: dict = Depends(require_perm(store_waste.CREATE))):
    """Catat bahan terbuang toko sendiri. Stok belum berkurang sampai disahkan orang lain."""
    enforce_outlet_scope(user, body.outlet_id)
    return ok_envelope(await store_waste.create_waste(body.to_payload(), user=user))


@router.post("/waste/{id_}/approve")
async def approve_w(id_: str, body: Optional[NoteIn] = Body(None),
                    user: dict = Depends(require_perm(store_waste.APPROVE))):
    """Sahkan: stok berkurang dan kerugiannya dijurnal. Bukan oleh pencatatnya."""
    await _adjustment(id_, user, waste=True)
    return ok_envelope(await store_waste.approve_waste(id_, user=user, note=body.note if body else None))


@router.post("/waste/{id_}/reject")
async def reject_w(id_: str, body: ReasonIn, user: dict = Depends(require_perm(store_waste.APPROVE))):
    await _adjustment(id_, user, waste=True)
    return ok_envelope(await store_waste.reject_waste(id_, user=user, reason=body.reason))


# Opname (M-188): tim toko (`outlet.opname.execute`) atau tim gudang untuk lokasinya menghitung & mengajukan — layar dan
# server memakai izin yang sama; selisih di atas batas disahkan manajer gudang (`_inventory/opname_approval.py`).
_COUNTERS = ("outlet.opname.execute", "inventory.opname.start", "inventory.opname.submit")


@router.get("/opname")
async def list_o(
    outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("inventory.balance.read")),
):
    outlet_ids = resolve_outlet_filter(user, outlet_id)
    items, meta = await inventory_service.list_opname(
        outlet_ids=outlet_ids, status=status, page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.get("/opname/periods")
async def opname_periods(user: dict = Depends(require_any_perm(*_COUNTERS))):
    """Periode opname yang bisa dipilih (bulan ini, bulan lalu) dan per tanggal berapa selisihnya dicatat; `closed` = buku
    bulan itu sudah ditutup."""
    return ok_envelope(await opname_booking.choices())


@router.get("/opname/{id_}")
async def get_o(id_: str, user: dict = Depends(approval_service.require_reader_or_approver(
        "stock_opname", "inventory.balance.read"))):
    sess = await inventory_service.get_opname(id_, user=user)
    ensure_doc_scope(user, sess, label="Opname")  # DUP-03
    return ok_envelope(sess)


@router.post("/opname/start")
async def start_o(body: OpnameStartIn,
                   user: dict = Depends(require_any_perm(*_COUNTERS))):
    """Mulai opname untuk bulan ini (bawaan) atau bulan lalu yang belum ditutup (`period`: YYYY-MM). Selisih bulan lalu
    dicatat per hari terakhir bulan itu."""
    payload = body.to_payload()
    enforce_outlet_scope(user, payload["outlet_id"])
    return ok_envelope(await inventory_service.start_opname(payload, user=user))


@router.patch("/opname/{id_}/period")
async def period_o(id_: str, body: OpnamePeriodIn, user: dict = Depends(require_any_perm(*_COUNTERS))):
    """Ganti periode sesi yang masih dihitung (bulan ini atau bulan lalu). Hitungannya tetap."""
    await _opname(id_, user)
    return ok_envelope(await inventory_service.set_opname_period(id_, body.period, user=user))


@router.patch("/opname/{id_}/lines")
async def update_o_lines(id_: str, body: OpnameLinesIn,
                          user: dict = Depends(require_any_perm(*_COUNTERS))):
    await _opname(id_, user)
    # exclude_unset (bukan to_payload): `notes: null` tetap mengosongkan catatan baris seperti sebelumnya
    lines = body.model_dump(exclude_unset=True).get("lines", [])
    return ok_envelope(await inventory_service.update_opname_lines(id_, lines, user=user))


@router.get("/opname/{id_}/submit-preview")
async def preview_o(id_: str, user: dict = Depends(require_any_perm(*_COUNTERS))):
    """Ringkasan sebelum diajukan: barang terhitung, nilai selisih, barang berselisih besar (`large`), dan apakah harus
    disahkan dulu (`needs_approval`)."""
    await _opname(id_, user)
    return ok_envelope(await inventory_service.opname_submit_preview(id_))


@router.post("/opname/{id_}/submit")
async def submit_o(id_: str, body: Optional[OpnameSubmitIn] = Body(None),
                    user: dict = Depends(require_any_perm(*_COUNTERS))):
    """Ajukan opname: selisih sampai batas langsung dibukukan (`posted`), di atasnya menunggu manajer gudang
    (`awaiting_approval`, stok belum berubah). Hitungan yang jauh dari stok sistem ditolak (409 OPNAME_LARGE_VARIANCE) sampai barangnya
    dikonfirmasi benar lewat `confirmed_item_ids`."""
    await _opname(id_, user)
    return ok_envelope(await inventory_service.submit_opname(
        id_, user=user, confirmed_item_ids=body.confirmed_item_ids if body else ()))


@router.post("/opname/{id_}/cancel")
async def cancel_o(id_: str, body: Optional[OpnameCancelIn] = Body(None),
                   user: dict = Depends(require_any_perm(*_COUNTERS))):
    """Batalkan sesi hitung yang belum diajukan (mis. salah toko). Stok tidak berubah."""
    await _opname(id_, user)
    return ok_envelope(await inventory_service.cancel_opname(id_, user=user, reason=body.reason if body else None))


@router.post("/opname/{id_}/approve")
async def approve_o(id_: str, body: Optional[NoteIn] = Body(None),
                    user: dict = Depends(require_perm("inventory.opname.approve"))):
    """Sahkan selisih opname yang menunggu (M-187): stok & jurnal berubah sekarang. Bukan oleh yang ikut menghitung."""
    await _opname(id_, user)
    return ok_envelope(await opname_approval.approve_opname(id_, user=user, note=body.note if body else None))


@router.post("/opname/{id_}/reject")
async def reject_o(id_: str, body: ReasonIn, user: dict = Depends(require_perm("inventory.opname.approve"))):
    """Tolak dengan alasan: opname kembali ke tim toko untuk dihitung ulang. Stok tidak berubah."""
    await _opname(id_, user)
    return ok_envelope(await opname_approval.reject_opname(id_, user=user, reason=body.reason))


# =================== PHASE 9C - MATRIX + LOW STOCK ===================

def _csv(val: Optional[str]) -> Optional[list[str]]:
    if not val:
        return None
    parts = [p.strip() for p in val.split(",") if p.strip()]
    return parts or None


@router.get("/balance-matrix")
async def balance_matrix(
    outlet_ids: Optional[str] = Query(None, description="Comma-separated outlet ids; defaults to all"),
    category_id: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    include_zero: bool = Query(True),
    days_for_par: int = Query(30, ge=7, le=180),
    par_buffer_days: int = Query(7, ge=1, le=30),
    user: dict = Depends(require_perm("inventory.balance.read")),
):
    """Pivot view of stock balance: rows=items × cols=outlets.

    Returns par level + below_par flag per cell so the UI can heatmap-color it.
    """
    o_ids = _scope_list(user, _csv(outlet_ids))  # A2-05: lingkup kosong ≠ tanpa batas

    return ok_envelope(await inventory_matrix_service.stock_balance_matrix(
        outlet_ids=o_ids, category_id=category_id, search=search,
        include_zero=include_zero, days_for_par=days_for_par,
        par_buffer_days=par_buffer_days,
    ))


@router.get("/movements/cell")
async def movements_cell(
    item_id: str = Query(..., description="Item id"),
    outlet_id: str = Query(..., description="Outlet id"),
    limit: int = Query(30, ge=1, le=200),
    user: dict = Depends(require_perm("inventory.movement.read")),
):
    """Last N movements for a single (item, outlet) cell — used for matrix drilldown."""
    enforce_outlet_scope(user, outlet_id)
    return ok_envelope(await inventory_matrix_service.movements_by_cell(
        item_id=item_id, outlet_id=outlet_id, limit=limit,
    ))


@router.get("/low-stock")
async def low_stock(
    outlet_ids: Optional[str] = Query(None, description="Comma-separated outlet ids"),
    include_zero: bool = Query(True),
    include_negative: bool = Query(True),
    days_for_par: int = Query(30, ge=7, le=180),
    par_buffer_days: int = Query(7, ge=1, le=30),
    limit: Optional[int] = Query(None, ge=1, le=5000, description="Potong daftar `items` saja (kosong = semua baris)"),
    user: dict = Depends(require_perm("inventory.balance.read")),
):
    """Barang habis / di bawah batas minimum. `total_below`, `critical`, `low`, `by_outlet` dihitung dari semua baris,
    juga bila `limit` memotong daftarnya (widget beranda)."""
    o_ids = narrow_to_brand(_scope_list(user, _csv(outlet_ids)))  # konteks brand (core/scope.py)

    return ok_envelope(await inventory_matrix_service.low_stock(
        outlet_ids=o_ids, include_zero=include_zero,
        include_negative=include_negative,
        days_for_par=days_for_par, par_buffer_days=par_buffer_days,
        limit=limit,
    ))


# =================== BATCH & KEDALUWARSA (ADR-0013 / L-48) ===================

@router.get("/batches/expiring")
async def batches_expiring(
    outlet_id: Optional[str] = None,
    item_id: Optional[str] = Query(None, max_length=100),
    days: Optional[int] = Query(None, ge=0, le=365,
                                description="Ambang hari ke depan (kosong = setelan BATCH_EXPIRY_WARN_DAYS, bawaan 7)"),
    include_expired: bool = Query(True, description="Sertakan batch yang sudah lewat tanggal kedaluwarsa"),
    limit: int = Query(200, ge=1, le=500),
    user: dict = Depends(require_perm("inventory.balance.read")),
):
    """Batch bersisa yang hampir/sudah kedaluwarsa (item terlacak), urut kedaluwarsa terdekat — lingkup toko pengguna."""
    return ok_envelope(await inv_batches.expiring(
        outlet_ids=resolve_outlet_filter(user, outlet_id), days=days, include_expired=include_expired,
        item_id=item_id, limit=limit))


@router.get("/batches")
async def list_batches(
    outlet_id: Optional[str] = None,
    item_id: Optional[str] = Query(None, max_length=100),
    batch_no: Optional[str] = Query(None, max_length=100, description="Cari nomor batch lintas toko (recall)"),
    include_empty: bool = Query(False, description="Sertakan batch yang sudah habis"),
    page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_perm("inventory.balance.read")),
):
    """Daftar batch per (toko, item) — sisa qty, tanggal kedaluwarsa, urut FEFO."""
    items, meta = await inv_batches.list_batches(
        outlet_ids=resolve_outlet_filter(user, outlet_id), item_id=item_id, batch_no=batch_no,
        include_empty=include_empty, page=page, per_page=per_page)
    return ok_envelope(items, meta)


@router.get("/batches/{batch_id}/movements")
async def batch_trace(batch_id: str, user: dict = Depends(require_perm("inventory.movement.read"))):
    """Penelusuran satu batch (recall): mutasi yang menyentuh batch itu. Batch di luar lingkup toko = 404."""
    batch = ensure_doc_scope(user, await inv_batches.get_batch(batch_id), label="Batch")
    return ok_envelope({"batch": batch, "movements": await inv_batches.trace(batch_id)})
