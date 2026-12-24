"""Klaim transisi status atomik — satu pintu untuk "cek status lalu ubah" (audit data 2026-12-12, P0-7).

Masalah yang ditutup (L-05..L-08, R4-A1): pola `doc = find_one(...); if doc["status"] != "x": raise; update_one({"id": ...})`
membiarkan dua permintaan bersamaan (klik ganda, dua pengguna, retry) sama-sama lolos cek lalu sama-sama menjalankan
efek samping (jurnal, saldo, stok, pembayaran). Di MongoDB, cara benar adalah satu `find_one_and_update` dengan status asal
di filter (compare-and-set): hanya SATU pemanggil yang menang, sisanya mendapat 409.

Aturan pakai:
- Efek samping (jurnal, saldo, stok, notifikasi) hanya dijalankan SETELAH klaim menang.
- Bila efek samping bisa gagal, pakai `claimed(...)`: status dipindah ke status antara (mis. "posting"), efek dijalankan,
  lalu status akhir ditetapkan; bila efek gagal, status dikembalikan ke asal dan galat diteruskan (tidak ada dokumen
  "disetujui tapi jurnalnya tidak ada").
- Untuk saldo, pakai `$inc` dengan syarat di filter (mis. `{"outstanding": {"$gte": amt}}`), bukan hitung di Python.
- Bila syaratnya melintasi banyak dokumen (jatah harian, "belum dipakai data lain", kapasitas), tidak ada satu dokumen
  yang bisa diklaim: pakai `short_lock(...)` di sekeliling cek + tulis.
"""
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Iterable, Optional, Union

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.db import get_db
from core.exceptions import ConflictError
from core.clock import now_iso as _now

Statuses = Union[str, Iterable[Optional[str]]]


def _as_list(s: Statuses) -> list:
    return [s] if isinstance(s, str) or s is None else list(s)


async def claim_transition(coll: str, doc_id: str, from_status: Statuses, to_status: str, *,
                           set_fields: Optional[dict] = None, extra_filter: Optional[dict] = None,
                           field: str = "status", inc: Optional[dict] = None, push: Optional[dict] = None,
                           message: Optional[str] = None, include_deleted: bool = False,
                           unset: Optional[Iterable[str]] = None, code: Optional[str] = None) -> dict:
    """Pindahkan `field` dokumen `doc_id` dari salah satu `from_status` ke `to_status` secara atomik.

    Mengembalikan dokumen SESUDAH diubah. Bila dokumen tidak ada, terhapus, statusnya sudah bukan `from_status`,
    atau `extra_filter` tidak cocok → `ConflictError` (409) dan TIDAK ada yang berubah. `unset` = field yang dihapus
    bersamaan (mis. `claimed_at`/`claim_from` saat penyapu klaim menyelesaikan/melepas klaim — L-33). `code` = kode galat
    409 khusus (bawaan `CONFLICT`) agar klien bisa membedakan jenis konflik (P1-7).
    """
    flt: dict[str, Any] = {"id": doc_id, field: {"$in": _as_list(from_status)}, **(extra_filter or {})}
    if not include_deleted:
        flt.setdefault("deleted_at", None)
    upd: dict[str, Any] = {"$set": {field: to_status, "updated_at": _now(), **(set_fields or {})}}
    if inc:
        upd["$inc"] = inc
    if push:
        upd["$push"] = push
    if unset:
        upd["$unset"] = {k: "" for k in unset}
    doc = await get_db()[coll].find_one_and_update(flt, upd, return_document=ReturnDocument.AFTER)
    if not doc:
        raise ConflictError(message or "Status dokumen sudah berubah (mungkin diproses pengguna lain atau klik ganda) — "
                                       "muat ulang halaman lalu coba lagi", code=code)
    return doc


async def release_claim(coll: str, doc_id: str, from_status: str, to_status: str, *, field: str = "status",
                        set_fields: Optional[dict] = None, unset: Optional[Iterable[str]] = None) -> bool:
    """Kembalikan klaim (status antara → status asal) bila efek samping gagal. True bila berhasil dikembalikan."""
    upd: dict[str, Any] = {"$set": {field: to_status, "updated_at": _now(), **(set_fields or {})}}
    if unset:
        upd["$unset"] = {k: "" for k in unset}
    res = await get_db()[coll].update_one({"id": doc_id, field: from_status}, upd)
    return bool(res.modified_count)


@asynccontextmanager
async def claimed(coll: str, doc_id: str, from_status: Statuses, via_status: str, to_status: str, *,
                  set_fields: Optional[dict] = None, done_fields: Optional[dict] = None,
                  extra_filter: Optional[dict] = None, field: str = "status",
                  message: Optional[str] = None, code: Optional[str] = None) -> AsyncIterator[dict]:
    """Klaim dua fase: asal → `via_status` (antara) → efek samping di blok `async with` → `to_status`.

        async with claimed("credit_notes", nid, "approved", "posting", "posted") as doc:
            await post_journal(doc)          # gagal → status kembali "approved", galat diteruskan

    Proses yang mati di tengah meninggalkan dokumen di `via_status` (terlihat, bisa disapu/diulang), bukan di status
    akhir tanpa efek. `done_fields` ditulis bersama status akhir.
    """
    froms = _as_list(from_status)
    doc = None
    for i, origin in enumerate(froms):  # tiap percobaan atomik; asal yang menang dicatat agar bisa dikembalikan
        try:
            doc = await claim_transition(coll, doc_id, origin, via_status, extra_filter=extra_filter, field=field,
                                         set_fields={"claimed_at": _now(), "claim_from": origin, **(set_fields or {})},
                                         message=message, code=code)
            break
        except ConflictError:
            if i == len(froms) - 1:
                raise
    assert doc is not None
    try:
        yield doc
    except BaseException:
        await release_claim(coll, doc_id, via_status, doc["claim_from"], field=field,
                            unset=["claimed_at", "claim_from"])
        raise
    res = await get_db()[coll].update_one({"id": doc_id, field: via_status},
                                          {"$set": {field: to_status, "updated_at": _now(), **(done_fields or {})},
                                           "$unset": {"claimed_at": "", "claim_from": ""}})
    if not res.modified_count:
        raise ConflictError(message or "Status dokumen berubah saat diproses — muat ulang lalu periksa hasilnya", code=code)


@asynccontextmanager
async def short_lock(key: str, *, message: str, code: Optional[str] = None, field: Optional[str] = None,
                     coll: Any = None, ttl: float = 30, wait: float = 10.0) -> AsyncIterator[None]:
    """Satu pemegang per `key` untuk cek + tulis yang singkat (lintas worker/instance): dokumen ber-`_id` unik di
    `short_locks` (atau koleksi kunci milik modul pemanggil, `coll`).
    Kunci yatim (proses mati) diambil alih sesudah `ttl` detik; menunggu lebih dari `wait` detik → 409."""
    locks = get_db()["short_locks"] if coll is None else coll
    token, loop = uuid.uuid4().hex, asyncio.get_running_loop()
    deadline = loop.time() + wait
    while True:
        now = datetime.now(timezone.utc)
        try:
            await locks.insert_one({"_id": key, "token": token, "expires_at": now + timedelta(seconds=ttl)})
            break
        except DuplicateKeyError:
            await locks.delete_one({"_id": key, "expires_at": {"$lt": now}})
            if loop.time() >= deadline:
                raise ConflictError(message, code=code, field=field)
            await asyncio.sleep(0.02)
    try:
        yield
    finally:
        await locks.delete_one({"_id": key, "token": token})
