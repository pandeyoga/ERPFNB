"""Shared helpers for reservation_service subpackage."""
from __future__ import annotations

import asyncio
import logging

from pymongo.errors import DuplicateKeyError
import re
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from typing import AsyncIterator, Optional

from core.db import get_db
from core.clock import date_label, now_utc, today_str
from services._money.spec import mark
from core.clock import now_iso as _now

logger = logging.getLogger("aurora.reservation")


# ────────────────────────────────────────────────
# Kunci slot reservasi (L-57)
# ────────────────────────────────────────────────

LOCK_TTL_SECONDS = 30        # kunci yatim (proses mati) kedaluwarsa sendiri
LOCK_WAIT_SECONDS = 10.0     # lama menunggu kunci yang dipegang permintaan lain sebelum 409


@asynccontextmanager
async def reservation_day_lock(outlet_id: str, reservation_date: str) -> AsyncIterator[None]:
    """Satu permintaan per (toko, tanggal) yang boleh cek duplikat + kapasitas + menyimpan reservasi (L-57 / R4-38, audit
    data 2026-12-12). Kunci = dokumen `reservation_locks` ber-`_id` unik (lintas worker/instance, tanpa replica set);
    kapasitas memakai jendela duduk yang tumpang tindih sehingga satu penghitung `$inc` per jam tidak cukup. Kunci yatim
    > `LOCK_TTL_SECONDS` diambil alih; menunggu > `LOCK_WAIT_SECONDS` → 409 `RESERVATION_BUSY`."""
    from core.exceptions import ConflictError
    db = get_db()
    key = f"{outlet_id}|{reservation_date}"
    token = uuid.uuid4().hex
    loop = asyncio.get_running_loop()
    deadline = loop.time() + LOCK_WAIT_SECONDS
    while True:
        now = datetime.now(timezone.utc)
        try:
            await db.reservation_locks.insert_one({"_id": key, "token": token,
                                                   "expires_at": now + timedelta(seconds=LOCK_TTL_SECONDS)})
            break
        except DuplicateKeyError:
            await db.reservation_locks.delete_one({"_id": key, "expires_at": {"$lt": now}})  # kunci yatim
            if loop.time() >= deadline:
                raise ConflictError("Reservasi di toko & tanggal ini sedang diproses permintaan lain — coba lagi",
                                    code="RESERVATION_BUSY", field="reservation_time")
            await asyncio.sleep(0.02)
    try:
        yield
    finally:
        await db.reservation_locks.delete_one({"_id": key, "token": token})


# ────────────────────────────────────────────────
# Phone normalization
# ────────────────────────────────────────────────

def _normalize_phone(phone: str) -> str:
    return re.sub(r"[\s\-\(\)]", "", phone or "").strip()


def require_guest_phone(phone: str) -> str:
    """Nomor HP tamu yang sah, dirapikan (IJ-11). Satu aturan untuk form tamu, form staf, dan Asisten AI: hanya angka dan
    tanda baca nomor, 10–15 digit. Dulu "12ab" dari form staf dan "081234" dari form tamu tersimpan."""
    from core.exceptions import ValidationError
    from services.customer_service import require_phone
    try:
        if not re.fullmatch(r"[0-9+()\-.\s]+", phone or ""):
            raise ValidationError("bukan nomor")
        require_phone(phone)
    except ValidationError:
        raise ValidationError("Nomor HP tamu tidak valid. Tulis angkanya lengkap, mis. 0812 3456 7890.",
                              field="customer_phone", code="PHONE_INVALID")
    return _normalize_phone(phone)


def require_upcoming(reservation_date: str, field: str = "reservation_date") -> None:
    """Tanggal reservasi hari ini (WIB) atau sesudahnya — yang bertanggal lampau tidak pernah masuk daftar menunggu."""
    from core.exceptions import ValidationError
    if str(reservation_date or "")[:10] < today_str():
        raise ValidationError(f"Tanggal reservasi {date_label(reservation_date)} sudah lewat. Pilih hari ini atau sesudahnya.",
                              field=field)


def _phone_variants(phone: str) -> list[str]:
    variants = {phone}
    if phone.startswith("+62"):
        local = "0" + phone[3:]
        variants.add(local)
        variants.add(phone[1:])  # without +
    elif phone.startswith("62"):
        local = "0" + phone[2:]
        variants.add(local)
        variants.add("+" + phone)
    elif phone.startswith("08"):
        variants.add("62" + phone[1:])
        variants.add("+62" + phone[1:])
    return list(variants)


# ────────────────────────────────────────────────
# Member auto-create / link
# ────────────────────────────────────────────────

async def _get_or_create_member(
    customer_name: str,
    customer_phone: str,
    customer_email: Optional[str],
    source: str,
    *,
    actor: Optional[str] = None,
) -> tuple[str, bool]:
    """Return (member_id, created:bool). Creates CRM customer if not found."""
    from services.customer_service import audit_member_created, get_customer_by_phone, phone_e164, phone_key
    db = get_db()
    normalized = _normalize_phone(customer_phone)

    # Try to find existing customer by phone (canonical key, legacy formats as fallback)
    found = await get_customer_by_phone(db, customer_phone)
    if found:
        return found.id, False

    # Try by email if provided
    if customer_email:
        existing = await db.customers.find_one({"email": customer_email.lower().strip()})
        if existing:
            return existing["id"], False

    # Create new member (CRM customer). P2-1 (L-37): koleksi customers memakai BSON Date (customer_service, kueri CRM
    # `$gte datetime`/`$dateToString`) — teks ISO di sini membuat member reservasi hilang dari hitungan CRM.
    now = now_utc()
    member_id = str(uuid.uuid4())
    name_parts = customer_name.strip().split(" ", 1)
    first_name = name_parts[0]
    last_name = name_parts[1] if len(name_parts) > 1 else ""

    customer_doc = {
        "id": member_id,
        "email": customer_email.lower().strip() if customer_email else f"guest_{member_id[:8]}@reservation.fnbgroup.id",
        "full_name": customer_name.strip(),
        "first_name": first_name,
        "last_name": last_name,
        "phone": phone_e164(customer_phone) or normalized or customer_phone,
        "phone_key": phone_key(customer_phone),
        "date_of_birth": None,
        "gender": None,
        "hashed_password": None,
        # DB-13/POS-20: same loyalty schema as the cashier/register paths
        "total_points": 0,
        "lifetime_points": 0,
        "loyalty_tier": "bronze",
        "tier_expires_at": None,
        "is_active": True,
        "is_verified": False,
        "registration_source": f"reservation_{source}",
        "registration_outlet": None,
        "notes": f"Auto-created from reservation ({source})",
        "created_at": now,
        "updated_at": now,
        "deleted_at": None,
        **mark("customers"),   # P3/F6 (ADR-0012): koleksi sen — dokumen baru langsung bertanda (tanpa total belanja)
    }
    try:
        await db.customers.insert_one(customer_doc)
    except DuplicateKeyError:
        found = await get_customer_by_phone(db, customer_phone)
        if found:
            return found.id, False
        raise
    await audit_member_created(customer_doc, actor)
    logger.info("Auto-created member %s from reservation", member_id)
    return member_id, True


# ────────────────────────────────────────────────
# Notification stubs
# ────────────────────────────────────────────────

MANAGE_PERMS = ("reservations.manage", "outlet.manager")      # yang boleh mengonfirmasi (routers/reservations.py)


async def _store_recipients(outlet_id: str) -> list[str]:
    """M-259: pengelola reservasi yang lingkupnya mencakup toko ini. Tidak ada → pemegang izin '*', supaya reservasi
    dari situs tidak pernah masuk tanpa diketahui siapa pun."""
    from core.security import get_user_permissions, outlet_in_scope, users_with_any_perm
    managers, supers = set(), set()
    for u in await users_with_any_perm(MANAGE_PERMS, projection={"_id": 0, "id": 1, "outlet_ids": 1, "role_ids": 1}):
        perms = await get_user_permissions(u)
        if "*" in perms:
            supers.add(u["id"])
        elif outlet_in_scope(u, outlet_id):
            managers.add(u["id"])
    return sorted(managers or supers)


async def _enqueue_site_reservation(doc: dict, outlet_name: str, user_ids: list[str]) -> list[str]:
    """Catat notifikasi reservasi baru dari situs (outbox, satu per penerima). Panggil bersama simpan reservasinya."""
    from core import outbox
    day = date.fromisoformat(doc["reservation_date"]).strftime("%d/%m/%Y")       # format sudah diperiksa form publik
    keys = []
    for uid in user_ids:
        keys.append(await outbox.enqueue(
            "notification.push",
            {"user_id": uid, "type": "warn", "title": f"Reservasi baru dari situs: {outlet_name}",
             "body": f"{doc['customer_name']}, {doc['pax']} tamu, {day} pukul "
                     f"{doc['reservation_time']}. Menunggu konfirmasi Anda.",
             "link": f"/outlet/reservations?open={doc['id']}", "source_type": "reservation", "source_id": doc["id"]},
            key=f"reservation-new:{doc['id']}:{uid}", source_type="reservation", source_id=doc["id"]))
    return keys


async def _notify_created(reservation: dict) -> None:
    """Stub: log notification intent. Ready for WA/email API when keys are configured."""
    db = get_db()
    log_entry = {
        "type": "reservation_created",
        "channel": "whatsapp",
        "recipient": reservation.get("customer_phone"),
        "reservation_id": reservation.get("id"),
        "sent_at": None,
        "status": "pending",
        "message": (
            f"Halo {reservation.get('customer_name')}, reservasi Anda di "
            f"{reservation.get('outlet_id')} pada {reservation.get('reservation_date')} "
            f"pukul {reservation.get('reservation_time')} untuk {reservation.get('pax')} orang "
            f"telah diterima. Status: menunggu konfirmasi."
        ),
        "created_at": _now(),
    }
    await db.notification_queue.insert_one(log_entry)
    logger.info("Reservation notification queued for %s", reservation.get("id"))
