"""Dashboard AI: grafik dari jawaban Asisten AI yang disematkan pengguna (`ai_pins`).

Dipindah dari `routers/ai_agent.py` (P3 / G8). Grafik ber-`source_query` diisi ulang dari datasetnya sebagai pengguna
itu (izin & field daftar-putih `agent.datasets`) — data tersemat selalu terbaru, tidak pernah melewati lingkup.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from core.db import get_db
from core.exceptions import NotFoundError, ValidationError

MAX_PINS = 30


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def list_pins(user: dict) -> list[dict]:
    return await get_db().ai_pins.find({"user_id": user["id"], "deleted_at": None}, {"_id": 0}).sort(
        "position", 1).to_list(100)


async def create_pin(user: dict, *, spec: dict, title: Optional[str] = None, session_id: Optional[str] = None) -> dict:
    from services.ai.agent import datasets, tools
    raw = dict(spec or {})
    if raw.get("source_query"):
        # isi data dari sumbernya (sekaligus cek izin & field) → grafik tersemat selalu data terbaru
        res = await datasets.run(user, raw["source_query"], max_rows=200)
        raw["data"] = res["rows"]
    out = tools.chart_spec(raw)
    if raw.get("source_query"):
        out["source_query"] = raw["source_query"]
    db = get_db()
    now = _now()
    count = await db.ai_pins.count_documents({"user_id": user["id"], "deleted_at": None})
    if count >= MAX_PINS:
        raise ValidationError(f"Maksimal {MAX_PINS} grafik di Dashboard AI — hapus yang tidak dipakai")
    doc = {"id": str(uuid.uuid4()), "user_id": user["id"], "title": str(title or out["title"] or "Grafik")[:120],
           "spec": out, "session_id": session_id, "position": count, "created_at": now,
           "refreshed_at": now, "deleted_at": None}
    await db.ai_pins.insert_one(doc)
    doc.pop("_id", None)
    return doc


async def refresh_pin(user: dict, pin_id: str) -> dict:
    """Jalankan ulang source_query (periode relatif → data terbaru) sebagai pengguna ini."""
    from services.ai.agent import datasets
    db = get_db()
    pin = await db.ai_pins.find_one({"id": pin_id, "user_id": user["id"], "deleted_at": None}, {"_id": 0})
    if not pin:
        raise NotFoundError("Grafik")
    q = (pin.get("spec") or {}).get("source_query")
    if not q:
        raise ValidationError("Grafik ini tidak punya sumber data — minta AI membuat ulang dengan source_query")
    res = await datasets.run(user, q, max_rows=200)
    keep = {pin["spec"]["x_key"], *[s["key"] for s in pin["spec"]["series"]]}
    data = [{k: v for k, v in r.items() if k in keep or k.endswith("_name")} for r in res["rows"]]
    now = _now()
    await db.ai_pins.update_one({"id": pin_id}, {"$set": {"spec.data": data, "refreshed_at": now}})
    return {**pin, "spec": {**pin["spec"], "data": data}, "refreshed_at": now}


async def delete_pin(user: dict, pin_id: str) -> None:
    r = await get_db().ai_pins.update_one({"id": pin_id, "user_id": user["id"], "deleted_at": None},
                                          {"$set": {"deleted_at": _now()}})
    if not r.matched_count:
        raise NotFoundError("Grafik")
