"""Satuan kanonis stok (audit data 2026-12-12: L-16 / E-23, A2-07, A2-08, R4-28).

Setiap item punya satu satuan dasar `items.unit_default`. Semua mutasi stok disimpan dalam satuan dasar itu
(`qty`, `unit`, `unit_cost` per satuan dasar) — dulu PO "2.000 g" untuk item "kg" menambah stok 2.000 kg dan
penjumlahan qty lintas satuan dianggap sah. Satuan input disimpan sebagai jejak (`unit_input`, `qty_input`,
`unit_factor`).

Konversi (urutan):
1. satuan sama dengan satuan dasar (abaikan huruf besar/spasi; sinonim berfaktor sama mis. "gram"/"g") → faktor 1;
2. `items.conversion_units` = [{"unit": "dus", "factor": 12}] → 1 dus = 12 satuan dasar;
3. dimensi sama di `services/ai_purchasing/units.py` (massa kg/g/ons, volume l/ml, hitungan pcs/butir) → faktornya;
4. selain itu DITOLAK (`ValidationError`) — misalnya "dus" untuk item "kg" tanpa konversi terdaftar.

Item tanpa `unit_default` (data lama) atau tidak ditemukan di master: qty dipakai apa adanya (tanpa konversi).
"""
from __future__ import annotations

import re
from typing import Optional

from core.db import get_db
from core.exceptions import ValidationError
from services.ai_purchasing.units import dim_of


def _norm(unit: Optional[str]) -> str:
    return re.sub(r"[^a-z]", "", (unit or "").lower())


def same_unit(a: Optional[str], b: Optional[str]) -> bool:
    if _norm(a) == _norm(b):
        return True
    da, fa = dim_of(a)
    db_, fb = dim_of(b)
    return bool(da) and da == db_ and abs(fa - fb) < 1e-12 and da in ("kg", "l", "pcs")


def factor_to_base(item: Optional[dict], unit: Optional[str]) -> tuple[float, Optional[str]]:
    """(faktor ke satuan dasar, satuan dasar). Tidak bisa dikonversi → ValidationError."""
    base = (item or {}).get("unit_default")
    if not base:
        return 1.0, unit or None
    if not unit or same_unit(unit, base):
        return 1.0, base
    for cu in (item or {}).get("conversion_units") or []:
        if isinstance(cu, dict) and _norm(cu.get("unit")) == _norm(unit):
            try:
                f = float(cu.get("factor") or 0)
            except (TypeError, ValueError):
                f = 0.0
            if f > 0:
                return f, base
    ud, uf = dim_of(unit)
    bd, bf = dim_of(base)
    if ud and ud == bd and ud in ("kg", "l", "pcs") and bf:
        return uf / bf, base
    name = (item or {}).get("name") or (item or {}).get("id") or "item"
    raise ValidationError(
        f"Satuan '{unit}' untuk {name} tidak bisa dikonversi ke satuan dasar '{base}' — gunakan satuan dasar atau "
        f"daftarkan konversi di master item (mis. 1 {unit} = N {base})", field="unit")


def to_base(item: Optional[dict], qty: float, unit: Optional[str]) -> tuple[float, float, Optional[str]]:
    """(qty dalam satuan dasar, faktor, satuan dasar)."""
    f, base = factor_to_base(item, unit)
    return round(float(qty) * f, 6), f, base


def fmt_qty(qty: float, *, sign: bool = False) -> str:
    """Jumlah stok untuk kalimat: maks. 3 desimal tanpa nol berlebih, format Indonesia (1.250,5). `sign` = +/− di depan
    (sama dengan `fmtQty` di layar)."""
    q = round(float(qty or 0), 3)
    text = f"{abs(q):,.3f}".rstrip("0").rstrip(".").translate(str.maketrans(",.", ".,"))
    return ("−" if q < 0 else "+" if sign and q > 0 else "") + text


async def load_items(item_ids) -> dict[str, dict]:
    """Master item (satuan dasar, konversi, flag pelacakan batch/kedaluwarsa — ADR-0013) per id — termasuk item yang sudah
    dihapus (mutasi lama tetap bisa dinilai)."""
    ids = sorted({i for i in item_ids if i})
    if not ids:
        return {}
    cur = get_db().items.find({"id": {"$in": ids}},
                              {"_id": 0, "id": 1, "name": 1, "unit_default": 1, "conversion_units": 1, "deleted_at": 1,
                               "track_batch": 1, "track_expiry": 1})
    return {d["id"]: d async for d in cur}


async def validate_line_units(lines: list[dict], *, unit_field: str = "unit") -> None:
    """Untuk dokumen hulu (PO/PR): tolak lebih awal satuan baris yang tidak bisa dikonversi ke satuan dasar item."""
    items = await load_items(ln.get("item_id") for ln in lines or [])
    for ln in lines or []:
        it = items.get(ln.get("item_id"))
        if it:
            factor_to_base(it, ln.get(unit_field))
