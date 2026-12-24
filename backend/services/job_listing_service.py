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


async def departments_of(listing_ids: list[str]) -> dict[str, str]:
    """{id: departemen} lowongan (termasuk yang sudah ditutup/dihapus) — untuk lamaran yang menunjuknya."""
    if not listing_ids:
        return {}
    return {j["id"]: j.get("department") async for j in get_db().job_listings.find(
        {"id": {"$in": listing_ids}}, {"_id": 0, "id": 1, "department": 1})}


async def ids_in_department(department: str) -> list[str]:
    return [j["id"] async for j in get_db().job_listings.find({"department": department}, {"_id": 0, "id": 1})]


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


# ── Admin CMS Karier & halaman Karier publik (P3 / G8: dulu query langsung di routers/_admin_cms/uploads.py dan
#    routers/public_content.py) ─────────────────────────────────────────────────────────────────────────────────
async def list_listings(*, department: Optional[str] = None, is_active: Optional[bool] = None,
                        search: Optional[str] = None, limit: int = 100, skip: int = 0) -> tuple[list[dict], int]:
    """Admin: semua lowongan (termasuk nonaktif), terbaru dulu → (halaman, total)."""
    import re
    db = get_db()
    query: dict = {}
    if department:
        query["department"] = department
    if is_active is not None:
        query["is_active"] = is_active
    if search:
        query["$or"] = [
            {"title": {"$regex": re.escape(search), "$options": "i"}},
            {"department": {"$regex": re.escape(search), "$options": "i"}},
            {"location": {"$regex": re.escape(search), "$options": "i"}},
        ]
    jobs = await db.job_listings.find(query, {"_id": 0}).sort("created_at", -1).skip(skip).limit(limit).to_list(
        length=limit)
    return jobs, await db.job_listings.count_documents(query)


async def update_listing(listing_id: str, data: dict) -> Optional[dict]:
    """Ubah field lowongan (+ updated_at) → dokumen baru; None bila tidak ada."""
    return await get_db().job_listings.find_one_and_update(
        {"id": listing_id}, {"$set": {**data, "updated_at": datetime.now(timezone.utc)}},
        return_document=True, projection={"_id": 0})


async def deactivate_listing(listing_id: str) -> Optional[dict]:
    """Tutup lowongan (is_active=False) → dokumen baru; None bila tidak ada."""
    return await get_db().job_listings.find_one_and_update(
        {"id": listing_id}, {"$set": {"is_active": False, "updated_at": datetime.now(timezone.utc)}},
        return_document=True, projection={"_id": 0})


_PUBLIC_HIDDEN = {"_id": 0, "created_by": 0, "updated_by": 0, "deleted_at": 0}


async def list_active_listings(*, department: Optional[str] = None, job_type: Optional[str] = None,
                               limit: int = 100) -> list[dict]:
    """Halaman Karier publik: hanya lowongan aktif, terbaru dulu ("All" = semua departemen). Field lowongan dinamis
    (form CMS/HR), jadi yang dibuang adalah field internal pembuat/pengubah (`_PUBLIC_HIDDEN`), bukan allowlist."""
    query: dict = {"is_active": True}
    if department and department != "All":
        query["department"] = department
    if job_type:
        query["job_type"] = job_type
    return await get_db().job_listings.find(query, _PUBLIC_HIDDEN).sort("created_at", -1).limit(limit).to_list(
        length=limit)
