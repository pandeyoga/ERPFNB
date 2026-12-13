"""Buku migrasi data `schema_migrations` (audit data 2026-12-12 L-58 / R1-18; ADR-0014).

Dulu migrasi data saat boot (`services/data_migrations.py`, backfill di `core/db.py`, migrasi modul lain di
`server.py`) mengubah dokumen — termasuk buku besar — tanpa catatan kapan dan berapa dokumen yang berubah.

`run_migration(id, fn)` membungkus satu migrasi TANPA mengubah logikanya:
- satu dokumen per migrasi (`_id` = `migration_id`, unik): versi, mode, status run terakhir, waktu mulai/selesai,
  hasil (`last_result`) & jumlah dokumen berubah (`last_changed`), jumlah run, galat terakhir;
- `history` (≤ HISTORY_MAX entri terakhir) hanya untuk run yang mengubah data atau gagal — jejak audit tanpa tumbuh
  tiap boot;
- kunci per migrasi (`lock_owner`/`lock_until`, sewa `LEASE` yang diperpanjang selama migrasi berjalan): dua proses yang start bersamaan tidak menjalankan
  migrasi yang sama berbarengan. Proses kedua MENUNGGU sampai kunci lepas lalu melewati migrasi itu (baru saja
  dijalankan proses pertama), sehingga urutan langkah boot di tiap proses tetap terjaga. Kunci proses yang mati
  kedaluwarsa sendiri;
- mode `every_boot` (migrasi lama: tetap jalan tiap boot, idempoten — perilaku lama) atau `once` (sekali per
  `version`; naikkan versi untuk menjalankan ulang);
- galat dicatat (`status: failed`) lalu DILEMPAR ULANG — penanganan galat pemanggil tidak berubah.

Waktu disimpan sebagai BSON Date (koleksi baru, KP-27).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import socket
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable

from core.clock import now_utc

logger = logging.getLogger("aurora.migrations")

COLLECTION = "schema_migrations"
EVERY_BOOT = "every_boot"
ONCE = "once"
MODES = (EVERY_BOOT, ONCE)
HISTORY_MAX = 50
LEASE = timedelta(minutes=15)
WAIT_S = 300.0


def _owner() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _jsonable(v: Any, depth: int = 0) -> Any:
    """Hasil migrasi → nilai yang aman disimpan & dibaca (ringkas: daftar ≤ 20, teks ≤ 300)."""
    if depth > 4:
        return str(v)[:300]
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k)[:80]: _jsonable(x, depth + 1) for k, x in list(v.items())[:50]}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x, depth + 1) for x in list(v)[:20]]
    return str(v)[:300]


# Kunci hasil yang MELAPORKAN (dilewati, kembar, tak tertaut, galat), bukan dokumen yang diubah.
_REPORT_KEY = re.compile(r"skip|dup|clash|unlink|unknown|conflict|review|unparsed|error|fail|dry_run", re.I)


def changed_count(result: Any) -> int:
    """Jumlah dokumen yang diubah menurut hasil migrasi: kunci `changed` bila ada, selain itu jumlah angka (bukan bool)
    di luar kunci laporan (`_REPORT_KEY`) — hasil migrasi lama berbentuk {kategori: jumlah}. `0` = tidak ada yang
    berubah (laporan lengkap tetap di `last_result`)."""
    if isinstance(result, bool) or result is None:
        return 0
    if isinstance(result, (int, float)):
        return int(result)
    if isinstance(result, dict):
        if isinstance(result.get("changed"), (int, float)) and not isinstance(result.get("changed"), bool):
            return int(result["changed"])
        return sum(changed_count(x) for k, x in result.items() if not _REPORT_KEY.search(str(k)))
    if isinstance(result, (list, tuple, set)):
        return len(result)
    return 0


async def run_migration(migration_id: str, fn: Callable[[], Awaitable[Any]], *, version: int = 1,
                        mode: str = EVERY_BOOT, title: str = "", wait_s: float = WAIT_S, poll_s: float = 0.5,
                        lease: timedelta = LEASE) -> Any:
    """Jalankan `fn()` sebagai migrasi tercatat. Kembalikan hasil `fn` (None bila dilewati)."""
    from pymongo import ReturnDocument
    from pymongo.errors import DuplicateKeyError

    from core.db import get_db
    if mode not in MODES:
        raise ValueError(f"mode migrasi tidak dikenal: {mode!r}")
    col = get_db()[COLLECTION]
    owner = _owner()
    try:  # dokumen buku: dua proses meng-upsert bersamaan → tetap satu (kunci _id)
        await col.update_one({"_id": migration_id}, {"$setOnInsert": {
            "id": migration_id, "migration_id": migration_id, "title": title or migration_id, "runs": 0,
            "status": "pending", "created_at": now_utc(), "lock_owner": None, "lock_until": None, "history": []}},
            upsert=True)
    except DuplicateKeyError:
        pass

    waited = False
    deadline = time.monotonic() + max(wait_s, 0)
    while True:
        doc = await col.find_one_and_update(
            {"_id": migration_id, "$or": [{"lock_until": None}, {"lock_until": {"$lt": now_utc()}}]},
            {"$set": {"lock_owner": owner, "lock_until": now_utc() + lease}},
            return_document=ReturnDocument.AFTER)
        if doc is not None:
            break
        if time.monotonic() >= deadline:
            logger.warning("migrasi %s: masih dikunci proses lain setelah %.0f dtk — dilewati di proses ini",
                           migration_id, wait_s)
            return None
        waited = True
        await asyncio.sleep(poll_s)

    async def _release(extra: dict | None = None, push: dict | None = None, inc: dict | None = None) -> None:
        upd: dict = {"$set": {"lock_owner": None, "lock_until": None, **(extra or {})}}
        if push:
            upd["$push"] = {"history": {"$each": [push], "$slice": -HISTORY_MAX}}
        if inc:
            upd["$inc"] = inc
        await col.update_one({"_id": migration_id, "lock_owner": owner}, upd)

    if mode == ONCE and doc.get("applied_version") == version:
        await _release()
        return None
    if waited and mode == EVERY_BOOT and doc.get("status") == "applied":
        await _release()  # proses lain baru saja menjalankannya selama kita menunggu
        return None

    started = now_utc()
    t0 = time.monotonic()
    await col.update_one({"_id": migration_id, "lock_owner": owner}, {"$set": {
        "status": "running", "version": version, "mode": mode, "title": title or doc.get("title") or migration_id,
        "last_started_at": started, "last_owner": owner}})

    async def _heartbeat() -> None:  # migrasi panjang: perpanjang sewa agar proses lain tidak mengambil alih
        while True:
            await asyncio.sleep(max(lease.total_seconds() / 3, 0.01))
            await col.update_one({"_id": migration_id, "lock_owner": owner}, {"$set": {"lock_until": now_utc() + lease}})

    hb = asyncio.create_task(_heartbeat())
    try:
        result = await fn()
    except BaseException as e:  # noqa: BLE001 — dicatat lalu dilempar ulang (perilaku pemanggil tetap)
        hb.cancel()
        finished = now_utc()
        err = f"{type(e).__name__}: {e}"[:500]
        try:
            await _release({"status": "failed", "last_finished_at": finished, "last_error": err,
                            "last_duration_ms": int((time.monotonic() - t0) * 1000)},
                           push={"version": version, "started_at": started, "finished_at": finished,
                                 "status": "failed", "error": err, "by": owner},
                           inc={"runs": 1})
        except Exception:  # noqa: BLE001
            logger.exception("migrasi %s: gagal mencatat kegagalan", migration_id)
        raise
    hb.cancel()
    finished = now_utc()
    res = _jsonable(result)
    n = changed_count(result)
    extra = {"status": "applied", "last_finished_at": finished, "last_result": res, "last_changed": n,
             "last_error": None, "last_duration_ms": int((time.monotonic() - t0) * 1000)}
    if mode == ONCE:
        extra.update({"applied_version": version, "applied_at": finished})
    if not doc.get("first_applied_at"):
        extra["first_applied_at"] = finished
    push = {"version": version, "started_at": started, "finished_at": finished, "status": "applied",
            "changed": n, "result": res, "by": owner} if n else None
    await _release(extra, push=push, inc={"runs": 1})
    if n:
        logger.info("migrasi %s v%s: %d perubahan %s", migration_id, version, n, res)
    return result


async def list_migrations() -> list[dict]:
    """Isi buku migrasi (diagnosa/Admin): tanpa riwayat lengkap."""
    from core.db import get_db, serialize
    out = []
    async for d in get_db()[COLLECTION].find({}, {"history": 0}).sort("migration_id", 1):
        out.append(serialize(d))
    return out
