"""Bacaan PUBLIK (tanpa login) konten CMS brand/outlet/news/menu — hanya konten TERBIT dan dalam jadwal tayang.

P3 (U3): selain memindahkan query dari `routers/public_content.py` (G8), dua celah lama ditutup:
- Parameter `status` publik dulu diteruskan ke filter → `?status=draft` menampilkan draft/konten yang belum disetujui.
  Sekarang hanya `published` yang dilayani; nilai lain → tanpa konten CMS (daftar kosong; outlet → cadangan outlet
  operasional ERP seperti saat tidak ada outlet CMS terbit). Parameter tetap diterima demi kompatibilitas.
- Filter brand (`$or` id/kode) dan filter jadwal (`$or` publish_at) memakai kunci yang sama di satu dict → salah satu
  tertimpa: detail brand mengembalikan brand terbit PERTAMA apa pun id/kodenya, dan daftar outlet per brand ikut
  menampilkan outlet yang jadwal terbitnya belum tiba. Sekarang kedua kondisi digabung lewat `$and`.
- Projection `{"_id": 0}` menyajikan dokumen utuh, termasuk email admin di `submitted_by`/`reviewed_by`/`published_by`,
  `review_comment`, `workflow_status`, `erp_outlet_id`. Sekarang hanya allowlist `services/cms/public_fields.py`.
"""
from typing import Optional

from core.db import get_db
from services.cms._common import NOW, PUBLISHED
from services.cms.outlet_link import with_link_info
from services.cms.public_fields import INTERNAL_FIELDS, projection


def schedule_filter() -> dict:
    """Mongo filter: buang konten yang jadwal terbitnya belum tiba atau sudah lewat jadwal tarik."""
    now = NOW()
    return {"$and": [
        {"$or": [{"publish_at": None}, {"publish_at": {"$lte": now}}]},
        {"$or": [{"unpublish_at": None}, {"unpublish_at": {"$gt": now}}]},
    ]}


def _visible(*conds: dict) -> dict:
    """Konten hidup + terbit + dalam jadwal tayang, ditambah kondisi lain (masing-masing utuh di `$and`)."""
    return {"deleted_at": None, "status": PUBLISHED, "$and": [*schedule_filter()["$and"], *conds]}


def _ref(ref: str, *fields: str) -> dict:
    return {"$or": [{f: ref} for f in fields]}


async def list_brands(status: str = PUBLISHED) -> list[dict]:
    if status != PUBLISHED:
        return []
    return await get_db().public_brands.find(_visible(), projection("public_brands")).sort("name", 1).to_list(length=100)


async def get_brand(ref: str) -> Optional[dict]:
    """Brand terbit menurut id ATAU kode."""
    return await get_db().public_brands.find_one(_visible(_ref(ref, "id", "code")), projection("public_brands"))


async def list_outlets(status: str = PUBLISHED, brand_ref: Optional[str] = None) -> list[dict]:
    """Outlet CMS terbit (filter brand menurut id ATAU kode). Bila TIDAK ada outlet CMS terbit, outlet operasional
    ERP (master `outlets`) dipetakan ke bentuk ringkas — perilaku lama halaman Lokasi/Reservasi.

    `accepts_reservations` (M-257): toko tertaut ke toko ERP yang aktif. Id toko ERP-nya sendiri tidak ikut tampil."""
    db = get_db()
    outlets = []
    if status == PUBLISHED:
        conds = [_ref(brand_ref, "brand_id", "brand_code")] if brand_ref else []
        outlets = await db.public_outlets.find(
            _visible(*conds), {**projection("public_outlets"), "erp_outlet_id": 1}).sort("name", 1).to_list(length=200)
    if outlets:
        return [{k: v for k, v in o.items() if k not in INTERNAL_FIELDS and k != "erp_outlet_name"}
                for o in await with_link_info(outlets)]
    op_query: dict = {"deleted_at": None}
    if brand_ref:
        op_query.update(_ref(brand_ref, "brand_id", "brand_code"))
    operational = await db.outlets.find(op_query, {"_id": 0}).sort("name", 1).to_list(length=200)
    return [
        {
            "id": o["id"],
            "name": o.get("name", ""),
            "address": o.get("address", ""),
            "brand_id": o.get("brand_id", ""),
            "phone": o.get("phone", ""),
            "status": "published",
            "accepts_reservations": o.get("active") is not False,
        }
        for o in operational
    ]


async def list_news(status: str = PUBLISHED, category: Optional[str] = None, limit: int = 20) -> list[dict]:
    if status != PUBLISHED:
        return []
    conds = [{"category": category}] if category else []
    return await get_db().public_news.find(_visible(*conds), projection("public_news")).sort("date", -1).limit(limit).to_list(
        length=limit)


async def get_news(ref: str) -> Optional[dict]:
    """Artikel terbit menurut id, lalu menurut `seo_slug`."""
    db = get_db()
    news = await db.public_news.find_one(_visible({"id": ref}), projection("public_news"))
    if not news:
        news = await db.public_news.find_one(_visible({"seo_slug": ref}), projection("public_news"))
    return news


async def list_menu_items(brand_id: Optional[str] = None, category: Optional[str] = None,
                          status: str = PUBLISHED, available: Optional[bool] = None) -> list[dict]:
    if status != PUBLISHED:
        return []
    conds = []
    if brand_id:
        conds.append({"brand_id": brand_id})
    if category:
        conds.append({"category": category})
    if available is not None:
        conds.append({"available": available})
    return await get_db().public_menu_items.find(_visible(*conds), projection("public_menu_items")).sort(
        [("brand_name", 1), ("category", 1), ("name", 1)]).to_list(length=500)
