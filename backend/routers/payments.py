"""/api/finance/payments router — PAY workflow endpoints."""
from typing import Optional

from fastapi import APIRouter, Body, Depends, Query

from core.exceptions import ok_envelope
from core.security import enforce_outlet_scope, require_perm
from models.money_in import (MoneyOutApproveIn, PaymentCreateIn, PaymentMarkPaidIn, PaymentUpdateIn,  # P1-10/P3 G9: body bermodel
                             ReasonIn)
from services import approval_service, payment_service

router = APIRouter(prefix="/api/finance/payments", tags=["finance-payments"])


@router.get("/kpi")
async def kpi(user: dict = Depends(require_perm("finance.ap.read"))):
    return ok_envelope(await payment_service.payments_kpi())


@router.get("/unpaid-grs")
async def unpaid_grs(user: dict = Depends(require_perm("finance.ap.read"))):
    return ok_envelope(await payment_service.list_unpaid_grs())


@router.get("")
async def list_payments(
    status: Optional[str] = None,
    payee_type: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    search: Optional[str] = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("finance.ap.read")),
):
    items, meta = await payment_service.list_payments(
        status=status, payee_type=payee_type,
        date_from=date_from, date_to=date_to, search=search,
        page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.get("/{pay_id}")
async def get_payment(pay_id: str,
                      user: dict = Depends(approval_service.require_reader_or_approver("payment_request", "finance.ap.read"))):
    return ok_envelope(await payment_service.get_payment(pay_id, user=user))


@router.post("")
async def create_payment(body: PaymentCreateIn,
                        user: dict = Depends(require_perm("finance.payment.create"))):
    if body.outlet_id:      # M-018: biaya hanya boleh dibebankan ke toko dalam lingkup pembuat
        enforce_outlet_scope(user, body.outlet_id)
    return ok_envelope(await payment_service.create_payment(body.to_payload(), user=user))


@router.patch("/{pay_id}")
async def update_payment(pay_id: str, body: PaymentUpdateIn,
                         user: dict = Depends(require_perm("finance.payment.create"))):
    if body.outlet_id:
        enforce_outlet_scope(user, body.outlet_id)
    return ok_envelope(await payment_service.update_payment(pay_id, body.to_payload(), user=user))


@router.post("/{pay_id}/submit")
async def submit_payment(pay_id: str,
                          user: dict = Depends(require_perm("finance.payment.create"))):
    return ok_envelope(await payment_service.submit_payment(pay_id, user=user))


@router.post("/{pay_id}/approve")
async def approve_payment(pay_id: str, body: Optional[MoneyOutApproveIn] = Body(None),
                           user: dict = Depends(approval_service.require_approver("payment_request"))):
    return ok_envelope(await approval_service.approve(
        "payment_request", pay_id, user=user, note=body.note if body else None,
        low_funds_reason=body.low_funds_reason if body else None,
    ))


@router.post("/{pay_id}/reject")
async def reject_payment(pay_id: str, body: ReasonIn,
                          user: dict = Depends(approval_service.require_approver("payment_request"))):
    return ok_envelope(await approval_service.reject(
        "payment_request", pay_id, user=user, reason=body.reason or "",
    ))


@router.post("/{pay_id}/mark-paid")
async def mark_paid(pay_id: str, body: Optional[PaymentMarkPaidIn] = Body(None),
                     user: dict = Depends(require_perm("finance.payment.mark_paid"))):
    return ok_envelope(await payment_service.mark_paid(pay_id, body.to_payload() if body else {}, user=user))


@router.post("/{pay_id}/cancel")
async def cancel_payment(pay_id: str, body: ReasonIn,
                          user: dict = Depends(require_perm("finance.payment.create"))):
    return ok_envelope(await payment_service.cancel_payment(
        pay_id, user=user, reason=body.reason or "",
    ))
