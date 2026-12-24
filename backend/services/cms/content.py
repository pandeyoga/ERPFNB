"""Konten CMS brand/outlet/news/menu (`public_brands`, `public_outlets`, `public_news`, `public_menu_items`).

Admin (router `routers/_admin_cms/`): daftar termasuk draft, buat, ubah (+ snapshot versi untuk brand/news), hapus
lunak, clone sebagai draft. Operasi per content_type (router `routers/_cms_advanced/`): cari item hidup, aksi massal,
pulihkan versi, antrean review. Bacaan publik ada di `services/cms/public.py` (hanya konten terbit).

Pesan galat & bentuk dokumen sama dengan kode router lama (P3 / G8 hanya memindahkan akses DB).
"""
import uuid
from datetime import datetime
from typing import Optional

from core.db import get_db
from core.exceptions import NotFoundError, ValidationError
from core.sanitizer import sanitize_html
from services.cms._common import CONTENT_COLLECTION_MAP, DRAFT, NOW, content_collection
from services.cms.outlet_link import auto_link_outlets, require_erp_outlet, with_link_info
from services.cms.versions import create_version_snapshot
from core.clock import now_utc as _now

_LIVE = {"deleted_at": None}


def _changes(data: dict) -> dict:
    """Field yang dikirim klien dan bukan null (null tidak menimpa apa pun)."""
    return {k: v for k, v in data.items() if v is not None}


def _schedule_keeps_draft(update_data: dict) -> None:
    """publish_at di masa depan tanpa status eksplisit → tetap draft (diterbitkan job terjadwal)."""
    if "publish_at" in update_data and "status" not in update_data:
        pub_at = update_data.get("publish_at")
        if pub_at and isinstance(pub_at, datetime) and pub_at > _now():
            update_data["status"] = DRAFT


def _clone_base(orig: dict, now) -> tuple[str, dict]:
    new_id = str(uuid.uuid4())
    cloned = {k: v for k, v in orig.items() if k != "_id"}
    cloned.update({"id": new_id, "status": DRAFT, "publish_at": None, "unpublish_at": None,
                   "created_at": now, "updated_at": now, "deleted_at": None})
    return new_id, cloned


def _copy_slug(orig: dict) -> str:
    return f"{orig.get('seo_slug', '')+'-copy' if orig.get('seo_slug') else ''}"


# ───────────────────────────── brand ─────────────────────────────

async def list_brands(status: Optional[str] = None) -> list[dict]:
    query = {"deleted_at": None}
    if status:
        query["status"] = status
    return await get_db().public_brands.find(query, {"_id": 0}).sort("name", 1).to_list(length=100)


async def get_brand(brand_id: str) -> Optional[dict]:
    """Brand hidup (belum dihapus) menurut id."""
    return await get_db().public_brands.find_one({"id": brand_id, "deleted_at": None})


async def find_brand_by_ref(ref: str) -> Optional[dict]:
    """Brand menurut id ATAU kode (termasuk yang sudah dihapus — perilaku lama halaman Instagram admin)."""
    return await get_db().public_brands.find_one({"$or": [{"id": ref}, {"code": ref}]})


async def create_brand(data: dict) -> str:
    db = get_db()
    if await db.public_brands.find_one({"code": data.get("code"), "deleted_at": None}):
        raise ValidationError(f"Brand code '{data.get('code')}' sudah digunakan")
    brand_id = str(uuid.uuid4())
    now = _now()
    await db.public_brands.insert_one({"id": brand_id, **data, "created_at": now, "updated_at": now,
                                       "deleted_at": None})
    return brand_id


async def update_brand(brand_id: str, data: dict, *, saved_by: str) -> bool:
    """Ubah brand (snapshot versi dulu). False bila tidak ada field yang berubah."""
    db = get_db()
    brand = await get_brand(brand_id)
    if not brand:
        raise NotFoundError("Brand tidak ditemukan")
    await create_version_snapshot(content_type="brand", item_id=brand_id,
                                  data={k: v for k, v in brand.items() if k != "_id"}, saved_by=saved_by)
    update_data = _changes(data)
    if not update_data:
        return False
    update_data["updated_at"] = _now()
    _schedule_keeps_draft(update_data)
    await db.public_brands.update_one({"id": brand_id}, {"$set": update_data})
    return True


async def delete_brand(brand_id: str) -> None:
    db = get_db()
    if not await get_brand(brand_id):
        raise NotFoundError("Brand tidak ditemukan")
    await db.public_brands.update_one({"id": brand_id}, {"$set": {"deleted_at": _now()}})


async def clone_brand(brand_id: str) -> dict:
    """Salin brand sebagai draft baru (status/jadwal direset)."""
    orig = await get_brand(brand_id)
    if not orig:
        raise NotFoundError("Brand tidak ditemukan")
    new_id, cloned = _clone_base(orig, _now())
    cloned.update({"name": f"{orig.get('name', 'Brand')} (Copy)",
                   "code": f"{orig.get('code', 'brand')}-copy-{new_id[:8]}",
                   "seo_slug": _copy_slug(orig)})
    await get_db().public_brands.insert_one(cloned)
    return cloned


# ───────────────────────────── outlet ─────────────────────────────

async def list_outlets(status: Optional[str] = None, brand_id: Optional[str] = None) -> list[dict]:
    query = {"deleted_at": None}
    if status:
        query["status"] = status
    if brand_id:
        query["brand_id"] = brand_id
    return await with_link_info(await get_db().public_outlets.find(query, {"_id": 0}).sort("name", 1).to_list(length=200))


async def get_outlet(outlet_id: str) -> Optional[dict]:
    return await get_db().public_outlets.find_one({"id": outlet_id, "deleted_at": None})


async def create_outlet(data: dict) -> str:
    db = get_db()
    if await db.public_outlets.find_one({"code": data.get("code"), "deleted_at": None}):
        raise ValidationError(f"Outlet code '{data.get('code')}' sudah digunakan")
    brand = await get_brand(data.get("brand_id"))
    if not brand:
        raise ValidationError("Brand tidak ditemukan")
    if data.get("erp_outlet_id"):
        await require_erp_outlet(data["erp_outlet_id"])
    outlet_id = str(uuid.uuid4())
    now = _now()
    await db.public_outlets.insert_one({"id": outlet_id, "brand_name": brand["name"], **data, "created_at": now,
                                        "updated_at": now, "deleted_at": None})
    if data.get("erp_outlet_id") is None:
        await auto_link_outlets(outlet_id)      # M-257: hanya bila kode/nama persis sama dan tunggal
    return outlet_id


async def update_outlet(outlet_id: str, data: dict) -> bool:
    """Ubah outlet CMS; `erp_outlet_id` (POS-08) harus outlet ERP yang ada, "" = lepas tautan. False bila tidak ada
    perubahan."""
    db = get_db()
    if not await get_outlet(outlet_id):
        raise NotFoundError("Outlet tidak ditemukan")
    update_data = _changes(data)
    if not update_data:
        return False
    if update_data.get("erp_outlet_id"):
        await require_erp_outlet(update_data["erp_outlet_id"])
    update_data["updated_at"] = _now()
    await db.public_outlets.update_one({"id": outlet_id}, {"$set": update_data})
    return True


async def delete_outlet(outlet_id: str) -> None:
    db = get_db()
    if not await get_outlet(outlet_id):
        raise NotFoundError("Outlet tidak ditemukan")
    await db.public_outlets.update_one({"id": outlet_id}, {"$set": {"deleted_at": _now()}})


async def clone_outlet(outlet_id: str) -> dict:
    orig = await get_outlet(outlet_id)
    if not orig:
        raise NotFoundError("Outlet tidak ditemukan")
    new_id, cloned = _clone_base(orig, _now())
    cloned.update({"name": f"{orig.get('name', 'Outlet')} (Copy)",
                   "code": f"{orig.get('code', 'outlet')}-copy-{new_id[:8]}",
                   "erp_outlet_id": None})         # salinan = lokasi lain: tautannya diisi sendiri
    await get_db().public_outlets.insert_one(cloned)
    return cloned


# ───────────────────────────── news ─────────────────────────────

async def list_news(status: Optional[str] = None) -> list[dict]:
    query = {"deleted_at": None}
    if status:
        query["status"] = status
    return await get_db().public_news.find(query, {"_id": 0}).sort("date", -1).to_list(length=200)


async def get_news(news_id: str) -> Optional[dict]:
    return await get_db().public_news.find_one({"id": news_id, "deleted_at": None})


async def create_news(data: dict) -> str:
    news_id = str(uuid.uuid4())
    now = _now()
    doc = {"id": news_id, **data, "created_at": now, "updated_at": now, "deleted_at": None}
    # A15 fix: SEC-010 — Sanitasi HTML konten sebelum simpan ke DB
    if doc.get("content"):
        doc["content"] = sanitize_html(doc["content"])
    await get_db().public_news.insert_one(doc)
    return news_id


async def update_news(news_id: str, data: dict, *, saved_by: str) -> bool:
    db = get_db()
    news = await get_news(news_id)
    if not news:
        raise NotFoundError("News tidak ditemukan")
    await create_version_snapshot(content_type="news", item_id=news_id,
                                  data={k: v for k, v in news.items() if k != "_id"}, saved_by=saved_by)
    update_data = _changes(data)
    if not update_data:
        return False
    # A15 fix: SEC-010 — Sanitasi HTML konten jika diupdate
    if update_data.get("content"):
        update_data["content"] = sanitize_html(update_data["content"])
    update_data["updated_at"] = _now()
    _schedule_keeps_draft(update_data)
    await db.public_news.update_one({"id": news_id}, {"$set": update_data})
    return True


async def delete_news(news_id: str) -> None:
    db = get_db()
    if not await get_news(news_id):
        raise NotFoundError("News tidak ditemukan")
    await db.public_news.update_one({"id": news_id}, {"$set": {"deleted_at": _now()}})


async def clone_news(news_id: str) -> dict:
    orig = await get_news(news_id)
    if not orig:
        raise NotFoundError("News tidak ditemukan")
    _new_id, cloned = _clone_base(orig, _now())
    cloned.update({"title": f"{orig.get('title', 'Article')} (Copy)", "seo_slug": _copy_slug(orig)})
    await get_db().public_news.insert_one(cloned)
    return cloned


# ───────────────────────────── menu item ─────────────────────────────

async def list_menu_items(brand_id: Optional[str] = None, status: Optional[str] = None) -> list[dict]:
    query = {"deleted_at": None}
    if brand_id:
        query["brand_id"] = brand_id
    if status:
        query["status"] = status
    return await get_db().public_menu_items.find(query, {"_id": 0}).sort(
        [("brand_name", 1), ("category", 1), ("name", 1)]).to_list(length=500)


async def get_menu_item(menu_id: str) -> Optional[dict]:
    return await get_db().public_menu_items.find_one({"id": menu_id, "deleted_at": None})


async def create_menu_item(data: dict) -> str:
    brand = await get_brand(data.get("brand_id"))
    if not brand:
        raise ValidationError("Brand tidak ditemukan")
    menu_id = str(uuid.uuid4())
    now = _now()
    await get_db().public_menu_items.insert_one({"id": menu_id, "brand_name": brand["name"], **data,
                                                 "created_at": now, "updated_at": now, "deleted_at": None})
    return menu_id


async def update_menu_item(menu_id: str, data: dict) -> bool:
    db = get_db()
    if not await get_menu_item(menu_id):
        raise NotFoundError("Menu item tidak ditemukan")
    update_data = _changes(data)
    if not update_data:
        return False
    update_data["updated_at"] = _now()
    await db.public_menu_items.update_one({"id": menu_id}, {"$set": update_data})
    return True


async def delete_menu_item(menu_id: str) -> None:
    db = get_db()
    if not await get_menu_item(menu_id):
        raise NotFoundError("Menu item tidak ditemukan")
    await db.public_menu_items.update_one({"id": menu_id}, {"$set": {"deleted_at": _now()}})


async def clone_menu_item(menu_id: str) -> dict:
    orig = await get_menu_item(menu_id)
    if not orig:
        raise NotFoundError("Menu item tidak ditemukan")
    new_id, cloned = _clone_base(orig, _now())
    cloned.update({"name": f"{orig.get('name', 'Item')} (Copy)",
                   "code": f"{orig.get('code', 'item')}-copy-{new_id[:8]}"})
    await get_db().public_menu_items.insert_one(cloned)
    return cloned


# ───────────────────────────── per content_type ─────────────────────────────

def require_content_type(content_type: str, *, list_valid: bool = False) -> None:
    if content_type not in CONTENT_COLLECTION_MAP:
        suffix = f". Valid: {list(CONTENT_COLLECTION_MAP.keys())}" if list_valid else ""
        raise ValidationError(f"Invalid content type: {content_type}{suffix}")


async def get_item(content_type: str, item_id: str) -> Optional[dict]:
    """Item hidup (belum dihapus) satu content_type; content_type harus sudah divalidasi."""
    return await content_collection(content_type).find_one({"id": item_id, "deleted_at": None})


async def list_pending_reviews(content_type: Optional[str] = None) -> list[dict]:
    """Item ber-workflow_status pending_review lintas content_type (terlama dulu, maks 100 per jenis);
    tiap dokumen diberi `_content_type`."""
    results = []
    types_to_check = [content_type] if content_type else list(CONTENT_COLLECTION_MAP.keys())
    for ct in types_to_check:
        if ct not in CONTENT_COLLECTION_MAP:
            continue
        docs = await content_collection(ct).find(
            {"deleted_at": None, "workflow_status": "pending_review"},
            {"_id": 0},
        ).sort("updated_at", 1).to_list(length=100)
        for doc in docs:
            doc["_content_type"] = ct
            results.append(doc)
    return results


BULK_ACTIONS = ("publish", "unpublish", "delete")


async def bulk_action(content_type: str, action: Optional[str], ids: list) -> dict:
    """Terbitkan/tarik/hapus banyak item. Tiap id diproses sendiri → {"success": [...], "failed": [{id, error}]}."""
    require_content_type(content_type)
    if not action or not ids:
        raise ValidationError("action and ids required")
    if action not in BULK_ACTIONS:
        raise ValidationError("action must be publish/unpublish/delete")

    coll = content_collection(content_type)
    results = {"success": [], "failed": []}
    for item_id in ids:
        try:
            if action in ("publish", "unpublish"):
                # P1-7 (audit data 2026-12-12, G1): transisi bersyarat — hanya item yang BELUM di status tujuan yang
                # ditulis (aksi bersamaan/klik ganda tidak saling timpa); id tak dikenal → gagal, bukan "sukses".
                target = "published" if action == "publish" else "draft"
                res = await coll.update_one(
                    {"id": item_id, "deleted_at": None, "status": {"$ne": target}},
                    {"$set": {"status": target, "workflow_status": target, "updated_at": NOW()}},
                )
                if not res.modified_count and not await coll.find_one(
                        {"id": item_id, "deleted_at": None, "status": target}, {"_id": 1}):
                    raise NotFoundError("Item tidak ditemukan")
            elif action == "delete":
                await coll.update_one(
                    {"id": item_id, "deleted_at": None},
                    {"$set": {"deleted_at": NOW()}},
                )
            results["success"].append(item_id)
        except Exception as e:  # noqa: BLE001 — galat per item dilaporkan, item lain tetap diproses
            results["failed"].append({"id": item_id, "error": str(e)})
    return results


async def restore_version(content_type: str, item_id: str, version_num: int, *, saved_by: str) -> None:
    """Kembalikan item ke snapshot versi tertentu (snapshot isi sekarang dibuat dulu)."""
    from services.cms.versions import get_version
    version = await get_version(content_type, item_id, version_num)
    if not version:
        raise NotFoundError("Version tidak ditemukan")
    collection = content_collection(content_type)
    current = await collection.find_one({"id": item_id, "deleted_at": None})
    if not current:
        raise NotFoundError("Item tidak ditemukan")
    await create_version_snapshot(content_type=content_type, item_id=item_id,
                                  data={k: v for k, v in current.items() if k != "_id"}, saved_by=saved_by)
    restore_data = {k: v for k, v in version["data"].items() if k not in ("_id", "id", "created_at")}
    restore_data["updated_at"] = NOW()
    await collection.update_one({"id": item_id}, {"$set": restore_data})


async def item_title(content_type: str, item_id: str) -> Optional[str]:
    """Nama/judul item untuk laporan analitik (None bila content_type/item tidak dikenal)."""
    if content_type not in CONTENT_COLLECTION_MAP:
        return None
    doc = await content_collection(content_type).find_one({"id": item_id}, {"name": 1, "title": 1, "_id": 0})
    return (doc.get("name") or doc.get("title")) if doc else None
