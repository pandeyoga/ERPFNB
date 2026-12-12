"""Alarm berpemilik untuk kontrol data (audit data 2026-12-12: L-25 / R1-13 / KP-15 — "alarm harus dapat
ditindaklanjuti dan punya penerima").

Penerima = pengguna AKTIF yang memegang peran pemilik alarm:
- `audience="finance"` (rekonsiliasi `data_invariants`, penyapu klaim dokumen uang): peran Finance Lead. Keputusan
  KP-15 → peran keuangan terdekat yang ada: `FINANCE_MANAGER`. Bisa diganti lewat env `ALERT_FINANCE_ROLES`
  (kode peran dipisah koma);
- `audience="ops"` (dead-letter outbox): env `ALERT_OPS_ROLES`, bawaan `SUPER_ADMIN`.
Bila tidak ada satu pun pengguna aktif di peran itu, alarm jatuh ke pemegang izin super (`*`) agar tidak pernah tanpa
penerima. Notifikasi bertipe `warn` (ikut dikirim ke WhatsApp bila pengguna menautkan nomornya) + Telegram ops
(`TELEGRAM_OPS_CHAT_ID`, best-effort).
"""
from __future__ import annotations

import logging
import os
from typing import Optional

from core.db import get_db

logger = logging.getLogger("aurora.ops_alerts")

_DEFAULT_ROLES = {"finance": "FINANCE_MANAGER", "ops": "SUPER_ADMIN"}


def owner_role_codes(audience: str = "finance") -> list[str]:
    raw = os.environ.get(f"ALERT_{audience.upper()}_ROLES") or _DEFAULT_ROLES.get(audience, "FINANCE_MANAGER")
    return [c.strip() for c in raw.split(",") if c.strip()]


async def owner_user_ids(audience: str = "finance") -> list[str]:
    """Id pengguna aktif pemilik alarm (lihat docstring modul)."""
    from core.security import is_active_user
    db = get_db()

    async def users_in(role_filter: dict) -> list[str]:
        role_ids = [r["id"] async for r in db.roles.find({**role_filter, "deleted_at": None}, {"_id": 0, "id": 1})]
        if not role_ids:
            return []
        users = await db.users.find({"role_ids": {"$in": role_ids}, "deleted_at": None, "status": "active"},
                                    {"_id": 0, "id": 1, "status": 1, "deleted_at": 1, "is_active": 1,
                                     "active": 1}).to_list(200)
        return sorted({u["id"] for u in users if is_active_user(u)})

    ids = await users_in({"code": {"$in": owner_role_codes(audience)}})
    return ids or await users_in({"permissions": "*"})


async def alert(title: str, body: str, *, link: Optional[str] = None, source_type: Optional[str] = None,
                source_id: Optional[str] = None, audience: str = "finance") -> int:
    """Kirim alarm ke pemilik (notifikasi + Telegram ops). Mengembalikan jumlah penerima notifikasi. Tidak melempar."""
    sent = 0
    try:
        from services import notification_service
        for uid in await owner_user_ids(audience):
            await notification_service.push(user_id=uid, type="warn", title=title, body=body, link=link,
                                            source_type=source_type, source_id=source_id)
            sent += 1
    except Exception:  # noqa: BLE001 — alarm tidak boleh menggagalkan job yang memanggilnya
        logger.exception("alarm '%s' gagal dikirim ke pemilik", title)
    if not sent:
        logger.error("alarm tanpa penerima (peran %s kosong): %s — %s", owner_role_codes(audience), title, body)
    try:
        chat_id = os.environ.get("TELEGRAM_OPS_CHAT_ID")
        if chat_id:
            from services import telegram_service
            await telegram_service.send_message(chat_id, f"⚠️ *{title}*\n{body}")
    except Exception:  # noqa: BLE001
        logger.warning("alarm Telegram ops gagal: %s", title)
    return sent
