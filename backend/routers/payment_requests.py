"""/api/finance/payment-requests router — weekly payment approval workflow."""
from typing import Optional
from fastapi import APIRouter, Depends, Query

from core.exceptions import AuroraException, ok_envelope
from core.security import load_scoped, require_perm, scoped_outlet_ids
from services import payment_request_service

router = APIRouter(prefix="/api/finance/payment-requests", tags=["finance-payment-requests"])


def _retired() -> None:
    """P0-04/SSOT-02: legacy module retired — single payment state machine lives in /api/finance/payments.
    Endpoint tulis yang dipensiunkan tidak membaca body (P3/G9: parameter `dict` yang tak terpakai dihapus → selalu 410)."""
    raise AuroraException(
        "Modul Payment Request lama sudah dipensiunkan. Gunakan /api/finance/payments (Payments).",
        code="ENDPOINT_RETIRED", status_code=410,
    )


@router.post("")
async def create_pr(
    user: dict = Depends(require_perm("finance.payment_request.create")),
):
    """Create new Payment Request (draft)."""
    _retired()


@router.get("")
async def list_prs(
    status: Optional[str] = None,
    period_week: Optional[str] = None,
    brand_id: Optional[str] = None,
    outlet_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("finance.payment_request.read")),
):
    """List Payment Requests with filters."""
    items, meta = await payment_request_service.list_payment_requests(
        status=status,
        period_week=period_week,
        brand_id=brand_id,
        outlet_id=outlet_id,
        date_from=date_from,
        date_to=date_to,
        page=page,
        per_page=per_page,
        outlet_ids=scoped_outlet_ids(user),   # P1-16
    )
    return ok_envelope(items, meta)


@router.get("/{pr_id}")
async def get_pr(
    pr_id: str,
    user: dict = Depends(require_perm("finance.payment_request.read")),
):
    """Get PR detail."""
    await load_scoped("payment_requests", pr_id, user, label="Payment Request")  # P1-16: di luar lingkup = 404
    return ok_envelope(await payment_request_service.get_payment_request(pr_id))


@router.post("/{pr_id}/submit")
async def submit_pr(
    pr_id: str,
    user: dict = Depends(require_perm("finance.payment_request.submit")),
):
    """Submit PR for approval."""
    _retired()


@router.post("/{pr_id}/approve")
async def approve_pr(
    pr_id: str,
    user: dict = Depends(require_perm("finance.payment_request.approve")),
):
    """Approve PR."""
    _retired()


@router.post("/{pr_id}/reject")
async def reject_pr(
    pr_id: str,
    user: dict = Depends(require_perm("finance.payment_request.approve")),
):
    """Reject PR."""
    _retired()


@router.post("/{pr_id}/mark-paid")
async def mark_paid(
    pr_id: str,
    user: dict = Depends(require_perm("finance.payment_request.mark_paid")),
):
    """Mark PR as paid after payment execution."""
    _retired()


@router.get("/helpers/open-ap")
async def get_open_ap(
    brand_id: Optional[str] = None,
    outlet_id: Optional[str] = None,
    vendor_id: Optional[str] = None,
    user: dict = Depends(require_perm("finance.payment_request.read")),
):
    """Get list of open AP items untuk dipilih dalam PR."""
    _retired()
