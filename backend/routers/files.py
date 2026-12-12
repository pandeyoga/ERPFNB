"""Serve public assets stored in object storage (CMS/menu/loyalty images & PDFs).

P0-1 (audit data 2026-12-12, S-01 / S-05 / R3-03 / R3-05): tidak ada lagi mount statis atas folder upload. Hanya prefix
publik (`aurora-erpfnb/public/...`) yang punya catatan `files` aktif yang disajikan — lewat `/api/files/...` dan alias
lama `/uploads/aurora-erpfnb/public/...`. Tipe & header dari `core.file_safety.safe_file_response` (tipe dari isi berkas,
nosniff, non-gambar sebagai unduhan). Berkas privat (`aurora-erpfnb/private/...`) hanya lewat `/api/uploads/{id}`.
"""
from pathlib import PurePosixPath

from fastapi import APIRouter

from core.db import get_db
from core.exceptions import NotFoundError
from core.file_safety import safe_file_response
from core.object_storage import PUBLIC_PREFIX, get_object

router = APIRouter(prefix="/api/files", tags=["files"])
legacy_router = APIRouter(tags=["files"])


async def _serve_public(path: str):
    parts = PurePosixPath(path).parts
    if not path.startswith(PUBLIC_PREFIX) or ".." in parts or "\\" in path or path.endswith("/"):
        raise NotFoundError("File")
    rec = await get_db().files.find_one({"storage_path": path, "is_deleted": False})
    if not rec:
        raise NotFoundError("File")
    data, _ct = await get_object(path)
    return safe_file_response(data, cache_control="public, max-age=86400")


@router.get("/{path:path}")
async def serve_public_file(path: str):
    return await _serve_public(path)


@legacy_router.get("/uploads/{path:path}", include_in_schema=False)
async def serve_legacy_public_upload(path: str):
    """Alias lama `/uploads/...` — HANYA aset publik; selain itu 404 (dulu `StaticFiles` atas seluruh folder upload)."""
    return await _serve_public(path)
