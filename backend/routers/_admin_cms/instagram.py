"""Admin CMS sub-router: brand Instagram posts CRUD.

Auto-extracted from former monolithic admin_cms.py. Akses data lewat `services/cms/instagram.py` (P3 / G8).
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional

from core.exceptions import ok_envelope
from core.security import require_perm
from services.cms import instagram as cms_instagram

from routers._admin_cms._common import _ser

router = APIRouter()


class IGPostCreate(BaseModel):
    post_url: str
    image_url: str
    thumbnail_url: Optional[str] = None
    caption: str
    likes: int = 0
    comments: int = 0
    post_type: str = "photo"  # photo / video / reel / carousel
    is_pinned: bool = False
    posted_at: Optional[str] = None


class IGPostUpdate(BaseModel):
    caption: Optional[str] = None
    image_url: Optional[str] = None
    thumbnail_url: Optional[str] = None
    likes: Optional[int] = None
    comments: Optional[int] = None
    post_type: Optional[str] = None
    is_pinned: Optional[bool] = None
    active: Optional[bool] = None
    posted_at: Optional[str] = None


@router.get("/brands/{brand_id}/instagram")
async def get_brand_ig_posts(
    brand_id: str,
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """Get all IG posts for a brand (admin view, includes inactive)."""
    posts = await cms_instagram.list_brand_posts(brand_id)
    return ok_envelope([_ser(p) for p in posts])


@router.post("/brands/{brand_id}/instagram")
async def add_ig_post(
    brand_id: str,
    payload: IGPostCreate,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Add a new IG post for a brand (brand id atau kode)."""
    post = await cms_instagram.add_post(brand_id, payload.dict())
    if post is None:
        raise HTTPException(404, "Brand not found")
    return ok_envelope(_ser(post))


@router.put("/brands/{brand_id}/instagram/{post_id}")
async def update_ig_post(
    brand_id: str,
    post_id: str,
    payload: IGPostUpdate,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Update an IG post."""
    result = await cms_instagram.update_post(post_id, payload.dict(exclude_unset=True))
    if not result:
        raise HTTPException(404, "IG post not found")
    return ok_envelope(_ser(result))


@router.delete("/brands/{brand_id}/instagram/{post_id}")
async def delete_ig_post(
    brand_id: str,
    post_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Delete an IG post (nonaktifkan)."""
    if not await cms_instagram.deactivate_post(post_id):
        raise HTTPException(404, "IG post not found")
    return ok_envelope({"success": True, "id": post_id})


@router.patch("/brands/{brand_id}/instagram/{post_id}/pin")
async def toggle_pin_ig_post(
    brand_id: str,
    post_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Toggle pin status of an IG post."""
    result = await cms_instagram.toggle_pin(post_id)
    if result is None:
        raise HTTPException(404, "IG post not found")
    return ok_envelope(_ser(result))
