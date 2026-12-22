"""Pustaka laporan Asisten AI: file yang dibuat agen untuk pengguna (`ai_files`, dibuat `agent.executor.save_file`).

Dipindah dari `routers/ai_agent.py` (P3 / G8). Hanya pemilik yang bisa melihat/mengunduh/menghapus; berkas yang sudah
dihapus dari pustaka tidak bisa diunduh lagi (R3-05).
"""
from __future__ import annotations

from datetime import datetime, timezone

from core.db import get_db
from core.exceptions import NotFoundError


async def list_files(user: dict) -> list[dict]:
    return await get_db().ai_files.find({"user_id": user["id"], "deleted_at": None},
                                        {"_id": 0, "storage_path": 0}).sort("created_at", -1).to_list(500)


async def get_file_record(file_id: str) -> dict | None:
    """Metadata satu berkas AI (path storage, nama, tipe) — kanal yang mengirim berkas hasil jawaban agen."""
    return await get_db().ai_files.find_one({"id": file_id})


async def delete_file(user: dict, file_id: str) -> None:
    res = await get_db().ai_files.update_one({"id": file_id, "user_id": user["id"]},
                                             {"$set": {"deleted_at": datetime.now(timezone.utc).isoformat()}})
    if not res.matched_count:
        raise NotFoundError("File")


async def download_file(user: dict, file_id: str) -> tuple[bytes, str, str]:
    """(isi, content_type, nama file) — 404 bila bukan milik pengguna atau sudah dihapus dari pustaka."""
    f = await get_db().ai_files.find_one({"id": file_id, "user_id": user["id"], "deleted_at": None})
    if not f:
        raise NotFoundError("File")
    from core.object_storage import get_object
    data, _ = await get_object(f["storage_path"])
    return data, f.get("content_type") or "application/octet-stream", f["filename"]
