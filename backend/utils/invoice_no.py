"""Normalisasi nomor invoice vendor — SATU fungsi untuk GR, AP, Impor Cerdas, migrasi, dan index unik.

Akar L-12 / E-15 (audit data 12 Des 2026): invoice vendor yang sama bisa dicatat dua kali karena varian huruf besar/kecil,
spasi, tanda baca ("INV/001" vs "inv-001" vs "INV 001") atau karakter tak terlihat (zero-width) — AP ganda bisa dibayar
dua kali. Kunci perbandingan = `invoice_no_norm`: huruf kecil (casefold), hanya huruf & angka (Unicode), tanpa spasi,
tanda baca, maupun karakter format/kontrol (zero-width, BOM). Kosong → None (tidak ikut index unik).
"""
from __future__ import annotations

import unicodedata


def normalize_invoice_no(value) -> str | None:
    if value is None:
        return None
    s = unicodedata.normalize("NFKC", str(value)).casefold()
    out = "".join(ch for ch in s if ch.isalnum())  # buang spasi, tanda baca, zero-width (Cf), kontrol
    return out or None


# Dokumen "aktif" untuk keunikan (dipakai index parsial & cek aplikasi — harus sama).
GR_ACTIVE_STATUSES = ["posted"]
AP_ACTIVE_STATUSES = ["open", "partial", "paid"]
INDEX_GR = "gr_vendor_invoice_norm_unique"
INDEX_AP = "ap_vendor_invoice_norm_unique"


def active_partial(statuses: list[str]) -> dict:
    return {"invoice_no_norm": {"$type": "string"}, "status": {"$in": statuses}, "deleted_at": None}
