"""Data Management Router — Backup & Pulihkan / Ekspor / Impor / Hapus.

Endpoints:
  GET  /api/admin/data/collections       → daftar koleksi + jumlah dokumen per kategori
  POST /api/admin/data/backup            → unduh backup LENGKAP .tar.gz (BSON, format mongodump — lossless)
  POST /api/admin/data/restore           → pulihkan dari backup .tar.gz (multipart file + confirm="PULIHKAN")
  GET  /api/admin/data/backups           → daftar backup otomatis sebelum pemulihan (3 terbaru)
  GET  /api/admin/data/backups/{name}    → unduh satu backup sebelum pemulihan
  POST /api/admin/data/export            → ekspor JSON/XLSX/ZIP untuk ANALISIS (bukan backup: tanggal/ID jadi teks)
  POST /api/admin/data/import            → impor JSON ke satu koleksi (olah/muat data)
  POST /api/admin/data/delete            → hapus data per kategori
  GET  /api/admin/data/preview/{collection} → contoh dokumen

Restore "full backup" JSON (`/import/backup`) dihapus (akar AK7 audit skema): JSON mengubah datetime/ObjectId/Decimal128
menjadi teks & membuang `_id`, sehingga query tanggal setelah "pulih" diam-diam kosong. Backup & pemulihan lossless:
services/backup_service.py.
"""
import io
import json
import logging
import uuid
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import xlsxwriter
from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File, Body, Form
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from core import audit
from core import collections as collections_registry
from core.db import get_db
from core.exceptions import (AuroraException, ConflictError, NotFoundError, ValidationError, ok_envelope,
                             require_fields)
from core.security import current_user, get_user_permissions
from services import backup_service


def require_role(roles):
    """Dependency factory - allows SUPER_ADMIN (has '*' permission) or specific roles."""
    async def dep(user: dict = Depends(current_user)) -> dict:
        # Check via permissions: SUPER_ADMIN has '*'
        perms = await get_user_permissions(user)
        if "*" in perms:
            return user
        # Fallback: check role_codes if present
        user_roles = user.get("role_codes", [])
        if any(r in user_roles for r in roles):
            return user
        # Check by looking up role codes from DB
        db = get_db()
        role_ids = user.get("role_ids", [])
        user_role_codes = []
        async for role in db.roles.find({"id": {"$in": role_ids}}):
            user_role_codes.append(role.get("code", ""))
        if any(r in user_role_codes for r in roles):
            return user
        raise HTTPException(status_code=403, detail=f"Required roles: {roles}")
    return dep

logger = logging.getLogger("aurora")
router = APIRouter(prefix="/api/admin/data", tags=["data-management"])


# ── Kategori koleksi (ekspor & hapus) — isi diturunkan dari registri core/collections.py ─────────────────────
# Dulu daftar ini ditulis tangan: 19 nama hantu & 105 koleksi nyata tertinggal (audit skema 11 Des 2026, B1).
_CATEGORY_META: Dict[str, Dict[str, str]] = {
    "master": {"label": "Master Data", "color": "blue",
               "description": "Grup, brand, outlet, COA, item, vendor, metode bayar, rekening, pajak, kategori"},
    "employees": {"label": "HR & Karyawan", "color": "purple",
                  "description": "Karyawan, gaji, payroll, kasbon, cuti, lembur, service charge, insentif, rekrutmen"},
    "finance": {"label": "Data Finance", "color": "green",
                "description": "Jurnal, hutang, piutang, payment, kas & bank, nota, rekonsiliasi, aset, pajak"},
    "outlet": {"label": "Data Outlet", "color": "orange",
               "description": "Daily sales, transaksi POS, petty cash, urgent purchase, daily close, budget outlet, FOC"},
    "procurement": {"label": "Data Procurement", "color": "yellow",
                    "description": "PR, PO, GR, RFQ, harga supplier & market list"},
    "inventory": {"label": "Data Inventori", "color": "cyan",
                  "description": "Pergerakan stok, transfer, penyesuaian, opname, menu & resep"},
    "crm": {"label": "CRM & Loyalty", "color": "pink",
            "description": "Pelanggan, poin loyalty, reward, redemption, reservasi"},
    "cms": {"label": "CMS & Konten", "color": "indigo",
            "description": "Konten website, e-menu, berita, halaman, media"},
    "ai": {"label": "Data AI", "color": "violet",
           "description": "Percakapan & run AI, memori, pengetahuan, otomasi, anomali, WhatsApp"},
    "system": {"label": "Data Sistem", "color": "gray",
               "description": "Audit log, notifikasi, scheduler, token, laporan terjadwal, lampiran"},
}


def _build_categories() -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for cat in collections_registry.backup_categories():
        meta = _CATEGORY_META.get(cat, {"label": cat, "color": "gray", "description": ""})
        out[cat] = {**meta, "collections": collections_registry.names_in_backup(cat)}
    return out


CATEGORIES: Dict[str, Dict[str, Any]] = _build_categories()
# Koleksi yang tidak pernah dihapus lewat Data Management (SEC-11: termasuk number_series).
PROTECTED = {c.name for c in collections_registry.COLLECTIONS.values() if c.protected}
# Ekspor "semua" = semua koleksi aktif yang terdaftar (cache tidak ikut).
ALL_COLLECTIONS = [c.name for c in collections_registry.COLLECTIONS.values() if c.status == "active"]
EXPORT_PURPOSE = ("Ekspor untuk analisis/olah data — BUKAN backup: tanggal, ObjectId & Decimal128 menjadi teks dan _id "
                  "dibuang. Backup lengkap: Admin › Data Management › Backup & Pulihkan.")


def serialize_doc(doc: dict) -> dict:
    """Convert MongoDB document to JSON-serializable dict."""
    if not isinstance(doc, dict):
        return doc
    result = {}
    for k, v in doc.items():
        if k == "_id":
            continue
        elif isinstance(v, datetime):
            result[k] = v.isoformat()
        elif isinstance(v, dict):
            result[k] = serialize_doc(v)
        elif isinstance(v, list):
            result[k] = [serialize_doc(i) if isinstance(i, dict) else
                          (i.isoformat() if isinstance(i, datetime) else i)
                          for i in v]
        else:
            result[k] = v
    return result


# ── Models ───────────────────────────────────────────────────────────────────
class ExportRequest(BaseModel):
    collections: List[str]  # list of collection names OR ["all"]
    format: str = "json"    # "json" or "xlsx" or "zip_json"
    include_system: bool = False


class DeleteRequest(BaseModel):
    categories: List[str]   # e.g. ["finance", "outlet"] or ["ALL"]
    confirm_phrase: str     # must be "HAPUS SEMUA DATA" to confirm


class ImportRequest(BaseModel):
    collection: str
    mode: str = "merge"  # "merge" (upsert) or "replace" (drop+insert)


# ── GET /api/admin/data/collections ──────────────────────────────────────────
@router.get("/collections")
async def list_collections(
    db=Depends(get_db),
    current_user=Depends(require_role(["SUPER_ADMIN"]))
):
    """Return all collections with document counts grouped by category."""
    db_colls = await db.list_collection_names()
    result = {}

    for cat_id, cat_info in CATEGORIES.items():
        cat_colls = []
        for coll_name in cat_info["collections"]:
            count = await db[coll_name].count_documents({}) if coll_name in db_colls else 0
            cat_colls.append({"name": coll_name, "count": count,
                              "exists": coll_name in db_colls})
        result[cat_id] = {
            **cat_info,
            "collections": cat_colls,
            "total_docs": sum(c["count"] for c in cat_colls),
        }

    # All collections summary
    all_stats = []
    for coll_name in sorted(db_colls):
        if coll_name.startswith("system."):
            continue
        count = await db[coll_name].count_documents({})
        all_stats.append({"name": coll_name, "count": count})

    return ok_envelope({"categories": result, "all_collections": all_stats})


# ── POST /api/admin/data/export ───────────────────────────────────────────────
@router.post("/export")
async def export_data(
    request: ExportRequest,
    db=Depends(get_db),
    current_user=Depends(require_role(["SUPER_ADMIN"]))
):
    """Export selected collections. Returns JSON or XLSX file."""
    db_colls = await db.list_collection_names()

    # Resolve collection list
    if "all" in request.collections:
        colls_to_export = [c for c in ALL_COLLECTIONS if c in db_colls]
    else:
        colls_to_export = [c for c in request.collections if c in db_colls]

    if not colls_to_export:
        raise HTTPException(400, "No valid collections selected")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    if request.format == "xlsx":
        return await _export_xlsx(db, colls_to_export, timestamp)
    elif request.format == "zip_json":
        return await _export_zip_json(db, colls_to_export, timestamp)
    else:  # json
        return await _export_json(db, colls_to_export, timestamp)


async def _export_json(db, collections: List[str], timestamp: str) -> StreamingResponse:
    export_data = {
        "_meta": {
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "app": "FnB Group ERP",
            "company": "FnB Group",
            "version": "0.3.0",
            "purpose": EXPORT_PURPOSE,
            "collections": collections,
        }
    }
    for coll_name in collections:
        docs = await db[coll_name].find({}).limit(10000).to_list(10000)
        export_data[coll_name] = [serialize_doc(d) for d in docs]

    json_bytes = json.dumps(export_data, ensure_ascii=False, indent=2).encode("utf-8")
    filename = f"fnb-export-{timestamp}.json"

    return StreamingResponse(
        io.BytesIO(json_bytes),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                 "Content-Length": str(len(json_bytes))}
    )


async def _export_zip_json(db, collections: List[str], timestamp: str) -> StreamingResponse:
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        meta = {"exported_at": datetime.now(timezone.utc).isoformat(),
                "app": "FnB Group ERP", "company": "FnB Group",
                "purpose": EXPORT_PURPOSE, "collections": collections}
        zf.writestr("_meta.json", json.dumps(meta, ensure_ascii=False, indent=2))

        for coll_name in collections:
            docs = await db[coll_name].find({}).limit(10000).to_list(10000)
            data = [serialize_doc(d) for d in docs]
            zf.writestr(f"{coll_name}.json",
                        json.dumps(data, ensure_ascii=False, indent=2))

    zip_buffer.seek(0)
    filename = f"fnb-export-{timestamp}.zip"
    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )


async def _export_xlsx(db, collections: List[str], timestamp: str) -> StreamingResponse:
    output = io.BytesIO()
    workbook = xlsxwriter.Workbook(output, {"in_memory": True})

    header_fmt = workbook.add_format({"bold": True, "bg_color": "#1a1a2e",
                                       "font_color": "white", "border": 1})
    cell_fmt = workbook.add_format({"border": 1, "text_wrap": False})

    # Summary sheet
    summary_ws = workbook.add_worksheet("_Summary")
    summary_ws.write(0, 0, "FnB Group ERP — Data Export", header_fmt)
    summary_ws.write(1, 0, f"Exported: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    summary_ws.write(2, 0, "Company: FnB Group")
    summary_ws.write(4, 0, "Collection", header_fmt)
    summary_ws.write(4, 1, "Records", header_fmt)
    summary_ws.set_column(0, 0, 35)
    summary_ws.set_column(1, 1, 12)

    row = 5
    for coll_name in collections:
        docs = await db[coll_name].find({}).limit(10000).to_list(10000)
        if not docs:
            summary_ws.write(row, 0, coll_name, cell_fmt)
            summary_ws.write(row, 1, 0, cell_fmt)
            row += 1
            continue

        # Serialize docs
        serialized = [serialize_doc(d) for d in docs]

        # Create worksheet (max 31 chars for sheet name)
        ws_name = coll_name[:31]
        ws = workbook.add_worksheet(ws_name)

        # Get all keys from first doc
        keys = list(serialized[0].keys()) if serialized else []
        # Write headers
        for col_idx, key in enumerate(keys):
            ws.write(0, col_idx, key, header_fmt)
            ws.set_column(col_idx, col_idx, max(12, len(key) + 2))

        # Write data
        for r_idx, record in enumerate(serialized):
            for c_idx, key in enumerate(keys):
                val = record.get(key, "")
                if isinstance(val, (dict, list)):
                    val = json.dumps(val, ensure_ascii=False)[:500]
                elif val is None:
                    val = ""
                ws.write(r_idx + 1, c_idx, val, cell_fmt)

        summary_ws.write(row, 0, coll_name, cell_fmt)
        summary_ws.write(row, 1, len(docs), cell_fmt)
        row += 1

    workbook.close()
    output.seek(0)
    xlsx_bytes = output.read()
    filename = f"fnb-export-{timestamp}.xlsx"

    return StreamingResponse(
        io.BytesIO(xlsx_bytes),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"',
                 "Content-Length": str(len(xlsx_bytes))}
    )


# ── POST /api/admin/data/import ───────────────────────────────────────────────
@router.post("/import")
async def import_data(
    file: UploadFile = File(...),
    collection: str = Body(...),
    mode: str = Body("merge"),
    db=Depends(get_db),
    current_user=Depends(require_role(["SUPER_ADMIN"]))
):
    """Impor JSON ke SATU koleksi (muat/olah data; bukan pemulihan backup — pakai /restore).
    mode='merge': upsert by 'id' field
    mode='replace': kosongkan koleksi lalu insert semua
    """
    if not collections_registry.is_registered(collection):
        raise HTTPException(400, f"Koleksi '{collection}' tidak dikenal (tidak terdaftar di registri)")
    if not file.filename.endswith(".json"):
        raise HTTPException(400, "Only .json files are supported for import")

    content = await file.read()
    try:
        data = json.loads(content.decode("utf-8"))
    except json.JSONDecodeError as e:
        raise HTTPException(400, f"Invalid JSON: {e}")

    # Array dokumen, atau file Ekspor data JSON ({_meta, <koleksi>: [...]})
    if isinstance(data, list):
        records = data
    elif isinstance(data, dict) and collection in data:
        records = data[collection]
    elif isinstance(data, dict) and "_meta" in data:
        # File ekspor JSON — ambil koleksi yang diminta
        if collection in data:
            records = data[collection]
        else:
            available = [k for k in data.keys() if k != "_meta"]
            raise HTTPException(400, f"Collection '{collection}' not found in backup. Available: {available}")
    else:
        raise HTTPException(400, "Format file tidak valid. Harus array dokumen atau file Ekspor data JSON.")

    if not records:
        return ok_envelope({"imported": 0, "collection": collection})

    # Clean _id fields
    for r in records:
        if isinstance(r, dict):
            r.pop("_id", None)

    if mode == "replace":
        await db[collection].delete_many({})  # SEC-11: keep indexes (drop() removed unique indexes)
        await db[collection].insert_many(records)
        count = len(records)
    else:  # merge - upsert by id
        from pymongo import UpdateOne
        ops = []
        for r in records:
            if isinstance(r, dict):
                filter_key = {"id": r["id"]} if "id" in r else {"_id": str(uuid.uuid4())}
                ops.append(UpdateOne(filter_key, {"$set": r}, upsert=True))
        if ops:
            result = await db[collection].bulk_write(ops)
            count = result.upserted_count + result.modified_count
        else:
            count = 0

    logger.info(f"data_import collection={collection} mode={mode} count={count} by={current_user.get('email')}")
    return ok_envelope({"imported": count, "collection": collection, "mode": mode})


# ── Backup & Pulihkan (lossless, BSON / format mongodump) ─────────────────────────────────────────────────────
def _backup_error(e: Exception) -> AuroraException:
    if isinstance(e, backup_service.BackupFormatError):
        return ValidationError(str(e))
    if isinstance(e, backup_service.BackupBusyError):
        return ConflictError(str(e))
    return AuroraException(str(e), code="BACKUP_ERROR", status_code=500)


def _unlink(path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


# ── POST /api/admin/data/backup ───────────────────────────────────────────────
@router.post("/backup")
async def download_backup(
    db=Depends(get_db),
    current_user=Depends(require_role(["SUPER_ADMIN"]))
):
    """Backup LENGKAP: .tar.gz bertata letak mongodump (dump/<db>/<koleksi>.bson + .metadata.json, manifest.json).
    Tipe data & _id utuh; bisa dipulihkan lewat /restore atau `mongorestore --drop --dir dump/`."""
    try:
        tmp = backup_service.new_tmp_path(".tar.gz")
    except backup_service.BackupError as e:
        raise _backup_error(e)
    try:
        manifest = await backup_service.create_backup(db, tmp)
    except Exception:
        _unlink(tmp)
        raise
    filename = backup_service.download_filename(manifest["db_name"])
    logger.warning(f"data_backup collections={manifest['collection_count']} docs={manifest['total_documents']} "
                   f"by={current_user.get('email')}")
    await audit.log(user_id=current_user.get("id"), entity_type="database", entity_id=manifest["db_name"],
                    action="backup_download", after={"collections": manifest["collection_count"],
                                                     "documents": manifest["total_documents"], "file": filename})
    # File sementara dihapus setelah terkirim.
    return FileResponse(tmp, media_type="application/gzip", filename=filename,
                        background=BackgroundTask(_unlink, tmp))


# ── POST /api/admin/data/restore ──────────────────────────────────────────────
@router.post("/restore")
async def restore_from_backup(
    file: Optional[UploadFile] = File(None),
    confirm: Optional[str] = Form(None),
    db=Depends(get_db),
    current_user=Depends(require_role(["SUPER_ADMIN"]))
):
    """Pulihkan dari backup .tar.gz (mode replace per koleksi). Wajib `confirm` = "PULIHKAN".
    Sebelum mengganti data, koleksi yang akan diganti di-backup otomatis (3 terbaru disimpan di server)."""
    require_fields({"file": file, "confirm": confirm}, "file", "confirm")
    if confirm.strip() != backup_service.CONFIRM_PHRASE:
        raise ValidationError(f'Konfirmasi tidak valid. Ketik "{backup_service.CONFIRM_PHRASE}".', field="confirm")
    fname = file.filename or ""
    if not fname.lower().endswith((".tar.gz", ".tgz")):
        raise ValidationError("File harus backup .tar.gz dari menu Backup & Pulihkan (atau folder mongodump yang "
                              "di-tar.gz)", field="file")
    try:
        tmp = backup_service.new_tmp_path(".tar.gz")
    except backup_service.BackupError as e:
        raise _backup_error(e)
    try:
        await backup_service.save_upload(file, tmp)
        result = await backup_service.restore_backup(db, tmp, pre_backup_dir=backup_service.pre_restore_dir())
    except backup_service.BackupError as e:
        raise _backup_error(e)
    finally:
        _unlink(tmp)
    logger.warning(f"data_restore file={fname!r} collections={result['collection_count']} "
                   f"docs={result['total_documents']} skipped={len(result['skipped'])} errors={len(result['errors'])} "
                   f"pre_backup={result['pre_backup']} by={current_user.get('email')}")
    # Dicatat SETELAH pemulihan agar entri ini ada di audit_log hasil pemulihan.
    await audit.log(user_id=current_user.get("id"), entity_type="database", entity_id=result["source"].get("db_name"),
                    action="restore", reason=fname,
                    after={"collections": result["collection_count"], "documents": result["total_documents"],
                           "skipped": result["skipped"], "errors": list(result["errors"]),
                           "pre_backup": result["pre_backup"], "by": current_user.get("email")})
    return ok_envelope(result)


# ── GET /api/admin/data/backups ───────────────────────────────────────────────
@router.get("/backups")
async def list_pre_restore_backups(
    current_user=Depends(require_role(["SUPER_ADMIN"]))
):
    """Backup otomatis yang dibuat sebelum setiap pemulihan (3 terbaru)."""
    try:
        items = backup_service.list_pre_restore_backups()
    except backup_service.BackupError as e:
        raise _backup_error(e)
    return ok_envelope(items, meta={"total": len(items), "keep": backup_service.PRE_RESTORE_KEEP})


# ── GET /api/admin/data/backups/{name} ────────────────────────────────────────
@router.get("/backups/{name}")
async def download_pre_restore_backup(
    name: str,
    current_user=Depends(require_role(["SUPER_ADMIN"]))
):
    if not backup_service.is_pre_restore_name(name):
        raise ValidationError("Nama file backup tidak valid", field="name")
    try:
        path = backup_service.pre_restore_path(name)
    except backup_service.BackupError as e:
        raise _backup_error(e)
    if path is None:
        raise NotFoundError("File backup tidak ditemukan")
    return FileResponse(path, media_type="application/gzip", filename=name)

# ── POST /api/admin/data/delete ───────────────────────────────────────────────
@router.post("/delete")
async def delete_data(
    request: DeleteRequest,
    db=Depends(get_db),
    current_user=Depends(require_role(["SUPER_ADMIN"]))
):
    """Delete data by category. Requires confirm_phrase='HAPUS SEMUA DATA'."""
    CONFIRM = "HAPUS SEMUA DATA"
    if request.confirm_phrase != CONFIRM:
        raise HTTPException(400, f"Konfirmasi tidak valid. Ketik: {CONFIRM}")

    results = {}
    categories_to_delete = request.categories

    if "ALL" in categories_to_delete:
        # Delete everything except protected collections (registry: users, roles, number_series, system_settings)
        db_colls = await db.list_collection_names()
        for coll in db_colls:
            if coll in PROTECTED or coll.startswith("system."):
                continue
            res = await db[coll].delete_many({})
            results[coll] = res.deleted_count
    else:
        for cat_id in categories_to_delete:
            if cat_id not in CATEGORIES:
                continue
            for coll_name in CATEGORIES[cat_id]["collections"]:
                # Never delete protected collections
                if coll_name in PROTECTED:
                    continue
                res = await db[coll_name].delete_many({})
                results[coll_name] = res.deleted_count

    total_deleted = sum(results.values())
    logger.warning(f"data_delete categories={categories_to_delete} total={total_deleted} by={current_user.get('email')}")

    return ok_envelope({"deleted": results, "total_deleted": total_deleted})


# ── GET /api/admin/data/preview/{collection} ─────────────────────────────────
@router.get("/preview/{collection}")
async def preview_collection(
    collection: str,
    limit: int = Query(10, ge=1, le=500),
    db=Depends(get_db),
    current_user=Depends(require_role(["SUPER_ADMIN"]))
):
    """Preview first N records of a collection."""
    docs = await db[collection].find({}).limit(limit).to_list(limit)
    total = await db[collection].count_documents({})
    return ok_envelope({"records": [serialize_doc(d) for d in docs],
                     "total": total, "preview_count": len(docs)})
