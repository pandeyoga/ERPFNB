"""Pesan dari formulir kontak situs (M-309): tersimpan, diberitahukan ke toko yang dipilih tamu, dan terlihat sampai dibalas.

Status: new (belum dibalas) → replied → done; bisa dibuka lagi. Balasannya dikirim staf lewat WhatsApp/email mereka sendiri,
lalu ditandai di sini. Tanpa toko (atau toko situs yang belum tertaut ke toko operasional) = pesan umum tingkat Group.
Isi dan kontak tamu hanya untuk pemegang `PERM`; notifikasi tidak memuatnya. Disimpan 1 tahun (`core/collections.py`).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import timedelta
from typing import Optional

from core import outbox
from core.audit import log as audit_log
from core.claims import claim_transition, short_lock
from core.clock import now_utc
from core.db import get_db, serialize
from core.enums import SiteMessageStatus
from core.exceptions import ConflictError, ValidationError
from core.security import (get_user_permissions, has_group_scope, load_scoped, outlet_in_scope, scoped_query,
                           users_with_any_perm)
from core.tx import run_in_transaction
from services import public_form_limits
from services.cms.outlet_link import linked_erp_outlet_id, site_outlet_name
from services.customer_service import phone_e164, phone_key, require_phone
from utils.mongo_regex import contains_ci

PERM = "crm.site_message.manage"
NEW, REPLIED, DONE = SiteMessageStatus.NEW, SiteMessageStatus.REPLIED, SiteMessageStatus.DONE
_FROM = {REPLIED: [NEW], DONE: [NEW, REPLIED], NEW: [REPLIED, DONE]}
ERASED = "[dihapus atas permintaan pemilik data]"


async def submit(form: dict) -> str:
    """Simpan pesan dari situs beserta notifikasinya. Mengembalikan id; gagal menyimpan → galat, tidak pernah diam."""
    if form.get("fax"):          # isian jebakan yang tidak terlihat manusia
        raise ValidationError("Pesan tidak bisa dikirim. Muat ulang halaman ini, lalu coba lagi.")
    if not form.get("email") and not form.get("phone"):
        raise ValidationError("Isi nomor WhatsApp atau email, supaya kami bisa membalas.", field="phone")
    if form.get("phone"):
        require_phone(form["phone"])
    site_id, now = form.get("outlet_id"), now_utc()
    outlet_id = await linked_erp_outlet_id(site_id) if site_id else None
    content = {"outlet_id": outlet_id, "name": form["name"], "email": form.get("email"), "phone_key": phone_key(form.get("phone")),
               "subject": form["subject"], "message": form["message"]}
    doc = {**content, "id": str(uuid.uuid4()), "outlet_name": await site_outlet_name(site_id) if site_id else None,
           "phone": phone_e164(form.get("phone")), "status": NEW, "history": [], "created_at": now, "updated_at": now, "deleted_at": None}
    recipients = await _recipients(outlet_id)

    async def _write() -> list[str]:
        await get_db().site_messages.insert_one(dict(doc))
        return [await outbox.enqueue(
            "notification.push",
            {"user_id": uid, "type": "warn", "title": f"Pesan baru dari situs: {doc['outlet_name'] or 'umum'}",
             "body": "Seorang tamu menunggu balasan. Buka untuk membaca dan membalasnya.",
             "link": f"/outlet/site-messages?open={doc['id']}", "source_type": "site_message", "source_id": doc["id"]},
            key=f"site-message:{doc['id']}:{uid}", source_type="site_message", source_id=doc["id"]) for uid in recipients]
    # R10: tombol Kirim yang ditekan berkali-kali = satu pesan, selama yang pertama belum ditangani
    digest = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    async with short_lock(f"site-message:{digest}", message="Pesan Anda sedang dikirim. Tunggu sebentar."):
        same = await get_db().site_messages.find_one(
            {**content, "status": NEW, "deleted_at": None, "created_at": {"$gte": now - timedelta(days=1)}}, {"_id": 0, "id": 1})
        if same:
            return same["id"]
        await public_form_limits.take("contact", form.get("phone") or form["email"])
        keys = await run_in_transaction(_write)
    await outbox.flush(keys)
    return doc["id"]


async def _recipients(outlet_id: Optional[str]) -> list[str]:
    """Pemegang `PERM` untuk toko itu (pesan umum: yang bertingkat Group). Tidak ada → pemegang izin '*'."""
    staff, supers = set(), set()
    for u in await users_with_any_perm((PERM,), projection={"_id": 0, "id": 1, "outlet_ids": 1, "role_ids": 1}):
        if "*" in await get_user_permissions(u):
            supers.add(u["id"])
        elif outlet_in_scope(u, outlet_id) and (outlet_id is None or not has_group_scope(u)):
            staff.add(u["id"])
    return sorted(staff or supers)


async def list_messages(*, user: dict, status: Optional[str], q: Optional[str], outlet_id: Optional[str], page: int,
                        per_page: int) -> tuple[list[dict], dict]:
    col = get_db().site_messages
    scope = scoped_query(user, {"deleted_at": None}, outlet_id=outlet_id)
    counts = {r["_id"]: r["n"] async for r in col.aggregate([{"$match": scope}, {"$group": {"_id": "$status", "n": {"$sum": 1}}}])}
    parts = [scope]
    if status:
        parts.append({"status": status})
    if q:
        parts.append({"$or": [{f: contains_ci(q)} for f in ("name", "subject", "message", "email")]
                      + [{"phone_key": contains_ci(phone_key(q) or q)}]})
    flt = {"$and": parts}
    rows = await col.find(flt, {"_id": 0, "phone_key": 0}).sort("created_at", -1).skip((page - 1) * per_page).limit(per_page).to_list(per_page)
    return [serialize(r) for r in rows], {"page": page, "per_page": per_page, "total": await col.count_documents(flt),
                                          "counts": {s: counts.get(s, 0) for s in (NEW, REPLIED, DONE)}}


async def get_message(id_: str, *, user: dict) -> dict:
    return serialize(await load_scoped("site_messages", id_, user, label="Pesan", projection={"_id": 0, "phone_key": 0}))


async def set_status(id_: str, status: str, note: Optional[str], *, user: dict) -> dict:
    """Tandai dibalas / selesai / buka lagi; siapa dan kapan tercatat. Dua orang bersamaan → satu yang berlaku."""
    doc, note = await load_scoped("site_messages", id_, user, label="Pesan"), (note or "").strip() or None
    if status == DONE and doc["status"] == NEW and not note:
        raise ValidationError("Pesan ini belum dibalas. Isi alasannya bila memang tidak perlu dibalas, mis. spam atau pesan ganda.",
                              field="note")
    changed = "Pesan ini baru saja ditandai orang lain. Muat ulang daftar untuk melihat status terbarunya."
    if doc["status"] not in _FROM[status]:
        raise ConflictError(changed)
    await claim_transition("site_messages", id_, doc["status"], status, set_fields={"updated_at": now_utc()}, message=changed,
                           push={"history": {"status": status, "by": user["id"], "at": now_utc(), "note": note,
                                             "by_name": user.get("full_name") or user.get("email")}})
    await audit_log(user_id=user["id"], entity_type="site_message", entity_id=id_, action=f"mark_{status}")
    return await get_message(id_, user=user)


async def anonymize_contact(*, phone: Optional[str], email: Optional[str], erased_by: str) -> int:
    """Kosongkan data tamu pada pesannya, termasuk catatan staf (hapus data subjek, UU PDP); jumlah pesan yang dikosongkan.
    Pesan itu tidak bisa dibalas lagi, jadi statusnya `done` supaya tidak terus diingatkan."""
    who = [{"phone_key": phone_key(phone)}] if phone_key(phone) else []
    if email:
        who.append({"email": email.strip().lower()})
    if not who:
        return 0
    col, n = get_db().site_messages, 0
    async for m in col.find({"$or": who}, {"_id": 0, "id": 1, "history": 1}):
        await claim_transition("site_messages", m["id"], [NEW, REPLIED, DONE], DONE, set_fields={
            "name": ERASED, "subject": ERASED, "message": ERASED, "email": None, "phone": None, "phone_key": None,
            **{f"history.{i}.note": None for i in range(len(m.get("history") or []))},
            "pii_erased_at": now_utc(), "pii_erased_by": erased_by, "updated_at": now_utc()})
        n += 1
    return n
