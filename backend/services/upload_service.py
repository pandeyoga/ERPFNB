"""File Upload Service — Phase 8B foundation.

Stores uploaded files via core.object_storage (local disk under UPLOAD_DIR, or S3) and creates an `attachments` Mongo doc per upload for retrieval + RBAC.

Design goals:
- Pragmatic local-disk storage (per PRD): no S3/GCS yet. Easy to swap later.
- Defensive: clear errors on size/type, idempotent file write, no path traversal.
- Auth-gated: any retrieval requires the file_id which is a UUID (unguessable),
  but additional scope checks happen via category/source linkage.
- Lightweight metadata: filename, content_type, size_bytes, sha256, category,
  source_type/id (optional linkage), uploaded_by, created_at.
"""
import hashlib
import logging
import mimetypes
import re
import uuid
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from pathlib import Path
from typing import Optional

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.exceptions import ForbiddenError, NotFoundError, ValidationError

logger = logging.getLogger("aurora.uploads")

# Configuration
from core.config import settings as _settings
from core.clock import now_iso as _now_iso

# File lokal lama (sebelum object storage) disimpan relatif terhadap folder upload. Dicari di
# UPLOAD_DIR dulu, lalu /app/uploads (lokasi di platform lama) — hanya dibaca, tidak dibuat.
LEGACY_UPLOAD_ROOTS = (Path(_settings.upload_dir), Path("/app/uploads"))
MAX_BYTES = _settings.max_upload_mb * 1024 * 1024  # B6: single size limit (MAX_UPLOAD_SIZE_MB)

# Magic bytes (first bytes) yang valid per tipe file — A17 fix: SEC-014
_MAGIC_SIGNATURES: dict[str, list[bytes]] = {
    "image/jpeg": [b"\xff\xd8\xff"],
    "image/jpg":  [b"\xff\xd8\xff"],
    "image/png":  [b"\x89PNG\r\n\x1a\n"],
    "image/webp": [b"RIFF"],
    "image/gif":  [b"GIF87a", b"GIF89a"],
    "application/pdf": [b"%PDF"],
    # CSV, XLSX, XLS, HEIC/HEIF tidak punya magic bytes yang mudah dicheck
    # — dikecualikan dari magic check, tapi sudah dilindungi MIME whitelist
}
ALLOWED_MIME = {
    # images
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/heic": ".heic",
    "image/heif": ".heif",
    # documents
    "application/pdf": ".pdf",
    # spreadsheets
    "text/csv": ".csv",
    "application/csv": ".csv",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.openxmlformats-officedefault.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    # plain text
    "text/plain": ".txt",
}

ALLOWED_CATEGORIES = {
    "receipt",        # struk / nota for petty cash, urgent purchase, etc.
    "deposit_slip",   # bukti setor bank for daily close
    "invoice",        # invoice vendor for GR / AP
    "bank_statement", # rekening koran for bank recon
    "po_attachment",  # PO docs / signed PO
    "gr_attachment",  # GR docs
    "opname_evidence",
    "general",        # catch-all
}


# Field internal penyimpanan — tidak pernah keluar lewat API (S-01: `storage_path` dibagikan ke semua pengguna login
# dan dulu bisa diunduh anonim lewat `/uploads/<storage_path>`).
_INTERNAL_FIELDS = ("storage_path", "absolute_path", "storage")


def public_view(doc: dict) -> dict:
    out = serialize(doc)
    for k in _INTERNAL_FIELDS:
        out.pop(k, None)
    return out


def _yyyy_mm() -> str:
    return _biz_period()


def _verify_magic_bytes(file_bytes: bytes, content_type: str) -> None:
    """Verifikasi magic bytes untuk mencegah file extension spoofing — A17 fix: SEC-014."""
    signatures = _MAGIC_SIGNATURES.get(content_type)
    if not signatures:
        # Tipe file tidak ada di magic dict → skip check (CSV, XLSX, dll.)
        return
    if not any(file_bytes.startswith(sig) for sig in signatures):
        raise ValidationError(
            f"Isi file tidak cocok dengan tipe yang diklaim ({content_type}). "
            "Pastikan file tidak dimodifikasi atau diubah ekstensinya.",
            field="file",
        )


def _normalize_category(category: Optional[str]) -> str:
    cat = (category or "general").strip().lower()
    if cat not in ALLOWED_CATEGORIES:
        return "general"
    return cat


def _safe_ext_from_mime(content_type: str, fallback_filename: str = "") -> str:
    ct = (content_type or "").lower().split(";")[0].strip()
    if ct in ALLOWED_MIME:
        return ALLOWED_MIME[ct]
    # try filename ext
    ext = Path(fallback_filename or "").suffix.lower()
    if ext and len(ext) <= 6 and ext.startswith("."):
        return ext
    # default
    guess = mimetypes.guess_extension(ct or "application/octet-stream") or ""
    return guess if guess else ""


async def save_upload(
    *,
    file_bytes: bytes,
    filename: str,
    content_type: str,
    user: dict,
    category: Optional[str] = None,
    source_type: Optional[str] = None,
    source_id: Optional[str] = None,
    description: Optional[str] = None,
) -> dict:
    """Persist file to disk + insert attachment doc.

    Returns the attachment document (with id, url, etc.).
    """
    if not file_bytes:
        raise ValidationError("File kosong / tidak terbaca", field="file")
    size = len(file_bytes)
    if size > MAX_BYTES:
        raise ValidationError(
            f"Ukuran file {size // 1024 // 1024}MB melebihi batas {MAX_BYTES // 1024 // 1024}MB",
            field="file",
        )
    ct = (content_type or "").lower().split(";")[0].strip()
    if not ct or ct == "application/octet-stream":
        import mimetypes
        ct = (mimetypes.guess_type(filename or "")[0] or "").lower()
    if ct not in ALLOWED_MIME:
        raise ValidationError(
            f"Tipe file '{ct}' tidak didukung. Gunakan JPG/PNG/WEBP/PDF/CSV/XLSX.",
            field="file",
        )
    # A17 fix: SEC-014 — Verifikasi magic bytes untuk tipe yang kita kenal
    _verify_magic_bytes(file_bytes, ct)
    cat = _normalize_category(category)
    sha = hashlib.sha256(file_bytes).hexdigest()
    file_id = str(uuid.uuid4())
    ext = _safe_ext_from_mime(ct, filename)
    if not ext:
        ext = ".bin"
    from core.object_storage import APP_NAME, put_object
    stored = await put_object(f"{APP_NAME}/private/{cat}/{_yyyy_mm()}/{file_id}{ext}", file_bytes,
                              ct or "application/octet-stream")
    rel_path = stored["path"]

    db = get_db()
    doc = {
        "id": file_id,
        "filename": filename or f"upload{ext}",
        "content_type": ct or "application/octet-stream",
        "size_bytes": size,
        "sha256": sha,
        "category": cat,
        "source_type": source_type,
        "source_id": source_id,
        "description": description,
        "storage_path": rel_path,            # object storage path
        "storage": "object",
        "url": f"/api/uploads/{file_id}",     # served via GET endpoint
        "uploaded_by": user.get("id"),
        "uploaded_by_name": user.get("full_name") or user.get("email"),
        "created_at": _now_iso(),
        "deleted_at": None,
    }
    await db.attachments.insert_one(doc)
    await audit_log(
        user_id=user.get("id"),
        entity_type="attachment",
        entity_id=file_id,
        action="upload",
        after={"category": cat, "size_bytes": size, "content_type": ct},
    )
    logger.info(
        "upload saved id=%s cat=%s size=%dKB by=%s",
        file_id, cat, size // 1024, user.get("email") or user.get("id"),
    )
    return public_view(doc)


_PERSONAL_SOURCES = frozenset({"ai_session", "ai_inbox", "whatsapp"})

# Struk belanja toko (M-242): terbuka bagi pembaca daftar dokumennya & penyetujunya (= izin route daftar/setujui di
# `routers/daily_sales.py`), hanya untuk toko dalam lingkup mereka.
_RECEIPT_READERS: dict[str, tuple[str, ...]] = {
    "urgent_purchase": ("outlet.daily_sales.read", "finance.payment.approve"),
    "petty_cash": ("outlet.petty_cash.read", "outlet.daily_sales.read", "finance.payment.approve"),
    # Slip setoran tutup harian: pemeriksa penjualan (Finance) & yang menjalankan tutup harian di toko itu. `_pending` =
    # sudah diunggah, harinya belum ditutup.
    "daily_close": ("finance.sales.validate", "outlet.daily_close.execute"),
    "daily_close_pending": ("finance.sales.validate", "outlet.daily_close.execute"),
    "stock_waste": ("outlet.waste.create", "outlet.waste.approve", "inventory.movement.read"),     # M-194: foto bahan terbuang
}


_UPLOAD_URL = re.compile(r"/api/uploads/([0-9a-fA-F-]{36})$")


async def receipt_exists(url: Optional[str]) -> bool:
    """Struk yang disebut dokumen benar-benar berkas yang pernah diunggah (`…/api/uploads/<id>`), bukan teks sembarang."""
    m = _UPLOAD_URL.search(url or "")
    return bool(m and await get_db().attachments.find_one({"id": m.group(1), "deleted_at": None}, {"_id": 1}))


async def own_photo(file_id: str, *, user: dict) -> dict:
    """Foto yang baru diunggah pengguna itu sendiri dan belum dipakai dokumen lain."""
    a = await get_db().attachments.find_one({"id": file_id, "uploaded_by": user["id"], "source_id": {"$in": [None, ""]},
                                             "deleted_at": None})
    if not a or not (a.get("content_type") or "").startswith("image/"):
        raise ValidationError("Fotonya tidak ditemukan. Ambil atau pilih ulang fotonya.", field="photo_id")
    return public_view(a)


async def link_receipt(url: Optional[str], *, source_type: str, source_id: str, user: dict) -> None:
    """Tautkan struk yang baru diunggah (`…/api/uploads/<id>`) ke dokumennya. Hanya unggahan pengguna itu sendiri yang belum
    dipakai dokumen lain; selain itu tidak ada yang berubah."""
    m = _UPLOAD_URL.search(url or "")
    if m:
        await get_db().attachments.update_one(
            {"id": m.group(1), "uploaded_by": user.get("id"), "source_id": {"$in": [None, ""]}, "deleted_at": None},
            {"$set": {"source_type": source_type, "source_id": source_id, "updated_at": _now_iso()}})


async def _assert_can_access_attachment(user: Optional[dict], attachment: dict) -> None:
    """Ownership/scope guard for reading or mutating an attachment.

    Allow if:
      - caller is the uploader (uploaded_by == user.id), OR
      - caller is super ('*' in perms), OR
      - attachment has source_type/source_id linkage AND caller holds any relevant
        read/manage permission for that source domain (best-effort — errs on the
        side of allowing if the caller has broad read perms on that domain).

    Otherwise raise 403. Enforced consistently across get/serve/link/delete so a
    UUID file_id is NOT the only access control.
    """
    if not user:
        # /uploads endpoints are already behind current_user; None only happens
        # via a bug — treat as forbidden.
        raise ForbiddenError("Auth diperlukan", code="UPLOAD_OWNERSHIP_REQUIRED")

    if attachment.get("uploaded_by") == user.get("id"):
        return

    from core.security import get_user_permissions
    perms = await get_user_permissions(user)
    if "*" in perms:
        return

    # Optional source-linked scope: if attachment is linked to a business entity,
    # allow any user who can read that domain (e.g. procurement PO attachment
    # visible to procurement.po.read holders). This matches the "attachments are
    # part of the record" mental model without exposing bare uploads across users.
    src = (attachment.get("source_type") or "").strip().lower()
    if src in _PERSONAL_SOURCES:
        # P0-1 / S-01: unggahan chat Asisten AI, bot WA & kotak masuk AI milik pribadi pengunggah — dulu heuristik
        # domain ("ai" → izin ai.* apa pun) membuka lampiran percakapan orang lain.
        raise ForbiddenError("Tidak boleh mengakses attachment yang bukan milik Anda", code="UPLOAD_OWNERSHIP_REQUIRED")
    if src in _RECEIPT_READERS:
        from core.security import outlet_in_scope
        from services.daily_close_service import slip_outlet_id
        from services.outlet_reads import receipt_outlet_id
        slip = src.startswith("daily_close")
        if any(p in perms for p in _RECEIPT_READERS[src]):
            outlet = await (slip_outlet_id(attachment) if slip else receipt_outlet_id(src, attachment))
            if outlet and outlet_in_scope({**user, "permissions": sorted(perms)}, outlet):
                return
        raise ForbiddenError("Slip setoran ini hanya bisa dilihat tim toko dan Finance" if slip else
                             "Struk ini hanya bisa dilihat tim toko dan penyetujunya", code="UPLOAD_OWNERSHIP_REQUIRED")
    if src:
        domain = src.split("_")[0]  # 'purchase_order' -> 'purchase' etc; also 'ar' 'ap' 'pr' 'po' 'gr'
        # Cheap wildcard: any read/create/write perm in that domain OR common aliases.
        aliases = {
            "purchase": ("procurement", "purchase"),
            "goods": ("procurement", "gr"),
            "ap": ("finance",),
            "ar": ("finance",),
            "je": ("finance",),
            "leave": ("hr",),
            "payroll": ("hr",),
            "employee": ("hr",),
            "asset": ("finance",),
            "inventory": ("inventory",),
            "adjustment": ("inventory",),
            "transfer": ("inventory",),
        }
        candidate_domains = {domain} | set(aliases.get(domain, ()))
        for p in perms:
            head = p.split(".")[0]
            if head in candidate_domains:
                return

    raise ForbiddenError(
        "Tidak boleh mengakses attachment yang bukan milik Anda",
        code="UPLOAD_OWNERSHIP_REQUIRED",
    )


async def _load_attachment(file_id: str, user: Optional[dict]) -> dict:
    """Dokumen lengkap (termasuk storage_path) untuk pemakaian internal; lampiran terhapus = tidak ada."""
    db = get_db()
    a = await db.attachments.find_one({"id": file_id, "deleted_at": None})
    if not a:
        raise NotFoundError("Attachment")
    if user is not None:
        await _assert_can_access_attachment(user, a)
    return a


async def get_attachment(file_id: str, *, user: Optional[dict] = None) -> dict:
    return public_view(await _load_attachment(file_id, user))


async def get_attachment_bytes(file_id: str, *, user: Optional[dict] = None) -> bytes:
    a = await _load_attachment(file_id, user)
    if a.get("storage") == "object":
        from core.object_storage import get_object
        data, _ = await get_object(a["storage_path"])
        return data
    # legacy local files
    candidates = [Path(a["absolute_path"])] if a.get("absolute_path") else []
    candidates += [root / a["storage_path"] for root in LEGACY_UPLOAD_ROOTS]
    p = next((c for c in candidates if c.exists()), None)
    if p is None:
        raise NotFoundError("File hilang dari storage")
    return p.read_bytes()


async def list_attachments(
    *, source_type: Optional[str] = None, source_id: Optional[str] = None,
    category: Optional[str] = None, page: int = 1, per_page: int = 50, user: Optional[dict] = None,
) -> tuple[list[dict], dict]:
    """Daftar lampiran yang BOLEH diakses `user` (S-01 / R3-05: dulu semua lampiran grup + storage_path).

    Tanpa super: hanya unggahan sendiri, kecuali bila disaring ke satu entitas sumber (source_type + source_id) —
    maka setiap baris tetap lewat `_assert_can_access_attachment`.
    """
    db = get_db()
    q: dict = {"deleted_at": None}
    for k, v in (("source_type", source_type), ("source_id", source_id), ("category", category)):
        if v is not None:
            if not isinstance(v, str):
                raise ValidationError(f"{k} harus teks", field=k)
            q[k] = v
    from core.security import get_user_permissions
    if user is None:
        raise ForbiddenError("Auth diperlukan", code="UPLOAD_OWNERSHIP_REQUIRED")
    if "*" not in await get_user_permissions(user) and not (source_type and source_id):
        q["uploaded_by"] = user.get("id")
    skip = max(0, (page - 1) * per_page)
    items = await db.attachments.find(q).sort("created_at", -1).skip(skip).limit(per_page).to_list(per_page)
    total = await db.attachments.count_documents(q)
    visible = []
    for d in items:
        try:
            await _assert_can_access_attachment(user, d)
        except ForbiddenError:
            continue
        visible.append(public_view(d))
    return visible, {"page": page, "per_page": per_page, "total": total if len(visible) == len(items) else len(visible)}


async def delete_attachment(file_id: str, *, user: dict) -> dict:
    db = get_db()
    a = await db.attachments.find_one({"id": file_id, "deleted_at": None})
    if not a:
        raise NotFoundError("Attachment")
    # Only uploader or super can delete
    from core.security import get_user_permissions
    perms = await get_user_permissions(user)
    if a.get("uploaded_by") != user.get("id") and "*" not in perms:
        raise ForbiddenError("Hanya uploader yang dapat menghapus file ini")
    await db.attachments.update_one({"id": file_id}, {"$set": {"deleted_at": _now_iso()}})
    # Soft delete: berkas fisik tetap (bukti transaksi/retensi) tetapi tidak tersaji lagi — tidak ada mount statis
    # (P0-1) dan semua jalur API memfilter `deleted_at` (R3-05).
    await audit_log(
        user_id=user.get("id"), entity_type="attachment", entity_id=file_id, action="delete",
    )
    return {"id": file_id, "deleted_at": _now_iso()}


async def link_attachment(
    file_id: str, *, source_type: str, source_id: str, user: dict,
) -> dict:
    """Update an attachment's source linkage (e.g. when later attached to a record).

    IDOR guard: only the uploader OR super may re-link. Prevents an attacker
    from re-parenting someone else's file into their own record.
    """
    db = get_db()
    a = await db.attachments.find_one({"id": file_id, "deleted_at": None})
    if not a:
        raise NotFoundError("Attachment")
    # Only uploader or super can re-link
    from core.security import get_user_permissions
    perms = await get_user_permissions(user)
    if a.get("uploaded_by") != user.get("id") and "*" not in perms:
        raise ForbiddenError(
            "Hanya uploader yang dapat mengubah linkage attachment ini",
            code="UPLOAD_OWNERSHIP_REQUIRED",
        )
    await db.attachments.update_one(
        {"id": file_id},
        {"$set": {
            "source_type": source_type,
            "source_id": source_id,
            "updated_at": _now_iso(),
        }},
    )
    return await get_attachment(file_id, user=user)
