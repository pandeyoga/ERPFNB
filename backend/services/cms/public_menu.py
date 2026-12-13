"""E-Menu publik per brand (tanpa login): item tersedia, kategori, dan PDF menu aktif.

Brand dicari di `public_brands` (milik CMS). Item/kategori/PDF ada di `brand_menu_*` yang dikelola `routers/admin_menu.py`
— bacaan lintas domain ini tercatat di `tests/collection_access_baseline.json` (dulu dari `routers/public_menu.py`);
setelah domain menu brand punya service, ganti dengan fungsi baca di sana. Respons hanya field allowlist
`services/cms/public_fields.py` (tanpa `created_by`/`updated_by`/`deleted_at`).
"""
import re
from typing import Optional

from core.db import get_db
from services.cms.public_fields import projection


async def find_brand(brand_slug: str) -> Optional[dict]:
    """Brand menurut id atau kode (kode juga dicoba huruf kecil)."""
    return await get_db().public_brands.find_one({
        "$or": [{"id": brand_slug}, {"code": brand_slug}, {"code": brand_slug.lower()}],
        "deleted_at": None,
    })


async def list_items(brand_id: str, *, category: Optional[str] = None, dietary: Optional[list[str]] = None,
                     q: Optional[str] = None) -> list[dict]:
    """Item yang tersedia (`is_available`) untuk publik; `dietary` = harus punya SEMUA tag."""
    query = {"brand_id": brand_id, "deleted_at": None, "is_available": True}
    if category:
        query["category"] = category
    if dietary:
        query["dietary_tags"] = {"$all": dietary}
    if q:
        query["$or"] = [
            {"name": {"$regex": re.escape(q), "$options": "i"}},
            {"description": {"$regex": re.escape(q), "$options": "i"}},
        ]
    return await get_db().brand_menu_items.find(query, projection("brand_menu_items")).sort(
        [("sort_order", 1), ("category", 1), ("name", 1)]).to_list(200)


async def list_categories(brand_id: str) -> list[dict]:
    return await get_db().brand_menu_categories.find({"brand_id": brand_id, "deleted_at": None},
                                                        projection("brand_menu_categories")).sort(
        "sort_order", 1).to_list(50)


async def active_pdf(brand_id: str) -> Optional[dict]:
    return await get_db().brand_menu_pdfs.find_one({"brand_id": brand_id, "is_active": True},
                                                     projection("brand_menu_pdfs"))
