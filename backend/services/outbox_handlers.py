"""Handler efek samping outbox (core/outbox.py; audit data 2026-12-12 L-33 / P1-13).

Setiap handler: `async def h(payload: dict, *, dispatch_key: str) -> None`, WAJIB idempoten (at-least-once). Galat →
percobaan diulang dengan backoff; setelah batas → dead-letter. Payload berisi SALINAN data yang dibutuhkan (dibuat di
dalam transaksi bisnis), jadi handler tidak membaca koleksi domain lain.

Menambah efek samping baru: tulis handler di sini, daftarkan di HANDLERS, lalu `await outbox.enqueue("<kind>", {...},
key=...)` di dalam `run_in_transaction` alur bisnisnya dan `await outbox.flush([key])` setelah commit.
"""
from __future__ import annotations

from pymongo.errors import DuplicateKeyError


async def notification_push(payload: dict, *, dispatch_key: str) -> None:
    """Notifikasi in-app (+ WhatsApp untuk tipe urgent/warn). Id notifikasi tetap per entri outbox → kirim ulang tidak
    menggandakan."""
    from core.db import get_db
    from services import notification_service
    notif_id = f"ob-{dispatch_key}"
    if await get_db().notifications.find_one({"id": notif_id}, {"_id": 1}):
        return
    try:
        await notification_service.push(**payload, notif_id=notif_id)
    except DuplicateKeyError:
        return  # terkirim oleh percobaan lain


async def gr_anomaly_check(payload: dict, *, dispatch_key: str) -> None:
    """Phase 7D — cek anomali vendor real-time untuk GR terposting (event anomali di-upsert per baris → idempoten)."""
    from services import anomaly_service
    await anomaly_service.check_gr_live(payload["gr"], user_id=payload.get("user_id"))


async def gr_vendor_item_price(payload: dict, *, dispatch_key: str) -> None:
    """Katalog vendor item: harga AKTUAL dari GR (upsert per vendor+item+satuan)."""
    from services import vendor_item_service
    await vendor_item_service.upsert_from_gr(payload["gr"], user_id=payload.get("user_id") or "system")


async def reservation_guest_message(payload: dict, *, dispatch_key: str) -> None:
    """M-258 — pesan WhatsApp ke tamu tentang reservasinya; hasilnya ditulis di reservasi itu."""
    from services._reservation import guest_message
    await guest_message.deliver(payload, dispatch_key=dispatch_key)


async def member_password_link(payload: dict, *, dispatch_key: str) -> None:
    """M-289 — tautan sandi member; rahasianya dibuat di sini, tidak pernah ada di payload."""
    from services import member_password
    await member_password.deliver(payload, dispatch_key=dispatch_key)


HANDLERS = {
    "notification.push": notification_push,
    "anomaly.gr_live": gr_anomaly_check,
    "vendor_item.gr_price": gr_vendor_item_price,
    "whatsapp.member_password": member_password_link,
    "whatsapp.reservation_guest": reservation_guest_message,
}
