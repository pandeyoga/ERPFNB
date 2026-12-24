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


def _conversions(item: Optional[dict]) -> list[dict]:
    """`items.conversion_units` yang sah: [{unit, factor > 0}]."""
    out = []
    for cu in (item or {}).get("conversion_units") or []:
        try:
            f = float(cu.get("factor") or 0) if isinstance(cu, dict) else 0.0
        except (TypeError, ValueError):
            f = 0.0
        if f > 0 and _norm(cu.get("unit")):
            out.append({"unit": cu["unit"].strip(), "factor": f})
    return out


_SAME_DIM = {"kg": ("kg", "g", "ons"), "l": ("l", "ml")}     # satuan sedimensi yang ditawarkan di pilihan satuan


def units_of(item: Optional[dict]) -> list[dict]:
    """Satuan yang bisa dipakai di PR/RFQ/PO/GR item ini: satuan dasar, konversi terdaftar, lalu satuan sedimensi."""
    base = (item or {}).get("unit_default")
    if not base:
        return []
    out = [{"unit": base, "factor": 1.0}, *_conversions(item)]
    dim, bf = dim_of(base)
    known = {_norm(u["unit"]) for u in out}
    out += [{"unit": u, "factor": dim_of(u)[1] / bf} for u in _SAME_DIM.get(dim, ())
            if _norm(u) not in known and not same_unit(u, base)]
    return out


def clean_conversion_units(value, base: Optional[str]) -> list[dict]:
    """Isian "Konversi satuan" di master item: 1 `unit` = `factor` satuan dasar. Salah isi → ValidationError."""
    def bad(msg: str) -> ValidationError:
        return ValidationError(f"Konversi satuan: {msg}", field="conversion_units")
    if value is not None and not isinstance(value, list):
        raise bad("format tidak dikenal")
    out: list[dict] = []
    for row in value or []:
        unit = str((row.get("unit") if isinstance(row, dict) else "") or "").strip()
        if not _norm(unit):
            raise bad("nama satuan wajib diisi dengan huruf, mis. dus")
        try:
            factor = float(row.get("factor") or 0)
        except (TypeError, ValueError):
            factor = 0.0
        if not 0 < factor < 1e9:
            raise bad(f"isi 1 {unit} = berapa {base or 'satuan dasar'} dengan angka lebih dari 0")
        if same_unit(unit, base):
            raise bad(f"'{unit}' sama dengan satuan dasar — hapus barisnya")
        if any(_norm(u["unit"]) == _norm(unit) for u in out):
            raise bad(f"'{unit}' tertulis dua kali (angka dan spasi diabaikan) — bedakan namanya, mis. dus besar")
        out.append({"unit": unit, "factor": factor})
    return out


def factor_to_base(item: Optional[dict], unit: Optional[str]) -> tuple[float, Optional[str]]:
    """(faktor ke satuan dasar, satuan dasar). Tidak bisa dikonversi → ValidationError."""
    base = (item or {}).get("unit_default")
    if not base:
        return 1.0, unit or None
    if not unit or same_unit(unit, base):
        return 1.0, base
    for cu in _conversions(item):
        if _norm(cu["unit"]) == _norm(unit):
            return cu["factor"], base
    ud, uf = dim_of(unit)
    bd, bf = dim_of(base)
    if ud and ud == bd and ud in ("kg", "l", "pcs") and bf:
        return uf / bf, base
    name = (item or {}).get("name") or (item or {}).get("id") or "item"
    raise ValidationError(
        f"Satuan '{unit}' untuk {name} tidak bisa dikonversi ke satuan dasar '{base}'. "
        f"Pakai {', '.join(u['unit'] for u in units_of(item))}, atau minta admin mendaftarkannya di Master Data → Items → "
        f"Konversi satuan (1 {unit} = berapa {base})", field="unit")


def to_base(item: Optional[dict], qty: float, unit: Optional[str]) -> tuple[float, float, Optional[str]]:
    """(qty dalam satuan dasar, faktor, satuan dasar)."""
    f, base = factor_to_base(item, unit)
    return round(float(qty) * f, 6), f, base


def convert_price(item: Optional[dict], price, unit_from: Optional[str], unit_to: Optional[str] = None) -> Optional[float]:
    """Harga per `unit_from` → harga per `unit_to` (kosong = satuan dasar barang). None bila satuannya tidak sebanding —
    pemanggil tidak boleh menampilkan atau membandingkan harga itu (dulu "Rp 57 per gram" tampil sebagai "Rp 57/kg")."""
    if not (item or {}).get("unit_default"):
        same = not unit_from or not unit_to or same_unit(unit_from, unit_to)
        return float(price) if same else None   # money-ok: harga per satuan (tarif), bukan nominal
    try:
        f_from, f_to = (factor_to_base(item, u)[0] for u in (unit_from, unit_to))
    except ValidationError:
        return None
    return round(float(price) / f_from * f_to, 6)   # money-ok: harga per satuan (tarif), bukan nominal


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


async def checked_lines(lines: list[dict], *, unit_field: str = "unit") -> tuple[list[dict], dict[str, dict]]:
    """Baris dokumen hulu (PR/RFQ/PO) dengan satuan yang sudah diperiksa + master itemnya. M-162: satuan salah dicegat
    sejak dokumen dibuat (dulu baru di GR, saat barang sudah di gudang); satuan kosong = satuan dasar item."""
    items = await validate_line_units(lines, unit_field=unit_field)
    return [ln if ln.get(unit_field) else
            {**ln, unit_field: (items.get(ln.get("item_id")) or {}).get("unit_default") or "pcs"} for ln in lines], items


async def validate_line_units(lines: list[dict], *, unit_field: str = "unit", number_rows: bool = True) -> dict[str, dict]:
    """Tolak satuan baris yang tidak bisa dikonversi ke satuan dasar item. Mengembalikan master item per id."""
    items = await load_items(ln.get("item_id") for ln in lines or [])
    for n, ln in enumerate(lines or [], 1):
        it = items.get(ln.get("item_id"))
        if it:
            try:
                factor_to_base(it, ln.get(unit_field))
            except ValidationError as exc:
                raise ValidationError(f"Baris {n}: {exc.message}" if number_rows else exc.message, field="unit") from exc
    return items
