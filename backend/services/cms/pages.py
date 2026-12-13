"""Page Builder (`custom_pages`) — admin (semua status) & publik (hanya `published`).

Body dari router sudah divalidasi `models.cms_in.CmsPageIn` dan diteruskan sebagai dict field yang DIKIRIM klien
(`exclude_unset`) supaya default lama (`payload.get(k, default)`) tetap berlaku.
"""
import re
import uuid
from typing import Optional

from core.db import get_db
from core.exceptions import NotFoundError, ValidationError
from services.cms._common import NOW, PUBLISHED, parse_schedule_dt
from services.cms.public_fields import projection

# field yang boleh diubah lewat PUT (selaras dengan field CmsPageIn)
UPDATABLE = {"title", "slug", "description", "status", "blocks", "seo_title", "seo_description", "seo_og_image",
             "publish_at", "unpublish_at"}


async def list_pages(status: Optional[str], q: Optional[str], page: int, page_size: int) -> tuple[list[dict], int]:
    db = get_db()
    query = {"deleted_at": None}
    if status:
        query["status"] = status
    if q:
        query["$or"] = [{"title": {"$regex": re.escape(q), "$options": "i"}},
                        {"slug": {"$regex": re.escape(q), "$options": "i"}}]
    total = await db.custom_pages.count_documents(query)
    skip = (page - 1) * page_size
    items = await db.custom_pages.find(query, {"_id": 0}).sort("updated_at", -1).skip(skip).limit(
        page_size).to_list(length=page_size)
    return items, total


async def create_page(data: dict, *, created_by: str) -> dict:
    if not data.get("title") or not data.get("slug"):
        raise ValidationError("title and slug required")
    db = get_db()
    if await db.custom_pages.find_one({"slug": data["slug"], "deleted_at": None}):
        raise ValidationError(f"Slug '{data['slug']}' sudah digunakan")
    now = NOW()
    doc = {
        "id": str(uuid.uuid4()),
        "title": data["title"],
        "slug": data["slug"],
        "description": data.get("description", ""),
        "status": data.get("status", "draft"),
        "blocks": data.get("blocks", []),
        "seo_title": data.get("seo_title", ""),
        "seo_description": data.get("seo_description", ""),
        "seo_og_image": data.get("seo_og_image", ""),
        "publish_at": parse_schedule_dt(data.get("publish_at")),
        "unpublish_at": parse_schedule_dt(data.get("unpublish_at")),
        "created_by": created_by,
        "created_at": now,
        "updated_at": now,
        "deleted_at": None,
    }
    await db.custom_pages.insert_one(doc)
    return {k: v for k, v in doc.items() if k != "_id"}


async def get_page(page_id: str) -> Optional[dict]:
    return await get_db().custom_pages.find_one({"id": page_id, "deleted_at": None}, {"_id": 0})


async def update_page(page_id: str, data: dict) -> dict:
    db = get_db()
    doc = await db.custom_pages.find_one({"id": page_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Halaman tidak ditemukan")
    new_slug = data.get("slug", doc["slug"])
    if new_slug != doc["slug"] and await db.custom_pages.find_one(
            {"slug": new_slug, "id": {"$ne": page_id}, "deleted_at": None}):
        raise ValidationError(f"Slug '{new_slug}' sudah digunakan")
    update_data = {k: v for k, v in data.items() if k in UPDATABLE}
    for k in ("publish_at", "unpublish_at"):
        if k in update_data:
            update_data[k] = parse_schedule_dt(update_data[k])
    update_data["updated_at"] = NOW()
    await db.custom_pages.update_one({"id": page_id}, {"$set": update_data})
    return await db.custom_pages.find_one({"id": page_id}, {"_id": 0})


async def delete_page(page_id: str) -> None:
    db = get_db()
    if not await db.custom_pages.find_one({"id": page_id, "deleted_at": None}):
        raise NotFoundError("Halaman tidak ditemukan")
    await db.custom_pages.update_one({"id": page_id}, {"$set": {"deleted_at": NOW()}})


# ───────────────────────────── publik ─────────────────────────────

async def list_published_pages() -> list[dict]:
    """Halaman terbit untuk daftar publik (allowlist publik, tanpa `blocks`)."""
    return await get_db().custom_pages.find(
        {"deleted_at": None, "status": PUBLISHED},
        projection("custom_pages", exclude=("blocks",)),
    ).sort("updated_at", -1).to_list(length=100)


async def get_published_page(slug: str) -> Optional[dict]:
    """Halaman terbit menurut slug — allowlist publik (tanpa `created_by` = email admin)."""
    return await get_db().custom_pages.find_one({"slug": slug, "deleted_at": None, "status": PUBLISHED},
                                                projection("custom_pages"))
