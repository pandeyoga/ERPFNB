"""Kode acak yang bisa ditukar/dibagikan (referral, voucher) — audit data 2026-12-12 S-32 / R6-10 (CWE-338).

Dulu memakai modul `random` (PRNG Mersenne Twister: keluaran bisa ditebak dari sampel) dan referral hanya 4 karakter
(36⁴ ≈ 1,7 juta → tabrakan pasti terjadi pada ribuan member, kode bisa ditebak beruntun). Sekarang:
- CSPRNG `secrets`, alfabet 32 karakter tanpa yang mirip (0/O, 1/I) → 5 bit per karakter;
- unik dijaga index unik di DB (`core/db.py`); tabrakan yang sangat jarang dibuat ulang saat insert/update.
"""
from __future__ import annotations

import secrets
from typing import Callable

from pymongo.errors import DuplicateKeyError

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # 32 karakter: tanpa I, O, 0, 1
MAX_ATTEMPTS = 5


def secure_code(length: int, alphabet: str = CODE_ALPHABET) -> str:
    """`length` karakter acak dari CSPRNG (`secrets`)."""
    return "".join(secrets.choice(alphabet) for _ in range(length))


def is_duplicate_on(err: DuplicateKeyError, field: str) -> bool:
    """True bila DuplicateKeyError berasal dari index yang memuat `field` (bukan index unik lain, mis. telepon)."""
    det = getattr(err, "details", None) or {}
    if field in (det.get("keyPattern") or {}) or field in (det.get("keyValue") or {}):
        return True
    return field in str(det.get("errmsg") or err)


async def insert_with_unique_code(coll, doc: dict, field: str, generate: Callable[[], str],
                                  attempts: int = MAX_ATTEMPTS):
    """insert_one; bila kode di `field` bertabrakan (index unik), buat kode baru lalu ulangi. Galat unik lain diteruskan."""
    for i in range(attempts):
        try:
            return await coll.insert_one(doc)
        except DuplicateKeyError as e:
            if not doc.get(field) or not is_duplicate_on(e, field) or i == attempts - 1:
                raise
            doc.pop("_id", None)
            doc[field] = generate()


async def set_unique_code(coll, flt: dict, field: str, generate: Callable[[], str],
                          attempts: int = MAX_ATTEMPTS) -> str:
    """Isi `field` dokumen `flt` dengan kode unik baru (mis. backfill referral member lama). → kode yang dipakai."""
    for i in range(attempts):
        code = generate()
        try:
            await coll.update_one(flt, {"$set": {field: code}})
            return code
        except DuplicateKeyError as e:
            if not is_duplicate_on(e, field) or i == attempts - 1:
                raise
    raise RuntimeError("unreachable")
