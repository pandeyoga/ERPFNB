"""Preferensi pengguna Asisten AI (mode latihan, jam tenang notifikasi) & umpan balik jawaban (👍/👎).

Pemilik koleksi `ai_user_prefs` & `ai_feedback` (paket `services/ai/`, registri `core/collections.py`). Dipindah dari
`routers/ai_agent.py` (P3 / G8 — router tidak mengakses DB langsung); bentuk respons sama.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from core.db import get_db
from core.exceptions import NotFoundError, ValidationError


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def practice_on(user_id: str) -> bool:
    """Mode latihan pribadi pengguna aktif? (satu-satunya pembaca `ai_user_prefs.practice`)."""
    p = await get_db().ai_user_prefs.find_one({"user_id": user_id}, {"_id": 0, "practice": 1})
    return bool((p or {}).get("practice"))


async def quiet_hours_pref(user_id: str) -> Optional[dict]:
    """Jam tenang pribadi {mode: ikut|mati|atur, start, end} atau None (= ikut kebijakan umum) — dibaca quiet_hours.py."""
    p = await get_db().ai_user_prefs.find_one({"user_id": user_id}, {"_id": 0, "quiet_hours": 1})
    return (p or {}).get("quiet_hours")


async def get_prefs(user: dict) -> dict:
    from services.ai import client as ai_client
    from services.ai import quiet_hours
    policy = await ai_client.get_policy()
    return {"practice": await practice_on(user["id"]),
            "practice_global": bool(policy.get("practice_mode")),
            "quiet_hours": quiet_hours.normalize_user(await quiet_hours_pref(user["id"])),
            "quiet_hours_global": policy.get("quiet_hours"),
            "quiet_hours_effective": await quiet_hours.window_for(user["id"])}


async def set_prefs(user: dict, *, practice: Optional[bool] = None, quiet_hours: Optional[dict] = None) -> dict:
    """Ubah preferensi yang DIKIRIM saja (field lain tetap)."""
    from services.ai import quiet_hours as qh
    upd: dict = {"user_id": user["id"], "updated_at": _now()}
    if practice is not None:
        upd["practice"] = bool(practice)
    if quiet_hours is not None:
        upd["quiet_hours"] = qh.normalize_user(quiet_hours, base=await quiet_hours_pref(user["id"]))
    await get_db().ai_user_prefs.update_one({"user_id": user["id"]}, {"$set": upd}, upsert=True)
    return await get_prefs(user)


async def save_feedback(user: dict, *, run_id: str, rating: str, comment: str = "") -> dict:
    """Umpan balik atas jawaban (run) milik pengguna sendiri — satu per (pengguna, run), bisa diubah."""
    db = get_db()
    run = await db.ai_runs.find_one({"id": str(run_id or ""), "user_id": user["id"]}, {"_id": 0, "id": 1, "session_id": 1})
    if not run:
        raise NotFoundError("Jawaban")
    if rating not in ("up", "down"):
        raise ValidationError("rating harus up | down")
    doc = {"user_id": user["id"], "run_id": run["id"], "session_id": run["session_id"], "rating": rating,
           "comment": str(comment or "")[:1000], "updated_at": _now()}
    await db.ai_feedback.update_one({"user_id": user["id"], "run_id": run["id"]}, {"$set": doc}, upsert=True)
    return doc
