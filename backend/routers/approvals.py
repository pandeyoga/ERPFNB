"""/api/approvals router — cross-portal "My Approvals" queue + counts."""
from typing import Optional
from fastapi import APIRouter, Depends, Query
from pydantic import Field

from core.db import serialize
from core.exceptions import ForbiddenError, ValidationError, ok_envelope
from core.security import current_user, load_scoped, require_group_scope
from models.money_in import BodyIn, Id, Money, OptDate, Short, Text
from services import approval_service

router = APIRouter(prefix="/api/approvals", tags=["approvals"])


# P3 / G9 (audit data 2026-12-12 L-39 / S-21): body bermodel — field asing → 422, teks/id dibatasi & bukan objek.
# Kosakata (entity_type, action) tetap divalidasi di handler agar galat & kodenya sama dengan sebelumnya (400 + field).
class QuickActionIn(BodyIn):
    """POST /api/approvals/quick-action (MyApprovals, OwnerCockpit)."""
    entity_type: Optional[Short] = None
    entity_id: Optional[Id] = None
    action: Optional[Short] = Field(None, description="approve | reject")
    note: Optional[Text] = None
    reason: Optional[Text] = None
    low_funds_reason: Optional[Text] = Field(None, description="alasan tetap menyetujui walau saldo rekening kurang (M-019)")
    version: Optional[int] = Field(None, ge=0, description="ar_invoice_send: `version` baris antrean yang dilihat (M-473)")
    total_amount: Optional[Money] = Field(None, description="ar_invoice_send: nominal baris antrean yang dilihat")


class DelegationIn(BodyIn):
    """POST /api/approvals/delegations (ApprovalDelegations). Tanggal kosong = tidak dibatasi."""
    delegate_id: Optional[Id] = None
    entity_types: Optional[list[Short]] = Field(None, max_length=50, description="kosong = semua jenis dokumen")
    reason: Optional[Text] = None
    from_date: OptDate = None
    to_date: OptDate = None


# Logika antrean ada di services/_approval/queue.py (fungsi baca resmi, dipakai juga Beranda/Briefing/Digest/
# jadwal laporan). Nama lama di bawah dipertahankan untuk pemanggil yang sudah ada.
ENTITY_QUERY_PROFILES = approval_service.ENTITY_QUERY_PROFILES
_SELF_SERVICE_TYPES = approval_service.SELF_SERVICE_TYPES
_build_queue_for_user = approval_service.build_queue


@router.get("/queue")
async def my_queue(
    entity_type: Optional[str] = Query(default=None),
    entity_types: Optional[str] = Query(default=None, description="CSV of entity types"),
    min_amount: Optional[float] = Query(default=None, ge=0),
    outlet_only: bool = Query(default=False),
    page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(current_user),
):
    if entity_types:
        types = [s.strip() for s in entity_types.split(",") if s.strip()]
    elif entity_type:
        types = [entity_type]
    else:
        types = None
    items = await approval_service.build_queue(
        user,
        entity_types=types,
        min_amount=min_amount,
        outlet_only=outlet_only,
    )
    total = len(items)
    skip = (page - 1) * per_page
    return ok_envelope(await approval_service.attach_funds(items[skip:skip + per_page], user), {
        "page": page, "per_page": per_page, "total": total,
    })



@router.get("/pending")
async def pending_approvals_alias(
    entity_type: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(current_user),
):
    """Alias for /queue — backward compatibility."""
    return await my_queue(entity_type, None, None, False, page, per_page, user)


@router.get("/counts")
async def my_counts(
    entity_types: Optional[str] = Query(default=None, description="CSV of entity types"),
    min_amount: Optional[float] = Query(default=None, ge=0),
    outlet_only: bool = Query(default=False),
    user: dict = Depends(current_user),
):
    types = None
    if entity_types:
        types = [s.strip() for s in entity_types.split(",") if s.strip()]
    return ok_envelope(await approval_service.pending_counts(
        user,
        entity_types=types,
        min_amount=min_amount,
        outlet_only=outlet_only,
    ))


@router.post("/quick-action")
async def quick_action(body: QuickActionIn,
                        user: dict = Depends(current_user)):
    """Phase 11F \u2014 unified one-click approve/reject for any approval entity.

    Body: { entity_type, entity_id, action: 'approve'|'reject', note?, reason? }
    """
    et, eid, action = body.entity_type, body.entity_id, body.action
    note, low = body.note, body.low_funds_reason
    reason = body.reason if body.reason is not None else ""
    if et not in ENTITY_QUERY_PROFILES:
        raise ValidationError(f"entity_type tidak dikenal: {et}", field="entity_type")
    if not eid:
        raise ValidationError("entity_id wajib", field="entity_id")
    if action not in ("approve", "reject"):
        raise ValidationError("action harus 'approve' atau 'reject'", field="action")
    # SEC-05 / M-110: satu aturan dengan antrean, halaman dokumen & eksekusi (`_approval/authority.decide`). Urutannya:
    # bukan penyetuju jenis ini → 403; dokumen toko lain → 404 (S-09); lalu tahap yang sedang berjalan.
    if not await approval_service.may_approve_type(user, et):
        raise ForbiddenError("Anda bukan penyetuju dokumen jenis ini", code="INSUFFICIENT_PERMISSION")
    if ENTITY_QUERY_PROFILES[et].get("group_only"):
        require_group_scope(user, approval_service.QUEUE_ENTITY_LABELS[et])
    doc = await load_scoped(ENTITY_QUERY_PROFILES[et]["collection"], eid, user,
                            fields=approval_service.scope_fields(et), label=f"{et}")
    verdict = await approval_service.decide(et, serialize(doc), user, warn=False)
    if verdict["code"] not in (None, "NOT_PENDING") and not verdict["can_approve" if action == "approve" else "can_reject"]:
        raise ForbiddenError(verdict["reason"], code=verdict["code"])     # NOT_PENDING: pesan status dari service-nya

    if et == "purchase_request":
        from services import procurement_service
        if action == "approve":
            res = await procurement_service.approve_pr(eid, user=user, note=note)
        else:
            res = await procurement_service.reject_pr(eid, user=user, reason=reason)
    elif et == "purchase_order":
        from services import procurement_service
        if action == "approve":
            res = await procurement_service.approve_po(eid, user=user, note=note)
        else:
            res = await procurement_service.reject_po(eid, user=user, reason=reason)
    elif et == "stock_adjustment":
        from services import inventory_service
        if action == "approve":
            res = await inventory_service.approve_adjustment(eid, user=user, note=note)
        else:
            res = await inventory_service.reject_adjustment(eid, user=user, reason=reason)
    elif et == "employee_advance":
        from services import hr_service
        if action == "approve":
            res = await hr_service.approve_advance(eid, user=user, note=note)
        else:
            res = await hr_service.reject_advance(eid, user=user, reason=reason)
    elif et == "payment_request":
        if action == "approve":
            res = await approval_service.approve("payment_request", eid, user=user, note=note, low_funds_reason=low)
        else:
            res = await approval_service.reject("payment_request", eid, user=user, reason=reason)
    elif et == "budget":
        from services import budget_service
        if action == "approve":
            res = await budget_service.approve_budget(eid, user_id=user["id"])
        else:
            res = await budget_service.reject_budget(eid, body.reason if body.reason is not None else "Ditolak",
                                                     user_id=user["id"])
    elif et == "leave_request":
        if action == "approve":
            res = await approval_service.approve("leave_request", eid, user=user, note=note)
        else:
            res = await approval_service.reject("leave_request", eid, user=user, reason=reason)
    elif et in _SELF_SERVICE_TYPES:
        from services import self_service
        decide = self_service.decide_reimbursement if et == "reimbursement" else self_service.decide_overtime
        res = await decide(eid, user=user, approve=action == "approve",
                           note=note if action == "approve" else body.reason)
    elif et in ("cash_voucher", "fund_transfer"):
        from services import cash_bank_service as cb
        if et == "cash_voucher":
            res = await (cb.approve_voucher(eid, user=user, note=note, low_funds_reason=low) if action == "approve"
                         else cb.reject_voucher(eid, user=user, reason=body.reason))
        else:
            res = await (cb.approve_transfer(eid, user=user, note=note, low_funds_reason=low) if action == "approve"
                         else cb.reject_transfer(eid, user=user, reason=body.reason))
    elif et == "credit_note":
        from services import credit_note_service as cns
        res = await (cns.approve_note(eid, user=user, note=note, low_funds_reason=low) if action == "approve"
                     else cns.reject_note(eid, user=user, reason=body.reason))
    elif et == "petty_cash":
        from services import outlet_service
        res = await (outlet_service.approve_petty_cash(eid, user=user) if action == "approve"
                     else outlet_service.reject_petty_cash(eid, reason=reason, user=user))
    elif et == "urgent_purchase":
        from services import outlet_service
        res = await (outlet_service.approve_urgent_purchase(eid, user=user) if action == "approve"
                     else outlet_service.reject_urgent_purchase(eid, reason=reason, user=user))
    elif et == "ar_invoice_send":
        if action != "approve":
            raise ValidationError("Draf invoice tidak ditolak dari sini. Minta pembuatnya memperbaiki, atau ubah draf itu di "
                                  "Finance › Piutang (AR)", field="action")
        from services import _ar as ar_service
        res = await ar_service.send_invoice(eid, user_id=user["id"], user=user, version=body.version,
                                            total_amount=body.total_amount)
    elif et == "stock_opname":
        from services._inventory import opname_approval
        res = await (opname_approval.approve_opname(eid, user=user, note=note) if action == "approve"
                     else opname_approval.reject_opname(eid, user=user, reason=reason))
    elif et == "stock_waste":
        from services._inventory import store_waste
        res = await (store_waste.approve_waste(eid, user=user, note=note) if action == "approve"
                     else store_waste.reject_waste(eid, user=user, reason=reason))
    elif et == "transfer_shortage":
        from services._inventory import transfer_shortage
        res = await (transfer_shortage.approve_shortage(eid, user=user, note=note) if action == "approve"
                     else transfer_shortage.reject_shortage(eid, user=user, reason=reason))
    elif et == "gr_price_variance":
        if action != "approve":
            raise ValidationError("Selisih harga tidak ditolak dari sini. Selama belum disetujui, hutangnya tidak bisa dibayar. "
                                  "Minta vendor membetulkan invoicenya, atau batalkan penerimaan barang (GR) itu.", field="action")
        from services import procurement_service
        res = await procurement_service.approve_match_variance(eid, user=user, note=note or "")
    elif et == "payment_cancellation":
        from services._finance import payment_cancellation as pc
        res = await (pc.approve_cancellation(eid, user=user, note=note) if action == "approve"
                     else pc.reject_cancellation(eid, user=user, reason=body.reason))
    elif et == "service_charge":
        from services import hr_service
        res = await (hr_service.approve_service_charge(eid, user=user) if action == "approve"
                     else hr_service.reject_service_charge(eid, user=user, reason=reason))
    elif et == "incentive_run":
        from services import hr_service
        res = await (hr_service.approve_incentive(eid, user=user) if action == "approve"
                     else hr_service.reject_incentive(eid, user=user, reason=reason))
    elif et in ("stock_transfer", "ar_invoice"):
        if action == "approve":
            res = await approval_service.approve(et, eid, user=user, note=note)
        else:
            res = await approval_service.reject(et, eid, user=user, reason=reason)
    else:
        raise ValidationError(f"Quick action belum support {et}", field="entity_type")
    return ok_envelope({"action": action, "entity_type": et, "entity_id": eid, "result": res})


# ─────────────────────────────────────────────────────────────
# DELEGATION MANAGEMENT
# ─────────────────────────────────────────────────────────────

@router.get("/delegations")
async def list_my_delegations(
    role: str = Query("delegator", regex="^(delegator|delegate)$"),
    user: dict = Depends(current_user),
):
    """List my outgoing (delegator) or incoming (delegate) delegations."""
    if role == "delegator":
        items = await approval_service.list_delegations(delegator_id=user["id"])
    else:
        items = await approval_service.list_delegations(delegate_id=user["id"])
    return ok_envelope(items)


@router.post("/delegations")
async def create_delegation(
    body: DelegationIn,
    user: dict = Depends(current_user),
):
    doc = await approval_service.create_delegation(body.to_payload(), user_id=user["id"])
    return ok_envelope(doc)


@router.delete("/delegations/{delegation_id}")
async def revoke_delegation(delegation_id: str, user: dict = Depends(current_user)):
    await approval_service.revoke_delegation(delegation_id, user_id=user["id"])
    return ok_envelope({"revoked": True})


@router.get("/entity-types")
async def entity_types(_: dict = Depends(current_user)):
    """Return all configurable entity types."""
    return ok_envelope([
        {"value": k, "label": v}
        for k, v in approval_service.ENTITY_LABELS.items()
    ])
