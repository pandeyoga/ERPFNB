"""Admin CMS sub-router: Menu Items CRUD.

Auto-extracted from former monolithic admin_cms.py. Akses data lewat `services/cms/content.py` (P3 / G8).
"""
from fastapi import APIRouter, Depends, Query
from typing import Optional

from core.exceptions import ok_envelope
from core.security import require_perm
from models.public_content import (
    CreateMenuItemRequest, UpdateMenuItemRequest,
)
from services.cms import content as cms_content


router = APIRouter()


@router.get("/menu")
async def admin_list_menu_items(
    brand_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """Admin: List all menu items."""
    return ok_envelope(await cms_content.list_menu_items(brand_id, status))


@router.post("/menu")
async def admin_create_menu_item(
    payload: CreateMenuItemRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Create new menu item."""
    menu_id = await cms_content.create_menu_item(payload.dict())
    return ok_envelope({"id": menu_id, "message": "Menu item created successfully"})


@router.put("/menu/{menu_id}")
async def admin_update_menu_item(
    menu_id: str,
    payload: UpdateMenuItemRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Update menu item."""
    if not await cms_content.update_menu_item(menu_id, payload.dict(exclude_unset=True)):
        return ok_envelope({"message": "No changes"})
    return ok_envelope({"message": "Menu item updated successfully"})


@router.delete("/menu/{menu_id}")
async def admin_delete_menu_item(
    menu_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Soft delete menu item."""
    await cms_content.delete_menu_item(menu_id)
    return ok_envelope({"message": "Menu item deleted successfully"})


@router.post("/menu/{menu_id}/clone")
async def admin_clone_menu_item(
    menu_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Clone menu item as new draft."""
    cloned = await cms_content.clone_menu_item(menu_id)
    return ok_envelope({"id": cloned["id"], "name": cloned["name"],
                        "message": "Menu item berhasil di-clone sebagai Draft"})
