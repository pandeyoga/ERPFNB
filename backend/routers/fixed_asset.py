"""Fixed Asset router — Sprint B (fixed router ordering, added per-asset depreciation).

Endpoints:
  GET    /api/assets/acquisition-accounts — pilihan akun lawan jurnal perolehan
  GET    /api/assets/categories          — list asset categories
  GET    /api/assets/register            — asset register report
  POST   /api/assets/depreciation/post   — post depreciation for ALL assets
  GET    /api/assets                     — list assets
  POST   /api/assets                     — create asset
  GET    /api/assets/{asset_id}          — get asset detail
  PUT    /api/assets/{asset_id}          — update asset
  DELETE /api/assets/{asset_id}          — soft delete
  GET    /api/assets/{asset_id}/schedule — depreciation schedule
  POST   /api/assets/{asset_id}/depreciation/post — post dep for single asset
  POST   /api/assets/{asset_id}/acquisition — catat perolehan (jurnal) untuk aset yang tersimpan tanpa jurnal
  POST   /api/assets/{asset_id}/dispose  — dispose asset
  POST   /api/assets/{asset_id}/revalue  — revalue asset

NOTE: Static paths (/categories, /register, /depreciation/post) MUST be defined
before dynamic paths (/{asset_id}) to avoid Starlette path shadowing.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope, AuroraException
from core.security import (current_user, enforce_outlet_scope, load_scoped, require_any_perm, require_perm,
                           resolve_outlet_filter, scoped_outlet_ids)
from services import fixed_asset_service
from models.fixed_asset import ASSET_CATEGORIES, DEP_METHODS
from models.money_in import (AssetAcquisitionIn, AssetCreateIn, AssetDisposeIn, AssetRevalueIn, AssetUpdateIn,  # G9: body bermodel
                             DepreciationPostIn)

router = APIRouter(prefix="/api/assets", tags=["fixed_assets"])


# ── Static routes (MUST be before /{asset_id}) ────────────────────────────────────────

@router.get("/categories")
async def get_asset_categories(user: dict = Depends(current_user)):
    """Return asset categories and depreciation methods."""
    return ok_envelope({
        "categories": ASSET_CATEGORIES,
        "dep_methods": DEP_METHODS,
    })


@router.get("/acquisition-accounts")
async def get_acquisition_accounts(user: dict = Depends(require_any_perm("finance.asset.create", "finance.asset.dispose"))):
    """Pilihan akun lawan jurnal perolehan per cara perolehan (rekening kas/bank, hutang, modal/saldo awal)."""
    return ok_envelope(await fixed_asset_service.acquisition_accounts(outlet_ids=scoped_outlet_ids(user)))


@router.get("/register")
async def get_asset_register(
    outlet_id: Optional[str] = Query(None),
    location: Optional[str] = Query(None),
    user: dict = Depends(require_perm("finance.asset.read")),
):
    """Asset register report grouped by outlet/location."""
    result = await fixed_asset_service.get_asset_register(outlet_ids=resolve_outlet_filter(user, outlet_id))
    return ok_envelope(result)


@router.post("/depreciation/post")
async def post_depreciation_all(
    body: DepreciationPostIn,
    user: dict = Depends(require_perm("finance.asset.depreciate")),
):
    """Post depreciation for ALL active depreciable assets for a given period (`period` YYYY-MM)."""
    result = await fixed_asset_service.post_all_depreciation(body.period, user_id=user["id"])
    return ok_envelope(result)


# ── Collection endpoints ───────────────────────────────────────────────────────────

@router.get("")
async def list_assets(
    category: Optional[str] = Query(None),
    outlet_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_perm("finance.asset.read")),
):
    """List fixed assets with filters."""
    items, meta = await fixed_asset_service.list_assets(
        category=category,
        outlet_ids=resolve_outlet_filter(user, outlet_id),  # akses user + konteks brand (core/scope.py)
        status=status,
        page=page,
        per_page=per_page,
    )
    return ok_envelope({"items": items, "meta": meta})


@router.post("")
async def create_asset(
    body: AssetCreateIn,
    user: dict = Depends(require_perm("finance.asset.create")),
):
    """Aset baru (+ JE perolehan bila `acquisition_credit_id` diisi: langsung hanya dengan izin finance.sod.override, selain
    itu diajukan dan diposting orang lain)."""
    if body.outlet_id:
        enforce_outlet_scope(user, body.outlet_id)
    asset = await fixed_asset_service.create_asset(body.to_payload(), user_id=user["id"], user=user)
    return ok_envelope(asset)


# ── Asset-level endpoints (dynamic — keep after static routes) ─────────────────────────

async def _asset_in_scope(asset_id: str, user: dict) -> None:
    """S-09: aset toko di luar lingkup → 404 (aset tanpa toko = tingkat Group). Hanya cek lingkup (area W1)."""
    await load_scoped("fixed_assets", asset_id, user, label="Aset")


@router.get("/{asset_id}")
async def get_asset(
    asset_id: str,
    user: dict = Depends(require_perm("finance.asset.read")),
):
    """Get asset detail."""
    await _asset_in_scope(asset_id, user)
    asset = await fixed_asset_service.get_asset(asset_id)
    if not asset:
        raise AuroraException('Asset not found', code='ASSET_NOT_FOUND', field='asset_id')
    return ok_envelope(asset)


@router.put("/{asset_id}")
async def update_asset(
    asset_id: str,
    body: AssetUpdateIn,
    user: dict = Depends(require_perm("finance.asset.update")),
):
    """Update asset metadata (name, location, outlet, notes)."""
    await _asset_in_scope(asset_id, user)
    payload = body.to_payload()
    if "outlet_id" in payload:                          # "" = pindah ke Pusat (hanya pengguna tingkat Group)
        payload["outlet_id"] = payload["outlet_id"] or None
        enforce_outlet_scope(user, payload["outlet_id"])
    asset = await fixed_asset_service.update_asset(asset_id, payload, user_id=user["id"])
    if not asset:
        raise AuroraException('Asset not found', code='ASSET_NOT_FOUND', field='asset_id')
    return ok_envelope(asset)


@router.post("/{asset_id}/acquisition")
async def record_asset_acquisition(
    asset_id: str,
    body: AssetAcquisitionIn,
    user: dict = Depends(require_perm("finance.asset.create")),
):
    """Catat jurnal perolehan aset yang tersimpan tanpa jurnal, atau tandai sudah dicatat di dokumen lain."""
    await _asset_in_scope(asset_id, user)
    return ok_envelope(await fixed_asset_service.record_acquisition(asset_id, body.to_payload(), user_id=user["id"],
                                                                   user=user))


@router.delete("/{asset_id}")
async def delete_asset(
    asset_id: str,
    user: dict = Depends(require_perm("finance.asset.delete")),
):
    """Soft delete asset."""
    await _asset_in_scope(asset_id, user)
    await fixed_asset_service.delete_asset(asset_id)
    return ok_envelope({"message": "Asset deleted"})


@router.get("/{asset_id}/schedule")
async def get_depreciation_schedule(
    asset_id: str,
    months: int = Query(60, ge=1, le=360),
    user: dict = Depends(require_perm("finance.asset.read")),
):
    """Get depreciation schedule for asset."""
    await _asset_in_scope(asset_id, user)
    asset = await fixed_asset_service.get_asset(asset_id)
    if not asset:
        raise AuroraException('Asset not found', code='ASSET_NOT_FOUND', field='asset_id')
    schedule = fixed_asset_service.build_depreciation_schedule(asset, months)
    return ok_envelope({"asset_id": asset_id, "schedule": schedule})


@router.post("/{asset_id}/depreciation/post")
async def post_depreciation_single(
    asset_id: str,
    body: DepreciationPostIn,
    user: dict = Depends(require_perm("finance.asset.depreciate")),
):
    """Post depreciation for a SINGLE asset for a given period (`period` YYYY-MM, idempotent)."""
    period = body.period
    await _asset_in_scope(asset_id, user)
    asset = await fixed_asset_service.get_asset(asset_id)
    if not asset:
        raise AuroraException('Asset not found', code='ASSET_NOT_FOUND', field='asset_id')
    result = await fixed_asset_service.post_depreciation(
        asset_id=asset_id,
        period=period,
        user_id=user["id"],
    )
    if result is None:  # P0-4: jangan tampilkan "berhasil" bila tidak ada jurnal penyusutan
        raise AuroraException(f"Tidak ada penyusutan untuk aset ini pada {period} (aset tidak aktif, dibeli sesudah bulan "
                              "itu, atau nilai buku sudah = nilai residu)", code="NO_DEPRECIATION", status_code=409,
                              field="period")
    return ok_envelope(result)


@router.post("/{asset_id}/dispose")
async def dispose_asset(
    asset_id: str,
    body: AssetDisposeIn,
    user: dict = Depends(require_perm("finance.asset.dispose")),
):
    """Dispose asset (calculate gain/loss, post JE).
    
    Payload:
      disposal_date: str (YYYY-MM-DD)
      disposal_proceeds (or disposal_amount): float (proceeds from sale, 0 if scrapped)
      bank_account_id: str (opsional — rekening penerima hasil; default akun bank_default di Pemetaan Akun)
      notes: str
    """
    await _asset_in_scope(asset_id, user)
    proceeds = body.disposal_proceeds if body.disposal_proceeds is not None else body.disposal_amount
    result = await fixed_asset_service.dispose_asset(
        asset_id=asset_id,
        payload={
            "disposal_date": body.disposal_date,
            "disposal_proceeds": proceeds or 0,
            "bank_account_id": body.bank_account_id,
            "notes": body.notes,
        },
        user_id=user["id"],
    )
    return ok_envelope(result)


@router.post("/{asset_id}/revalue")
async def revalue_asset(
    asset_id: str,
    body: AssetRevalueIn,
    user: dict = Depends(require_perm("finance.asset.revalue")),
):
    """Revalue asset (post revaluation JE).
    
    Payload:
      revaluation_date: str (YYYY-MM-DD)
      new_fair_value (or new_cost): float
      notes: str
    """
    await _asset_in_scope(asset_id, user)
    result = await fixed_asset_service.revalue_asset(
        asset_id=asset_id,
        payload={
            "revaluation_date": body.revaluation_date,
            "new_fair_value": body.new_fair_value if body.new_fair_value is not None else (body.new_cost or 0),
            "notes": body.notes,
        },
        user_id=user["id"],
    )
    return ok_envelope(result)
