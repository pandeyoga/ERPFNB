"""Admin CMS sub-router: Outlets CRUD.

Auto-extracted from former monolithic admin_cms.py. Akses data lewat `services/cms/content.py` (P3 / G8).
"""
from fastapi import APIRouter, Depends, Query
from typing import Optional

from core.exceptions import ok_envelope
from core.security import require_perm
from models.public_content import (
    CreateOutletRequest, UpdateOutletRequest,
)
from services.cms import content as cms_content


router = APIRouter()


@router.get("/outlets")
async def admin_list_outlets(
    status: Optional[str] = Query(None),
    brand_id: Optional[str] = Query(None),
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """Admin: List all outlets."""
    return ok_envelope(await cms_content.list_outlets(status, brand_id))


@router.post("/outlets")
async def admin_create_outlet(
    payload: CreateOutletRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Create new outlet."""
    outlet_id = await cms_content.create_outlet(payload.dict())
    return ok_envelope({"id": outlet_id, "message": "Outlet created successfully"})


@router.put("/outlets/{outlet_id}")
async def admin_update_outlet(
    outlet_id: str,
    payload: UpdateOutletRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Update outlet."""
    if not await cms_content.update_outlet(outlet_id, payload.dict(exclude_unset=True)):
        return ok_envelope({"message": "No changes"})
    return ok_envelope({"message": "Outlet updated successfully"})


@router.delete("/outlets/{outlet_id}")
async def admin_delete_outlet(
    outlet_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Soft delete outlet."""
    await cms_content.delete_outlet(outlet_id)
    return ok_envelope({"message": "Outlet deleted successfully"})


@router.post("/outlets/{outlet_id}/clone")
async def admin_clone_outlet(
    outlet_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Clone outlet as new draft."""
    cloned = await cms_content.clone_outlet(outlet_id)
    return ok_envelope({"id": cloned["id"], "name": cloned["name"], "message": "Outlet berhasil di-clone sebagai Draft"})
