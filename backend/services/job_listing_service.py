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


async def list_all_listings(*, limit: int = 200) -> list[dict]:
    """Semua lowongan (termasuk yang nonaktif) terbaru dulu, tanpa `_id` — tampilan HR (`GET /api/hr/job-listings`).
    P3 / G8: dulu query langsung di `routers/hr.py`."""
    return await get_db().job_listings.find({}, {"_id": 0}).sort("created_at", -1).to_list(length=limit)


async def update_listing(listing_id: str, updates: dict) -> Optional[dict]:
    """Ubah field lowongan (daftar-putih dari model body pemanggil) + `updated_at`; kembalikan dokumen terbaru tanpa
    `_id`, None bila lowongan tidak ada. P3 / G8: dulu `update_one` + `find_one` langsung di `routers/hr.py`."""
    db = get_db()
    res = await db.job_listings.update_one({"id": listing_id},
                                           {"$set": {**updates, "updated_at": datetime.now(timezone.utc)}})
    if res.matched_count == 0:
        return None
    return await db.job_listings.find_one({"id": listing_id}, {"_id": 0})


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
