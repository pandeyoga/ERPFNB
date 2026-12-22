"""Custom pages (Page Builder) CRUD. Data lewat `services/cms/pages.py` (P3 / G8); body = `CmsPageIn` (G9)."""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope, NotFoundError
from core.security import require_perm
from models.cms_in import CmsPageIn
from services.cms import pages as cms_pages

from routers._cms_advanced._common import _serialize_doc

router = APIRouter()


@router.get("/pages")
async def list_pages(
    status: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """List custom pages."""
    items, total = await cms_pages.list_pages(status, q, page, page_size)
    return ok_envelope({"items": [_serialize_doc(i) for i in items], "total": total, "page": page, "page_size": page_size})


@router.post("/pages")
async def create_page(
    payload: CmsPageIn,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Create a custom page."""
    doc = await cms_pages.create_page(payload.model_dump(exclude_unset=True), created_by=user.get("email", "unknown"))
    return ok_envelope(_serialize_doc(doc))


@router.get("/pages/{page_id}")
async def get_page(
    page_id: str,
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """Get a single custom page by ID."""
    doc = await cms_pages.get_page(page_id)
    if not doc:
        raise NotFoundError("Halaman tidak ditemukan")
    return ok_envelope(_serialize_doc(doc))


@router.put("/pages/{page_id}")
async def update_page(
    page_id: str,
    payload: CmsPageIn,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Update a custom page (field yang tidak dikirim tidak berubah)."""
    updated = await cms_pages.update_page(page_id, payload.model_dump(exclude_unset=True))
    return ok_envelope(_serialize_doc(updated))


@router.delete("/pages/{page_id}")
async def delete_page(
    page_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Soft delete a custom page."""
    await cms_pages.delete_page(page_id)
    return ok_envelope({"message": "Halaman dihapus"})
