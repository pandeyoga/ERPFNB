"""Override SEO per path halaman (`seo_settings`) + konteks grup untuk prompt AI SEO.

Bentuk dokumen & stempel waktu (teks ISO) sama dengan `routers/seo.py` lama.
"""
import uuid
from datetime import datetime, timezone
from typing import Optional

from core.db import get_db


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def get_by_path(path: str) -> Optional[dict]:
    """Override aktif untuk satu path (dokumen mentah; pemanggil men-serialisasi)."""
    return await get_db().seo_settings.find_one({"path": path, "deleted_at": None})


async def list_settings() -> list[dict]:
    return [d async for d in get_db().seo_settings.find({"deleted_at": None}, {"_id": 0}).sort("path", 1)]


async def upsert_by_path(payload: dict, *, user_id: str) -> dict:
    """Buat atau timpa override untuk `payload["path"]` → dokumen hasil (gabungan lama + baru bila menimpa)."""
    db = get_db()
    now = _now()
    existing = await get_by_path(payload["path"])
    if existing:
        payload = {**payload, "updated_at": now, "updated_by": user_id}
        await db.seo_settings.update_one({"_id": existing["_id"]}, {"$set": payload})
        return {**existing, **payload}
    doc = {
        "id": str(uuid.uuid4()),
        "created_at": now,
        "updated_at": now,
        "created_by": user_id,
        "updated_by": user_id,
        "deleted_at": None,
        **payload,
    }
    await db.seo_settings.insert_one(doc)
    return doc


async def update(seo_id: str, payload: dict, *, user_id: str) -> Optional[dict]:
    """Timpa override menurut id → dokumen hasil; None bila tidak ada."""
    db = get_db()
    existing = await db.seo_settings.find_one({"id": seo_id, "deleted_at": None})
    if not existing:
        return None
    payload = {**payload, "updated_at": _now(), "updated_by": user_id}
    await db.seo_settings.update_one({"id": seo_id}, {"$set": payload})
    return {**existing, **payload}


async def soft_delete(seo_id: str, *, user_id: str) -> bool:
    db = get_db()
    if not await db.seo_settings.find_one({"id": seo_id, "deleted_at": None}):
        return False
    await db.seo_settings.update_one({"id": seo_id}, {"$set": {"deleted_at": _now(), "updated_by": user_id}})
    return True


async def save_ai_analysis(path: str, analysis: dict) -> None:
    """Simpan hasil analisis keyword AI ke override path itu (tidak membuat override baru)."""
    await get_db().seo_settings.update_one(
        {"path": path, "deleted_at": None},
        {"$set": {"ai_analysis": analysis, "updated_at": _now()}},
        upsert=False,
    )


async def brand_names() -> list[str]:
    """Nama brand aktif dari master `brands` (konteks prompt AI SEO)."""
    return [b.get("name") async for b in get_db().brands.find({"deleted_at": None}, {"name": 1}) if b.get("name")]
