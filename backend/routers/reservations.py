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
  POST /api/reservations/{id}/notify    — send notification stub

Reports:
  GET  /api/reservations/reports/executive   — exec summary
  GET  /api/reservations/reports/deposits    — finance deposit summary

Admin settings:
  GET  /api/reservations/settings            — get outlet reservation settings
  PUT  /api/reservations/settings/{outlet_id}— update outlet settings
"""
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope, AuroraException
from core.security import current_user, enforce_outlet_scope, require_any_perm, resolve_outlet_filter
from models.money_in import DepositUpdateIn  # P1-10: body bermodel (validasi di batas)
from models.public_forms import PublicReservationIn
from services import _reservation as reservation_service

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
    from core.db import get_db
    db = get_db()
    if not await db.outlets.find_one({"id": payload["outlet_id"], "deleted_at": None}, {"_id": 1}):
        pub = await db.public_outlets.find_one({"id": payload["outlet_id"]}, {"_id": 0, "erp_outlet_id": 1, "name": 1})
        if not pub or not isinstance(pub.get("erp_outlet_id"), str) or not pub["erp_outlet_id"]:
            raise AuroraException("Outlet ini belum menerima reservasi online (belum terhubung ke ERP)",
                                  code="OUTLET_NOT_LINKED", field="outlet_id")
        payload["outlet_id"] = pub["erp_outlet_id"]
    result = await reservation_service.create_reservation(payload, created_by=None, auto_link_member=False,  # INV-04
                                                          trusted=False)
    return ok_envelope({
        "reservation_id": result["id"],
        "status": result["status"],
        "member_created": result.get("member_created", False),
        "member_id": result.get("member_id"),
        "message": "Reservasi Anda berhasil dikirim! Tim kami akan segera mengkonfirmasi.",
    })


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
    return ok_envelope({"items": items, "meta": meta})


@router.post("/api/reservations")
async def create_reservation(
    payload: dict,
    user: dict = Depends(require_any_perm("reservations.create", "outlet.manager", "reservations.manage")),
):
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
    from core.db import get_db, serialize
    db = get_db()
    q = {"type": "reservation_settings"}
    if outlet_id:
        q["outlet_id"] = outlet_id
    items = await db.system_configs.find(q, {"id": 1, "key": 1, "value": 1, "group": 1, "description": 1, "_id": 0}).to_list(20)
    return ok_envelope({"items": [serialize(i) for i in items]})


@router.put("/api/reservations/settings/{outlet_id}")
async def update_reservation_settings(
    outlet_id: str,
    payload: dict,
    user: dict = Depends(require_any_perm("admin.settings", "reservations.manage")),
):
    from core.db import get_db, serialize
    enforce_outlet_scope(user, outlet_id)
    db = get_db()
    now = datetime.now(timezone.utc).isoformat()
    await db.system_configs.update_one(
        {"type": "reservation_settings", "outlet_id": outlet_id},
        {"$set": {
            "type": "reservation_settings",
            "outlet_id": outlet_id,
            "time_slots": payload.get("time_slots", []),
            "area_options": payload.get("area_options", []),
            "deposit_required": payload.get("deposit_required", False),
            "deposit_amount": payload.get("deposit_amount", 0),
            "max_pax": payload.get("max_pax", 20),
            "advance_days": payload.get("advance_days", 30),
            "notes_template": payload.get("notes_template", ""),
            "updated_at": now,
            "updated_by": user["id"],
        }},
        upsert=True,
    )
    doc = await db.system_configs.find_one({"type": "reservation_settings", "outlet_id": outlet_id})
    return ok_envelope(serialize(doc) if doc else {})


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
    payload: dict,
    user: dict = Depends(require_any_perm("reservations.manage", "outlet.manager")),
):
    await _scoped_reservation(reservation_id, user)
    result = await reservation_service.update_reservation(reservation_id, payload, user_id=user["id"])
    if not result:
        raise AuroraException("Reservasi tidak ditemukan", code="NOT_FOUND", field="reservation_id")
    return ok_envelope(result)


@router.delete("/api/reservations/{reservation_id}")
async def delete_reservation(
    reservation_id: str,
    user: dict = Depends(require_any_perm("reservations.manage", "outlet.manager")),
):
    await _scoped_reservation(reservation_id, user)
    await reservation_service.delete_reservation(reservation_id, user_id=user["id"])
    return ok_envelope({"message": "Reservasi berhasil dihapus"})


@router.post("/api/reservations/{reservation_id}/status")
async def update_reservation_status(
    reservation_id: str,
    payload: dict,
    user: dict = Depends(require_any_perm("reservations.manage", "outlet.manager")),
):
    await _scoped_reservation(reservation_id, user)
    new_status = payload.get("status")
    reason = payload.get("reason")
    if not new_status:
        raise AuroraException("Field 'status' diperlukan", code="VALIDATION_ERROR", field="status")
    from core.exceptions import ValidationError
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
    payload: dict,
    user: dict = Depends(require_any_perm("reservations.manage", "outlet.manager")),
):
    await _scoped_reservation(reservation_id, user)
    channel = payload.get("channel", "whatsapp")
    result = await reservation_service.send_confirmation(reservation_id, channel=channel)
    return ok_envelope(result)


@router.post("/api/reservations/{reservation_id}/reschedule")
async def reschedule_reservation(
    reservation_id: str,
    payload: dict,
    user: dict = Depends(require_any_perm("reservations.manage", "outlet.manager")),
):
    """Reschedule reservation to a new date/time."""
    await _scoped_reservation(reservation_id, user)
    new_date = payload.get("new_date")
    new_time = payload.get("new_time")
    reason = payload.get("reason")
    if not new_date or not new_time:
        raise AuroraException("Field 'new_date' dan 'new_time' diperlukan", code="VALIDATION_ERROR", field="new_date")
    from core.exceptions import ValidationError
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
    bank_account_id, dp_reference, dp_deadline, reason, sales_date."""
    await _scoped_reservation(reservation_id, user)
    payload = body.to_payload()
    deposit_status = payload.get("deposit_status")
    if not deposit_status:
        raise AuroraException("Field 'deposit_status' diperlukan", code="VALIDATION_ERROR", field="deposit_status")
    from core.exceptions import ValidationError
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
        )
    except ValidationError as e:
        raise AuroraException(str(e), code="VALIDATION_ERROR", field=getattr(e, "field", None) or "deposit_status")
    if not result:
        raise AuroraException("Reservasi tidak ditemukan", code="NOT_FOUND", field="reservation_id")
    return ok_envelope(result)
