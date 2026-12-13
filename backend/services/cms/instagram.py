"""Postingan Instagram per brand (`brand_instagram_posts`) — admin (termasuk nonaktif) & publik (hanya `active`)."""
import uuid
from datetime import datetime, timezone
from typing import Optional

from core.db import get_db
from services.cms.content import find_brand_by_ref

_FEED_SORT = [("is_pinned", -1), ("posted_at", -1)]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _brand_ref_query(brand_ref: str) -> dict:
    """Brand menurut id ATAU kode."""
    return {"$or": [{"brand_id": brand_ref}, {"brand_code": brand_ref}]}


async def list_brand_posts(brand_ref: str) -> list[dict]:
    """Admin: semua postingan brand (aktif maupun tidak)."""
    return await get_db().brand_instagram_posts.find(_brand_ref_query(brand_ref), {"_id": 0}).sort(
        _FEED_SORT).to_list(1000)


async def add_post(brand_ref: str, data: dict) -> Optional[dict]:
    """Tambah postingan untuk brand (id/kode); None bila brand tidak ada. `data` = field IGPostCreate."""
    brand = await find_brand_by_ref(brand_ref)
    if not brand:
        return None
    now = datetime.now(timezone.utc)
    rest = {k: v for k, v in data.items() if k not in ("thumbnail_url", "posted_at")}
    post = {
        "id": str(uuid.uuid4()),
        "brand_id": brand["id"],
        "brand_code": brand["code"],
        "thumbnail_url": data.get("thumbnail_url") or data.get("image_url"),
        "posted_at": data.get("posted_at") or now.isoformat(),
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
        "active": True,
        **rest,
    }
    await get_db().brand_instagram_posts.insert_one(post)
    post.pop("_id", None)
    return post


async def update_post(post_id: str, data: dict) -> Optional[dict]:
    """Ubah postingan (field null diabaikan); None bila tidak ada."""
    update_data = {k: v for k, v in data.items() if v is not None}
    update_data["updated_at"] = _now_iso()
    return await get_db().brand_instagram_posts.find_one_and_update(
        {"id": post_id}, {"$set": update_data}, return_document=True, projection={"_id": 0})


async def deactivate_post(post_id: str) -> Optional[dict]:
    """Hapus = nonaktifkan; None bila tidak ada."""
    return await get_db().brand_instagram_posts.find_one_and_update(
        {"id": post_id}, {"$set": {"active": False, "updated_at": _now_iso()}},
        return_document=True, projection={"_id": 0})


async def toggle_pin(post_id: str) -> Optional[dict]:
    """Balik status sematan; None bila tidak ada."""
    db = get_db()
    post = await db.brand_instagram_posts.find_one({"id": post_id})
    if not post:
        return None
    return await db.brand_instagram_posts.find_one_and_update(
        {"id": post_id}, {"$set": {"is_pinned": not post.get("is_pinned", False), "updated_at": _now_iso()}},
        return_document=True, projection={"_id": 0})


# ───────────────────────────── publik ─────────────────────────────

async def list_public_brand_posts(brand_ref: str, limit: int) -> list[dict]:
    return await get_db().brand_instagram_posts.find({**_brand_ref_query(brand_ref), "active": True}, {"_id": 0}).sort(
        _FEED_SORT).limit(limit).to_list(length=limit)


async def list_public_posts(limit: int) -> list[dict]:
    """Feed beranda: postingan aktif terbaru semua brand."""
    return await get_db().brand_instagram_posts.find({"active": True}, {"_id": 0}).sort(
        _FEED_SORT).limit(limit).to_list(length=limit)
