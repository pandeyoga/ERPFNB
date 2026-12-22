"""Media library: list / upload / bulk-upload / update / delete.

Berkas & varian WebP disimpan di object storage di sini; metadata lewat `services/cms/media.py` (P3 / G8).
"""
import asyncio
import io
import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile

from core.exceptions import ok_envelope, ValidationError
from core.security import require_perm
from models.cms_in import CmsMediaUpdateIn
from services.cms import media as cms_media

from routers._cms_advanced._common import (
    ALLOWED_TYPES, MAX_SIZE_BYTES,
    _serialize_doc,
)

router = APIRouter()


def _variant_bytes(img, size: int, quality: int) -> tuple[bytes, int, int]:
    out = img.copy()
    out.thumbnail((size, size))
    buf = io.BytesIO()
    out.save(buf, "WEBP", quality=quality)
    return buf.getvalue(), out.width, out.height


async def _store_variants(content: bytes, stem: str) -> dict:
    """Generate thumbnail + medium WebP variants and store them in object storage."""
    from core.object_storage import store_public
    try:
        from PIL import Image
        img = Image.open(io.BytesIO(content))
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        variants = {}
        for key, size, q in (("thumbnail", 300, 80), ("medium", 800, 85)):
            data, w, h = await asyncio.to_thread(_variant_bytes, img, size, q)
            url = await store_public(data, folder=f"media/{key}", ext=".webp", content_type="image/webp",
                                     name=f"{stem}_{key}")
            variants[key] = {"url": url, "width": w, "height": h}
        variants["original"] = {"width": img.width, "height": img.height}
        return variants
    except Exception:  # noqa: BLE001
        return {}


@router.get("/media")
async def list_media(
    search: Optional[str] = Query(None),
    tag: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """List media library items."""
    items, total = await cms_media.list_media(search, tag, page, page_size)
    return ok_envelope({"items": [_serialize_doc(i) for i in items], "total": total, "page": page, "page_size": page_size})


@router.post("/media")
async def upload_media(
    file: UploadFile = File(...),
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Upload image to media library with WebP variant generation. Tipe dari isi berkas (S-05 / R3-03)."""
    from core.file_safety import validate_public_file
    content = await file.read()
    file_size = len(content)
    mime, file_extension = validate_public_file(content, allowed=ALLOWED_TYPES, max_bytes=MAX_SIZE_BYTES)

    stem = str(uuid.uuid4())
    unique_filename = f"{stem}{file_extension}"
    from core.object_storage import store_public
    try:
        stored_url = await store_public(content, folder="media", ext=file_extension,
                                        content_type=mime, original_filename=file.filename, name=stem)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save file: {str(e)}")
    variants = await _store_variants(content, stem)
    doc = await cms_media.record_upload(filename=unique_filename, original_filename=file.filename, url=stored_url,
                                        variants=variants, file_size=file_size, content_type=mime,
                                        uploaded_by=user.get("email", "unknown"))

    return ok_envelope({
        "id": doc["id"],
        "url": doc["url"],
        "url_thumbnail": doc["url_thumbnail"],
        "url_medium": doc["url_medium"],
        "filename": unique_filename,
        "original_filename": file.filename,
        "file_size": file_size,
        "variants": variants,
    })


@router.post("/media/bulk")
async def upload_media_bulk(
    files: List[UploadFile] = File(...),
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Bulk upload multiple images to media library."""
    from core.file_safety import validate_public_file
    results = []
    for file in files:
        content = await file.read()
        try:
            mime, ext = validate_public_file(content, allowed=ALLOWED_TYPES, max_bytes=MAX_SIZE_BYTES)
        except ValidationError as e:
            results.append({"filename": file.filename, "error": e.message})
            continue
        stem = str(uuid.uuid4())
        fname = f"{stem}{ext}"
        from core.object_storage import store_public
        stored_url = await store_public(content, folder="media", ext=ext,
                                        content_type=mime, original_filename=file.filename, name=stem)
        variants = await _store_variants(content, stem)
        doc = await cms_media.record_upload(filename=fname, original_filename=file.filename, url=stored_url,
                                            variants=variants, file_size=len(content), content_type=mime,
                                            uploaded_by=user.get("email", "unknown"), with_dimensions=False)
        results.append({"id": doc["id"], "filename": fname, "original_filename": file.filename, "url": doc["url"]})
    return ok_envelope({"uploaded": len([r for r in results if "error" not in r]), "results": results})


@router.put("/media/{media_id}")
async def update_media_metadata(
    media_id: str,
    payload: CmsMediaUpdateIn,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Update media metadata (judul/alt/tag saja; G9: body model ketat)."""
    await cms_media.update_metadata(media_id, payload.model_dump(exclude_unset=True))
    return ok_envelope({"message": "Media updated"})


@router.delete("/media/{media_id}")
async def delete_media(
    media_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Soft delete media library item."""
    await cms_media.delete_media(media_id)
    return ok_envelope({"message": "Media deleted"})
