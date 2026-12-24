"""/api/outlet/kdo, /bdo, /fdo dan /daily-orders/{id} — pesanan harian dapur/bar/floor.

These are thin wrappers over the procurement PR engine, scoped to outlet and
with fixed source. Satu pesanan (buka, ubah draf, ajukan, batalkan — M-127/M-217) lewat `/daily-orders/{id}`: izin jenisnya
(kdo/bdo/fdo) dan lingkup toko diperiksa `kdo_bdo_service` terhadap dokumennya.
"""
from typing import Optional

from fastapi import APIRouter, Body, Depends, Query

from core.exceptions import ok_envelope
from core.scope import narrow_to_brand
from core.security import require_any_perm, require_perm
from models.procurement_in import PrUpdateIn, PurchaseRequestIn, ReasonIn  # G9 (P3): baris KDO/BDO/FDO = baris PR
from services import kdo_bdo_service


def _scoped(user: dict, outlet_id):
    """CTL-12: restricted users only see their outlets; outlet_id must be in scope."""
    from core.security import enforce_outlet_scope, scoped_outlet_ids
    if outlet_id:  # filter opsional; kosong = semua toko dalam lingkup (S-09: enforce kini fail-closed)
        enforce_outlet_scope(user, outlet_id)
        return narrow_to_brand([outlet_id])
    scope = scoped_outlet_ids(user)
    return narrow_to_brand(scope if scope is not None else None)  # konteks brand (core/scope.py)


router = APIRouter(prefix="/api/outlet", tags=["kdo-bdo"])


# ---------- KDO (Kitchen Daily Order) ----------

@router.get("/kdo")
async def list_kdo(
    outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("outlet.kdo.create")),
):
    outlet_ids = _scoped(user, outlet_id)
    items, meta = await kdo_bdo_service.list_kdo_bdo(
        kind="kdo", outlet_ids=outlet_ids, status=status,
        date_from=date_from, date_to=date_to, page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.post("/kdo")
async def create_kdo(body: PurchaseRequestIn,
                     user: dict = Depends(require_perm("outlet.kdo.create"))):
    return ok_envelope(await kdo_bdo_service.create(body.to_payload(), kind="kdo", user=user))


@router.get("/kdo/favorites")
async def kdo_favorites(
    outlet_id: str = Query(...),
    limit: int = Query(12, ge=1, le=50),
    user: dict = Depends(require_perm("outlet.kdo.create")),
):
    return ok_envelope(await kdo_bdo_service.favorites(
        outlet_id=outlet_id, kind="kdo", limit=limit,
    ))


# ---------- BDO (Bar Daily Order) ----------

@router.get("/bdo")
async def list_bdo(
    outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("outlet.bdo.create")),
):
    outlet_ids = _scoped(user, outlet_id)
    items, meta = await kdo_bdo_service.list_kdo_bdo(
        kind="bdo", outlet_ids=outlet_ids, status=status,
        date_from=date_from, date_to=date_to, page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.post("/bdo")
async def create_bdo(body: PurchaseRequestIn,
                     user: dict = Depends(require_perm("outlet.bdo.create"))):
    return ok_envelope(await kdo_bdo_service.create(body.to_payload(), kind="bdo", user=user))


@router.get("/bdo/favorites")
async def bdo_favorites(
    outlet_id: str = Query(...),
    limit: int = Query(12, ge=1, le=50),
    user: dict = Depends(require_perm("outlet.bdo.create")),
):
    return ok_envelope(await kdo_bdo_service.favorites(
        outlet_id=outlet_id, kind="bdo", limit=limit,
    ))


# ---------- FDO (Floor Daily Order) ----------

@router.get("/fdo")
async def list_fdo(
    outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("outlet.fdo.create")),
):
    outlet_ids = _scoped(user, outlet_id)
    items, meta = await kdo_bdo_service.list_kdo_bdo(
        kind="fdo", outlet_ids=outlet_ids, status=status,
        date_from=date_from, date_to=date_to, page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.post("/fdo")
async def create_fdo(body: PurchaseRequestIn,
                     user: dict = Depends(require_perm("outlet.fdo.create"))):
    return ok_envelope(await kdo_bdo_service.create(body.to_payload(), kind="fdo", user=user))


@router.get("/fdo/favorites")
async def fdo_favorites(
    outlet_id: str = Query(...),
    limit: int = Query(12, ge=1, le=50),
    user: dict = Depends(require_perm("outlet.fdo.create")),
):
    return ok_envelope(await kdo_bdo_service.favorites(
        outlet_id=outlet_id, kind="fdo", limit=limit,
    ))


# ---------- Satu pesanan (KDO/BDO/FDO) ----------

_any_order = require_any_perm("outlet.kdo.create", "outlet.bdo.create", "outlet.fdo.create")


@router.get("/daily-orders/{id_}")
async def order_detail(id_: str, user: dict = Depends(_any_order)):
    return ok_envelope(await kdo_bdo_service.get_order(id_, user=user))


@router.put("/daily-orders/{id_}")
async def update_order(id_: str, body: PrUpdateIn, user: dict = Depends(_any_order)):
    return ok_envelope(await kdo_bdo_service.update(id_, body.to_payload(), user=user))


@router.post("/daily-orders/{id_}/submit")
async def submit_order(id_: str, user: dict = Depends(_any_order)):
    return ok_envelope(await kdo_bdo_service.submit(id_, user=user))


@router.post("/daily-orders/{id_}/cancel")
async def cancel_order(id_: str, body: Optional[ReasonIn] = Body(None), user: dict = Depends(_any_order)):
    return ok_envelope(await kdo_bdo_service.cancel(id_, user=user, reason=body.reason if body else None))
