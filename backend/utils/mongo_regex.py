"""Filter `$regex` MongoDB yang aman untuk nilai dari pengguna (audit data 2026-12-12 S-22 / R6-04, CWE-943/1333).

Nilai dari pengguna (nama baris KDO/BDO, parameter `period`/`year`) yang dipakai mentah sebagai regex membuat
`"Ayam (potong"` gagal dikompilasi (500), `".*"` mencocokkan dokumen mana pun, dan pola bertingkat bisa membuat query
lambat (ReDoS). Semua nilai di sini di-`re.escape` sehingga dicocokkan sebagai teks biasa.
"""
from __future__ import annotations

import re


def prefix_match(value) -> dict:
    """`{"$regex": "^<value>"}` dengan nilai di-escape — filter "diawali" (periode "2026-11", tahun "2026")."""
    return {"$regex": f"^{re.escape(str(value))}"}


def exact_ci(value) -> dict:
    """Sama persis tanpa membedakan huruf besar/kecil — mis. mencari item master berdasarkan nama."""
    return {"$regex": f"^{re.escape(str(value))}$", "$options": "i"}


def contains_ci(value) -> dict:
    """Memuat teks ini di mana saja, tanpa membedakan huruf besar/kecil — kotak "Cari"."""
    return {"$regex": re.escape(str(value)), "$options": "i"}
