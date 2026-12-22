"""Admin CMS sub-router: News CRUD.

Auto-extracted from former monolithic admin_cms.py. Akses data lewat `services/cms/content.py` (P3 / G8); HTML konten
disanitasi di service (A15 / SEC-010).
"""
from fastapi import APIRouter, Depends, Query
from typing import Optional

from core.exceptions import ok_envelope
from core.security import require_perm
from models.public_content import (
    CreateNewsRequest, UpdateNewsRequest,
)
from services.cms import content as cms_content


router = APIRouter()


@router.get("/news")
async def admin_list_news(
    status: Optional[str] = Query(None),
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """Admin: List all news articles."""
    return ok_envelope(await cms_content.list_news(status))


@router.post("/news")
async def admin_create_news(
    payload: CreateNewsRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Create new news article."""
    news_id = await cms_content.create_news(payload.dict())
    return ok_envelope({"id": news_id, "message": "News created successfully"})


@router.put("/news/{news_id}")
async def admin_update_news(
    news_id: str,
    payload: UpdateNewsRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Update news article (snapshot versi dibuat sebelum diubah)."""
    changed = await cms_content.update_news(news_id, payload.dict(exclude_unset=True),
                                            saved_by=user.get("email", "system"))
    if not changed:
        return ok_envelope({"message": "No changes"})
    return ok_envelope({"message": "News updated successfully"})


@router.delete("/news/{news_id}")
async def admin_delete_news(
    news_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Soft delete news article."""
    await cms_content.delete_news(news_id)
    return ok_envelope({"message": "News deleted successfully"})


@router.post("/news/{news_id}/clone")
async def admin_clone_news(
    news_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Admin: Clone news article as new draft."""
    cloned = await cms_content.clone_news(news_id)
    return ok_envelope({"id": cloned["id"], "title": cloned["title"],
                        "message": "Artikel berhasil di-clone sebagai Draft"})
