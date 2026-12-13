"""Model body route data master (`/api/master/{entity}`) & master menu ERP (`/api/menu/...`).

P3 / G9 (audit data 2026-12-12, S-21 / R6-03, L-39): dulu `payload: dict` mentah.

`MasterRecordIn` SENGAJA bebas bentuk (dict terbatas): field yang boleh ditulis berbeda per jenis master dan per dokumen
tersimpan — daftar putih `_FIELDS` di `routers/master.py` (S-21) + aturan gema (form mengirim ulang seluruh dokumen; field
di luar daftar yang nilainya sama dengan dokumen tersimpan diabaikan, selain itu 400). Aturan itu butuh `{entity}` & dokumen
lama, jadi diterapkan router, bukan model. Model ini membatasi BENTUK (`models.free_form`): nama field aman (bukan
operator/path MongoDB), ≤ 150 field, nilai berbatas kedalaman/ukuran, angka hingga. Validasi isi master yang sudah ada
(daftar putih, `master_refs`, `_check_gl_refs`, `_check_item_flags`, metode bayar, karyawan/gaji, number series) tidak
berubah dan tetap berjalan dengan urutan yang sama.

Master menu: field eksplisit sesuai pemanggil (MenuRecipePage.jsx, body_hints agen AI). Angka dari form boleh teks angka
(perilaku lama `float(...)`), teks kosong = tidak diisi. Validasi isi & pesan 400 tetap di `services/menu_recipe_service.py`.
"""
from __future__ import annotations

from typing import Annotated, Any, Optional, Union

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, model_validator

from models.free_form import check_top_level

MAX_MASTER_FIELDS = 150


class MasterRecordIn(BaseModel):
    """Dokumen master (POST) / perubahan (PATCH) — lihat docstring modul untuk alasan bentuk bebas-terbatas."""
    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def _bounded(self):
        extra = self.model_extra or {}
        if len(extra) > MAX_MASTER_FIELDS:
            raise ValueError(f"Terlalu banyak field (maks. {MAX_MASTER_FIELDS})")
        check_top_level(extra)
        return self

    def as_dict(self) -> dict:
        return dict(self.model_extra or {})

    @classmethod
    def coerce(cls, payload: Any) -> dict:
        """Body → dict field yang dikirim. Pemanggil internal/tes yang memanggil handler langsung dengan dict tetap
        lewat batas bentuk yang sama."""
        return (payload if isinstance(payload, cls) else cls.model_validate(payload or {})).as_dict()


# ───────────────────────────── master menu ERP ─────────────────────────────

def _blank_none(v):
    return None if isinstance(v, str) and not v.strip() else v


Name = Annotated[str, StringConstraints(max_length=200)]
Id = Annotated[str, StringConstraints(max_length=100)]
_Finite = Annotated[float, Field(allow_inf_nan=False)]
LaxNum = Annotated[Optional[Union[int, _Finite]], BeforeValidator(_blank_none)]
Price = Annotated[Optional[Union[Annotated[int, Field(ge=0, le=10_000_000_000_000)],
                                 Annotated[float, Field(ge=0, le=10_000_000_000_000, allow_inf_nan=False)]]],
                  BeforeValidator(_blank_none)]


class _Menu(BaseModel):
    model_config = ConfigDict(extra="ignore")

    def sent(self) -> dict:
        return self.model_dump(exclude_unset=True)


class MenuItemCreateIn(_Menu):
    """POST /api/menu/items: {brand_id, name, category?, bucket?: food|beverage|other, price?, aliases?}."""
    brand_id: Optional[Id] = None
    name: Optional[Name] = None
    category: Optional[Name] = None
    bucket: Optional[Name] = None
    price: Price = None
    aliases: Optional[list[Name]] = Field(None, max_length=100)


class MenuItemUpdateIn(_Menu):
    """PATCH /api/menu/items/{id}: kirim hanya yang diubah."""
    name: Optional[Name] = None
    category: Optional[Name] = None
    bucket: Optional[Name] = None
    price: Price = None
    active: Optional[bool] = None
    needs_review: Optional[bool] = None
    add_aliases: Optional[list[Name]] = Field(None, max_length=100)
    remove_aliases: Optional[list[Name]] = Field(None, max_length=100)


class MenuMergeIn(_Menu):
    source_ids: list[Id] = Field(default_factory=list, max_length=200)


class RecipeLineIn(_Menu):
    """Baris resep. `item_name` = bahan usulan (AI/what-if) yang belum ada di master item (hanya simulasi)."""
    item_id: Optional[Id] = None
    item_name: Optional[Name] = None
    qty: LaxNum = None
    unit: Optional[Annotated[str, StringConstraints(max_length=20)]] = None
    waste_pct: LaxNum = None
    note: Optional[Annotated[str, StringConstraints(max_length=1000)]] = None


class RecipeIn(_Menu):
    """PUT /api/menu/items/{id}/recipe: {yield_qty, lines, instructions?, price?} → versi resep baru."""
    yield_qty: LaxNum = None
    lines: Optional[list[RecipeLineIn]] = Field(None, max_length=200)
    instructions: Optional[Annotated[str, StringConstraints(max_length=20_000)]] = None
    price: Price = None


class RecipeSimulateIn(RecipeIn):
    """POST /api/menu/recipe/simulate — what-if, tidak menyimpan."""

