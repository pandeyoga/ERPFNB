"""Lowongan kerja (`job_listings`) — pemilik data lowongan.

Lowongan dikelola dari Admin CMS (`routers/_admin_cms/uploads.py`) dan HR (`routers/hr.py`), tampil di halaman Karier
publik (`GET /api/public/jobs`), dan dirujuk lamaran (`job_applications.job_id`). Modul lain membaca lowongan lewat
fungsi di sini, bukan query sendiri — `job_application_service` dulu mencari di koleksi `jobs` yang tidak pernah ada
sehingga semua lamaran tersimpan tanpa judul lowongan (audit skema 11 Des 2026, B7).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from core.db import get_db


async def get_listing(listing_id: Optional[str]) -> Optional[dict]:
    """Satu lowongan menurut id (aktif maupun sudah ditutup), tanpa `_id`; None bila tidak ada."""
    if not listing_id:
        return None
    return await get_db().job_listings.find_one({"id": str(listing_id), "deleted_at": None}, {"_id": 0})


async def create_listing(data: dict, *, user: Optional[dict] = None) -> dict:
    """Simpan lowongan baru (field dari form CMS) + stempel waktu & pembuat."""
    now = datetime.now(timezone.utc)
    job = {
        "id": str(uuid.uuid4()),
        **data,
        "created_at": now,
        "updated_at": now,
        "created_by": (user or {}).get("id"),
    }
    await get_db().job_listings.insert_one(job)
    job.pop("_id", None)
    return job
