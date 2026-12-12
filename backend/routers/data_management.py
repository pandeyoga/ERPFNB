"""Data Management Router — Backup & Pulihkan / Ekspor / Impor / Hapus.

Endpoints:
  GET  /api/admin/data/collections       → daftar koleksi + jumlah dokumen per kategori
  POST /api/admin/data/backup            → unduh backup LENGKAP .tar.gz (BSON, format mongodump — lossless)
  POST /api/admin/data/restore           → pulihkan dari backup .tar.gz (multipart file + confirm="PULIHKAN")
  GET  /api/admin/data/backups           → daftar backup otomatis sebelum pemulihan (3 terbaru)
  GET  /api/admin/data/backups/{name}    → unduh satu backup sebelum pemulihan
  POST /api/admin/data/export            → ekspor JSON/XLSX/ZIP untuk ANALISIS (bukan backup: tanggal/ID jadi teks);
                                           TANPA batas baris diam-diam, manifest total + sha256 per koleksi
  POST /api/admin/data/import            → impor JSON ke satu koleksi (olah/muat data); memverifikasi checksum manifest
  POST /api/admin/data/delete            → hapus data per kategori (koleksi legal_hold dilewati/ditolak)
  GET  /api/admin/data/preview/{collection} → contoh dokumen

Legal hold (S-03/L-49, audit 12 Des 2026): koleksi uang/pajak/audit (registri `core/collections.py::LEGAL_HOLD`) TIDAK bisa
dihapus/dikosongkan/ditimpa lewat hapus & impor (403). Setiap aksi DM (ekspor, impor, hapus, backup, pemulihan) menulis
`audit_log` (siapa, koleksi, jumlah, sha256 berkas).

Restore "full backup" JSON (`/import/backup`) dihapus (akar AK7 audit skema): JSON mengubah datetime/ObjectId/Decimal128
menjadi teks & membuang `_id`, sehingga query tanggal setelah "pulih" diam-diam kosong. Backup & pemulihan lossless:
services/backup_service.py.
"""
import hashlib
import io
import json
import logging
import os
import tempfile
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
from core.exceptions import (AuroraException, ConflictError, ForbiddenError, NotFoundError, ValidationError,
                             ok_envelope, require_fields)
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


# ── Legal hold, manifest & checksum ─────────────────────────────────────────────────────────────────────────
MANIFEST_VERSION = 1
HASH_NOTE = ("sha256 atas JSON kanonik tiap dokumen (kunci diurutkan, tanpa spasi, `_id` dibuang), satu dokumen per baris, "
             "urutan sesuai file")
XLSX_MAX_ROWS = 1_048_575  # batas baris Excel (1 baris header); lebih dari ini dilaporkan eksplisit, bukan dipotong diam-diam


def locked_reason(name: str) -> str:
    return collections_registry.legal_hold_reason(name)


def _canon(doc: dict) -> str:
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def records_checksum(records: List[dict]) -> str:
    h = hashlib.sha256()
    for r in records:
        h.update(_canon(r).encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def _lock_error(names: List[str]) -> ForbiddenError:
    parts = [f"{n} ({locked_reason(n)})" for n in names]
    return ForbiddenError("Koleksi dikunci (legal hold) — tidak boleh dihapus/ditimpa lewat Data Management: "
                          + "; ".join(parts) + ". Gunakan koreksi lewat modul terkait (jurnal pembalik, void) atau "
                          "Backup & Pulihkan.")


async def _audit_dm(user: dict, action: str, entity_id: str, after: dict, reason: Optional[str] = None) -> None:
    await audit.log(user_id=user.get("id"), entity_type="data_management", entity_id=entity_id, action=action,
                    after={**after, "by": user.get("email")}, reason=reason)


def _sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _tmp_file():
    fd, path = tempfile.mkstemp(prefix="dm-export-", suffix=".tmp")
    return os.fdopen(fd, "wb"), path


def _rm(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


class _HashWriter:
    """Tulis ke berkas sementara sambil menghitung sha256 & ukuran seluruh berkas (untuk audit)."""

    def __init__(self, fh):
        self.fh, self.h, self.size = fh, hashlib.sha256(), 0

    def write(self, b: bytes) -> int:
        self.h.update(b)
        self.size += len(b)
        return self.fh.write(b)

    def flush(self) -> None:
        self.fh.flush()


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
            reason = locked_reason(coll_name)
            cat_colls.append({"name": coll_name, "count": count, "exists": coll_name in db_colls,
                              "locked": bool(reason), "locked_reason": reason})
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
        all_stats.append({"name": coll_name, "count": count, "locked": bool(locked_reason(coll_name))})

    return ok_envelope({"categories": result, "all_collections": all_stats})


# ── POST /api/admin/data/export ───────────────────────────────────────────────
@router.post("/export")
async def export_data(
    request: ExportRequest,
    db=Depends(get_db),
    current_user=Depends(require_role(["SUPER_ADMIN"]))
):
    """Ekspor koleksi terpilih (JSON / XLSX / ZIP-JSON). TANPA batas baris diam-diam (dulu terpotong 10.000 — L-49):
    seluruh dokumen dialirkan ke berkas sementara; manifest memuat total baris + sha256 per koleksi; aksi tercatat di
    audit_log (siapa, koleksi, jumlah, sha256 berkas)."""
    db_colls = await db.list_collection_names()

    # Resolve collection list
    if "all" in request.collections:
        colls_to_export = [c for c in ALL_COLLECTIONS if c in db_colls]
    else:
        colls_to_export = [c for c in request.collections if c in db_colls]

    if not colls_to_export:
        raise HTTPException(400, "No valid collections selected")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    fh, path = _tmp_file()
    try:
        with fh:
            w = _HashWriter(fh)
            if request.format == "xlsx":
                manifest, filename, media = await _export_xlsx(db, colls_to_export, timestamp, path)
            elif request.format == "zip_json":
                manifest, filename, media = await _export_zip_json(db, colls_to_export, timestamp, w)
            else:  # json
                manifest, filename, media = await _export_json(db, colls_to_export, timestamp, w)
    except Exception:
        _rm(path)
        raise
    if request.format == "xlsx":  # xlsxwriter menulis berkasnya sendiri
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        file_sha, file_size = h.hexdigest(), os.path.getsize(path)
    else:
        file_sha, file_size = w.h.hexdigest(), w.size
    await _audit_dm(current_user, "data_export", filename, {
        "format": request.format, "collections": {k: v["rows"] for k, v in manifest["collections"].items()},
        "total_rows": manifest["total_rows"], "file": filename, "file_sha256": file_sha, "file_bytes": file_size,
        "legal_hold_included": [c for c in colls_to_export if locked_reason(c)]})
    logger.warning(f"data_export collections={len(colls_to_export)} rows={manifest['total_rows']} "
                   f"sha256={file_sha[:12]} by={current_user.get('email')}")
    return FileResponse(path, media_type=media, filename=filename, background=BackgroundTask(_rm, path),
                        headers={"X-Export-Total-Rows": str(manifest["total_rows"]), "X-Export-Sha256": file_sha})


async def _stream_collection(db, coll_name: str, emit) -> Dict[str, Any]:
    """Alirkan seluruh dokumen satu koleksi: `emit(json_text, first)` per dokumen. Kembalikan {rows, sha256}."""
    h = hashlib.sha256()
    n = 0
    async for d in db[coll_name].find({}):
        doc = serialize_doc(d)
        canon = _canon(doc)
        h.update(canon.encode("utf-8"))
        h.update(b"\n")
        emit(canon, n == 0)
        n += 1
    return {"rows": n, "sha256": h.hexdigest()}


def _manifest(per: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    return {"version": MANIFEST_VERSION, "exported_at": datetime.now(timezone.utc).isoformat(),
            "total_rows": sum(v["rows"] for v in per.values()), "hash": HASH_NOTE, "collections": per}


async def _export_json(db, collections: List[str], timestamp: str, w: _HashWriter):
    meta = {"exported_at": datetime.now(timezone.utc).isoformat(), "app": "FnB Group ERP", "company": "FnB Group",
            "version": "0.3.0", "purpose": EXPORT_PURPOSE, "collections": collections}
    w.write(b'{"_meta":' + json.dumps(meta, ensure_ascii=False).encode("utf-8"))
    per: Dict[str, Dict[str, Any]] = {}
    for coll_name in collections:
        w.write(b"," + json.dumps(coll_name).encode("utf-8") + b":[")
        per[coll_name] = await _stream_collection(
            db, coll_name, lambda t, first: w.write(("" if first else ",").encode() + t.encode("utf-8")))
        w.write(b"]")
    manifest = _manifest(per)
    w.write(b',"_manifest":' + json.dumps(manifest, ensure_ascii=False).encode("utf-8") + b"}")
    return manifest, f"fnb-export-{timestamp}.json", "application/json"


async def _export_zip_json(db, collections: List[str], timestamp: str, w: _HashWriter):
    per: Dict[str, Dict[str, Any]] = {}
    with zipfile.ZipFile(w, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        meta = {"exported_at": datetime.now(timezone.utc).isoformat(),
                "app": "FnB Group ERP", "company": "FnB Group",
                "purpose": EXPORT_PURPOSE, "collections": collections}
        zf.writestr("_meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
        for coll_name in collections:
            with zf.open(f"{coll_name}.json", "w", force_zip64=True) as out:
                out.write(b"[")
                per[coll_name] = await _stream_collection(
                    db, coll_name, lambda t, first: out.write(("" if first else ",").encode() + t.encode("utf-8")))
                out.write(b"]")
        manifest = _manifest(per)
        zf.writestr("_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest, f"fnb-export-{timestamp}.zip", "application/zip"


async def _export_xlsx(db, collections: List[str], timestamp: str, path: str):
    from core.export_safe import XLSXWRITER_OPTIONS
    workbook = xlsxwriter.Workbook(path, {"in_memory": True, **XLSXWRITER_OPTIONS})   # S-16: teks bukan formula

    header_fmt = workbook.add_format({"bold": True, "bg_color": "#1a1a2e",
                                       "font_color": "white", "border": 1})
    cell_fmt = workbook.add_format({"border": 1, "text_wrap": False})

    # Summary sheet
    summary_ws = workbook.add_worksheet("_Summary")
    summary_ws.write(0, 0, "FnB Group ERP — Data Export", header_fmt)
    summary_ws.write(1, 0, f"Exported: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    summary_ws.write(2, 0, "Company: FnB Group")
    for i, label in enumerate(("Collection", "Records", "SHA256", "Baris di sheet")):
        summary_ws.write(4, i, label, header_fmt)
    summary_ws.set_column(0, 0, 35)
    summary_ws.set_column(1, 1, 12)
    summary_ws.set_column(2, 2, 66)
    summary_ws.set_column(3, 3, 40)

    row = 5
    per: Dict[str, Dict[str, Any]] = {}
    for coll_name in collections:
        ws = workbook.add_worksheet(coll_name[:31])  # nama sheet maks. 31 karakter
        keys: List[str] = []
        state = {"r": 0}

        def emit(canon: str, first: bool, ws=ws, keys=keys, state=state):
            record = json.loads(canon)
            if first:
                keys.extend(record.keys())
                for col_idx, key in enumerate(keys):
                    ws.write(0, col_idx, key, header_fmt)
                    ws.set_column(col_idx, col_idx, max(12, len(key) + 2))
            if state["r"] >= XLSX_MAX_ROWS:
                return
            state["r"] += 1
            for c_idx, key in enumerate(keys):
                val = record.get(key, "")
                if isinstance(val, (dict, list)):
                    val = json.dumps(val, ensure_ascii=False)[:500]
                elif val is None:
                    val = ""
                ws.write(state["r"], c_idx, val, cell_fmt)

        per[coll_name] = await _stream_collection(db, coll_name, emit)
        summary_ws.write(row, 0, coll_name, cell_fmt)
        summary_ws.write(row, 1, per[coll_name]["rows"], cell_fmt)
        summary_ws.write(row, 2, per[coll_name]["sha256"], cell_fmt)
        shown = state["r"]
        summary_ws.write(row, 3, f"{shown}" if shown == per[coll_name]["rows"]
                         else f"{shown} (DIPOTONG: batas {XLSX_MAX_ROWS} baris Excel — pakai ekspor JSON/ZIP)", cell_fmt)
        per[coll_name]["rows_in_sheet"] = shown
        row += 1

    workbook.close()
    return _manifest(per), f"fnb-export-{timestamp}.xlsx", \
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# ── POST /api/admin/data/import ───────────────────────────────────────────────
def _keep_stored_types(existing: dict, incoming: dict) -> dict:
    """Ekspor mengubah datetime BSON menjadi teks ISO. Saat merge, bila nilai tersimpan adalah datetime dan teks masuk
    = isoformat-nya, pakai kembali nilai tersimpan (tipe utuh; round-trip ekspor→impor tidak mengubah apa pun)."""
    out = {}
    for k, v in incoming.items():
        cur = existing.get(k)
        if isinstance(cur, datetime) and isinstance(v, str) and v == cur.isoformat():
            out[k] = cur
        elif isinstance(cur, dict) and isinstance(v, dict):
            out[k] = _keep_stored_types(cur, v)
        else:
            out[k] = v
    return out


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
    Koleksi legal_hold ditolak (403). File Ekspor data JSON memuat `_manifest`: jumlah baris & sha256 koleksi diverifikasi
    SEBELUM data diubah (tidak cocok → 422, tidak ada perubahan)."""
    if not collections_registry.is_registered(collection):
        raise HTTPException(400, f"Koleksi '{collection}' tidak dikenal (tidak terdaftar di registri)")
    if locked_reason(collection):
        await _audit_dm(current_user, "data_import_denied", collection, {"collection": collection, "mode": mode,
                                                                          "legal_hold": locked_reason(collection)})
        raise _lock_error([collection])
    if mode not in ("merge", "replace"):
        raise ValidationError("mode harus 'merge' atau 'replace'", field="mode")
    if not (file.filename or "").endswith(".json"):
        raise HTTPException(400, "Only .json files are supported for import")

    content = await file.read()
    file_sha = hashlib.sha256(content).hexdigest()
    try:
        data = json.loads(content.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise HTTPException(400, f"Invalid JSON: {e}")

    # Array dokumen, atau file Ekspor data JSON ({_meta, <koleksi>: [...], _manifest})
    manifest = None
    if isinstance(data, list):
        records = data
    elif isinstance(data, dict) and collection in data:
        records = data[collection]
        manifest = data.get("_manifest")
    elif isinstance(data, dict) and "_meta" in data:
        available = [k for k in data.keys() if k not in ("_meta", "_manifest")]
        raise HTTPException(400, f"Collection '{collection}' not found in backup. Available: {available}")
    else:
        raise HTTPException(400, "Format file tidak valid. Harus array dokumen atau file Ekspor data JSON.")
    if not isinstance(records, list):
        raise HTTPException(400, "Format file tidak valid: isi koleksi harus berupa array dokumen.")

    # Clean _id fields
    for r in records:
        if isinstance(r, dict):
            r.pop("_id", None)

    checksum_verified = False
    if isinstance(manifest, dict):
        entry = (manifest.get("collections") or {}).get(collection)
        if not entry:
            raise ValidationError(f"Manifest tidak memuat koleksi '{collection}'", field="file")
        if int(entry.get("rows", -1)) != len(records) or entry.get("sha256") != records_checksum(records):
            raise ValidationError(
                f"Checksum/jumlah baris tidak cocok dengan manifest (manifest {entry.get('rows')} baris, berkas "
                f"{len(records)} baris) — berkas rusak atau diubah; tidak ada data yang diimpor.", field="file")
        checksum_verified = True

    before = await db[collection].count_documents({})
    if not records:
        await _audit_dm(current_user, "data_import", collection, {
            "collection": collection, "mode": mode, "imported": 0, "before_count": before,
            "file_sha256": file_sha, "checksum_verified": checksum_verified})
        return ok_envelope({"imported": 0, "collection": collection, "checksum_verified": checksum_verified})

    if mode == "replace":
        await db[collection].delete_many({})  # SEC-11: keep indexes (drop() removed unique indexes)
        await db[collection].insert_many(records)
        count = len(records)
    else:  # merge - upsert by id
        from pymongo import UpdateOne
        ids = [r["id"] for r in records if isinstance(r, dict) and "id" in r]
        stored = {d["id"]: d async for d in db[collection].find({"id": {"$in": ids}})} if ids else {}
        ops = []
        for r in records:
            if isinstance(r, dict):
                filter_key = {"id": r["id"]} if "id" in r else {"_id": str(uuid.uuid4())}
                body = _keep_stored_types(stored[r["id"]], r) if r.get("id") in stored else r
                if body:
                    ops.append(UpdateOne(filter_key, {"$set": body}, upsert=True))
        if ops:
            result = await db[collection].bulk_write(ops)
            count = result.upserted_count + result.modified_count
        else:
            count = 0

    after = await db[collection].count_documents({})
    logger.info(f"data_import collection={collection} mode={mode} count={count} by={current_user.get('email')}")
    await _audit_dm(current_user, "data_import", collection, {
        "collection": collection, "mode": mode, "imported": count, "rows_in_file": len(records),
        "before_count": before, "after_count": after, "file": file.filename, "file_sha256": file_sha,
        "checksum_verified": checksum_verified})
    return ok_envelope({"imported": count, "collection": collection, "mode": mode,
                        "checksum_verified": checksum_verified})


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
                                                     "documents": manifest["total_documents"], "file": filename,
                                                     "file_sha256": _sha256_file(tmp), "by": current_user.get("email")})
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
        upload_sha = _sha256_file(tmp)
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
                           "pre_backup": result["pre_backup"], "file_sha256": upload_sha,
                           "by": current_user.get("email")})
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
    """Hapus data per kategori. Wajib confirm_phrase='HAPUS SEMUA DATA'. Koleksi legal_hold (uang/pajak/audit) TIDAK
    dihapus: dilewati dan dilaporkan di `skipped_locked`; bila tidak ada yang bisa dihapus sama sekali → 403.
    Setiap penghapusan tercatat di audit_log (siapa, koleksi, jumlah)."""
    CONFIRM = "HAPUS SEMUA DATA"
    if request.confirm_phrase != CONFIRM:
        raise HTTPException(400, f"Konfirmasi tidak valid. Ketik: {CONFIRM}")

    categories_to_delete = request.categories
    targets: List[str] = []
    if "ALL" in categories_to_delete:
        # Semua koleksi kecuali protected (registri: users, roles, number_series, system_settings)
        for coll in await db.list_collection_names():
            if coll in PROTECTED or coll.startswith("system."):
                continue
            targets.append(coll)
    else:
        for cat_id in categories_to_delete:
            if cat_id not in CATEGORIES:
                continue
            targets.extend(c for c in CATEGORIES[cat_id]["collections"] if c not in PROTECTED)
    targets = list(dict.fromkeys(targets))
    locked = [c for c in targets if locked_reason(c)]
    deletable = [c for c in targets if not locked_reason(c)]
    if locked and not deletable:
        await _audit_dm(current_user, "data_delete_denied", ",".join(categories_to_delete),
                        {"categories": categories_to_delete, "locked": locked})
        raise _lock_error(locked)

    results = {}
    for coll in deletable:
        res = await db[coll].delete_many({})
        results[coll] = res.deleted_count

    total_deleted = sum(results.values())
    logger.warning(f"data_delete categories={categories_to_delete} total={total_deleted} locked={len(locked)} "
                   f"by={current_user.get('email')}")
    await _audit_dm(current_user, "data_delete", ",".join(categories_to_delete), {
        "categories": categories_to_delete, "deleted": results, "total_deleted": total_deleted,
        "skipped_locked": locked})

    return ok_envelope({"deleted": results, "total_deleted": total_deleted, "skipped_locked": locked})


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
