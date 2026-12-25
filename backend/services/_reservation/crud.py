"""Reservation CRUD operations."""
from __future__ import annotations

import re
from typing import Optional

from core import outbox
from core.db import get_db, serialize
from core.money import cents_to_float, dual, read_cents
from core.tx import run_in_transaction
from models.reservation import make_reservation_doc
from services import public_form_limits
from services._money.spec import mark
from services._reservation import guest_message as guest
from services._reservation._common import (
    _normalize_phone, _now, _phone_variants, require_guest_phone, require_upcoming,
    _enqueue_site_reservation, _get_or_create_member, _store_recipients, logger, reservation_day_lock,
)


# SEC-10: form publik tidak memberi tahu bahwa sebuah nomor sudah punya reservasi (jawaban umum) dan tidak menyebut jumlah
# tamu. Jam penuh dikatakan apa adanya supaya tamu tahu harus memilih jam lain. Staf tetap mendapat sebab rincinya.
PUBLIC_DUPLICATE = "Reservasi untuk jam ini belum bisa diterima. Silakan pilih jam lain atau hubungi outlet kami."
PUBLIC_SLOT_FULL = "Jam ini sudah penuh. Pilih jam lain."


async def create_reservation(
    payload: dict,
    *,
    created_by: Optional[str] = None,
    auto_link_member: bool = True,
    trusted: bool = True,
) -> dict:
    """Create a new reservation. Auto-creates CRM member if phone not found.

    `trusted=False` (form publik, P0-14 / S-06 / R3-04): hanya field daftar-putih `PUBLIC_RESERVATION_FIELDS` yang
    dipakai; DP (nominal/status/deadline/metode/referensi), member, brand, status & source ditetapkan server
    (DP "none", source "website", brand dari outlet). Pertahanan berlapis di samping skema Pydantic di router.
    """
    db = get_db()
    if not trusted:
        from models.public_forms import PUBLIC_RESERVATION_FIELDS
        payload = {k: v for k, v in payload.items() if k in PUBLIC_RESERVATION_FIELDS}
        payload["source"] = "website"
        bad = [k for k in ("outlet_id", "reservation_date", "reservation_time", "customer_name", "customer_phone")
               if not isinstance(payload.get(k), str)]
        if bad:
            from core.exceptions import ValidationError
            raise ValidationError(f"Field '{bad[0]}' wajib berupa teks", field=bad[0])

    # P1-5 / L-18: DP saat reservasi dibuat hanya boleh "none"/"pending" (nominal > 0). DP yang langsung dibayar
    # dicatat lewat jalur berjurnal (receive_deposit) SETELAH reservasi tersimpan — bukan status tanpa jurnal.
    from core.exceptions import ValidationError as _VE0
    dep_status = payload.get("deposit_status") or "none"
    if dep_status not in ("none", "pending", "paid"):
        raise _VE0("Status DP awal hanya: tidak perlu / menunggu / lunas", field="deposit_status")
    dep_sen = 0                                # P3/F6: DP dalam integer sen (ADR-0012)
    if dep_status != "none" or payload.get("deposit_amount"):
        from services._reservation.deposit import parse_amount_sen
        dep_sen = parse_amount_sen(payload.get("deposit_amount"))
        if dep_status == "none":
            dep_status = "pending"
        if dep_status == "paid":               # M-264: diperiksa sebelum reservasi tersimpan
            from services._reservation.deposit import require_receive_method
            require_receive_method(payload.get("dp_payment_method"))
    phone = require_guest_phone(payload.get("customer_phone", ""))
    outlet_id = payload.get("outlet_id", "")
    reservation_date = payload.get("reservation_date", "")
    reservation_time = payload.get("reservation_time", "")
    require_upcoming(reservation_date)

    # L-57 / R4-38 (audit data 2026-12-12): cek duplikat + kapasitas lalu simpan dulu baca-lalu-tulis tanpa kunci → 5
    # reservasi 8 pax bersamaan lolos di kapasitas 20 (40 pax) dan klik ganda membuat reservasi kembar. Kini satu kunci
    # per (toko, tanggal) lintas worker selama cek → simpan; permintaan lain menunggu lalu melihat reservasi terbaru.
    async with reservation_day_lock(outlet_id, reservation_date):
        # Duplicate prevention
        if phone and outlet_id and reservation_date and reservation_time:
            phone_variants = _phone_variants(phone)
            existing_reservation = await db.reservations.find_one({
                "customer_phone": {"$in": phone_variants},
                "outlet_id": outlet_id,
                "reservation_date": reservation_date,
                "reservation_time": reservation_time,
                "status": {"$in": ["pending", "confirmed"]},
                "deleted_at": None
            })
            if existing_reservation:
                from core.exceptions import ValidationError
                raise ValidationError(
                    PUBLIC_DUPLICATE if not trusted else
                    f"Duplicate reservation: Customer sudah memiliki reservasi pada {reservation_date} pukul {reservation_time} "
                    f"(ID: {existing_reservation['id'][:8]}). Silakan pilih waktu lain atau hubungi outlet untuk reschedule.",
                    field="reservation_time"
                )

        # Capacity validation (INV-04: outlet must exist; capacity counts overlapping seatings, not the exact hour only)
        from core.exceptions import ValidationError as _VE
        outlet = await db.outlets.find_one({"id": outlet_id, "deleted_at": None}) if outlet_id else None
        if not outlet or outlet.get("active") is False:
            raise _VE("Outlet tidak ditemukan / tidak aktif", field="outlet_id")
        try:
            hh, mm = [int(x) for x in str(reservation_time).split(":")[:2]]
        except (ValueError, TypeError):
            raise _VE("Format jam reservasi harus HH:MM", field="reservation_time")
        if outlet:
            settings = await db.system_configs.find_one({
                "type": "reservation_settings",
                "outlet_id": outlet_id
            })
            max_pax = settings.get("max_pax") if settings else 100
            seating_min = int((settings or {}).get("seating_minutes", 120))
            same_day = await db.reservations.find({
                "outlet_id": outlet_id,
                "reservation_date": reservation_date,
                "status": {"$in": ["pending", "confirmed"]},
                "deleted_at": None
            }).to_list(None)

            def _mins(t):
                try:
                    h, m = [int(x) for x in str(t).split(":")[:2]]
                    return h * 60 + m
                except (ValueError, TypeError):
                    return None
            reservations_at_slot = [r for r in same_day
                                    if _mins(r.get("reservation_time")) is not None
                                    and abs(_mins(r.get("reservation_time")) - (hh * 60 + mm)) < seating_min]
            total_pax = sum(r.get("pax", 0) for r in reservations_at_slot)
            requested_pax = int(payload.get("pax", 2))
            if total_pax + requested_pax > max_pax:
                from core.exceptions import ValidationError
                raise ValidationError(
                    PUBLIC_SLOT_FULL if not trusted else
                    f"Kapasitas penuh: Outlet hanya bisa menampung {max_pax} tamu pada waktu ini. "
                    f"Saat ini sudah ada {total_pax} tamu terdaftar. "
                    f"Silakan pilih waktu lain atau hubungi outlet untuk waitlist.",
                    field="reservation_time"
                )

        # Auto-link or create member
        member_id = payload.get("member_id")
        member_created = False
        if auto_link_member:
            member_id, member_created = await _get_or_create_member(
                customer_name=payload.get("customer_name", ""),
                customer_phone=phone,
                customer_email=payload.get("customer_email"),
                source=payload.get("source", "website"),
                actor=created_by,
            )

        # Resolve outlet/brand
        brand_id = payload.get("brand_id")
        if outlet_id and not brand_id:
            outlet = await db.outlets.find_one({"id": outlet_id})
            if outlet:
                brand_id = outlet.get("brand_id")

        doc = {**make_reservation_doc(
            outlet_id=outlet_id,
            brand_id=brand_id,
            reservation_date=payload.get("reservation_date", ""),
            reservation_time=payload.get("reservation_time", ""),
            pax=int(payload.get("pax", 2)),
            customer_name=payload.get("customer_name", ""),
            customer_phone=phone,
            customer_email=payload.get("customer_email"),
            area_preference=payload.get("area_preference"),
            table_preference=payload.get("table_preference"),
            special_requests=payload.get("special_requests"),
            deposit_amount=cents_to_float(dep_sen),
            deposit_status="pending" if dep_status == "paid" else dep_status,
            dp_deadline=payload.get("dp_deadline"),
            dp_payment_method=payload.get("dp_payment_method"),
            dp_reference=payload.get("dp_reference"),
            notes=payload.get("notes"),
            source=payload.get("source", "website"),
            member_id=member_id,
            created_by=created_by,
        ), **dual("deposit_amount", dep_sen), **mark("reservations")}

        if not trusted:
            await public_form_limits.take("reservation", phone)
        doc["guest_message"] = await guest.new_message("received") if trusted else await guest.site_message(phone)
        recipients = [] if trusted else await _store_recipients(outlet_id)

        async def _write() -> list[str]:
            await db.reservations.insert_one(dict(doc))
            return await _enqueue_site_reservation(doc, outlet.get("name") or "toko", recipients) \
                + await guest.enqueue_message(doc["id"], doc["guest_message"])
        notif_keys = await run_in_transaction(_write)
    await outbox.flush(notif_keys)
    if dep_status == "paid":
        # gagal (mis. pemetaan akun belum diisi) → reservasi tetap tersimpan dengan DP "menunggu", galat diteruskan
        from services._reservation.deposit import receive_deposit
        await receive_deposit(doc["id"], user_id=created_by or "system", amount=cents_to_float(dep_sen),
                              method=payload.get("dp_payment_method") or None,
                              reference=payload.get("dp_reference"))
    result = serialize(await db.reservations.find_one({"id": doc["id"]}, {"_id": 0}) or doc)   # termasuk hasil kirim WA
    result["member_created"] = member_created
    return result


async def list_reservations(
    *,
    outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    search: Optional[str] = None,
    source: Optional[str] = None,
    page: int = 1,
    per_page: int = 20,
) -> tuple[list[dict], dict]:
    db = get_db()
    q: dict = {"deleted_at": None}
    if isinstance(outlet_id, list):  # outlet scope list from the router (SEC: POS-07)
        q["outlet_id"] = {"$in": outlet_id}
    elif outlet_id:
        q["outlet_id"] = outlet_id
    if status:
        q["status"] = status
    if date_from:
        q["reservation_date"] = q.get("reservation_date", {})
        q["reservation_date"]["$gte"] = date_from
    if date_to:
        q.setdefault("reservation_date", {})
        q["reservation_date"]["$lte"] = date_to
    if source:
        q["source"] = source
    if search:
        q["$or"] = [
            {"customer_name": {"$regex": re.escape(search), "$options": "i"}},
            {"customer_phone": {"$regex": re.escape(search), "$options": "i"}},
        ]
        # ID yang disimpan tamu (8 huruf terakhir, "#8989B901") dan nomor HP yang ditulis dengan spasi/tanda hubung
        code = search.strip().lstrip("#").lower()
        if re.fullmatch(r"[0-9a-f-]{4,36}", code):
            q["$or"].append({"id": {"$regex": f"{re.escape(code)}$"}})
        phone = re.sub(r"^(\+?62|0)(?=8)", "", _normalize_phone(search))      # 0812… = +62812…
        if phone != search and re.fullmatch(r"\+?\d{4,}", phone):
            q["$or"].append({"customer_phone": {"$regex": re.escape(phone)}})
    skip = (page - 1) * per_page
    items = await db.reservations.find(q).sort(
        [("reservation_date", 1), ("reservation_time", 1)]
    ).skip(skip).limit(per_page).to_list(per_page)
    total = await db.reservations.count_documents(q)
    # Per-status counts over the whole filtered set (ignoring the status filter itself) so the
    # summary tiles don't count only the rows on the current page.
    q_all = {k: v for k, v in q.items() if k != "status"}
    status_counts = {r["_id"]: r["n"] async for r in db.reservations.aggregate(
        [{"$match": q_all}, {"$group": {"_id": "$status", "n": {"$sum": 1}}}])}
    return [serialize(i) for i in items], {"page": page, "per_page": per_page, "total": total,
                                           "status_counts": status_counts}


async def get_reservation(reservation_id: str) -> Optional[dict]:
    db = get_db()
    doc = await db.reservations.find_one({"id": reservation_id, "deleted_at": None})
    if not doc:
        return None
    result = serialize(doc)
    outlet = await db.outlets.find_one({"id": doc.get("outlet_id")})
    result["outlet_name"] = outlet.get("name") if outlet else None
    return result


async def update_reservation(reservation_id: str, payload: dict, *, user_id: str) -> Optional[dict]:
    """PUT umum. P1-5 / L-18: status DP TIDAK bisa diubah di sini (jalur berjurnal: PATCH /deposit); nominal DP hanya
    selama DP belum diterima (none/pending) dan harus > 0."""
    from core.exceptions import ValidationError
    db = get_db()
    updatable_fields = [
        "reservation_date", "reservation_time", "pax",
        "customer_name", "customer_phone", "customer_email",
        "area_preference", "table_preference", "special_requests",
        "notes", "outlet_notes",
    ]
    updates = {k: v for k, v in payload.items() if k in updatable_fields}
    cur = await db.reservations.find_one({"id": reservation_id, "deleted_at": None}, {"_id": 0})
    if not cur:
        return None
    if updates.get("reservation_date") not in (None, cur.get("reservation_date")):     # data lama tetap bisa dilengkapi
        require_upcoming(updates["reservation_date"])
    if "customer_phone" in updates and updates["customer_phone"] != cur.get("customer_phone"):
        updates["customer_phone"] = require_guest_phone(updates["customer_phone"])
    cur_dep = cur.get("deposit_status") or "none"
    want_dep = payload.get("deposit_status")
    from services._reservation.deposit import parse_amount_sen, require_positive_sen
    want_amt = payload.get("deposit_amount")
    if want_amt is not None:      # P3/F6: dibandingkan dalam sen persis (dulu float ± 0,005)
        want_amt = parse_amount_sen(want_amt or 0, allow_zero=True)
    cur_amt = read_cents(cur, "deposit_amount")
    dep_changes = (want_dep not in (None, cur_dep)) or (want_amt is not None and want_amt != cur_amt)
    if dep_changes:
        if cur_dep not in ("none", "pending"):
            raise ValidationError("DP yang sudah diterima diubah lewat panel DP (pakai / kembalikan / hangus)",
                                  field="deposit_status")
        target = want_dep or cur_dep
        if target not in ("none", "pending"):
            raise ValidationError("Status DP diubah lewat panel DP (terima / pakai / kembalikan / hangus)",
                                  field="deposit_status")
        amt = want_amt if want_amt is not None else cur_amt
        if target == "pending" or amt:
            updates.update({**dual("deposit_amount", require_positive_sen(amt)), "deposit_status": "pending"})
        else:
            updates.update({**dual("deposit_amount", 0), "deposit_status": "none"})
        updates["_dep_from"] = cur_dep
    if not updates:
        return await get_reservation(reservation_id)
    updates["updated_at"] = _now()
    updates["updated_by"] = user_id
    flt = {"id": reservation_id, "deleted_at": None}
    dep_from = updates.pop("_dep_from", None)
    if dep_from is not None:
        flt["deposit_status"] = dep_from  # DP tidak berubah (diterima) di antara baca & tulis
    msg = await guest.message_for_update(cur, updates)      # M-258
    if msg:
        updates["guest_message"] = msg

    async def _write():
        # money-ok: field umum daftar-putih tanpa uang; DP hanya lewat money.dual di atas (deposit_amount + _sen)
        res = await db.reservations.update_one(flt, {"$set": updates})
        return res, await guest.enqueue_message(reservation_id, msg) if msg and res.matched_count else []
    res, keys = await run_in_transaction(_write)
    await outbox.flush(keys)
    if dep_from is not None and not res.matched_count:
        from core.exceptions import ConflictError
        raise ConflictError("Status DP berubah saat menyimpan — muat ulang halaman")
    return await get_reservation(reservation_id)


_DP_HELD = ("paid", "refund_pending", "receiving", "applying", "refunding", "forfeiting")


async def delete_reservation(reservation_id: str, *, user_id: str) -> dict:
    """L-18: reservasi dengan DP yang masih menjadi kewajiban (lunas / menunggu pengembalian) tidak bisa dihapus —
    kembalikan atau nyatakan hangus dulu (dulu terhapus begitu saja, uang muka pelanggan hilang dari catatan).

    → {"guest_message"}: kabar pembatalan ke tamu dan hasil kirimnya; None bila tamu tidak perlu dikabari (R3)."""
    db = get_db()
    cur = await db.reservations.find_one({"id": reservation_id, "deleted_at": None}, {"_id": 0}) or {}
    msg = await guest.message_for_delete(cur)

    async def _write():
        res = await db.reservations.update_one(
            {"id": reservation_id, "deleted_at": None, "status": cur.get("status"),
             "deposit_status": {"$nin": list(_DP_HELD)}},
            {"$set": {"deleted_at": _now(), "updated_by": user_id, **({"guest_message": msg} if msg else {})}})
        return res, await guest.enqueue_message(reservation_id, msg) if msg and res.matched_count else []
    res, keys = await (run_in_transaction(_write) if msg else _write())
    left = None if res.matched_count else await db.reservations.find_one({"id": reservation_id, "deleted_at": None}, {"_id": 0, "deposit_status": 1})
    if left:
        from core.exceptions import ConflictError
        raise ConflictError("Reservasi ber-DP lunas tidak bisa dihapus — kembalikan DP atau nyatakan hangus dulu"
                            if left.get("deposit_status") in _DP_HELD else
                            "Reservasi ini baru saja berubah. Muat ulang halaman, lalu coba lagi.")
    await outbox.flush(keys)
    now = await db.reservations.find_one({"id": reservation_id}, {"_id": 0, "guest_message": 1}) or {}
    return {"guest_message": now.get("guest_message") if msg else None}
