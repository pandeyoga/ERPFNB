"""Pengiriman hasil Monitor & Otomasi Asisten AI ke pengguna: kanal, kanal cadangan, jam tenang (rencana §6.8, §6.9, §11).

Kanal: `app` (notifikasi aplikasi), `whatsapp` (bot Asisten AI, nomor tertaut), `telegram` (chat terdaftar di
Owner → Alert Settings / langganan digest), `email` (alamat akun, lewat layanan email yang ada).

- Semua kanal di `channels` dicoba. Bila ada yang GAGAL (belum ditautkan/dikonfigurasi, gateway menolak), kanal di
  `fallback` dicoba berurutan sampai satu berhasil. Bila tidak ada satu pun yang berhasil, notifikasi aplikasi dipakai
  sebagai jaring pengaman (hasil tidak pernah hilang diam-diam).
- Jam tenang (`quiet_hours.py`): hasil berprioritas normal yang jatuh di jam tenang pengguna DITUNDA — disimpan di
  `ai_notify_queue` dan dikirim job `ai_automations` (tiap menit) saat jam tenang berakhir. Prioritas `kritis` selalu
  langsung dikirim.
- Teks dikirim apa adanya (data dari ERP/agen); Telegram memakai HTML ter-escape (tidak pernah gagal parse Markdown).
"""
from __future__ import annotations

import html
import logging
import uuid
from typing import Awaitable, Callable, Optional

from core.clock import now_utc
from core.db import get_db

logger = logging.getLogger("aurora.ai.notify")

CHANNELS = ("app", "whatsapp", "telegram", "email")
CHANNEL_LABELS = {"app": "Aplikasi", "whatsapp": "WhatsApp", "telegram": "Telegram", "email": "Email"}
PRIORITIES = ("normal", "kritis")
FLUSH_LIMIT = 20
STALE_MIN = 10


def clean_channels(v, default: Optional[list[str]] = None) -> list[str]:
    out: list[str] = []
    for c in v or []:
        if c in CHANNELS and c not in out:
            out.append(c)
    return out or list(default or [])


# ───────────────────────────── kanal ─────────────────────────────

async def _send_app(user: dict, msg: dict) -> tuple[bool, str]:
    from services import notification_service
    await notification_service.push(user_id=user["id"], type="ai_automation", title=msg["title"],
                                    body=(msg["text"] or "")[:500], link=msg.get("link"),
                                    source_type=msg.get("source_type") or "ai_automation", source_id=msg.get("source_id"))
    return True, ""


async def _send_whatsapp(user: dict, msg: dict) -> tuple[bool, str]:
    from services.wa_bot import service as wa
    return await wa.send_to_user(user, title=msg["title"], text=msg["text"], run_id=msg.get("run_id"))


async def _send_telegram(user: dict, msg: dict) -> tuple[bool, str]:
    from services import owner_digest_service, telegram_service
    if not await telegram_service.is_configured():
        return False, "Telegram bot belum dikonfigurasi"
    chat = await owner_digest_service.telegram_chat_for(user["id"])
    if not chat:
        return False, "Chat Telegram belum terdaftar (Owner → Alert Settings)"
    body = f"🔔 <b>{html.escape(msg['title'])}</b>\n{html.escape((msg['text'] or '')[:3500])}"
    res = await telegram_service.send_message(chat, body, parse_mode="HTML")
    return bool(res.get("sent")), "" if res.get("sent") else f"Telegram: {res.get('status')}"


async def _send_email(user: dict, msg: dict) -> tuple[bool, str]:
    from services import email_service
    to = (user.get("email") or "").strip()
    if not to or "@" not in to:
        return False, "Akun tanpa alamat email"
    text = msg["text"] or ""
    page = ("<p style=\"font-family:sans-serif;font-size:14px\"><b>" + html.escape(msg["title"]) + "</b></p>"
            "<pre style=\"white-space:pre-wrap;font-family:sans-serif;font-size:14px\">" + html.escape(text) + "</pre>"
            "<p style=\"font-family:sans-serif;font-size:12px;color:#555\">Dikirim Monitor &amp; Otomasi Asisten AI. "
            "Rincian lengkap ada di aplikasi (Beranda → Asisten AI).</p>")
    res = await email_service.send_email([to], f"[Asisten AI] {msg['title']}"[:200], page, text=text)
    ok = res.get("status") == "sent"
    return ok, "" if ok else ("Layanan email belum dikonfigurasi" if res.get("status") == "mocked"
                              else f"Email: {res.get('status')}")


_SENDERS = {"app": _send_app, "whatsapp": _send_whatsapp, "telegram": _send_telegram, "email": _send_email}


async def _try(ch: str, user: dict, msg: dict) -> tuple[bool, str]:
    try:
        return await _SENDERS[ch](user, msg)
    except Exception as e:  # noqa: BLE001 — satu kanal gagal tidak boleh memutus kanal lain
        logger.warning("kirim %s gagal", ch, exc_info=True)
        return False, f"{type(e).__name__}"


async def send_now(user: dict, msg: dict, channels: list[str], fallback: list[str], *, already: Optional[list[str]] = None,
                   on_sent: Optional[Callable[[str], Awaitable[None]]] = None) -> dict:
    """Kirim sekarang → {terkirim, gagal: {kanal: alasan}, cadangan: [kanal cadangan yang dipakai]}.
    `already` = kanal yang sudah berhasil pada percobaan sebelumnya (tidak dikirim lagi); `on_sent(kanal)` dipanggil
    segera setelah tiap kanal berhasil."""
    sent: list[str] = list(already or [])
    failed: dict[str, str] = {}

    async def attempt(ch: str) -> bool:
        ok, why = await _try(ch, user, msg)
        if ok:
            sent.append(ch)
            if on_sent:
                await on_sent(ch)
        else:
            failed[ch] = why
        return ok

    primary = clean_channels(channels, ["app"])
    for ch in primary:
        if ch not in sent:
            await attempt(ch)
    used: list[str] = [ch for ch in sent if ch not in primary]
    if failed and not used:
        for ch in clean_channels(fallback):
            if ch in sent or ch in failed:
                continue
            if await attempt(ch):
                used.append(ch)
                break
    if not sent and await attempt("app"):                                    # jaring pengaman: hasil tidak hilang
        used.append("app")
    return {"terkirim": sent, "gagal": failed, "cadangan": used}


# ───────────────────────────── jam tenang: tunda & kirim kemudian ─────────────────────────────

async def deliver(user: dict, msg: dict, *, channels: list[str], fallback: Optional[list[str]] = None,
                  priority: str = "normal", automation_run_id: Optional[str] = None) -> dict:
    """Kirim sekarang, atau tunda ke akhir jam tenang (prioritas normal). Hasil seperti `send_now` + `ditunda_sampai`."""
    from services.ai import quiet_hours
    if priority != "kritis":
        until = await quiet_hours.defer_until(user["id"])
        if until:
            qid = str(uuid.uuid4())
            await get_db().ai_notify_queue.insert_one({
                "id": qid, "user_id": user["id"], "status": "queued", "deliver_at": until, "created_at": now_utc(),
                "channels": clean_channels(channels, ["app"]), "fallback": clean_channels(fallback), "msg": msg,
                "automation_run_id": automation_run_id, "attempts": 0, "result": None})
            return {"terkirim": [], "gagal": {}, "cadangan": [], "ditunda_sampai": until.isoformat(), "antrean_id": qid}
    return {**await send_now(user, msg, channels, fallback or []), "ditunda_sampai": None}


async def flush_due(limit: int = FLUSH_LIMIT) -> int:
    """Kirim notifikasi tertunda yang jam tenangnya sudah berakhir (dipanggil job `ai_automations` tiap menit).
    Klaim atomik queued → sending per item (aman di banyak worker); pemilik nonaktif → `batal`. Kanal yang sudah terkirim
    dicatat per item (`sent_channels`) sehingga percobaan ulang hanya mengirim kanal yang belum berhasil."""
    from datetime import timedelta

    from core.security import load_active_user
    db = get_db()
    # klaim macet (proses mati saat mengirim) → antre lagi, maks. 3 percobaan
    stale = now_utc() - timedelta(minutes=STALE_MIN)
    await db.ai_notify_queue.update_many({"status": "sending", "claimed_at": {"$lt": stale}, "attempts": {"$lt": 3}},
                                         {"$set": {"status": "queued"}})
    await db.ai_notify_queue.update_many({"status": "sending", "claimed_at": {"$lt": stale}, "attempts": {"$gte": 3}},
                                         {"$set": {"status": "failed", "finished_at": now_utc(),
                                                   "result": {"alasan": "gagal dikirim 3 kali"}}})
    due = await db.ai_notify_queue.find({"status": "queued", "deliver_at": {"$lte": now_utc()}},
                                        {"_id": 0, "id": 1}).sort("deliver_at", 1).to_list(limit)
    n = 0
    for row in due:
        item = await db.ai_notify_queue.find_one_and_update(
            {"id": row["id"], "status": "queued"}, {"$set": {"status": "sending", "claimed_at": now_utc()},
                                                    "$inc": {"attempts": 1}}, projection={"_id": 0})
        if not item:
            continue                                         # diambil worker lain
        user = await load_active_user(item["user_id"])
        if not user:
            await db.ai_notify_queue.update_one({"id": item["id"], "status": "sending"},
                                                {"$set": {"status": "batal", "result": {"alasan": "pengguna nonaktif"},
                                                          "finished_at": now_utc()}})
            continue

        async def mark(ch: str, qid: str = item["id"]) -> None:
            await db.ai_notify_queue.update_one({"id": qid}, {"$addToSet": {"sent_channels": ch}})
        res = await send_now(user, item["msg"], item["channels"], item["fallback"], already=item.get("sent_channels"),
                             on_sent=mark)
        await db.ai_notify_queue.update_one({"id": item["id"], "status": "sending"},
                                            {"$set": {"status": "sent" if res["terkirim"] else "failed", "result": res,
                                                      "finished_at": now_utc()}})
        if item.get("automation_run_id"):
            await db.ai_automation_runs.update_one({"id": item["automation_run_id"]},
                                                   {"$set": {"terkirim": res["terkirim"], "gagal_kanal": res["gagal"],
                                                             "cadangan": res["cadangan"],
                                                             "dikirim_at": now_utc().isoformat()}})
        n += 1
    return n


async def queue_summary() -> dict:
    """Untuk kartu kesehatan AI: jumlah notifikasi tertunda & yang gagal 24 jam terakhir."""
    from datetime import timedelta
    db = get_db()
    since = now_utc() - timedelta(hours=24)
    return {"tertunda": await db.ai_notify_queue.count_documents({"status": {"$in": ["queued", "sending"]}}),
            "gagal_24j": await db.ai_notify_queue.count_documents({"status": "failed", "finished_at": {"$gte": since}})}
