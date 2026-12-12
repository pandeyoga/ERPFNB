"""Helper transaksi MongoDB `core/tx.py` (audit data 2026-12-12: L-19, L-20 / R1-05, R1-10; P1-13 dimajukan).

Diuji tanpa MongoDB nyata:
- replica set palsu (`tests/fake_tx.py`): sesi disuntikkan ke operasi koleksi dari `get_db()` selama transaksi (hanya di
  task pemilik), commit/abort, retry `TransientTransactionError` (seluruh fungsi) dan `UnknownTransactionCommitResult`
  (commit saja), batas waktu retry, galat diteruskan, transaksi bersarang ikut transaksi luar, `CancelledError` → abort;
- fallback (mongomock biasa = standalone): fungsi dijalankan biasa tanpa sesi, peringatan dicatat sekali.
"""
import asyncio
import logging

import mongomock_motor
import pytest
from pymongo.errors import OperationFailure

from core import db as core_db
from core import tx
from tests.fake_tx import TxDb


def run(c):
    return asyncio.run(c)


def _labeled(label: str, code: int = 112) -> OperationFailure:
    return OperationFailure(f"galat uji ({label})", code=code, details={"errorLabels": [label], "code": code})


@pytest.fixture()
def tdb(monkeypatch):
    fake = TxDb(mongomock_motor.AsyncMongoMockClient()["txtest"])
    monkeypatch.setattr(core_db, "_db", fake)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.setattr(tx, "_warned", False)
    return fake


@pytest.fixture()
def plain(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["txplain"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.setattr(tx, "_warned", False)
    return mdb


async def _count(coll: str) -> int:
    return await core_db.get_db()[coll].count_documents({})


# ── jalur transaksi ─────────────────────────────────────────────────────────────────────────────────────────────

def test_detects_replica_set_and_standalone(tdb):
    async def go():
        assert await tx.transactions_supported() is True
        assert await tx.topology() == {"replica_set": "rs0", "transactions": True}
        tdb.supports_tx = False
        tx._support = (None, False)
        assert await tx.transactions_supported() is False
        assert (await tx.topology())["replica_set"] is None
    run(go())


def test_session_injected_only_inside_transaction_and_owner_task(tdb):
    """Semua operasi di dalam fungsi transaksi membawa sesi yang sama; di luar transaksi, di task anak (gather), dan
    dengan `session=None` eksplisit tidak ada sesi."""
    async def body():
        db = core_db.get_db()
        assert tx.tx_active() is True
        await db.goods_receipts.insert_one({"id": "gr-1"})
        await db["ap_ledgers"].insert_one({"id": "ap-1"})
        await db.get_collection("journal_entries").insert_one({"id": "je-1"})
        assert await db.goods_receipts.find_one({"id": "gr-1"}) is not None
        assert len(await db.goods_receipts.find({}).to_list(10)) == 1
        await db.audit_log.insert_one({"id": "a-1"}, session=None)          # sengaja di luar transaksi

        async def child():                                                  # task anak (create_task/gather): tanpa sesi
            await core_db.get_db().notifications.insert_one({"id": "n-1"})
        await asyncio.gather(child())
        # operasi bersesi yang dijalankan paralel di task lain ditolak keras (satu sesi tidak boleh dipakai bersamaan)
        with pytest.raises(RuntimeError, match="berurutan"):
            await asyncio.gather(db.notifications.insert_one({"id": "n-2"}))
        return "selesai"

    async def go():
        db = core_db.get_db()
        await db.items.insert_one({"id": "i-luar"})
        assert tx.tx_active() is False
        assert await tx.run_in_transaction(body) == "selesai"
        await db.items.insert_one({"id": "i-sesudah"})
        assert tx.tx_active() is False

    run(go())
    s = tdb.sessions[0]
    for coll, op in [("goods_receipts", "insert_one"), ("ap_ledgers", "insert_one"),
                     ("journal_entries", "insert_one"), ("goods_receipts", "find_one"), ("goods_receipts", "find")]:
        assert tdb.sessions_for(coll, op) == [s], (coll, op)
    assert tdb.sessions_for("audit_log", "insert_one") == [None]
    assert tdb.sessions_for("notifications", "insert_one") == [None]   # n-2 tidak pernah dikirim ke DB
    assert tdb.sessions_for("items", "insert_one") == [None, None]
    assert (tdb.tx_started, tdb.commits, tdb.aborts) == (1, 1, 0)
    assert s.has_ended
    assert s.options["write_concern"].document == {"w": "majority"}
    assert s.options["read_concern"].level == "snapshot"


def test_error_aborts_rolls_back_and_propagates_without_retry(tdb):
    calls = []

    async def body():
        calls.append(1)
        await core_db.get_db().goods_receipts.insert_one({"id": "gr-1"})
        raise ValueError("galat bisnis setelah langkah 1")

    async def go():
        with pytest.raises(ValueError, match="setelah langkah 1"):
            await tx.run_in_transaction(body)
        assert await _count("goods_receipts") == 0

    run(go())
    assert len(calls) == 1
    assert (tdb.commits, tdb.aborts) == (0, 1)


def test_non_transient_pymongo_error_is_not_retried(tdb):
    calls = []

    async def body():
        calls.append(1)
        await core_db.get_db().goods_receipts.insert_one({"id": "gr-1"})
        raise OperationFailure("bukan transient", code=2)

    async def go():
        with pytest.raises(OperationFailure):
            await tx.run_in_transaction(body)
        assert await _count("goods_receipts") == 0

    run(go())
    assert len(calls) == 1


def test_transient_error_retries_whole_function(tdb):
    """WriteConflict (label TransientTransactionError) → transaksi dibatalkan lalu SELURUH fungsi diulang; tulisan
    percobaan pertama tidak tersisa."""
    attempts = []

    async def body(prefix):
        attempts.append(prefix)
        await core_db.get_db().goods_receipts.insert_one({"id": f"{prefix}-{len(attempts)}"})
        if len(attempts) == 1:
            raise _labeled("TransientTransactionError")
        return len(attempts)

    async def go():
        assert await tx.run_in_transaction(body, "gr") == 2
        ids = [d["id"] async for d in core_db.get_db().goods_receipts.find({})]
        assert ids == ["gr-2"]

    run(go())
    assert (tdb.tx_started, tdb.commits, tdb.aborts) == (2, 1, 1)


def test_unknown_commit_result_retries_commit_only(tdb):
    attempts = []
    tdb.commit_faults.append((_labeled("UnknownTransactionCommitResult", code=91), False))

    async def body():
        attempts.append(1)
        await core_db.get_db().goods_receipts.insert_one({"id": "gr-1"})
        return "ok"

    async def go():
        assert await tx.run_in_transaction(body) == "ok"
        assert await _count("goods_receipts") == 1

    run(go())
    assert len(attempts) == 1
    assert (tdb.tx_started, tdb.commits) == (1, 1)


def test_transient_error_on_commit_retries_whole_function(tdb):
    attempts = []
    tdb.commit_faults.append((_labeled("TransientTransactionError"), True))

    async def body():
        attempts.append(1)
        await core_db.get_db().goods_receipts.insert_one({"id": f"gr-{len(attempts)}"})

    async def go():
        await tx.run_in_transaction(body)
        assert [d["id"] async for d in core_db.get_db().goods_receipts.find({})] == ["gr-2"]

    run(go())
    assert len(attempts) == 2
    assert (tdb.tx_started, tdb.commits) == (2, 1)


def test_retry_stops_at_time_limit(tdb, monkeypatch):
    monkeypatch.setattr(tx, "RETRY_TIME_LIMIT", 0)
    attempts = []

    async def body():
        attempts.append(1)
        raise _labeled("TransientTransactionError")

    async def go():
        with pytest.raises(OperationFailure):
            await tx.run_in_transaction(body)

    run(go())
    assert len(attempts) == 1


def test_cancelled_error_aborts_transaction(tdb):
    """Proses/permintaan dibatalkan di tengah (R4-13: CancelledError lolos dari `except Exception`) → transaksi
    dibatalkan, tidak ada data setengah jadi."""
    async def body():
        await core_db.get_db().goods_receipts.insert_one({"id": "gr-1"})
        raise asyncio.CancelledError()

    async def go():
        with pytest.raises(asyncio.CancelledError):
            await tx.run_in_transaction(body)
        assert await _count("goods_receipts") == 0

    run(go())
    assert (tdb.commits, tdb.aborts) == (0, 1)


def test_nested_call_joins_outer_transaction(tdb):
    async def inner():
        await core_db.get_db().ap_ledgers.insert_one({"id": "ap-1"})
        raise ValueError("galat di fungsi dalam")

    async def outer():
        await core_db.get_db().goods_receipts.insert_one({"id": "gr-1"})
        await tx.run_in_transaction(inner)

    async def go():
        with pytest.raises(ValueError):
            await tx.run_in_transaction(outer)
        assert await _count("goods_receipts") == 0 and await _count("ap_ledgers") == 0

    run(go())
    assert tdb.tx_started == 1 and len(tdb.sessions) == 1


def test_transaction_context_manager_commit_abort_and_no_body_retry(tdb):
    async def go():
        db = core_db.get_db()
        async with tx.transaction() as s:
            assert s is tdb.sessions[0]
            await db.goods_receipts.insert_one({"id": "gr-1"})
        assert await _count("goods_receipts") == 1

        with pytest.raises(RuntimeError):
            async with tx.transaction():
                await db.goods_receipts.insert_one({"id": "gr-2"})
                raise RuntimeError("gagal")
        assert await _count("goods_receipts") == 1

        # bentuk blok tidak bisa mengulang isi blok: galat transient diteruskan ke pemanggil
        with pytest.raises(OperationFailure):
            async with tx.transaction():
                await db.goods_receipts.insert_one({"id": "gr-3"})
                raise _labeled("TransientTransactionError")
        assert await _count("goods_receipts") == 1
        assert tx.tx_active() is False

    run(go())
    assert (tdb.commits, tdb.aborts) == (1, 2)


# ── fallback: standalone / mongomock ────────────────────────────────────────────────────────────────────────────

def test_fallback_runs_without_session_and_warns_once(plain, caplog):
    """Standalone (instalasi lama) / mongomock: fungsi tetap jalan (perilaku lama, TANPA atomisitas), peringatan
    sekali saja."""
    async def body(x):
        assert tx.tx_active() is False
        await core_db.get_db().goods_receipts.insert_one({"id": x})
        if x == "gr-2":
            raise ValueError("galat")
        return x

    async def go():
        assert await tx.transactions_supported() is False
        assert await tx.run_in_transaction(body, "gr-1") == "gr-1"
        with pytest.raises(ValueError):
            await tx.run_in_transaction(body, "gr-2")
        async with tx.transaction() as s:
            assert s is None
        # tanpa transaksi tidak ada rollback: tulisan sebelum galat tetap ada (alasan kompensasi lama dipertahankan)
        assert await _count("goods_receipts") == 2

    with caplog.at_level(logging.WARNING, logger="aurora.tx"):
        run(go())
    warns = [r for r in caplog.records if r.name == "aurora.tx" and r.levelno == logging.WARNING]
    assert len(warns) == 1 and "replica set" in warns[0].getMessage()


def test_health_reports_transaction_support(tdb, monkeypatch):
    from services import metrics_service

    async def go():
        h = await metrics_service.health_extended()
        assert h["db"] == "ok" and h["db_transactions"] is True and h["db_replica_set"] == "rs0"
        tdb.supports_tx = False
        tx._support = (None, False)
        h = await metrics_service.health_extended()
        assert h["db_transactions"] is False and h["db_replica_set"] is None

    run(go())
