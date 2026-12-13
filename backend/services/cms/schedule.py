"""Terbit/tarik konten CMS terjadwal (`publish_at` / `unpublish_at`) — DUP-01.

G6 (audit data 2026-12-12, L-24 / R1-03): dulu job `services/_scheduler/jobs.py` menulis `status` lima koleksi CMS
sendiri (di luar pemilik). Sekarang job memanggil fungsi pemilik ini. Transisi tetap bersyarat (filter memuat status
asal): draft → published hanya bila masih draft, published → draft hanya bila masih published — aksi admin yang
mengubah status bersamaan tidak ditimpa.
"""
from datetime import datetime, timezone
from typing import Optional

from core.db import get_db
from services.cms._common import DRAFT, PUBLISHED

SCHEDULED_COLLECTIONS = ("public_brands", "public_news", "public_menu_items", "public_outlets", "custom_pages")


async def publish_due(now: Optional[datetime] = None) -> dict:
    """Terbitkan draft yang `publish_at`-nya lewat dan tarik (→ draft) konten yang `unpublish_at`-nya lewat.

    → {koleksi: {"published": n, "unpublished": n}}."""
    db = get_db()
    now = now or datetime.now(timezone.utc)
    out: dict = {}
    for col in SCHEDULED_COLLECTIONS:
        pub = await db[col].update_many(
            {"status": DRAFT, "publish_at": {"$ne": None, "$lte": now}, "deleted_at": None},
            {"$set": {"status": PUBLISHED, "updated_at": now}})
        unpub = await db[col].update_many(
            {"status": PUBLISHED, "unpublish_at": {"$ne": None, "$lte": now}, "deleted_at": None},
            {"$set": {"status": DRAFT, "updated_at": now}})
        out[col] = {"published": pub.modified_count, "unpublished": unpub.modified_count}
    return out
