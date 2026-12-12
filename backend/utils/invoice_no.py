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


async def backfill_invoice_no_norm(db) -> dict:
    """Isi `invoice_no_norm` untuk data lama (idempoten; dijalankan SEBELUM index unik dibuat)."""
    res = {}
    for coll in ("goods_receipts", "ap_ledgers"):
        n = 0
        async for d in db[coll].find({"invoice_no": {"$type": "string", "$ne": ""}}, {"id": 1, "invoice_no": 1, "invoice_no_norm": 1}):
            norm = normalize_invoice_no(d.get("invoice_no"))
            if d.get("invoice_no_norm") != norm:
                await db[coll].update_one({"_id": d["_id"]}, {"$set": {"invoice_no_norm": norm}})
                n += 1
        res[coll] = n
    return res


async def duplicate_groups(db, coll: str, statuses: list[str]) -> list[dict]:
    """Kelompok (vendor, nomor ternormalisasi) kembar di dokumen aktif — dilaporkan, TIDAK digabung otomatis."""
    groups: dict[tuple, list[str]] = {}
    async for d in db[coll].find({"invoice_no_norm": {"$type": "string"}, "status": {"$in": statuses}, "deleted_at": None},
                                 {"id": 1, "vendor_id": 1, "invoice_no_norm": 1}):
        groups.setdefault((d.get("vendor_id"), d["invoice_no_norm"]), []).append(d["id"])
    return [{"vendor_id": k[0], "invoice_no_norm": k[1], "ids": v} for k, v in groups.items() if len(v) > 1]
