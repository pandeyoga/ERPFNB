"""/api/menu/items — master menu ERP (per brand) + alias nama per sumber (POS, GoFood, …).

Dipakai untuk mencocokkan baris item penjualan hasil impor ke menu yang sama walau namanya berbeda antar sumber, dan
siap disambung ke resep/BOM. Item yang dibuat otomatis dari impor bertanda needs_review.

P3 / G8 + G9: akses data di `services/menu_recipe_service.py` (pemilik `menu_items`); body = model `models/master_in.py`.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope
from core.security import require_perm
from models.master_in import MenuItemCreateIn, MenuItemUpdateIn, MenuMergeIn, RecipeIn, RecipeSimulateIn
from services import menu_recipe_service as svc

router = APIRouter(prefix="/api/menu", tags=["menu-master"])
BUCKETS = svc.BUCKETS


@router.get("/items", summary="Daftar master menu")
async def list_items(brand_id: Optional[str] = Query(None), q: Optional[str] = Query(None),
                     needs_review: Optional[bool] = Query(None), limit: int = Query(500, ge=1, le=2000),
                     user: dict = Depends(require_perm("menu.item.read"))):
    return ok_envelope(await svc.list_menu_items(brand_id=brand_id, q=q, needs_review=needs_review, limit=limit))


@router.post("/items", summary="Tambah menu")
async def create_item(payload: MenuItemCreateIn, user: dict = Depends(require_perm("menu.item.manage"))):
    """{brand_id, name, category?, bucket?: food|beverage|other, price?, aliases?: [nama lain]}"""
    return ok_envelope(await svc.create_menu_item(payload.sent(), user=user))


@router.patch("/items/{item_id}", summary="Ubah menu / alias")
async def update_item(item_id: str, payload: MenuItemUpdateIn, user: dict = Depends(require_perm("menu.item.manage"))):
    """{name?, category?, bucket?, price?, active?, needs_review?, add_aliases?: [..], remove_aliases?: [..]}"""
    return ok_envelope(await svc.update_menu_item(item_id, payload.sent(), user=user))


@router.post("/items/{item_id}/merge", summary="Gabungkan menu duplikat")
async def merge_items(item_id: str, payload: MenuMergeIn, user: dict = Depends(require_perm("menu.item.manage"))):
    """Gabungkan menu duplikat ke item ini: {source_ids: [..]} — nama & alias sumber jadi alias, baris penjualan dipindah."""
    return ok_envelope(await svc.merge_menu_items(item_id, payload.source_ids, user=user))


@router.delete("/items/{item_id}", summary="Hapus menu")
async def delete_item(item_id: str, user: dict = Depends(require_perm("menu.item.manage"))):
    await svc.delete_menu_item(item_id, user=user)
    return ok_envelope({"deleted": True})


# ---------------- Resep (BOM) & HPP ----------------

@router.get("/costing", summary="Ringkasan HPP & food cost % semua menu")
async def costing(brand_id: Optional[str] = Query(None), user: dict = Depends(require_perm("menu.item.read"))):
    return ok_envelope(await svc.costing_overview(brand_id))


@router.get("/engineering", summary="Menu engineering: popularitas × margin per porsi → Star/Plowhorse/Puzzle/Dog + saran")
async def engineering(brand_id: Optional[str] = Query(None), start: Optional[str] = Query(None), end: Optional[str] = Query(None),
                      user: dict = Depends(require_perm("menu.item.read"))):
    from core.security import scoped_outlet_ids
    return ok_envelope(await svc.menu_engineering(brand_id, start=start, end=end, outlet_ids=scoped_outlet_ids(user)))


@router.get("/items/{item_id}/recipe", summary="Resep menu + perhitungan HPP")
async def get_recipe(item_id: str, user: dict = Depends(require_perm("menu.item.read"))):
    return ok_envelope(await svc.get_recipe(item_id))


@router.put("/items/{item_id}/recipe", summary="Simpan resep menu (versi baru)")
async def save_recipe(item_id: str, payload: RecipeIn, user: dict = Depends(require_perm("menu.item.manage"))):
    """{yield_qty: porsi, lines: [{item_id, qty, unit (g/kg/ml/l/pcs), waste_pct, note}], instructions?, price?}"""
    return ok_envelope(await svc.save_recipe(item_id, payload.sent(), user=user))


@router.post("/recipe/simulate", summary="Simulasi HPP resep (what-if, tanpa menyimpan)")
async def simulate(payload: RecipeSimulateIn, user: dict = Depends(require_perm("menu.item.read"))):
    """{lines: [...], yield_qty, price} — untuk riset/variasi resep, ganti bahan, atau uji harga jual."""
    p = payload.sent()
    return ok_envelope(await svc.cost_recipe(p.get("lines") or [], float(p.get("yield_qty") or 1), p.get("price")))
