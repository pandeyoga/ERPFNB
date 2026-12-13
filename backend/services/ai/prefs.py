"""Preferensi pengguna Asisten AI (mode latihan) & umpan balik jawaban (👍/👎).

Pemilik koleksi `ai_user_prefs` & `ai_feedback` (paket `services/ai/`, registri `core/collections.py`). Dipindah dari
`routers/ai_agent.py` (P3 / G8 — router tidak mengakses DB langsung); bentuk respons sama.
"""
from __future__ import annotations

from datetime import datetime, timezone

from core.db import get_db
from core.exceptions import NotFoundError, ValidationError


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def practice_on(user_id: str) -> bool:
    """Mode latihan pribadi pengguna aktif? (satu-satunya pembaca `ai_user_prefs.practice`)."""
    p = await get_db().ai_user_prefs.find_one({"user_id": user_id}, {"_id": 0, "practice": 1})
    return bool((p or {}).get("practice"))


async def get_prefs(user: dict) -> dict:
    from services.ai import client as ai_client
    return {"practice": await practice_on(user["id"]),
            "practice_global": bool((await ai_client.get_policy()).get("practice_mode"))}


async def set_prefs(user: dict, *, practice: bool) -> dict:
    await get_db().ai_user_prefs.update_one({"user_id": user["id"]}, {"$set": {
        "user_id": user["id"], "practice": bool(practice), "updated_at": _now()}}, upsert=True)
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
