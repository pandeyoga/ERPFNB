"""Analitik tayangan konten CMS (`content_analytics_daily`: satu baris per content_type+content_id+tanggal)."""
import uuid
from datetime import timedelta
from typing import Optional

from core.db import get_db
from services.cms._common import NOW
from services.cms.content import item_title


async def track_view(content_type: str, content_id: str) -> None:
    """+1 tayangan hari ini (upsert). Nilai sudah lolos skema daftar-putih `PublicPageViewIn` (P0-14 / R3-11)."""
    today = NOW().date().isoformat()
    await get_db().content_analytics_daily.update_one(
        {"content_type": content_type, "content_id": content_id, "date": today},
        {"$inc": {"views": 1}, "$setOnInsert": {
            "id": str(uuid.uuid4()),
            "content_type": content_type,
            "content_id": content_id,
            "date": today,
        }},
        upsert=True,
    )


async def overview(days: int) -> dict:
    """Total tayangan, tren harian, dan per content_type untuk `days` hari terakhir."""
    db = get_db()
    since = (NOW() - timedelta(days=days)).date().isoformat()
    daily = await db.content_analytics_daily.aggregate([
        {"$match": {"date": {"$gte": since}}},
        {"$group": {"_id": "$date", "views": {"$sum": "$views"}}},
        {"$sort": {"_id": 1}},
    ]).to_list(length=400)
    daily_trend = [{"date": d["_id"], "views": d["views"]} for d in daily]
    total_views_all = sum(d["views"] for d in daily)
    since_7 = (NOW() - timedelta(days=7)).date().isoformat()
    total_views_7d = sum(d["views"] for d in daily if d["_id"] >= since_7)
    by_type = await db.content_analytics_daily.aggregate([
        {"$match": {"date": {"$gte": since}}},
        {"$group": {"_id": "$content_type", "views": {"$sum": "$views"}}},
        {"$sort": {"views": -1}},
    ]).to_list(length=20)
    return {
        "total_views": total_views_all,
        "views_7d": total_views_7d,
        "daily_trend": daily_trend,
        "by_type": {b["_id"]: b["views"] for b in by_type},
        "period_days": days,
    }


async def popular(days: int, content_type: Optional[str], limit: int) -> list[dict]:
    """Konten terpopuler menurut tayangan, diperkaya judul item."""
    since = (NOW() - timedelta(days=days)).date().isoformat()
    match = {"date": {"$gte": since}}
    if content_type:
        match["content_type"] = content_type
    results = await get_db().content_analytics_daily.aggregate([
        {"$match": match},
        {"$group": {"_id": {"content_type": "$content_type", "content_id": "$content_id"}, "views": {"$sum": "$views"}}},
        {"$sort": {"views": -1}},
        {"$limit": limit},
    ]).to_list(length=limit)
    enriched = []
    for r in results:
        ct = r["_id"]["content_type"]
        cid = r["_id"]["content_id"]
        title = await item_title(ct, cid) or cid
        enriched.append({"content_type": ct, "content_id": cid, "title": title, "views": r["views"]})
    return enriched
