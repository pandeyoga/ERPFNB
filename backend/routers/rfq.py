"""RFQ (Request for Quotation) router — Sprint E.

Endpoints:
  GET  /api/rfq                           — list RFQs
  POST /api/rfq                           — create RFQ
  GET  /api/rfq/{rfq_id}                  — get detail
  PUT  /api/rfq/{rfq_id}                  — update
  POST /api/rfq/{rfq_id}/send             — mark as sent
  POST /api/rfq/{rfq_id}/quotes/{vid}     — upsert vendor quote
  DELETE /api/rfq/{rfq_id}/quotes/{vid}   — remove vendor quote
  GET  /api/rfq/{rfq_id}/compare          — get comparison matrix
  POST /api/rfq/{rfq_id}/accept/{vid}     — accept vendor -> create PO
  POST /api/rfq/{rfq_id}/cancel           — cancel RFQ
"""
from typing import Optional
from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope, AuroraException
from core.security import enforce_outlet_scope, load_scoped, require_perm, scoped_outlet_ids
from models.procurement_in import RfqCreateIn, RfqQuoteIn, RfqUpdateIn  # G9 (P3)
from services import rfq_service as svc

router = APIRouter(prefix="/api/rfq", tags=["rfq"])


async def _rfq_in_scope(rfq_id: str, user: dict) -> None:
    """S-09: RFQ toko di luar lingkup → 404 (RFQ tanpa toko = tingkat Group)."""
    await load_scoped("rfqs", rfq_id, user, label="RFQ", include_deleted=True)


@router.get("")
async def list_rfqs(
    status: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("procurement.rfq.read")),
):
    # SEC-07/S-09: lingkup toko pengguna (approver tingkat Group = mencakup semua toko → tanpa batas)
    outlet_ids = scoped_outlet_ids(user)
    items, meta = await svc.list_rfqs(status=status, outlet_ids=outlet_ids, search=search, page=page, per_page=per_page)
    return ok_envelope({"items": items, "meta": meta})


@router.post("")
async def create_rfq(
    body: RfqCreateIn,
    user: dict = Depends(require_perm("procurement.rfq.create")),
):
    payload = body.to_payload()
    if payload.get("outlet_id"):
        enforce_outlet_scope(user, payload["outlet_id"])  # S-09: sama dengan PUT
    rfq = await svc.create_rfq(payload, user)
    return ok_envelope(rfq)


@router.get("/{rfq_id}")
async def get_rfq(
    rfq_id: str,
    user: dict = Depends(require_perm("procurement.rfq.read")),
):
    await _rfq_in_scope(rfq_id, user)
    rfq = await svc.get_rfq(rfq_id)
    if not rfq:
        raise AuroraException('RFQ not found', code='NOT_FOUND', field='rfq_id')
    return ok_envelope(rfq)


@router.put("/{rfq_id}")
async def update_rfq(
    rfq_id: str,
    body: RfqUpdateIn,
    user: dict = Depends(require_perm("procurement.rfq.create")),
):
    await _rfq_in_scope(rfq_id, user)
    payload = body.to_payload()
    if payload.get("outlet_id"):
        enforce_outlet_scope(user, payload["outlet_id"])
    rfq = await svc.update_rfq(rfq_id, payload)
    if not rfq:
        raise AuroraException('RFQ not found', code='NOT_FOUND', field='rfq_id')
    return ok_envelope(rfq)


@router.post("/{rfq_id}/send")
async def send_rfq(
    rfq_id: str,
    user: dict = Depends(require_perm("procurement.rfq.create")),
):
    await _rfq_in_scope(rfq_id, user)
    rfq = await svc.update_rfq(rfq_id, {"status": "sent"})
    if not rfq:
        raise AuroraException('RFQ not found', code='NOT_FOUND', field='rfq_id')
    return ok_envelope(rfq)


@router.post("/{rfq_id}/quotes/{vendor_id}")
async def upsert_quote(
    rfq_id: str,
    vendor_id: str,
    body: RfqQuoteIn,
    user: dict = Depends(require_perm("procurement.rfq.create")),
):
    await _rfq_in_scope(rfq_id, user)
    rfq = await svc.upsert_quote(rfq_id, vendor_id, body.to_payload())
    if not rfq:
        raise AuroraException('RFQ not found', code='NOT_FOUND', field='rfq_id')
    # Penawaran RFQ = penawaran supplier yang berlaku (Sourcing) — dibandingkan dengan acuan & supplier lain
    quote = next((q for q in rfq.get("quotes", []) if q.get("vendor_id") == vendor_id), None)
    if quote:
        from services import sourcing_service
        await sourcing_service.offers_from_rfq_quote(rfq, quote, user=user)
    return ok_envelope(rfq)


@router.get("/{rfq_id}/compare")
async def get_compare(
    rfq_id: str,
    user: dict = Depends(require_perm("procurement.rfq.read")),
):
    await _rfq_in_scope(rfq_id, user)
    matrix = await svc.get_compare_matrix(rfq_id)
    if not matrix:
        raise AuroraException('RFQ not found', code='NOT_FOUND', field='rfq_id')
    return ok_envelope(matrix)


@router.post("/{rfq_id}/accept/{vendor_id}")
async def accept_quote(
    rfq_id: str,
    vendor_id: str,
    allow_incomplete: bool = Query(False, description="Terima walau ada barang yang tidak ditawar (barang itu tidak ikut ke PO)"),
    user: dict = Depends(require_perm("procurement.rfq.create")),
):
    await _rfq_in_scope(rfq_id, user)
    result = await svc.accept_quote(rfq_id, vendor_id, user, allow_incomplete=allow_incomplete)
    if not result:
        raise AuroraException('RFQ or quote not found', code='NOT_FOUND', field='vendor_id')
    return ok_envelope(result)


@router.post("/{rfq_id}/cancel")
async def cancel_rfq(
    rfq_id: str,
    user: dict = Depends(require_perm("procurement.rfq.create")),
):
    await _rfq_in_scope(rfq_id, user)
    rfq = await svc.update_rfq(rfq_id, {"status": "cancelled"})
    if not rfq:
        raise AuroraException('RFQ not found', code='NOT_FOUND', field='rfq_id')
    return ok_envelope(rfq)
