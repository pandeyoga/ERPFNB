"""/api/finance/payment-run-templates router."""
from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope
from core.security import enforce_outlet_scope, require_perm, require_any_perm
from models.money_in import (PaymentRunTemplateApplyIn, PaymentRunTemplateCreateIn,  # P3/G9: body bermodel
                             PaymentRunTemplateUpdateIn)
from services import payment_run_templates_service

router = APIRouter(prefix="/api/finance/payment-run-templates", tags=["finance-payment-run-templates"])

READ_PERM = "finance.ap.read"
WRITE_PERM = "finance.payment.create"
APPROVE_PERM = "finance.payment.approve"


def _check_stores(user: dict, body) -> None:
    """M-018: item hanya boleh dibebankan ke toko dalam lingkup pengguna (sama dengan Payment)."""
    for it in body.items or []:
        if it.outlet_id:
            enforce_outlet_scope(user, it.outlet_id)


@router.get("")
async def list_templates(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm(READ_PERM)),
):
    items, meta = await payment_run_templates_service.list_templates(page=page, per_page=per_page)
    return ok_envelope(items, meta)


@router.post("")
async def create_template(
    body: PaymentRunTemplateCreateIn,
    user: dict = Depends(require_perm(WRITE_PERM)),
):
    _check_stores(user, body)
    tmpl = await payment_run_templates_service.create_template(body.to_payload(), user=user)
    return ok_envelope(tmpl)


@router.get("/{tmpl_id}")
async def get_template(tmpl_id: str, user: dict = Depends(require_perm(READ_PERM))):
    tmpl = await payment_run_templates_service.get_template(tmpl_id)
    return ok_envelope(tmpl)


@router.patch("/{tmpl_id}")
async def update_template(
    tmpl_id: str,
    body: PaymentRunTemplateUpdateIn,
    user: dict = Depends(require_perm(WRITE_PERM)),
):
    _check_stores(user, body)
    tmpl = await payment_run_templates_service.update_template(tmpl_id, body.to_payload(), user=user)
    return ok_envelope(tmpl)


@router.delete("/{tmpl_id}")
async def delete_template(
    tmpl_id: str,
    user: dict = Depends(require_any_perm(APPROVE_PERM, WRITE_PERM)),
):
    await payment_run_templates_service.delete_template(tmpl_id, user=user)
    return ok_envelope({"deleted": tmpl_id})


@router.post("/{tmpl_id}/apply")
async def apply_template(
    tmpl_id: str,
    body: PaymentRunTemplateApplyIn,
    user: dict = Depends(require_any_perm(APPROVE_PERM, WRITE_PERM)),
):
    """Apply template: creates Payment Requests + draft Payment Run."""
    result = await payment_run_templates_service.apply_template(tmpl_id, body.to_payload(), user=user)
    return ok_envelope(result)
