"""E-Menu brand (Admin › CMS › Menu): kategori, item & PDF menu per brand — akses data koleksi `brand_menu_*`.

P3 / G8: dipindah apa adanya dari routers/admin_menu.py (router: unggah berkas tervalidasi, izin, bentuk respons).
Halaman publik membaca koleksi yang sama lewat routers/public_menu.py. `db` = handle dari `Depends(get_db)` router.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from core.exceptions import NotFoundError


def _now() -> datetime:
    return datetime.now(timezone.utc)


def ser(doc):
    """Serialize MongoDB doc (tanpa `_id`, datetime → ISO, rekursif)."""
    if doc is None:
        return None
    if isinstance(doc, list):
        return [ser(d) for d in doc]
    if isinstance(doc, dict):
        result = {}
        for k, v in doc.items():
            if k == "_id":
                continue
            if isinstance(v, datetime):
                result[k] = v.isoformat()
            elif isinstance(v, dict) or isinstance(v, list):
                result[k] = ser(v)
            else:
                result[k] = v
        return result
    return doc


# ── PDF ──────────────────────────────────────────────────────────────────────────────────────────────────────
async def add_pdf(db, *, brand_id: str, pdf_url: str, filename: str, version: str, user_id: Optional[str]) -> dict:
    """PDF baru menjadi satu-satunya PDF aktif brand (yang lama dinonaktifkan)."""
    await db.brand_menu_pdfs.update_many({"brand_id": brand_id}, {"$set": {"is_active": False}})
    pdf_doc = {
        "id": str(uuid.uuid4()),
        "brand_id": brand_id,
        "pdf_url": pdf_url,
        "filename": filename,
        "version": version,
        "is_active": True,
        "created_at": _now(),
        "created_by": user_id,
    }
    await db.brand_menu_pdfs.insert_one(pdf_doc)
    return ser(pdf_doc)


async def list_pdfs(db, *, brand_id: Optional[str]) -> list[dict]:
    query = {}
    if brand_id:
        query["brand_id"] = brand_id
    return [ser(p) for p in await db.brand_menu_pdfs.find(query).sort("created_at", -1).to_list(100)]


async def delete_pdf(db, pdf_id: str) -> None:
    if not await db.brand_menu_pdfs.find_one({"id": pdf_id}):
        raise NotFoundError("PDF not found")
    await db.brand_menu_pdfs.delete_one({"id": pdf_id})


# ── Kategori ─────────────────────────────────────────────────────────────────────────────────────────────────
async def list_categories(db, *, brand_id: Optional[str]) -> list[dict]:
    query = {"deleted_at": None}
    if brand_id:
        query["brand_id"] = brand_id
    return [ser(c) for c in await db.brand_menu_categories.find(query).sort("sort_order", 1).to_list(100)]


async def create_category(db, data: dict, *, user_id: Optional[str]) -> dict:
    doc = {
        "id": str(uuid.uuid4()),
        "brand_id": data["brand_id"],
        "name": data["name"],
        "description": data.get("description"),
        "sort_order": data["sort_order"],
        "created_at": _now(),
        "created_by": user_id,
        "deleted_at": None,
    }
    await db.brand_menu_categories.insert_one(doc)
    return ser(doc)


async def update_category(db, category_id: str, updates: dict, *, user_id: Optional[str]) -> dict:
    if not await db.brand_menu_categories.find_one({"id": category_id, "deleted_at": None}):
        raise NotFoundError("Category not found")
    if updates:
        updates = {**updates, "updated_at": _now(), "updated_by": user_id}
        await db.brand_menu_categories.update_one({"id": category_id}, {"$set": updates})
    return ser(await db.brand_menu_categories.find_one({"id": category_id}))


async def delete_category(db, category_id: str, *, user_id: Optional[str]) -> None:
    if not await db.brand_menu_categories.find_one({"id": category_id, "deleted_at": None}):
        raise NotFoundError("Category not found")
    await db.brand_menu_categories.update_one(
        {"id": category_id}, {"$set": {"deleted_at": _now(), "deleted_by": user_id}})


# ── Item ─────────────────────────────────────────────────────────────────────────────────────────────────────
async def list_items(db, *, brand_id: Optional[str], category: Optional[str], q: Optional[str], page: int,
                     per_page: int) -> tuple[list[dict], int]:
    query = {"deleted_at": None}
    if brand_id:
        query["brand_id"] = brand_id
    if category:
        query["category"] = category
    if q:
        query["$or"] = [
            {"name": {"$regex": re.escape(q), "$options": "i"}},
            {"description": {"$regex": re.escape(q), "$options": "i"}},
        ]
    skip = (page - 1) * per_page
    items = await db.brand_menu_items.find(query).sort([("sort_order", 1), ("created_at", -1)]).skip(skip) \
        .limit(per_page).to_list(per_page)
    total = await db.brand_menu_items.count_documents(query)
    return [ser(i) for i in items], total


async def get_item(db, item_id: str) -> dict:
    item = await db.brand_menu_items.find_one({"id": item_id, "deleted_at": None})
    if not item:
        raise NotFoundError("Menu item not found")
    return ser(item)


async def create_item(db, data: dict, *, user_id: Optional[str]) -> dict:
    doc = {
        "id": str(uuid.uuid4()),
        "brand_id": data["brand_id"],
        "name": data["name"],
        "description": data.get("description"),
        "price": data["price"],
        "category": data.get("category"),
        "dietary_tags": data.get("dietary_tags") or [],
        "image_url": data.get("image_url"),
        "is_featured": data["is_featured"],
        "is_available": data["is_available"],
        "sort_order": data["sort_order"],
        "created_at": _now(),
        "created_by": user_id,
        "deleted_at": None,
    }
    await db.brand_menu_items.insert_one(doc)
    return ser(doc)


async def update_item(db, item_id: str, updates: dict, *, user_id: Optional[str]) -> dict:
    if not await db.brand_menu_items.find_one({"id": item_id, "deleted_at": None}):
        raise NotFoundError("Menu item not found")
    if updates:
        updates = {**updates, "updated_at": _now(), "updated_by": user_id}
        await db.brand_menu_items.update_one({"id": item_id}, {"$set": updates})
    return ser(await db.brand_menu_items.find_one({"id": item_id}))


async def delete_item(db, item_id: str, *, user_id: Optional[str]) -> None:
    if not await db.brand_menu_items.find_one({"id": item_id, "deleted_at": None}):
        raise NotFoundError("Menu item not found")
    await db.brand_menu_items.update_one(
        {"id": item_id}, {"$set": {"deleted_at": _now(), "deleted_by": user_id}})
