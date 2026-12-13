"""Public Menu API - View E-Menu per brand (no auth required).

P3 / G8: data lewat `services/cms/public_menu.py`. Parameter `db=None` lama (dibaca FastAPI sebagai query string
`?db=...` → 500) dihapus.
"""
from fastapi import APIRouter, Query
from typing import Optional, List
from pathlib import Path

from core.exceptions import ok_envelope, NotFoundError
from services.cms import public_menu as cms_menu

router = APIRouter(prefix="/api/public/menu", tags=["public-menu"])


def _ser(doc):
    """Serialize MongoDB doc."""
    if doc is None:
        return None
    if isinstance(doc, list):
        return [_ser(d) for d in doc]
    if isinstance(doc, dict):
        result = {}
        for k, v in doc.items():
            if k == "_id":
                continue
            if hasattr(v, "isoformat"):
                result[k] = v.isoformat()
            elif isinstance(v, dict) or isinstance(v, list):
                result[k] = _ser(v)
            else:
                result[k] = v
        return result
    return doc


# =================== MENU ITEMS (PUBLIC) ===================

async def _brand_id(brand_slug: str) -> str:
    brand = await cms_menu.find_brand(brand_slug)
    if not brand:
        raise NotFoundError(f"Brand '{brand_slug}' not found")
    return brand["id"]


@router.get("/brands/{brand_slug}/items")
async def get_brand_menu_items(
    brand_slug: str,
    category: Optional[str] = Query(None),
    dietary: Optional[List[str]] = Query(None),
    q: Optional[str] = Query(None),
):
    """Get menu items for a brand (public, no auth). Hanya item tersedia; `dietary` = semua tag harus ada."""
    items = await cms_menu.list_items(await _brand_id(brand_slug), category=category, dietary=dietary, q=q)
    return ok_envelope([_ser(i) for i in items])


@router.get("/brands/{brand_slug}/categories")
async def get_brand_menu_categories(brand_slug: str):
    """Get menu categories for a brand (public)."""
    categories = await cms_menu.list_categories(await _brand_id(brand_slug))
    return ok_envelope([_ser(c) for c in categories])


@router.get("/brands/{brand_slug}/pdf")
async def get_brand_menu_pdf(brand_slug: str):
    """Get active PDF menu for a brand (public)."""
    pdf = await cms_menu.active_pdf(await _brand_id(brand_slug))
    if not pdf:
        return ok_envelope(None)
    return ok_envelope(_ser(pdf))


# =================== FILE SERVING ===================

def _legacy_menu_file(folder: str, filename: str):
    """Berkas menu lama (sebelum object storage) di `UPLOAD_DIR/<folder>/`. Tipe dari isi berkas + header aman
    (S-05 / R3-03): bukan gambar/PDF → diunduh, tidak pernah tersaji text/html."""
    from core.config import settings
    from core.file_safety import safe_file_response
    if not filename or filename.startswith(".") or "/" in filename or "\\" in filename:
        raise NotFoundError("File")
    file_path = Path(settings.upload_dir) / folder / filename
    if not file_path.is_file():
        raise NotFoundError("File")
    return safe_file_response(file_path.read_bytes(), cache_control="public, max-age=86400")


@router.get("/uploads/menu_images/{filename}")
async def serve_menu_image(filename: str):
    """Serve uploaded menu image (legacy path)."""
    return _legacy_menu_file("menu_images", filename)


@router.get("/uploads/menu_pdfs/{filename}")
async def serve_menu_pdf(filename: str):
    """Serve uploaded menu PDF (legacy path)."""
    return _legacy_menu_file("menu_pdfs", filename)
