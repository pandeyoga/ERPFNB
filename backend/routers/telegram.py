"""Phase 11C — /api/telegram webhook router (public).

Processes incoming Telegram updates. Currently supports:
  - /start — reply with chat_id + instructions
  - /help  — short help text
  - /digest — if user is registered, dispatch digest now
"""
import hmac
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Body, Header
from pymongo.errors import DuplicateKeyError

from core.exceptions import ForbiddenError, ok_envelope
from core.db import get_db
from core.runtime_config import get_setting
from core.security import load_active_user
from services import telegram_service, owner_digest_service

logger = logging.getLogger("aurora.telegram.webhook")

router = APIRouter(prefix="/api/telegram", tags=["telegram"])

# S-18 / R3-12: `/digest` manual per langganan dibatasi (agregasi berat; dulu bisa dipicu tanpa batas).
DIGEST_COOLDOWN_MIN = 10


async def _first_delivery(update_id) -> bool:
    """S-18 / E-70: Telegram mengirim ulang update yang sama (retry) — proses tiap `update_id` sekali saja."""
    if not isinstance(update_id, int):
        return True
    try:
        await get_db().telegram_webhook_updates.insert_one(
            {"update_id": update_id, "created_at": datetime.now(timezone.utc).isoformat()})
        return True
    except DuplicateKeyError:
        return False


async def _claim_digest_slot(sub_id: str) -> bool:
    """Klaim atomik jatah `/digest` manual (1× per DIGEST_COOLDOWN_MIN menit per langganan)."""
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(minutes=DIGEST_COOLDOWN_MIN)).isoformat()
    res = await get_db().digest_subscriptions.update_one(
        {"id": sub_id, "$or": [{"last_manual_digest_at": None}, {"last_manual_digest_at": {"$lte": cutoff}}]},
        {"$set": {"last_manual_digest_at": now.isoformat()}})
    return bool(res.modified_count)


@router.post("/webhook")
async def webhook(payload: dict = Body(...),
                   x_telegram_bot_api_secret_token: str | None = Header(None)):
    """Telegram webhook endpoint.

    S-12 / R3-12 (audit data 2026-12-12): rahasia webhook WAJIB. Tanpa `TELEGRAM_WEBHOOK_SECRET` (Admin → Integrations
    atau env) semua update ditolak 403 — dulu opsional, sehingga siapa pun bisa memicu `/digest`. Rahasia didaftarkan
    ke Telegram oleh `telegram_service.set_webhook` (parameter `secret_token`).
    """
    expected = (await get_setting("TELEGRAM_WEBHOOK_SECRET") or "").strip()
    if not expected:
        logger.warning("telegram webhook rejected: TELEGRAM_WEBHOOK_SECRET belum diatur")
        raise ForbiddenError("Webhook Telegram belum dikonfigurasi (TELEGRAM_WEBHOOK_SECRET)")
    if not hmac.compare_digest(str(x_telegram_bot_api_secret_token or ""), expected):  # SEC-14
        logger.warning("telegram webhook rejected: bad secret token")
        raise ForbiddenError("Token webhook Telegram salah")
    if not await _first_delivery(payload.get("update_id")):
        return ok_envelope({"duplicate": True})
    parsed = telegram_service.parse_webhook_update(payload)
    if not parsed:
        return ok_envelope({"ignored": True})
    chat_id = parsed["chat_id"]
    cmd = parsed.get("command")

    if cmd == "/start":
        msg = (
            "👋 *Selamat datang di FnB Group!*\n\n"
            f"*Chat ID Anda:* `{chat_id}`\n\n"
            "Salin chat_id di atas dan paste ke menu *Owner > Digest Settings* di aplikasi FnB ERP.\n"
            "Setelah terdaftar, Anda akan menerima *daily digest* setiap pagi 06:00 WIB "
            "berisi cash position, revenue kemarin, AP jatuh tempo, anomalies, dan pending approvals.\n\n"
            "Ketik /help untuk bantuan."
        )
        await telegram_service.send_message(chat_id, msg)
    elif cmd == "/help":
        msg = (
            "*FnB Group Bot — Help*\n\n"
            "• /start — Tampilkan chat_id (untuk registrasi)\n"
            "• /digest — Kirim daily digest sekarang\n"
            "• /help — Bantuan\n\n"
            "Untuk berhenti menerima notifikasi, hapus subscription di aplikasi FnB ERP."
        )
        await telegram_service.send_message(chat_id, msg)
    elif cmd == "/digest":
        # Look up subscription by target chat_id
        db = get_db()
        sub = await db.digest_subscriptions.find_one({
            "channel": "telegram", "target": str(chat_id),
            "enabled": True, "deleted_at": None,
        })
        if not sub:
            await telegram_service.send_message(
                chat_id,
                "❌ Anda belum terdaftar. Buka aplikasi FnB ERP → Owner → Digest Settings, lalu masukkan chat_id ini.",
            )
        else:
            # S-12 / R3-02: hanya pengguna AKTIF yang masih memegang izin digest
            user = await load_active_user(sub.get("user_id"))
            perms = set((user or {}).get("permissions") or [])
            if user and ("*" in perms or "owner.digest.manage" in perms):
                if await _claim_digest_slot(sub["id"]):
                    await owner_digest_service.send_digest_to_user(user)
                else:
                    await telegram_service.send_message(
                        chat_id, f"⏳ Digest baru saja dikirim. Coba lagi dalam {DIGEST_COOLDOWN_MIN} menit.")
            else:
                await telegram_service.send_message(chat_id, "❌ Akun Anda tidak lagi punya akses digest. Hubungi admin.")
    else:
        # Friendly default
        await telegram_service.send_message(
            chat_id,
            "🤖 Ketik /start untuk mendapatkan chat_id Anda, atau /help untuk bantuan.",
        )
    return ok_envelope({"handled": True})
