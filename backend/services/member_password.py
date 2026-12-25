"""Sandi member lewat tautan WhatsApp (M-289): dikirim saat kasir mendaftarkan member, dan untuk "Lupa sandi".

Tautan membawa rahasia acak 32 byte. Yang tersimpan hanya hash-nya (`customers.password_link`), dan rahasianya baru dibuat
saat pesan dikirim, jadi outbox, log, jejak audit, dan layar kasir tidak pernah memuatnya. Sekali pakai; tautan baru
mematikan tautan lama. Hanya nomor yang tercatat pada akun itu yang menerimanya.
"""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
import uuid
from datetime import timedelta
from typing import Optional

from pymongo import ReturnDocument

from core import outbox
from core.audit import log as audit_log
from core.clock import now_utc
from core.config import cors_origins
from core.db import get_db
from core.exceptions import NotFoundError, ValidationError
from core.runtime_config import get_setting
from core.security import run_hash
from core.validators import validate_password_strength
from services import whatsapp_service
from models.customer import CustomerUpdate
from services.customer_service import (AUDIT_ENTITY, CustomerInDB, get_customer_by_id, get_customer_by_phone, hash_password,
                                       member_actor, phone_key, update_customer)

logger = logging.getLogger("aurora.loyalty")
KIND = "whatsapp.member_password"
WELCOME, FORGOT = "welcome", "forgot"
VALID_HOURS = {WELCOME: 24, FORGOT: 1}
MAX_PER_HOUR = 3                 # per member (= per nomor), lintas kasir & halaman Lupa sandi
MAX_TRIES = 4
LINK_INVALID = "Tautan ini sudah dipakai, sudah lewat masa berlakunya, atau tidak lengkap. Minta tautan baru lewat Lupa sandi."
FORGOT_ANSWER = ("Bila nomor ini terdaftar sebagai member, tautan untuk membuat sandi baru sudah kami kirim ke WhatsApp-nya. "
                 "Tautan berlaku 1 jam.")
NOT_ACTIVE = "WhatsApp belum aktif, jadi tautan sandi belum bisa dikirim."


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


async def site_url() -> Optional[str]:
    """Alamat situs untuk tautan: setting `PUBLIC_SITE_URL`, selain itu origin aplikasi dari env. Tidak pernah dari header
    permintaan (header Host palsu akan mengirim rahasia member ke situs orang lain)."""
    raw = str(await get_setting("PUBLIC_SITE_URL") or "").strip() or next(iter(cors_origins()), "")
    url = raw.rstrip("/")
    return url if re.fullmatch(r"https?://[^\s/?#@]+", url) else None


async def ready() -> bool:
    return await whatsapp_service.is_configured() and bool(await site_url())


async def _take_quota(customer_id: str) -> bool:
    """Jatah kirim per jam, atomik (dua permintaan bersamaan tidak melampauinya)."""
    col, now = get_db().customers, now_utc()
    fresh = await col.update_one(
        {"id": customer_id, "$or": [{"password_link_quota.since": None}, {"password_link_quota.since": {"$lte": now - timedelta(hours=1)}}]},
        {"$set": {"password_link_quota": {"since": now, "count": 1}}})
    if fresh.matched_count:
        return True
    res = await col.update_one({"id": customer_id, "password_link_quota.count": {"$lt": MAX_PER_HOUR}},
                               {"$inc": {"password_link_quota.count": 1}})
    return bool(res.matched_count)


def _result(status: str, message: str) -> dict:
    return {"status": status, "message": message}


async def send_link(customer_id: str, *, actor: str, purpose: Optional[str] = None) -> dict:
    """Kirim tautan ke nomor member. → {status: sent|queued|failed|limited|not_configured, message} untuk staf, tanpa
    tautannya. `purpose` kosong = 24 jam bila member belum pernah membuat sandi, selain itu 1 jam."""
    db = get_db()
    doc = await db.customers.find_one({"id": customer_id, "deleted_at": None}, {
        "_id": 0, "phone": 1, "is_active": 1, "is_auto_created": 1, "password_set_at": 1, "hashed_password": 1})
    if not doc:
        raise NotFoundError("Member tidak ditemukan")
    if not doc.get("is_active", True):
        raise ValidationError("Akun member ini dinonaktifkan. Hubungi admin loyalty.", field="customer_id")
    if not await ready():
        return _result("not_configured", NOT_ACTIVE)
    if not doc.get("phone"):
        return _result("failed", "Member ini belum punya nomor HP. Lengkapi nomornya di admin loyalty.")
    if not await _take_quota(customer_id):
        return _result("limited", f"Tautan sudah dikirim {MAX_PER_HOUR} kali dalam satu jam terakhir. Coba lagi nanti.")
    never_set = not doc.get("password_set_at") and (doc.get("is_auto_created") or not doc.get("hashed_password"))
    link = {"id": str(uuid.uuid4()), "purpose": purpose or (WELCOME if never_set else FORGOT), "status": "queued"}
    await db.customers.update_one({"id": customer_id}, {"$set": {"password_link": link}})
    key = await outbox.enqueue(KIND, {"customer_id": customer_id, "link_id": link["id"]},
                               key=f"member-password:{link['id']}", source_type="loyalty_customer", source_id=customer_id)
    await outbox.flush([key])
    await audit_log(user_id=actor, entity_type=AUDIT_ENTITY, entity_id=customer_id, action="send_password_link",
                    after={"purpose": link["purpose"]})
    now = (await db.customers.find_one({"id": customer_id}, {"_id": 0, "password_link": 1}) or {}).get("password_link") or {}
    if now.get("status") == "sent":
        return _result("sent", "Tautan untuk membuat sandi sudah dikirim ke WhatsApp pelanggan. Berlaku "
                               f"{VALID_HOURS[link['purpose']]} jam.")
    if now.get("status") == "failed":
        return _result("failed", f"Tautan sandi gagal dikirim. {now.get('error') or ''}".strip())
    return _result("queued", "Tautan sandi belum terkirim, dicoba lagi otomatis.")


async def update_by_staff(customer_id: str, data: CustomerUpdate, *, actor: str,
                          may_edit_identity: bool) -> tuple[Optional[CustomerInDB], Optional[dict]]:
    """Staf mengubah data member. Nomor yang dibetulkan menghapus sandi yang lahir dari nomor lama
    (`customer_service.number_replaced`), jadi tautan baru langsung dikirim ke nomor yang benar. → (member, hasil kirim)."""
    db = get_db()
    before = await get_customer_by_id(db, customer_id)
    after = await update_customer(db, customer_id, data, actor=actor, may_edit_identity=may_edit_identity)
    if not before or not after or phone_key(before.phone) == phone_key(after.phone) or after.hashed_password or not after.is_active:
        return after, None
    return after, await send_link(customer_id, actor=actor)


async def deliver(payload: dict, *, dispatch_key: str = "") -> None:
    """Handler outbox: buat rahasia, simpan hash-nya, kirim. Tiap percobaan memakai rahasia baru."""
    db, now = get_db(), now_utc()
    mine = {"id": payload["customer_id"], "password_link.id": payload["link_id"], "password_link.status": "queued"}
    secret = secrets.token_urlsafe(32)
    doc = await db.customers.find_one({**mine, "deleted_at": None, "is_active": True}, {"_id": 0, "phone": 1, "password_link": 1})
    if not doc:
        return                                           # sudah terkirim, digantikan tautan baru, atau akun dinonaktifkan
    hours = VALID_HOURS[doc["password_link"]["purpose"]]
    saved = await db.customers.find_one_and_update(mine, {
        "$set": {"password_link.hash": _hash(secret), "password_link.expires_at": now + timedelta(hours=hours)},
        "$inc": {"password_link.tries": 1}}, return_document=ReturnDocument.AFTER)
    if not saved:
        return
    head = "Akun member Anda sudah siap. Buat sandi" if doc["password_link"]["purpose"] == WELCOME else \
        "Kami menerima permintaan sandi baru untuk akun member Anda. Buat sandi baru"
    res = await whatsapp_service.send_message(to=doc.get("phone") or "", text=(
        f"{head} lewat tautan ini (berlaku {hours} jam, sekali pakai):\n"
        f"{await site_url()}/loyalty/password#{payload['customer_id']}.{secret}\n\n"
        "Jangan teruskan tautan ini ke siapa pun. Bila Anda tidak memintanya, abaikan pesan ini."))
    why = whatsapp_service.explain(res)
    again = res.get("status") == "error" and saved["password_link"]["tries"] < MAX_TRIES
    await db.customers.update_one(mine, {"$set": {
        "password_link.status": "sent" if res.get("sent") else "queued" if again else "failed", "password_link.error": why}})
    if again:
        raise RuntimeError(why)


async def forgot(phone: str) -> None:
    """"Lupa sandi" dari halaman masuk. Dijalankan SESUDAH jawaban dikirim, jadi lamanya jawaban tidak memberi tahu apakah
    nomor itu terdaftar. Tidak pernah melempar galat."""
    try:
        member = await get_customer_by_phone(get_db(), phone)
        if member and member.is_active:
            await send_link(member.id, actor=member_actor(member.id), purpose=FORGOT)
    except Exception as e:  # noqa: BLE001 — jawaban ke pengunjung sudah terkirim
        logger.warning("tautan lupa sandi gagal diproses: %s", type(e).__name__)


async def set_password(link: str, new_password: str) -> CustomerInDB:
    """Tukar tautan dengan sandi baru. Sekali pakai (atomik); semua sesi lama member berakhir (`token_version`)."""
    customer_id, _, secret = (link or "").strip().rpartition(".")
    invalid = ValidationError(LINK_INVALID, field="link", code="PASSWORD_LINK_INVALID")
    if not customer_id or len(secret) < 40:
        raise invalid
    db, now = get_db(), now_utc()
    flt = {"id": customer_id, "password_link.hash": _hash(secret), "password_link.expires_at": {"$gt": now},
           "deleted_at": None, "is_active": True}
    if not await db.customers.find_one(flt, {"_id": 1}):
        raise invalid
    validate_password_strength(new_password, field="new_password")       # tautan belum terpakai bila sandinya ditolak
    hashed = await run_hash(hash_password, new_password)
    doc = await db.customers.find_one_and_update(flt, {
        "$set": {"hashed_password": hashed, "password_set_at": now, "updated_at": now},
        "$unset": {"password_link": ""}, "$inc": {"token_version": 1}}, return_document=ReturnDocument.AFTER)
    if not doc:
        raise invalid
    await audit_log(user_id=member_actor(customer_id), entity_type=AUDIT_ENTITY, entity_id=customer_id,
                    action="set_password_by_link")
    return CustomerInDB(**doc)
