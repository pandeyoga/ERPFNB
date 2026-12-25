"""Reservation status transitions, reschedule and deposit management."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from core import outbox
from core.db import get_db
from core.clock import date_label, now_local, today_str
from core.money import read_cents
from core.status_labels import status_label
from core.tx import run_in_transaction
from models.reservation import DEPOSIT_STATUSES
from services._reservation import guest_message as guest
from services._reservation._common import _now, logger, require_upcoming
from services._reservation.crud import get_reservation
from utils.rupiah import angka


_ON_THE_DAY = {"no_show": "Tidak Hadir", "completed": "Selesai"}     # tidak bisa dikembalikan → bukan sebelum harinya


async def update_status(
    reservation_id: str,
    new_status: str,
    *,
    user_id: str,
    reason: Optional[str] = None,
) -> Optional[dict]:
    """Transition reservation status."""
    db = get_db()
    allowed_transitions = {
        "pending":      ["confirmed", "waitlist", "cancelled"],
        "waitlist":     ["confirmed", "pending", "cancelled"],
        "confirmed":    ["completed", "no_show", "cancelled"],
        "rescheduled":  ["confirmed", "cancelled"],
        "cancelled":    [],
        "completed":    [],
        "no_show":      [],
    }
    doc = await db.reservations.find_one({"id": reservation_id, "deleted_at": None})
    if not doc:
        return None
    current = doc.get("status", "pending")
    if new_status not in allowed_transitions.get(current, []):
        from core.exceptions import ValidationError
        raise ValidationError(
            f"Tidak dapat mengubah status dari '{current}' ke '{new_status}'"
        )
    if new_status in _ON_THE_DAY and (doc.get("reservation_date") or "") > today_str():      # hari bisnis WIB (IJ-10)
        from core.exceptions import ValidationError
        raise ValidationError(f"Reservasi ini untuk {date_label(doc['reservation_date'])}. {_ON_THE_DAY[new_status]} baru bisa "
                              "dicatat pada hari itu. Bila tamu membatalkan, pakai Batalkan.")

    # Cancellation deadline policy
    if new_status == "cancelled" and current in ["pending", "confirmed"]:
        reservation_date_str = doc.get("reservation_date")
        reservation_time_str = doc.get("reservation_time")
        if reservation_date_str and reservation_time_str:
            from datetime import date, time
            res_date = date.fromisoformat(reservation_date_str)
            res_time_parts = reservation_time_str.split(":")
            res_time = time(int(res_time_parts[0]), int(res_time_parts[1]))
            reservation_datetime = datetime.combine(res_date, res_time)
            outlet_id = doc.get("outlet_id")
            settings = await db.system_configs.find_one({
                "type": "reservation_settings",
                "outlet_id": outlet_id
            })
            cancellation_hours = settings.get("cancellation_deadline_hours", 2) if settings else 2
            # L-37: jam reservasi = waktu lokal toko (WIB); datetime.now() = jam server (UTC di kontainer → batas
            # pembatalan meleset 7 jam)
            now_dt = now_local().replace(tzinfo=None)
            deadline = reservation_datetime - timedelta(hours=cancellation_hours)
            if now_dt > deadline:
                from core.exceptions import ValidationError
                hours_left = (reservation_datetime - now_dt).total_seconds() / 3600
                if hours_left < 0:
                    raise ValidationError(
                        "Tidak dapat membatalkan: Reservasi sudah lewat. "
                        "Silakan hubungi outlet untuk refund/reschedule."
                    )
                else:
                    raise ValidationError(
                        f"Deadline pembatalan terlewat: Harus membatalkan minimal {cancellation_hours} jam sebelum reservasi. "
                        f"Tersisa {angka(hours_left)} jam. Silakan hubungi outlet langsung untuk pembatalan darurat."
                    )

    now = _now()
    updates: dict = {"updated_by": user_id}
    extra: dict = {}
    if new_status == "confirmed":
        updates["confirmed_at"] = now
        updates["confirmed_by"] = user_id
    elif new_status == "waitlist":
        updates["waitlisted_at"] = now
    elif new_status == "rescheduled":
        updates["rescheduled_at"] = now
        updates["rescheduled_by"] = user_id
        if reason:
            updates["reschedule_reason"] = reason
    elif new_status == "cancelled":
        updates["cancelled_at"] = now
        updates["cancelled_by"] = user_id
        if reason:
            updates["cancellation_reason"] = reason
        if doc.get("deposit_status") == "paid":
            # L-18 (audit 2026-12-12): DP lunas tetap kewajiban sampai uang benar-benar dikembalikan (atau dinyatakan
            # hangus) lewat aksi DP — dulu langsung "refunded" tanpa uang keluar & tanpa jurnal.
            updates["deposit_status"] = "refund_pending"
        # P3/G12 (L-18): status DP dikunci ke nilai yang dibaca — terima DP yang menang di antara baca & tulis dulu
        # membuat reservasi batal dengan DP `paid` (bukan refund_pending); sekarang pembatalan kalah → 409, ulangi.
        extra["deposit_status"] = doc.get("deposit_status")
    elif new_status == "completed":
        updates["completed_at"] = now
    elif new_status == "no_show":
        updates["no_show_at"] = now  # DP lunas: hangus/kembali diputuskan lewat aksi DP (berjurnal), bukan otomatis
    # Transisi atomik (core/claims): dua klik/pengguna bersamaan → satu menang, sisanya 409.
    # Pesan ke tamu (M-258) dicatat bersama perubahannya, dikirim sesudah tersimpan.
    msg = await guest.new_message(new_status) if new_status in ("confirmed", "cancelled") else None
    if msg:
        updates["guest_message"] = msg
    await _claim_and_tell(reservation_id, current, new_status, updates, msg, extra_filter=extra or None,
                          message="Status reservasi/DP sudah berubah (diproses pengguna lain) — muat ulang halaman")
    return await get_reservation(reservation_id)


async def _claim_and_tell(reservation_id: str, current: Optional[str], new_status: str, fields: dict, msg: Optional[dict],
                          **claim) -> None:
    from core.claims import claim_transition

    async def _write() -> list[str]:
        await claim_transition("reservations", reservation_id, current, new_status, set_fields=fields, **claim)
        return await guest.enqueue_message(reservation_id, msg) if msg else []
    await outbox.flush(await run_in_transaction(_write))


async def reschedule_reservation(
    reservation_id: str,
    new_date: str,
    new_time: str,
    *,
    user_id: str,
    reason: Optional[str] = None,
) -> Optional[dict]:
    """Move reservation to new date/time and set status=rescheduled."""
    db = get_db()
    doc = await db.reservations.find_one({"id": reservation_id, "deleted_at": None})
    if not doc:
        return None
    current_status = doc.get("status", "pending")
    reschedulable = ["pending", "confirmed", "waitlist", "rescheduled"]
    if current_status not in reschedulable:
        from core.exceptions import ValidationError
        raise ValidationError(
            f"Reservasi berstatus {status_label(current_status)} tidak bisa dijadwalkan ulang."
        )
    require_upcoming(new_date, "new_date")
    now = _now()
    history_entry = {
        "old_date": doc.get("reservation_date"),
        "old_time": doc.get("reservation_time"),
        "new_date": new_date,
        "new_time": new_time,
        "reason": reason,
        "changed_at": now,
        "changed_by": user_id,
    }
    # P1-7 (audit data 2026-12-12, G1): transisi atomik dari status yang dibaca + riwayat lewat `$push` (dulu daftar
    # riwayat ditulis ulang dari snapshot dan status tanpa syarat → jadwal ulang ∥ batal/selesai saling timpa).
    msg = await guest.new_message("rescheduled")
    await _claim_and_tell(reservation_id, doc.get("status"), "rescheduled", {
        "guest_message": msg,
        "reservation_date": new_date,
        "reservation_time": new_time,
        "rescheduled_at": now,
        "rescheduled_by": user_id,
        "reschedule_reason": reason,
        "updated_at": now,
        "updated_by": user_id,
    }, msg, push={"reschedule_history": history_entry},
        message="Status reservasi sudah berubah (diproses pengguna lain) — muat ulang halaman")
    return await get_reservation(reservation_id)


async def update_deposit(
    reservation_id: str,
    *,
    user_id: str,
    deposit_status: str,
    deposit_amount: Optional[float] = None,
    dp_payment_method: Optional[str] = None,
    dp_reference: Optional[str] = None,
    dp_deadline: Optional[str] = None,
    payment_method_id: Optional[str] = None,
    bank_account_id: Optional[str] = None,
    reason: Optional[str] = None,
    sales_date: Optional[str] = None,
    refund_amount: Optional[float] = None,
    low_funds_reason: Optional[str] = None,
    user: Optional[dict] = None,
) -> Optional[dict]:
    """Ubah DP ke `deposit_status` tujuan lewat transisi berjurnal (services/_reservation/deposit.py; P1-5 / L-18).

    pending = minta DP (nominal > 0) · paid = terima DP (jurnal kewajiban) · applied = DP dipakai di tagihan ·
    refunded = kembalikan DP (jurnal; `refund_amount` opsional — P4: kurang dari DP hanya untuk reservasi
    batal/no-show, sisanya pendapatan lain/biaya pembatalan di jurnal yang sama) · forfeited = DP hangus (jurnal;
    reservasi no-show/batal) · none = batal minta.
    Dulu field di-`$set` langsung: nominal bebas (boleh negatif), tanpa jurnal, tanpa klaim atomik."""
    from core.exceptions import ValidationError
    from services._reservation import deposit as dep
    db = get_db()
    doc = await db.reservations.find_one({"id": reservation_id, "deleted_at": None})
    if not doc:
        return None
    if deposit_status not in DEPOSIT_STATUSES:
        raise ValidationError(f"Status deposit tidak valid: {deposit_status}", field="deposit_status")
    if deposit_amount is not None:  # nominal yang dikirim selalu divalidasi (L-18: −500.000 dulu diterima)
        amount_sen = dep.parse_amount_sen(deposit_amount)      # P3/F6: sen (ADR-0012)
    current = doc.get("deposit_status") or "none"
    if refund_amount is not None and deposit_status != "refunded":
        raise ValidationError("Nominal dikembalikan hanya untuk status DP 'refunded'", field="refund_amount",
                              status_code=422)
    if deposit_status == current and deposit_status not in ("pending",):
        # hanya detail (metode/referensi/deadline) yang berubah — nominal & status DP lunas tidak bisa diubah di sini
        if deposit_amount is not None and amount_sen != read_cents(doc, "deposit_amount"):
            raise ValidationError("Nominal DP yang sudah diterima tidak bisa diubah — kembalikan DP lalu catat ulang",
                                  field="deposit_amount")
        if refund_amount is not None and dep.parse_refund_sen(refund_amount) != read_cents(
                doc, "dp_refund_amount", default=read_cents(doc, "deposit_amount")):   # DP refunded lama = penuh
            raise ValidationError("Nominal DP yang sudah dikembalikan tidak bisa diubah", field="refund_amount",
                                  status_code=422)
        info = {k: v for k, v in (("dp_reference", dp_reference), ("dp_deadline", dp_deadline)) if v is not None}
        if info:
            await db.reservations.update_one({"id": reservation_id, "deposit_status": current},
                                             {"$set": {**info, "updated_at": _now(), "updated_by": user_id}})
        return await get_reservation(reservation_id)
    if deposit_status == "pending":
        await dep.request_deposit(reservation_id, user_id=user_id,
                                  amount=deposit_amount if deposit_amount is not None else doc.get("deposit_amount"),
                                  dp_deadline=dp_deadline)
    elif deposit_status == "none":
        await dep.cancel_request(reservation_id, user_id=user_id)
    elif deposit_status == "paid":
        await dep.receive_deposit(reservation_id, user_id=user_id, amount=deposit_amount, method=dp_payment_method,
                                  payment_method_id=payment_method_id, bank_account_id=bank_account_id,
                                  reference=dp_reference)
    elif deposit_status == "applied":
        await dep.apply_deposit(reservation_id, user_id=user_id, sales_date=sales_date, reference=dp_reference)
    elif deposit_status == "refunded":
        await dep.refund_deposit(reservation_id, user_id=user_id, method=dp_payment_method,
                                 bank_account_id=bank_account_id, reference=dp_reference, reason=reason,
                                 amount=refund_amount, low_funds_reason=low_funds_reason, user=user)
    elif deposit_status == "forfeited":
        await dep.forfeit_deposit(reservation_id, user_id=user_id, reason=reason)
    else:  # refund_pending diatur oleh pembatalan reservasi
        raise ValidationError(f"Status DP '{deposit_status}' tidak bisa dipilih langsung", field="deposit_status")
    return await get_reservation(reservation_id)


async def send_confirmation(reservation_id: str) -> dict:
    """Kirim (ulang) pesan WhatsApp sesuai status reservasi; jawabannya hasil yang sebenarnya, bukan janji."""
    doc = await get_db().reservations.find_one({"id": reservation_id, "deleted_at": None}, {"_id": 0})
    if not doc:
        return {"success": False, "message": "Reservasi tidak ditemukan"}
    return await guest.resend(doc)
