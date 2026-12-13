"""Admin CMS - Menu Management API
Endpoints untuk manage brand E-Menu items, categories, dan PDF uploads.

P3 / G8: akses data koleksi `brand_menu_*` di `services/emenu_admin_service.py`; router = unggah berkas tervalidasi,
izin, bentuk respons.
"""
import re
import uuid
from core.clock import period_now as _biz_period  # SSOT-11: WIB business date
from typing import Optional
from pathlib import Path

from fastapi import APIRouter, Depends, Query, UploadFile, File, Form

from core.db import get_db
from core.exceptions import ok_envelope
from core.security import require_perm
from models.menu import (
    CreateMenuItemRequest,
    UpdateMenuItemRequest,
    CreateMenuCategoryRequest,
    UpdateMenuCategoryRequest,
)
from services import emenu_admin_service as svc

router = APIRouter(prefix="/api/admin/cms/menu", tags=["admin-cms-menu"])

# Upload configuration
from core.config import settings as _settings  # B6: single upload root
UPLOAD_DIR = Path(_settings.upload_dir)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
MENU_IMAGES_DIR = UPLOAD_DIR / "menu_images"
MENU_IMAGES_DIR.mkdir(parents=True, exist_ok=True)
MENU_PDFS_DIR = UPLOAD_DIR / "menu_pdfs"
MENU_PDFS_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}   # diverifikasi dari isi (core/file_safety.py)
MAX_IMAGE_SIZE_MB = 5
MAX_PDF_SIZE_MB = 10
MAX_IMAGE_SIZE_BYTES = MAX_IMAGE_SIZE_MB * 1024 * 1024
MAX_PDF_SIZE_BYTES = MAX_PDF_SIZE_MB * 1024 * 1024


# =================== IMAGE UPLOAD ===================

@router.post("/upload-image")
async def upload_menu_image(
    file: UploadFile = File(...),
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Upload menu item image. Tipe & ekstensi dari isi berkas (S-05 / R3-03), bukan nama/Content-Type klien."""
    from core.file_safety import validate_public_file
    content = await file.read()
    mime, ext = validate_public_file(content, allowed=ALLOWED_IMAGE_TYPES, max_bytes=MAX_IMAGE_SIZE_BYTES)
    from core.object_storage import store_public
    image_url = await store_public(content, folder="menu_images", ext=ext,
                                   content_type=mime, original_filename=file.filename)
    filename = image_url.rsplit("/", 1)[-1]

    return ok_envelope({"url": image_url, "filename": filename})


# =================== PDF UPLOAD ===================

@router.post("/upload-pdf")
async def upload_menu_pdf(
    brand_id: str = Form(...),
    file: UploadFile = File(...),
    version: Optional[str] = Form(None),
    user: dict = Depends(require_perm("admin.cms.write")),
    db=Depends(get_db),
):
    """Upload brand menu PDF. Isi harus PDF sungguhan (magic bytes), bukan sekadar Content-Type klien (S-05)."""
    from core.file_safety import PDF_MIME, validate_public_file
    content = await file.read()
    mime, ext = validate_public_file(content, allowed=PDF_MIME, max_bytes=MAX_PDF_SIZE_BYTES)
    from core.object_storage import store_public
    safe_brand = re.sub(r"[^A-Za-z0-9_-]", "_", brand_id)[:64]
    pdf_url = await store_public(content, folder="menu_pdfs", ext=ext, content_type=mime,
                                 original_filename=file.filename, name=f"{safe_brand}_{uuid.uuid4()}")
    filename = pdf_url.rsplit("/", 1)[-1]
    return ok_envelope(await svc.add_pdf(db, brand_id=brand_id, pdf_url=pdf_url, filename=filename,
                                         version=version or _biz_period(), user_id=user.get("id")))


# =================== PDF LIST ===================

@router.get("/pdfs")
async def list_menu_pdfs(
    brand_id: Optional[str] = Query(None),
    user: dict = Depends(require_perm("admin.cms.read")),
    db=Depends(get_db),
):
    """List all PDFs (optionally filtered by brand)."""
    return ok_envelope(await svc.list_pdfs(db, brand_id=brand_id))


@router.delete("/pdfs/{pdf_id}")
async def delete_menu_pdf(
    pdf_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
    db=Depends(get_db),
):
    """Delete a menu PDF."""
    await svc.delete_pdf(db, pdf_id)
    return ok_envelope({"deleted": True, "id": pdf_id})


# =================== MENU CATEGORIES ===================

@router.get("/categories")
async def list_menu_categories(
    brand_id: Optional[str] = Query(None),
    user: dict = Depends(require_perm("admin.cms.read")),
    db=Depends(get_db),
):
    """List menu categories."""
    return ok_envelope(await svc.list_categories(db, brand_id=brand_id))


@router.post("/categories")
async def create_menu_category(
    payload: CreateMenuCategoryRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
    db=Depends(get_db),
):
    """Create menu category."""
    return ok_envelope(await svc.create_category(db, payload.model_dump(), user_id=user.get("id")))


@router.put("/categories/{category_id}")
async def update_menu_category(
    category_id: str,
    payload: UpdateMenuCategoryRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
    db=Depends(get_db),
):
    """Update menu category."""
    return ok_envelope(await svc.update_category(db, category_id, payload.model_dump(exclude_unset=True),
                                                 user_id=user.get("id")))


@router.delete("/categories/{category_id}")
async def delete_menu_category(
    category_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
    db=Depends(get_db),
):
    """Soft delete menu category."""
    await svc.delete_category(db, category_id, user_id=user.get("id"))
    return ok_envelope({"deleted": True, "id": category_id})


# =================== MENU ITEMS ===================

@router.get("/items")
async def list_menu_items(
    brand_id: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    user: dict = Depends(require_perm("admin.cms.read")),
    db=Depends(get_db),
):
    """List menu items with filters."""
    items, total = await svc.list_items(db, brand_id=brand_id, category=category, q=q, page=page, per_page=per_page)
    return ok_envelope(items, {"page": page, "per_page": per_page, "total": total})


@router.get("/items/{item_id}")
async def get_menu_item(
    item_id: str,
    user: dict = Depends(require_perm("admin.cms.read")),
    db=Depends(get_db),
):
    """Get menu item by ID."""
    return ok_envelope(await svc.get_item(db, item_id))


@router.post("/items")
async def create_menu_item(
    payload: CreateMenuItemRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
    db=Depends(get_db),
):
    """Create menu item."""
    return ok_envelope(await svc.create_item(db, payload.model_dump(), user_id=user.get("id")))


@router.put("/items/{item_id}")
async def update_menu_item(
    item_id: str,
    payload: UpdateMenuItemRequest,
    user: dict = Depends(require_perm("admin.cms.write")),
    db=Depends(get_db),
):
    """Update menu item."""
    return ok_envelope(await svc.update_item(db, item_id, payload.model_dump(exclude_unset=True),
                                             user_id=user.get("id")))


@router.delete("/items/{item_id}")
async def delete_menu_item(
    item_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
    db=Depends(get_db),
):
    """Soft delete menu item."""
    await svc.delete_item(db, item_id, user_id=user.get("id"))
    return ok_envelope({"deleted": True, "id": item_id})
