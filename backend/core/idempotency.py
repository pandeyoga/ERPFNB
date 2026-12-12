"""Idempotensi permintaan uang — POST identik yang diulang menghasilkan SATU efek (audit data 2026-12-12, P0-15).

Masalah (L-09 / R4-18 / R1-04): retry setelah timeout (jaringan outlet seluler), klik ganda, atau agen AI yang mengulang
membuat voucher/receipt/kas kecil/urgent purchase ganda. Agen AI sudah mengirim header `Idempotency-Key`
(`services/ai/agent/executor.py`) tetapi server tidak membacanya.

Kontrak (desain minimal; middleware umum untuk semua POST = P1-15):
- Klien mengirim kunci unik PER AKSI PENGGUNA (bukan per percobaan) lewat header `Idempotency-Key`, atau field body
  `idempotency_key` / `client_request_id`. Tanpa kunci → perilaku lama (tidak ada dedup).
- Kunci berlaku per (pengguna, alur). Catatan disimpan di koleksi `idempotency_keys` dengan `_id` deterministik
  (sha256 pengguna+alur+kunci) → keunikan dijamin MongoDB tanpa bergantung index tambahan; umur 2 hari (retensi registri).
- Ulangan setelah sukses → hasil pertama diputar ulang (dokumen terkini, `idempotent_replay: true`), tanpa efek baru.
- Ulangan saat percobaan pertama masih berjalan → 409. Kunci sama dengan isi berbeda → 422.
- Percobaan yang gagal (galat) menghapus catatannya → ulangan dengan kunci sama dijalankan normal.

Dipakai: voucher kas (`cash_bank_service.create_voucher`, termasuk `post_now`), penerimaan AR
(`_ar/receipt.record_receipt`), kas kecil (`outlet_service.add_petty_cash`), urgent purchase
(`outlet_service.create_urgent_purchase`).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from pymongo.errors import DuplicateKeyError

from core.db import get_db
from core.exceptions import ConflictError, ValidationError

HEADER = "Idempotency-Key"
BODY_FIELDS = ("idempotency_key", "client_request_id")
COLLECTION = "idempotency_keys"
MAX_LEN = 200


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def key_from(payload: Optional[dict] = None, request: Any = None) -> Optional[str]:
    """Kunci dari header (prioritas) atau body. String kosong = tidak ada kunci."""
    raw = None
    if request is not None:
        raw = request.headers.get(HEADER)
    if not raw and isinstance(payload, dict):
        raw = next((payload.get(f) for f in BODY_FIELDS if payload.get(f)), None)
    if raw is None:
        return None
    key = str(raw).strip()
    if not key:
        return None
    if len(key) > MAX_LEN:
        raise ValidationError(f"{HEADER} maksimal {MAX_LEN} karakter", field="idempotency_key")
    return key


def with_request_key(payload: Optional[dict], request: Any) -> dict:
    """Router: salin header `Idempotency-Key` ke payload (`idempotency_key`) agar service memakai satu jalur."""
    out = dict(payload or {})
    key = key_from(None, request)
    if key and not out.get("idempotency_key"):
        out["idempotency_key"] = key
    return out


def fingerprint(payload: Any) -> str:
    """Sidik isi permintaan (tanpa field kunci) — kunci sama dengan isi berbeda ditolak."""
    body = {k: v for k, v in payload.items() if k not in BODY_FIELDS} if isinstance(payload, dict) else payload
    raw = json.dumps(body, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _record_id(user_id: str, scope: str, key: str) -> str:
    return hashlib.sha256(f"{user_id}\x1f{scope}\x1f{key}".encode()).hexdigest()


async def run_once(scope: str, key: Optional[str], *, user_id: str, payload: Any,
                   run: Callable[[], Awaitable[dict]], load: Callable[[str], Awaitable[dict]]) -> dict:
    """Jalankan `run()` paling banyak sekali per (pengguna, `scope`, kunci).

    `run` mengembalikan dokumen hasil (wajib ber-`id`); `load(id)` memuat dokumen itu untuk diputar ulang.
    """
    if not key:
        return await run()
    db = get_db()
    rid = _record_id(user_id, scope, key)
    fp = fingerprint(payload)
    try:
        await db[COLLECTION].insert_one({"_id": rid, "id": rid, "user_id": user_id, "scope": scope,
                                         "key_hash": hashlib.sha256(key.encode()).hexdigest(), "fingerprint": fp,
                                         "status": "processing", "result_id": None, "created_at": _now(),
                                         "updated_at": _now()})
    except DuplicateKeyError:
        rec = await db[COLLECTION].find_one({"_id": rid}) or {}
        if rec.get("fingerprint") != fp:
            raise ValidationError(f"{HEADER} sudah dipakai untuk permintaan lain dengan isi berbeda — buat kunci baru",
                                  code="IDEMPOTENCY_KEY_REUSED", status_code=422)
        if rec.get("status") == "done" and rec.get("result_id"):
            doc = await load(rec["result_id"])
            return {**doc, "idempotent_replay": True}
        raise ConflictError("Permintaan yang sama sedang diproses — tunggu sebentar lalu muat ulang daftar",
                            code="IDEMPOTENCY_IN_PROGRESS")
    try:
        result = await run()
    except BaseException:
        await db[COLLECTION].delete_one({"_id": rid, "status": "processing"})
        raise
    await db[COLLECTION].update_one({"_id": rid}, {"$set": {"status": "done", "result_id": (result or {}).get("id"),
                                                            "updated_at": _now()}})
    return result
