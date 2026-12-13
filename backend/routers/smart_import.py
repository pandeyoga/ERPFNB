"""/api/imports — Impor Cerdas (penjualan detail per struk/item & mutasi bank dari file format apa pun).

Alur: POST /api/imports (attachment_id) atau /api/imports/upload (file) → GET pratinjau → PATCH pemetaan/opsi/nilai →
POST /{id}/commit → (bila perlu) POST /{id}/rollback. Lihat services/smart_import/service.py.
"""
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile

from core.exceptions import ok_envelope
from core.security import require_perm
from models.ai_in import ImportCommitIn, ImportCreateIn, ImportUpdateIn, dump_set
from services import upload_service
from services.smart_import import service

router = APIRouter(prefix="/api/imports", tags=["smart-import"])
USE = "import.smart.use"


@router.get("", summary="Daftar batch Impor Cerdas")
async def list_batches(limit: int = Query(50, ge=1, le=200), user: dict = Depends(require_perm(USE))):
    return ok_envelope(await service.list_batches(user, limit))


@router.post("", summary="Buat pratinjau Impor Cerdas dari lampiran (belum menyimpan data)")
async def create_batch(payload: ImportCreateIn, user: dict = Depends(require_perm(USE))):
    """{attachment_id, target?: "sales"|"bank", options?: {outlet_id, channel, bank_account_id, cutoff_hour, default_bucket,
    date_order: DMY|MDY|YMD, decimal: ","|"."}} → batch + pratinjau (belum menyimpan data)."""
    return ok_envelope(await service.create_batch(user, attachment_id=payload.attachment_id or "",
                                                  target=payload.target or None, options=dump_set(payload.options) or None))


@router.post("/upload", summary="Unggah file lalu buat pratinjau impor")
async def upload_and_create(file: UploadFile = File(...), target: Optional[str] = Form(None),
                            outlet_id: Optional[str] = Form(None), bank_account_id: Optional[str] = Form(None),
                            user: dict = Depends(require_perm(USE))):
    """Unggah file lalu langsung buat batch impor."""
    data = await file.read()
    att = await upload_service.save_upload(file_bytes=data, filename=file.filename or "impor",
                                           content_type=file.content_type or "application/octet-stream", user=user,
                                           category="import", source_type="import_batch")
    opts = {k: v for k, v in {"outlet_id": outlet_id, "bank_account_id": bank_account_id}.items() if v}
    return ok_envelope(await service.create_batch(user, attachment_id=att["id"], target=target or None, options=opts or None))


@router.get("/targets", summary="Jenis data yang bisa diimpor (penjualan, mutasi bank, master, pembelian, opname, saldo awal, budget)")
async def targets(user: dict = Depends(require_perm("import.smart.use"))):
    from services.smart_import import mapping as mp
    from services.smart_import.records import PERMS
    return ok_envelope([{"value": k, "label": v, "izin": list(PERMS.get(k, ()))} for k, v in mp.TARGET_LABELS.items()])


@router.get("/recipes", summary="Daftar resep impor per sumber")
async def list_recipes(user: dict = Depends(require_perm(USE))):
    return ok_envelope(await service.list_recipes(user))


@router.delete("/recipes/{recipe_id}", summary="Hapus resep impor")
async def delete_recipe(recipe_id: str, user: dict = Depends(require_perm(USE))):
    await service.delete_recipe(recipe_id, user)
    return ok_envelope({"deleted": True})


@router.get("/{batch_id}", summary="Pratinjau batch impor")
async def get_batch(batch_id: str, user: dict = Depends(require_perm(USE))):
    """Pratinjau: kolom & pemetaan, ringkasan, rekap per toko/hari dengan status duplikasi, masalah, contoh transaksi."""
    return ok_envelope(await service.view(batch_id, user))


@router.patch("/{batch_id}", summary="Ubah pemetaan/opsi batch impor")
async def update_batch(batch_id: str, payload: ImportUpdateIn, user: dict = Depends(require_perm(USE))):
    """{mapping?: {nama_kolom|index: field|null}, options?: {..., day_actions: {"<outlet_id>|<YYYY-MM-DD>":
    "create"|"replace"|"merge"|"skip"}, allow_duplicate_file}, value_maps?: {outlet: {nilai_file: outlet_id},
    payment: {nilai_file: payment_method_id}}, sheet?, header_row?, target?, source?}"""
    return ok_envelope(await service.update_batch(
        batch_id, user, mapping=payload.mapping, options=dump_set(payload.options), value_maps=payload.value_maps,
        sheet=payload.sheet, header_row=payload.header_row, target=payload.target, source=payload.source))


@router.post("/{batch_id}/commit", summary="Impor batch: simpan transaksi & rekap Daily Sales draf / sesi rekonsiliasi")
async def commit(batch_id: str, payload: Optional[ImportCommitIn] = None, user: dict = Depends(require_perm(USE))):
    """Simpan transaksi + rekap ke Daily Sales DRAF (penjualan) atau buat sesi rekonsiliasi (bank).
    {save_recipe?: true, recipe_name?}"""
    payload = payload or ImportCommitIn()
    return ok_envelope(await service.commit(batch_id, user, save_recipe=payload.save_recipe,
                                            recipe_name=payload.recipe_name))


@router.post("/{batch_id}/rollback", summary="Batalkan impor")
async def rollback(batch_id: str, user: dict = Depends(require_perm(USE))):
    """Batalkan impor: transaksi dihapus, Daily Sales draf dihitung ulang / dikembalikan (yang sudah divalidasi tidak diubah)."""
    return ok_envelope(await service.rollback(batch_id, user))
