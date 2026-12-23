"""Perlindungan data pribadi untuk Asisten AI (kesiapan UU PDP No. 27/2022).

- **Samarkan PII** (kebijakan `mask_pii`): data yang dikirim ke model (hasil aksi baca & query data) disamarkan —
  telepon, email, NIK/KTP, NPWP, nomor rekening, alamat — berdasarkan nama field dan pola teks. Angka bisnis tetap.
- **Retensi** (kebijakan `retention_days`): percakapan, run, file hasil AI, log pesan WhatsApp & riwayat otomasi yang
  lebih lama dari N hari dihapus terjadwal oleh job harian `data_retention` — kebijakan per koleksi di registri
  `core/collections.py` (`days_from="ai_policy"`), mesinnya `services/archival_service.py`. Memori & dokumen
  pengetahuan tidak ikut (dikelola manual).
- **Hak subjek data**: pengguna bisa mengunduh & menghapus data AI miliknya (percakapan, memori pribadi, file).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional

from core.db import get_db

PII_KEYS = re.compile(r"(phone|telp|telepon|hp|mobile|whatsapp|wa_number|email|e_mail|nik|ktp|npwp|bank_account|account_number|"
                      r"rekening|no_rek|iban|address|alamat|birth|tanggal_lahir|ibu_kandung|passport|bpjs)", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
_PHONE = re.compile(r"(?<!\d)(?:\+?62|0)8\d{7,11}(?!\d)")
_NIK = re.compile(r"(?<!\d)\d{16}(?!\d)")
_NPWP = re.compile(r"\b\d{2}\.\d{3}\.\d{3}\.\d-\d{3}\.\d{3}\b")
_SAFE_KEYS = {"phone_verified", "email_verified", "has_email"}


def _mask_str(s: str) -> str:
    s = _EMAIL.sub(lambda m: m.group(0)[0] + "***@***", s)
    s = _NPWP.sub("**.***.***.*-***.***", s)
    s = _NIK.sub(lambda m: m.group(0)[:4] + "*" * 12, s)
    return _PHONE.sub(lambda m: m.group(0)[:4] + "****" + m.group(0)[-2:], s)


def mask_text(s: Any) -> Any:
    """Samarkan pola PII (email, telepon, NIK, NPWP) di dalam teks bebas; non-teks dikembalikan apa adanya."""
    return _mask_str(s) if isinstance(s, str) else s


def _mask_value(v: Any) -> Any:
    if v in (None, "", [], {}):
        return v
    if isinstance(v, (int, float)):
        return "***"
    if isinstance(v, str):
        return (v[:2] + "***") if len(v) > 4 else "***"
    return "***"


def mask(obj: Any, _depth: int = 0) -> Any:
    """Salinan obj dengan PII disamarkan (rekursif)."""
    if _depth > 12:
        return obj
    if isinstance(obj, dict):
        return {k: (_mask_value(v) if (isinstance(k, str) and PII_KEYS.search(k) and k not in _SAFE_KEYS
                                       and not isinstance(v, (dict, list, bool))) else mask(v, _depth + 1))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask(x, _depth + 1) for x in obj]
    if isinstance(obj, str):
        return _mask_str(obj)
    return obj


async def enabled() -> bool:
    from services.ai import client as ai_client
    return bool((await ai_client.get_policy()).get("mask_pii"))


# Kunci ringkasan apply_retention → koleksi (kebijakan `ai_policy` di core/collections.py).
RETENTION_LABELS = {"percakapan": "ai_sessions", "run": "ai_runs", "file": "ai_files", "pesan_wa": "wa_messages",
                    "riwayat_otomasi": "ai_automation_runs"}


async def apply_retention(days: int | None = None) -> dict:
    """Hapus data AI lebih lama dari `days` (default dari kebijakan). None/0 = simpan selamanya.
    Memakai mesin retensi bersama (`services/archival_service.py`) — sama dengan job harian `data_retention`."""
    from core.collections import RETENTION
    from services import archival_service
    from services.ai import client as ai_client
    days = days if days is not None else (await ai_client.get_policy()).get("retention_days")
    if not days:
        return {"aktif": False}
    names = [n for n, p in RETENTION.items() if p.days_from == "ai_policy"]
    res = await archival_service.run_archival(retention_overrides={n: int(days) for n in names}, collections=names)
    out: dict = {"aktif": True, "batas": archival_service.cutoff_for(int(days)).isoformat()[:10]}
    for key, coll in RETENTION_LABELS.items():
        out[key] = res["summary"].get(coll, {}).get("deleted", 0)
    if res["more"]:
        out["belum_selesai"] = True
    if res["errors"]:
        out["galat"] = res["errors"]
    return out


async def delete_file_objects(docs: list[dict]) -> None:
    """Hook retensi `ai_files` (`on_delete` di registri): hapus objek storage sebelum dokumennya dihapus."""
    from core.object_storage import delete_object
    for f in docs:
        if not f.get("storage_path"):
            continue
        try:
            await delete_object(f["storage_path"])
        except Exception:  # noqa: BLE001 — objek mungkin sudah hilang / storage tanpa delete
            pass


async def export_my_data(user: dict) -> dict:
    db = get_db()
    sessions = await db.ai_sessions.find({"user_id": user["id"], "deleted_at": None},
                                         {"_id": 0, "id": 1, "title": 1, "channel": 1, "created_at": 1, "display": 1}).to_list(2000)
    return {"dibuat": datetime.now(timezone.utc).isoformat(), "user_id": user["id"],
            "percakapan": sessions,
            "memori_pribadi": await db.ai_memories.find({"user_id": user["id"], "scope": "pribadi", "deleted_at": None}, {"_id": 0}).to_list(1000),
            "file": await db.ai_files.find({"user_id": user["id"], "deleted_at": None}, {"_id": 0, "storage_path": 0}).to_list(2000),
            "usulan_aksi": await db.ai_actions.find({"user_id": user["id"]}, {"_id": 0, "id": 1, "title": 1, "status": 1,
                                                                             "method": 1, "path": 1, "created_at": 1}).to_list(5000),
            "umpan_balik": await db.ai_feedback.find({"user_id": user["id"]}, {"_id": 0}).to_list(2000),
            "otomasi": await db.ai_automations.find({"owner_id": user["id"], "deleted_at": None}, {"_id": 0}).to_list(500),
            "preferensi": await db.ai_user_prefs.find_one({"user_id": user["id"]}, {"_id": 0}),
            "notifikasi_tertunda": [{**q, "deliver_at": str(q.get("deliver_at")), "created_at": str(q.get("created_at"))}
                                    for q in await db.ai_notify_queue.find({"user_id": user["id"]}, {"_id": 0}).to_list(500)],
            "whatsapp": await _wa_links(user["id"], {"_id": 0, "pin_hash": 0, "code_hash": 0}, limit=20)}


def _scrub(node: Any, clean) -> Any:
    """Salinan pesan tersimpan dengan `clean(teks)` diterapkan ke blok teks (blok lain — thinking, alat — tidak disentuh)."""
    if isinstance(node, list):
        return [_scrub(x, clean) for x in node]
    if isinstance(node, dict):
        return {k: clean(v) if k in ("text", "content") and isinstance(v, str) else _scrub(v, clean) if k == "content" else v
                for k, v in node.items()}
    return node


async def scrub_sessions(channel: str, clean) -> int:
    """Terapkan `clean(teks)` ke pesan PENGGUNA di percakapan `channel` yang tersimpan (mis. menyamarkan PIN lama).
    Mengembalikan jumlah percakapan yang berubah."""
    db = get_db()
    n = 0
    async for s in db.ai_sessions.find({"channel": channel}, {"_id": 1, "title": 1, "display": 1, "messages": 1}):
        new = {"title": clean(s["title"]) if isinstance(s.get("title"), str) else s.get("title"),
               **{k: [_scrub(m, clean) if isinstance(m, dict) and m.get("role") == "user" else m for m in s.get(k) or []]
                  for k in ("display", "messages")}}
        changed = {k: v for k, v in new.items() if v != (s.get(k) if k == "title" else s.get(k) or [])}
        if changed:
            await db.ai_sessions.update_one({"_id": s["_id"]}, {"$set": changed})
            n += 1
    return n


async def _wa_links(user_id: str, projection: dict, *, limit: Optional[int] = None) -> list[dict]:
    from services.wa_bot.service import links_of_user   # impor malas: bot WA memakai modul AI
    return await links_of_user(user_id, projection=projection, limit=limit)


async def _delete_wa_messages(link_ids: list[str]) -> int:
    """Hapus log pesan WA. Pesan masuk yang masih di dalam jendela kirim-ulang gateway disisakan sebagai id + waktu saja
    (tanpa isi, nomor, pengguna): id itu yang mencegah pesan lama yang dikirim ulang diproses sebagai perintah baru."""
    from services.wa_bot.service import REPLAY_WINDOW
    db = get_db()
    since = (datetime.now(timezone.utc) - REPLAY_WINDOW).isoformat()
    q = {"link_id": {"$in": link_ids}}
    kept = await db.wa_messages.update_many(
        {**q, "direction": "in", "created_at": {"$gte": since}},
        {"$set": {"text": "", "type": "dihapus", "jid": None, "link_id": None, "user_id": None}})
    return kept.modified_count + (await db.wa_messages.delete_many(q)).deleted_count


async def delete_my_data(user: dict) -> dict:
    """Hapus percakapan, memori pribadi, file, umpan balik & riwayat pesan WA milik pengguna. Jejak audit usulan aksi
    (ai_actions) disimpan karena bagian dari catatan transaksi perusahaan."""
    db = get_db()
    uid = user["id"]
    now = datetime.now(timezone.utc).isoformat()
    out = {"percakapan": (await db.ai_sessions.delete_many({"user_id": uid})).deleted_count,
           "run": (await db.ai_runs.delete_many({"user_id": uid})).deleted_count,
           "memori": (await db.ai_memories.update_many({"user_id": uid, "scope": "pribadi", "deleted_at": None},
                                                       {"$set": {"deleted_at": now}})).modified_count,
           "file": (await db.ai_files.update_many({"user_id": uid, "deleted_at": None}, {"$set": {"deleted_at": now}})).modified_count,
           "umpan_balik": (await db.ai_feedback.delete_many({"user_id": uid})).deleted_count,
           "notifikasi_tertunda": (await db.ai_notify_queue.delete_many({"user_id": uid})).deleted_count}
    links = [x["id"] for x in await _wa_links(uid, {"id": 1})]
    out["pesan_wa"] = await _delete_wa_messages(links) if links else 0
    from core.audit import log as audit_log
    await audit_log(user_id=uid, entity_type="ai_privacy", entity_id=uid, action="delete_my_data", after=out)
    return out
