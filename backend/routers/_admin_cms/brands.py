"""Admin CMS sub-router: Brands CRUD.

Auto-extracted from former monolithic admin_cms.py. Akses data lewat `services/cms/content.py` (P3 / G8).
"""
from fastapi import APIRouter, Depends, Query
from typing import Optional

from core.exceptions import ok_envelope
from core.security import require_perm
from models.public_content import (
    CreateBrandRequest, UpdateBrandRequest,
)
from services.cms import content as cms_content


router = APIRouter()


@router.get("/brands")
async def admin_list_brands(
    status: Optional[str] = Query(None),
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """Admin: List all brands (including drafts)."""
    return ok_envelope(await cms_content.list_brands(status))


@router.post("/brands")
async def admin_create_brand(
    payload: CreateBrandRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Create new brand."""
    brand_id = await cms_content.create_brand(payload.dict())
    return ok_envelope({"id": brand_id, "message": "Brand created successfully"})


@router.put("/brands/{brand_id}")
async def admin_update_brand(
    brand_id: str,
    payload: UpdateBrandRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Update brand (snapshot versi dibuat sebelum diubah)."""
    changed = await cms_content.update_brand(brand_id, payload.dict(exclude_unset=True),
                                             saved_by=user.get("email", "system"))
    if not changed:
        return ok_envelope({"message": "No changes"})
    return ok_envelope({"message": "Brand updated successfully"})


@router.delete("/brands/{brand_id}")
async def admin_delete_brand(
    brand_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Soft delete brand."""
    await cms_content.delete_brand(brand_id)
    return ok_envelope({"message": "Brand deleted successfully"})


@router.post("/brands/{brand_id}/clone")
async def admin_clone_brand(
    brand_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Clone a brand as a new draft (copy all fields, reset status/schedule)."""
    cloned = await cms_content.clone_brand(brand_id)
    return ok_envelope({"id": cloned["id"], "name": cloned["name"], "message": "Brand berhasil di-clone sebagai Draft"})
