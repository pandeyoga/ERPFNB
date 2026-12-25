"""Reservation router.

Public endpoints (no auth):
  POST /api/public/reservations         — create from website

Outlet staff endpoints (auth required):
  GET  /api/reservations                — list reservations
  POST /api/reservations                — create (staff-managed)
  GET  /api/reservations/{id}           — get detail
  PUT  /api/reservations/{id}           — update
  DELETE /api/reservations/{id}         — soft delete
  POST /api/reservations/{id}/status    — transition status
  POST /api/reservations/{id}/notify    — kirim (ulang) pesan WhatsApp ke tamu

Reports:
  GET  /api/reservations/reports/executive   — exec summary
  GET  /api/reservations/reports/deposits    — finance deposit summary

Admin settings:
  GET  /api/reservations/settings            — get outlet reservation settings
  PUT  /api/reservations/settings/{outlet_id}— update outlet settings
"""
from typing import Optional

from fastapi import APIRouter, Body, Depends, Query

from core.exceptions import ok_envelope, AuroraException, ValidationError
from core.security import current_user, enforce_outlet_scope, require_any_perm, resolve_outlet_filter
from models.money_in import DepositUpdateIn  # P1-10: body bermodel (validasi di batas)
from models.public_forms import PublicReservationIn
from models.reservation_in import (ReservationCreateIn, ReservationNotifyIn,  # G9 (P3)
                                   ReservationRescheduleIn, ReservationSettingsIn, ReservationStatusIn,
                                   ReservationUpdateIn)
from services import _reservation as reservation_service, whatsapp_service

router = APIRouter(tags=["reservations"])


# ────────────────────────────────────────────────
# PUBLIC — no auth
# ────────────────────────────────────────────────

@router.post("/api/public/reservations")
async def create_public_reservation(body: PublicReservationIn):
    """Public endpoint for website/WA reservation forms.

    P0-14 (S-06 / R3-04): skema daftar-putih — DP/member/brand/source/status dari publik diabaikan (server yang
    menetapkan), tipe ketat sehingga operator Mongo → 422. Lihat `models/public_forms.py`.
    """
    payload = body.to_payload()
    # POS-08: the website lists CMS `public_outlets`; reservations live on ERP `outlets`.
    payload["outlet_id"] = await reservation_service.resolve_public_outlet(payload["outlet_id"])
    result = await reservation_service.create_reservation(payload, created_by=None, auto_link_member=False,  # INV-04
                                                          trusted=False)
    return ok_envelope({
        "reservation_id": result["id"],
        "status": result["status"],
        "member_created": result.get("member_created", False),
        "member_id": result.get("member_id"),
        "whatsapp_sent": (result.get("guest_message") or {}).get("status") == "sent",      # hanya bila sungguh terkirim
        "message": "Reservasi Anda sudah kami terima dan menunggu konfirmasi outlet.",
    })


@router.get("/api/public/reservation-settings")
async def get_public_reservation_settings(outlet_id: str = Query(..., max_length=64)):
    """Jam, area, dan batas tamu untuk toko yang dipilih di situs (R9)."""
    return ok_envelope(await reservation_service.public_settings(outlet_id))


# ────────────────────────────────────────────────
# OUTLET STAFF
# ────────────────────────────────────────────────

@router.get("/api/reservations")
async def list_reservations(
    outlet_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    source: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_any_perm("reservations.read", "outlet.manager", "reservations.manage")),
):
    scope = resolve_outlet_filter(user, outlet_id)  # POS-07: managers only see their outlets
    if scope == []:
        return ok_envelope({"items": [], "meta": {"page": page, "per_page": per_page, "total": 0}})
    items, meta = await reservation_service.list_reservations(
        outlet_id=scope,
        status=status,
        date_from=date_from,
        date_to=date_to,
        search=search,
        source=source,
        page=page,
        per_page=per_page,
    )
    meta["whatsapp_active"] = await whatsapp_service.is_configured()       # M-258: tamu dikabari otomatis atau tidak
    return ok_envelope({"items": items, "meta": meta})


@router.post("/api/reservations")
async def create_reservation(
    body: ReservationCreateIn,
    user: dict = Depends(require_any_perm("reservations.create", "outlet.manager", "reservations.manage")),
):
    payload = body.to_payload()
    payload["source"] = payload.get("source", "phone")
    enforce_outlet_scope(user, payload.get("outlet_id") or "__missing__")
    result = await reservation_service.create_reservation(payload, created_by=user["id"], auto_link_member=True)
    return ok_envelope(result)


@router.get("/api/reservations/reports/executive")
async def reservation_executive_summary(
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    outlet_id: Optional[str] = Query(None),
    user: dict = Depends(require_any_perm("executive.view", "reservations.read", "reservations.reports")),
):
    result = await reservation_service.executive_summary(
        date_from=date_from,
        date_to=date_to,
        outlet_id=resolve_outlet_filter(user, outlet_id),
    )
    return ok_envelope(result)


@router.get("/api/reservations/reports/deposits")
async def reservation_deposit_summary(
    period: Optional[str] = Query(None, description="YYYY-MM"),
    outlet_id: Optional[str] = Query(None),
    user: dict = Depends(require_any_perm("reservations.read", "reservations.reports", "finance.report.profit_loss")),
):
    result = await reservation_service.finance_deposit_summary(
        period=period,
        outlet_id=resolve_outlet_filter(user, outlet_id),
    )
    return ok_envelope(result)


# ────────────────────────────────────────────────
# SETTINGS (outlet-level reservation config)
# Must be before {reservation_id} route
# ────────────────────────────────────────────────

@router.get("/api/reservations/settings")
async def get_reservation_settings(
    outlet_id: Optional[str] = Query(None),
    user: dict = Depends(current_user),
):
    return ok_envelope({"items": await reservation_service.list_settings(outlet_id)})


@router.put("/api/reservations/settings/{outlet_id}")
async def update_reservation_settings(
    outlet_id: str,
    body: ReservationSettingsIn,
    user: dict = Depends(require_any_perm("admin.settings", "reservations.manage")),
):
    enforce_outlet_scope(user, outlet_id)
    return ok_envelope(await reservation_service.save_settings(outlet_id, body.to_payload(), user_id=user["id"]))


async def _scoped_reservation(reservation_id: str, user: dict) -> dict:
    """Load a reservation and enforce the caller's outlet scope (POS-07: no cross-outlet edits)."""
    result = await reservation_service.get_reservation(reservation_id)
    if not result:
        raise AuroraException("Reservasi tidak ditemukan", code="NOT_FOUND", field="reservation_id")
    enforce_outlet_scope(user, result.get("outlet_id") or "__missing__")
    return result


@router.get("/api/reservations/{reservation_id}")
async def get_reservation(
    reservation_id: str,
    user: dict = Depends(require_any_perm("reservations.read", "outlet.manager", "reservations.manage")),
):
    result = await _scoped_reservation(reservation_id, user)
    return ok_envelope(result)


@router.put("/api/reservations/{reservation_id}")
async def update_reservation(
    reservation_id: str,
    body: ReservationUpdateIn,
    user: dict = Depends(require_any_perm("reservations.manage", "outlet.manager")),
):
    await _scoped_reservation(reservation_id, user)
    result = await reservation_service.update_reservation(reservation_id, body.to_payload(), user_id=user["id"])
    if not result:
        raise AuroraException("Reservasi tidak ditemukan", code="NOT_FOUND", field="reservation_id")
    return ok_envelope(result)


@router.delete("/api/reservations/{reservation_id}")
async def delete_reservation(
    reservation_id: str,
    user: dict = Depends(require_any_perm("reservations.manage", "outlet.manager")),
):
    await _scoped_reservation(reservation_id, user)
    result = await reservation_service.delete_reservation(reservation_id, user_id=user["id"])
    return ok_envelope({"message": "Reservasi berhasil dihapus", **result})


@router.post("/api/reservations/{reservation_id}/status")
async def update_reservation_status(
    reservation_id: str,
    body: ReservationStatusIn,
    user: dict = Depends(require_any_perm("reservations.manage", "outlet.manager")),
):
    await _scoped_reservation(reservation_id, user)
    new_status, reason = body.status, (body.reason or "").strip()
    if new_status == "cancelled" and not reason:
        raise ValidationError("Isi alasan pembatalan, mis. tamu membatalkan lewat telepon.", field="reason")
    try:
        result = await reservation_service.update_status(
            reservation_id, new_status, user_id=user["id"], reason=reason
        )
    except ValidationError as e:
        raise AuroraException(str(e), code="VALIDATION_ERROR", field="status")
    if not result:
        raise AuroraException("Reservasi tidak ditemukan", code="NOT_FOUND", field="reservation_id")
    return ok_envelope(result)


@router.post("/api/reservations/{reservation_id}/notify")
async def send_notification(
    reservation_id: str,
    body: Optional[ReservationNotifyIn] = Body(None),
    user: dict = Depends(require_any_perm("reservations.manage", "outlet.manager")),
):
    """Kirim (ulang) pesan WhatsApp sesuai status reservasi; `success` hanya bila layanan WhatsApp menerimanya (M-258)."""
    await _scoped_reservation(reservation_id, user)
    if body and body.channel not in (None, "whatsapp"):
        raise ValidationError("Pesan ke tamu hanya lewat WhatsApp.", field="channel")
    return ok_envelope(await reservation_service.send_confirmation(reservation_id))


@router.post("/api/reservations/{reservation_id}/reschedule")
async def reschedule_reservation(
    reservation_id: str,
    body: ReservationRescheduleIn,
    user: dict = Depends(require_any_perm("reservations.manage", "outlet.manager")),
):
    """Reschedule reservation to a new date/time."""
    await _scoped_reservation(reservation_id, user)
    new_date, new_time, reason = body.new_date, body.new_time, body.reason
    try:
        result = await reservation_service.reschedule_reservation(
            reservation_id, new_date, new_time, user_id=user["id"], reason=reason
        )
    except ValidationError as e:
        raise AuroraException(str(e), code="VALIDATION_ERROR", field="status")
    if not result:
        raise AuroraException("Reservasi tidak ditemukan", code="NOT_FOUND", field="reservation_id")
    return ok_envelope(result)


@router.patch("/api/reservations/{reservation_id}/deposit")
async def update_deposit(
    reservation_id: str,
    body: DepositUpdateIn,
    user: dict = Depends(require_any_perm("reservations.manage", "outlet.manager")),
):
    """Ubah DP ke status tujuan lewat transisi berjurnal (P1-5 / L-18): pending (minta, nominal > 0) · paid (terima:
    Dr kas/bank, Cr uang muka pelanggan) · applied (dipakai di tagihan) · refunded (kembalikan) · forfeited (hangus,
    reservasi no-show/batal) · none. Field opsional: deposit_amount, dp_payment_method, payment_method_id,
    bank_account_id, dp_reference, dp_deadline, reason, sales_date, refund_amount (P4: nominal dikembalikan saat
    refunded; kosong = DP penuh; kurang dari DP hanya untuk reservasi batal/no-show → sisanya biaya pembatalan)."""
    await _scoped_reservation(reservation_id, user)
    payload = body.to_payload()
    deposit_status = payload.get("deposit_status")
    if not deposit_status:
        raise AuroraException("Field 'deposit_status' diperlukan", code="VALIDATION_ERROR", field="deposit_status")
    try:
        result = await reservation_service.update_deposit(
            reservation_id,
            user_id=user["id"],
            deposit_status=deposit_status,
            deposit_amount=payload.get("deposit_amount"),
            dp_payment_method=payload.get("dp_payment_method"),
            dp_reference=payload.get("dp_reference"),
            dp_deadline=payload.get("dp_deadline"),
            payment_method_id=payload.get("payment_method_id"),
            bank_account_id=payload.get("bank_account_id"),
            reason=payload.get("reason"),
            sales_date=payload.get("sales_date"),
            refund_amount=payload.get("refund_amount"),
            low_funds_reason=payload.get("low_funds_reason"), user=user,
        )
    except ValidationError as e:   # P4: kode status dipertahankan (refund_amount tidak valid → 422)
        raise AuroraException(str(e), code="VALIDATION_ERROR", status_code=e.status_code,
                              field=getattr(e, "field", None) or "deposit_status")
    if not result:
        raise AuroraException("Reservasi tidak ditemukan", code="NOT_FOUND", field="reservation_id")
    return ok_envelope(result)
