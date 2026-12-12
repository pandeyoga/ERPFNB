"""Pengaman ekspor spreadsheet (S-16 / R3-10, audit data 2026-12-12; OWASP "CSV Injection", CWE-1236).

Data dari kanal publik (nama tamu reservasi, pelamar, pelanggan) bisa berisi teks seperti `=HYPERLINK(...)`. Saat staf
membuka ekspor di Excel/LibreOffice, teks itu dulu menjadi FORMULA aktif (bisa mengirim isi sel ke server luar).
Semua eksportir memakai helper ini:

- CSV: `safe_cell` / `safe_rows` — teks berawalan `= + - @ TAB CR` diberi prefiks `'` (angka murni seperti "-1500"
  dibiarkan, agar data numerik tidak berubah).
- XLSX xlsxwriter: `XLSXWRITER_OPTIONS` (`strings_to_formulas=False`) → teks selalu ditulis sebagai teks.
- XLSX openpyxl: `neutralize_openpyxl(wb)` sebelum disimpan — sel ber-tipe formula diubah menjadi teks (laporan
  tidak pernah menulis formula sengaja; bila kelak perlu, kecualikan selnya lewat `keep`).
"""
from __future__ import annotations

import re
from typing import Any, Iterable

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_PLAIN_NUMBER = re.compile(r"^[+-]?(\d+([.,]\d+)*|\d*[.,]\d+)([eE][+-]?\d+)?$")

# Opsi xlsxwriter.Workbook(..., options) / pd.ExcelWriter(engine_kwargs={"options": ...})
XLSXWRITER_OPTIONS = {"strings_to_formulas": False, "strings_to_urls": False}


def is_formula_like(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(FORMULA_PREFIXES) and not _PLAIN_NUMBER.match(value.strip())


def safe_cell(value: Any) -> Any:
    """Nilai sel aman untuk CSV: teks mirip formula → diawali `'`; selain itu tidak berubah."""
    return "'" + value if is_formula_like(value) else value


def safe_row(row: Any) -> Any:
    if isinstance(row, dict):
        return {k: safe_cell(v) for k, v in row.items()}
    if isinstance(row, (list, tuple)):
        return [safe_cell(v) for v in row]
    return safe_cell(row)


def safe_rows(rows: Iterable[Any]) -> list:
    return [safe_row(r) for r in rows]


def safe_dataframe(df):
    """Salinan DataFrame pandas dengan sel teks mirip formula diberi prefiks (untuk `to_csv`)."""
    import pandas as pd
    out = df.copy()
    for c in out.columns:   # object ATAU dtype string pandas ≥ 2 (pandas 3: teks default ber-dtype "str")
        if pd.api.types.is_object_dtype(out[c]) or pd.api.types.is_string_dtype(out[c]):
            out[c] = out[c].map(safe_cell).astype(object)
    return out


def neutralize_openpyxl(wb, keep: Iterable[str] = ()) -> int:
    """Ubah semua sel formula di workbook openpyxl menjadi teks biasa. Return jumlah sel yang dinetralkan."""
    keep_set = set(keep)
    n = 0
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if cell.data_type == "f" and f"{ws.title}!{cell.coordinate}" not in keep_set:
                    cell.data_type = "s"
                    n += 1
    return n
