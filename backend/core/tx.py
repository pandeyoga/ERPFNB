"""Transaksi MongoDB multi-dokumen — satu pintu (audit data 2026-12-12: L-19, L-20 / R1-05, R1-10; P1-13 dimajukan).

Alur uang menulis beberapa dokumen berurutan (GR → mutasi stok → hutang → jurnal; payment run → payment → jurnal;
posting payroll → jurnal → cicilan kasbon). Tanpa transaksi, galat atau proses mati di tengah meninggalkan data
setengah jadi. Sejak deploy memakai replica set (`docker-compose.yml`: `--replSet rs0`), alur itu dibungkus transaksi:

    from core.tx import run_in_transaction, tx_active

    async def _tulis():                       # semua tulisan di sini: jadi semua, atau tidak sama sekali
        je = await journal_service.post_for_gr(gr_doc, user_id=uid)
        await simpan_dokumen(gr_doc)          # insert_one/update_one biasa lewat get_db()
        await catat_hutang(ap)
        return je
    je = await run_in_transaction(_tulis)     # TransientTransactionError (WriteConflict, failover) → diulang utuh
    # contoh nyata: services/procurement_service.py::_post_gr_unlocked

    async with transaction() as session:      # bentuk blok: isi blok TIDAK diulang (hanya commit); galat transient
        ...                                   # diteruskan ke pemanggil. Pilih run_in_transaction bila bisa.

Sesi tidak perlu diteruskan manual: selama transaksi, koleksi dari `get_db()` (core/db.py) menyuntikkan `session=` ke
setiap operasi yang dipanggil dari task yang sama. `session=` eksplisit tetap dihormati (`session=None` = sengaja di luar
transaksi). Panggilan bersarang ikut transaksi luar.

FALLBACK: MongoDB standalone (instalasi lama yang belum di-upgrade) dan mongomock di tes tidak mendukung transaksi →
fungsi dijalankan biasa (perilaku lama, TANPA atomisitas) dan peringatan dicatat SEKALI. Karena itu kompensasi lama
dipertahankan untuk mode fallback: jalankan hanya bila `not tx_active()` (di dalam transaksi, abort yang membereskan).

Aturan di dalam fungsi transaksi:
- Jangan `asyncio.gather`/`create_task` operasi DB: satu sesi tidak boleh dipakai bersamaan (ditolak RuntimeError);
  task anak yang membuka koleksi sendiri berjalan DI LUAR transaksi.
- Fungsi bisa dijalankan lebih dari sekali (retry): efek di luar MongoDB (notifikasi, WA, AI, berkas, cache) dan hook
  "best-effort" dijalankan SETELAH `run_in_transaction` kembali; jangan mutasi state luar yang tidak idempoten.
- Kunci/klaim yang harus terlihat permintaan lain sebelum commit (`stock_lock`) diambil SEBELUM transaksi.
- Galat tulis (DuplicateKeyError, dll.) membatalkan transaksi di server: menangkapnya lalu lanjut membaca/menulis tidak
  bisa (operasi berikutnya gagal NoSuchTransaction berlabel transient → fungsi diulang sampai RETRY_TIME_LIMIT).
  Biarkan naik; pola "insert, bila duplikat ambil yang ada" → cek dulu dengan find_one sebelum insert.
- Tidak didukung di transaksi: create_index/drop, estimated_document_count, koleksi capped, `$out/$merge`, transaksi
  > 60 detik (transactionLifetimeLimitSeconds). Jaga transaksi singkat: validasi & bacaan berat di luar.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Awaitable, Callable, Optional, TypeVar

from pymongo.errors import OperationFailure, PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.write_concern import WriteConcern

from core import db as core_db

logger = logging.getLogger("aurora.tx")
T = TypeVar("T")

# Batas total waktu retry (driver resmi: 120 dtk; untuk permintaan web cukup 30 dtk).
RETRY_TIME_LIMIT = 30.0
_TXN_OPTS = {"read_concern": ReadConcern("snapshot"), "write_concern": WriteConcern("majority")}

_support: tuple = (None, False)   # (client, didukung?) — hasil `hello` terakhir yang berhasil dibaca
_topology: dict = {"replica_set": None, "transactions": False}
_warned = False


def _inner_db():
    core_db.get_db()  # galat jelas bila DB belum diinisialisasi
    return core_db._db


async def _probe() -> tuple[bool, Optional[str]]:
    """(transaksi didukung?, nama replica set). Hasil di-cache per client; galat koneksi tidak di-cache."""
    global _support, _topology
    inner = _inner_db()
    client = getattr(inner, "client", None)
    if client is None or not hasattr(client, "start_session"):
        return False, None
    if _support[0] is client:
        return _support[1], _topology["replica_set"]
    try:
        hello = await inner.command("hello")
    except (NotImplementedError, OperationFailure):   # mongomock / server sangat lama: pasti tanpa transaksi
        hello = {}
    except Exception as e:  # noqa: BLE001 — koneksi putus dsb.: anggap tidak didukung KALI INI, coba lagi nanti
        logger.debug("cek dukungan transaksi gagal: %s", e)
        return False, None
    set_name = hello.get("setName") or None
    ok = bool((set_name or hello.get("msg") == "isdbgrid") and hello.get("logicalSessionTimeoutMinutes") is not None)
    _support = (client, ok)
    _topology = {"replica_set": set_name, "transactions": ok}
    return ok, set_name


async def transactions_supported() -> bool:
    """True bila MongoDB adalah replica set / sharded cluster (transaksi multi-dokumen tersedia)."""
    return (await _probe())[0]


async def topology() -> dict:
    """{"replica_set": nama | None, "transactions": bool} — untuk /api/health & diagnosa."""
    ok, name = await _probe()
    return {"replica_set": name, "transactions": ok}


def tx_active() -> bool:
    """True bila task ini sedang berada di dalam transaksi sungguhan (bukan fallback)."""
    s = core_db.current_session()
    return bool(s is not None and getattr(s, "in_transaction", False))


def _warn_fallback() -> None:
    global _warned
    if not _warned:
        _warned = True
        logger.warning("MongoDB tanpa dukungan transaksi (standalone/mongomock): alur multi-dokumen berjalan TANPA "
                       "atomisitas (perilaku lama). Aktifkan replica set — docs/DEPLOY.md §4a.")


def _has_label(exc: BaseException, label: str) -> bool:
    return isinstance(exc, PyMongoError) and exc.has_error_label(label)


def _max_time_expired(exc: BaseException) -> bool:
    if not isinstance(exc, OperationFailure):
        return False
    if exc.code == 50:  # MaxTimeMSExpired
        return True
    wce = (exc.details or {}).get("writeConcernError") or {}
    return wce.get("code") == 50


async def _backoff(attempt: int) -> None:
    await asyncio.sleep(random.uniform(0, min(0.05 * (2 ** attempt), 1.0)))


async def _abort_quietly(session) -> None:
    try:
        if session.in_transaction:
            await session.abort_transaction()
    except Exception as e:  # noqa: BLE001 — server tetap membatalkan transaksi saat sesi berakhir
        logger.warning("abort transaksi gagal (diabaikan; sesi diakhiri): %s", e)


async def _commit(session, deadline: float) -> bool:
    """Commit dengan retry UnknownTransactionCommitResult. True = sukses; False = transaksi perlu diulang utuh."""
    while True:
        try:
            await session.commit_transaction()
            return True
        except PyMongoError as exc:
            within = time.monotonic() < deadline
            if _has_label(exc, "UnknownTransactionCommitResult") and within and not _max_time_expired(exc):
                continue
            if _has_label(exc, "TransientTransactionError") and within:
                return False
            raise


async def run_in_transaction(fn: Callable[..., Awaitable[T]], *args: Any, **kwargs: Any) -> T:
    """Jalankan `await fn(*args, **kwargs)` dalam satu transaksi; kembalikan hasilnya.

    - Galat apa pun (termasuk `CancelledError`) → transaksi dibatalkan, galat diteruskan.
    - Galat berlabel `TransientTransactionError` (WriteConflict, failover) → seluruh `fn` diulang (backoff acak) sampai
      `RETRY_TIME_LIMIT`; `UnknownTransactionCommitResult` saat commit → commit diulang.
    - Sudah di dalam transaksi (task yang sama) → `fn` ikut transaksi luar.
    - Server tanpa transaksi → `fn` dijalankan biasa (fallback, lihat docstring modul).
    """
    if core_db.current_session() is not None:
        return await fn(*args, **kwargs)
    if not await transactions_supported():
        _warn_fallback()
        return await fn(*args, **kwargs)

    client = _inner_db().client
    deadline = time.monotonic() + RETRY_TIME_LIMIT
    attempt = 0
    async with await client.start_session() as session:
        while True:
            attempt += 1
            session.start_transaction(**_TXN_OPTS)
            token = core_db._TX_SESSION.set((session, asyncio.current_task()))
            try:
                result = await fn(*args, **kwargs)
            except BaseException as exc:
                core_db._TX_SESSION.reset(token)
                await _abort_quietly(session)
                if _has_label(exc, "TransientTransactionError") and time.monotonic() < deadline:
                    logger.info("transaksi diulang (percobaan %d): %s", attempt + 1, exc)
                    await _backoff(attempt)
                    continue
                raise
            core_db._TX_SESSION.reset(token)
            if not session.in_transaction:   # fn sengaja mengakhiri transaksi sendiri
                return result
            if await _commit(session, deadline):
                return result
            logger.info("commit transient, transaksi diulang (percobaan %d)", attempt + 1)
            await _backoff(attempt)


@asynccontextmanager
async def transaction() -> AsyncIterator[Optional[Any]]:
    """`async with transaction() as session:` — commit bila blok selesai, abort bila galat.

    Isi blok TIDAK diulang otomatis (galat transient diteruskan ke pemanggil); commit diulang bila hasilnya tidak
    pasti. `session` = None di mode fallback. Di dalam transaksi lain (task yang sama) → ikut transaksi luar.
    """
    current = core_db.current_session()
    if current is not None:
        yield current
        return
    if not await transactions_supported():
        _warn_fallback()
        yield None
        return
    client = _inner_db().client
    async with await client.start_session() as session:
        session.start_transaction(**_TXN_OPTS)
        token = core_db._TX_SESSION.set((session, asyncio.current_task()))
        try:
            yield session
        except BaseException:
            core_db._TX_SESSION.reset(token)
            await _abort_quietly(session)
            raise
        core_db._TX_SESSION.reset(token)
        if session.in_transaction and not await _commit(session, time.monotonic() + RETRY_TIME_LIMIT):
            raise OperationFailure("Transaksi dibatalkan server saat commit (transient) — ulangi operasi",
                                   code=112, details={"errorLabels": ["TransientTransactionError"]})
