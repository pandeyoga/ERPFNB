"""Media Library CMS (`media_library`). Penyimpanan berkas & varian WebP tetap di router (unggah); modul ini mencatat
dan membaca metadata."""
import re
import uuid
from pathlib import Path
from typing import Optional

from core.db import get_db
from core.exceptions import NotFoundError
from services.cms._common import NOW

METADATA_FIELDS = ("title", "alt_text", "tags")


async def list_media(search: Optional[str], tag: Optional[str], page: int, page_size: int) -> tuple[list[dict], int]:
    db = get_db()
    query = {"deleted_at": None}
    if search:
        query["$or"] = [
            {"title": {"$regex": re.escape(search), "$options": "i"}},
            {"alt_text": {"$regex": re.escape(search), "$options": "i"}},
            {"original_filename": {"$regex": re.escape(search), "$options": "i"}},
        ]
    if tag:
        query["tags"] = {"$in": [tag]}
    skip = (page - 1) * page_size
    total = await db.media_library.count_documents(query)
    items = await db.media_library.find(query, {"_id": 0}).sort("created_at", -1).skip(skip).limit(
        page_size).to_list(length=page_size)
    return items, total


async def record_upload(*, filename: str, original_filename: str, url: str, variants: dict, file_size: int,
                        content_type: str, uploaded_by: str, with_dimensions: bool = True) -> dict:
    """Catat berkas yang sudah tersimpan di object storage. `with_dimensions=False` = bentuk dokumen unggah massal
    lama (tanpa width/height)."""
    stem = Path(original_filename).stem
    doc = {
        "id": str(uuid.uuid4()),
        "filename": filename,
        "original_filename": original_filename,
        "url": url,
        "url_thumbnail": variants.get("thumbnail", {}).get("url"),
        "url_medium": variants.get("medium", {}).get("url"),
    }
    if with_dimensions:
        doc["width"] = variants.get("original", {}).get("width")
        doc["height"] = variants.get("original", {}).get("height")
    doc.update({
        "variants": variants,
        "alt_text": stem,
        "title": stem,
        "file_size": file_size,
        "content_type": content_type,
        "tags": [],
        "uploaded_by": uploaded_by,
        "created_at": NOW(),
        "deleted_at": None,
    })
    await get_db().media_library.insert_one(doc)
    return doc


async def update_metadata(media_id: str, data: dict) -> None:
    """Ubah judul/alt/tag (field lain diabaikan)."""
    db = get_db()
    if not await db.media_library.find_one({"id": media_id, "deleted_at": None}):
        raise NotFoundError("Media tidak ditemukan")
    update_data = {k: v for k, v in data.items() if k in METADATA_FIELDS}
    if update_data:
        await db.media_library.update_one({"id": media_id}, {"$set": update_data})


async def delete_media(media_id: str) -> None:
    db = get_db()
    if not await db.media_library.find_one({"id": media_id, "deleted_at": None}):
        raise NotFoundError("Media tidak ditemukan")
    await db.media_library.update_one({"id": media_id}, {"$set": {"deleted_at": NOW()}})
