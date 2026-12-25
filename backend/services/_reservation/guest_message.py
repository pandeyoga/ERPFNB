"""Pesan WhatsApp ke tamu tentang reservasinya (M-258): diterima, dikonfirmasi, diubah, dibatalkan.

`reservations.guest_message` = pesan TERAKHIR dan nasib sebenarnya, supaya staf tidak mengira tamu sudah tahu:
queued (belum terkirim, dicoba lagi otomatis) · sent · failed (`error` = sebabnya) · not_configured (WhatsApp belum aktif).
Niat kirim ditulis ke outbox bersama perubahan reservasinya; isi pesan disusun saat dikirim, jadi outbox & log tidak
memuat nama maupun nomor tamu. Pesan yang sudah digantikan kejadian berikutnya tidak dikirim.
"""
from __future__ import annotations

import re
import uuid
from datetime import timedelta
from typing import Optional

from pymongo import ReturnDocument

from core import outbox
from core.clock import date_label, now_utc, today_str
from core.db import get_db
from core.exceptions import ConflictError, ValidationError
from core.tx import run_in_transaction
from services import whatsapp_service
from services._reservation._common import _now, _phone_variants
from services.cms.outlet_link import guest_contact
from services.customer_service import phone_key

KIND = "whatsapp.reservation_guest"
MAX_TRIES = 4                    # hanya untuk layanan yang tidak menjawab; penolakan layanan langsung `failed`
SITE_MAX_PER_HOUR = 3            # form situs tanpa login tidak boleh dipakai membanjiri nomor orang lain
_BY_STATUS = {"pending": "received", "waitlist": "received", "confirmed": "confirmed", "rescheduled": "rescheduled",
              "cancelled": "cancelled"}


async def new_message(event: str) -> dict:
    """Pesan baru untuk `event`; tersimpan bersama perubahan reservasinya."""
    on = await whatsapp_service.is_configured()
    return {"id": str(uuid.uuid4()), "event": event, "status": "queued" if on else "not_configured",
            "error": None, "at": _now()}


async def message_for_update(cur: dict, updates: dict) -> Optional[dict]:
    """Pesan untuk perubahan lewat Edit: tamu dikabari bila tanggal, jam, atau jumlahnya berubah; nomor yang diganti
    menerima keadaan reservasinya sekarang (R2). None = tidak ada yang perlu dikabarkan."""
    if cur.get("status") not in _BY_STATUS or cur["status"] == "cancelled":
        return None
    if any(k in updates and updates[k] != cur.get(k) for k in ("reservation_date", "reservation_time", "pax")):
        return await new_message("changed")
    if "customer_phone" in updates and phone_key(updates["customer_phone"]) != phone_key(cur.get("customer_phone")):
        return await new_message(_BY_STATUS[cur["status"]])
    return None


async def message_for_delete(cur: dict) -> Optional[dict]:
    """Pesan pembatalan untuk reservasi yang dihapus staf (R3); yang sudah lewat atau sudah dibatalkan tidak dikabari lagi."""
    if cur.get("status") not in _BY_STATUS or cur["status"] == "cancelled" or str(cur.get("reservation_date") or "") < today_str():
        return None
    return await new_message("cancelled")


async def site_message(phone: str) -> dict:
    """Pesan "reservasi diterima" untuk form situs, dibatasi per nomor."""
    since = (now_utc() - timedelta(hours=1)).isoformat()
    n = await get_db().reservations.count_documents(
        {"customer_phone": {"$in": _phone_variants(phone)}, "source": "website", "created_at": {"$gte": since}})
    msg = await new_message("received")
    if msg["status"] == "queued" and n >= SITE_MAX_PER_HOUR:
        msg.update(status="failed", error="Terlalu banyak reservasi dari nomor ini dalam satu jam.")
    return msg


async def enqueue_message(reservation_id: str, msg: dict) -> list[str]:
    """Panggil di dalam transaksi perubahan reservasinya; → kunci untuk `outbox.flush` sesudah commit."""
    if msg["status"] != "queued":
        return []
    return [await outbox.enqueue(KIND, {"reservation_id": reservation_id, "message_id": msg["id"]},
                                 key=f"reservation-wa:{msg['id']}", source_type="reservation", source_id=reservation_id)]


def _greeting(name: Optional[str]) -> str:
    """Nama depan saja dan hanya huruf: nama diisi bebas dari situs, tidak boleh menjadi iklan/tautan ke nomor orang."""
    first = (name or "").strip().split(" ")[0]
    return f"Halo {first}" if re.fullmatch(r"[^\W\d_]{1,30}", first) else "Halo"


def message_text(doc: dict, outlet: dict, event: str) -> str:
    at = f"{outlet.get('name') or 'toko kami'}"
    when = f"{date_label(doc.get('reservation_date'))} pukul {doc.get('reservation_time')} WIB untuk {doc.get('pax')} orang"
    body = {
        "received": f"permintaan reservasi Anda di {at} sudah kami terima: {when}. Reservasi berlaku setelah toko "
                    "mengonfirmasi; kabarnya kami kirim ke nomor ini.",
        "confirmed": f"reservasi Anda di {at} SUDAH DIKONFIRMASI: {when}. Sampai jumpa!",
        "changed": f"reservasi Anda di {at} diubah menjadi {when}.",
        "rescheduled": f"jadwal reservasi Anda di {at} dipindah menjadi {when}.",
        "cancelled": f"reservasi Anda di {at} untuk {when} DIBATALKAN.",
    }[event]
    phone = str(outlet.get("phone") or "").strip()
    return (f"{_greeting(doc.get('customer_name'))}, {body}\nKode reservasi: {doc['id'][-8:].upper()}"
            + (f"\nAda pertanyaan? Hubungi toko: {phone}" if phone else ""))


async def deliver(payload: dict, *, dispatch_key: str = "") -> None:
    """Handler outbox. Melempar galat hanya bila layanan tidak menjawab dan masih ada jatah coba ulang."""
    db = get_db()
    mine = {"id": payload["reservation_id"], "guest_message.id": payload["message_id"], "guest_message.status": "queued"}
    # reservasi yang dihapus hanya masih mengabarkan pembatalannya
    alive = {"$or": [{"deleted_at": None}, {"guest_message.event": "cancelled"}]}
    doc = await db.reservations.find_one_and_update({**mine, **alive}, {"$inc": {"guest_message.tries": 1}},
                                                    projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if not doc:
        return                                           # sudah terkirim, digantikan pesan berikutnya, atau dihapus
    msg = doc["guest_message"]
    text = message_text(doc, await guest_contact(doc.get("outlet_id")), msg["event"])
    res = await whatsapp_service.send_message(to=doc.get("customer_phone") or "", text=text)
    why = whatsapp_service.explain(res)
    again = res.get("status") == "error" and msg["tries"] < MAX_TRIES
    status = "sent" if res.get("sent") else "queued" if again else \
        "not_configured" if res.get("status") == "not_configured" else "failed"
    await db.reservations.update_one(mine, {"$set": {"guest_message.status": status, "guest_message.error": why,
                                                     "guest_message.at": _now()}})
    if again:
        raise RuntimeError(why)


async def resend(doc: dict) -> dict:
    """Kirim (ulang) pesan sesuai status reservasi sekarang. Dua klik bersamaan → satu pesan."""
    event = _BY_STATUS.get(doc.get("status"))
    if not event:
        raise ValidationError("Reservasi yang sudah selesai atau tidak dihadiri tidak dikirimi pesan lagi.", field="status")
    msg, old = await new_message(event), (doc.get("guest_message") or {}).get("id")
    if msg["status"] == "not_configured":
        return {"success": False, "guest_message": msg, "message": "WhatsApp belum aktif. Hubungi tamunya langsung."}

    async def _write() -> list[str]:
        res = await get_db().reservations.update_one(
            {"id": doc["id"], "status": doc["status"], "deleted_at": None, "guest_message.id": old},
            {"$set": {"guest_message": msg}})
        return await enqueue_message(doc["id"], msg) if res.matched_count else []
    keys = await run_in_transaction(_write)
    if not keys:
        raise ConflictError("Pesan ini baru saja dikirim atau reservasinya berubah. Muat ulang untuk melihat hasilnya.")
    await outbox.flush(keys)
    now = (await get_db().reservations.find_one({"id": doc["id"]}, {"_id": 0, "guest_message": 1}) or {}).get("guest_message") or msg
    if now["status"] == "sent":
        text = "Pesan sudah dikirim ke WhatsApp tamu."
    elif now["status"] == "queued":
        text = "Pesan belum terkirim, dicoba lagi otomatis. Bila mendesak, hubungi tamunya langsung."
    else:
        text = f"Pesan gagal dikirim. {now.get('error') or ''} Hubungi tamunya langsung.".replace("  ", " ")
    return {"success": now["status"] == "sent", "guest_message": now, "message": text}
