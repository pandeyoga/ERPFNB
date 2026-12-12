"""Klaim transisi status atomik `core/claims.py` (audit data 2026-12-12, P0-7). Tanpa jaringan (mongomock)."""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db
from core.claims import claim_transition, claimed
from core.exceptions import ConflictError
from tests.race import race, yield_db_ops


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["claims"]
    monkeypatch.setattr(core_db, "_db", mdb)
    return mdb


def test_only_one_concurrent_claim_wins(db, monkeypatch):
    yield_db_ops(monkeypatch)
    calls = []

    async def approve():
        doc = await claim_transition("credit_notes", "cn-1", "pending", "approved")
        calls.append(doc["id"])  # efek samping hanya untuk pemenang

    async def go():
        await db.credit_notes.insert_one({"id": "cn-1", "status": "pending", "deleted_at": None})
        return await race(*(approve() for _ in range(5)))

    ok, errs = run(go())
    assert len(ok) == 1 and len(calls) == 1
    assert len(errs) == 4 and all(isinstance(e, ConflictError) and e.status_code == 409 for e in errs)


def test_naive_check_then_write_races_without_claim(db, monkeypatch):
    """Kontrol: pola lama (baca lalu tulis) memang lolos ganda dengan selang-seling — membuktikan harness bekerja."""
    yield_db_ops(monkeypatch)
    effects = []

    async def naive():
        d = await db.credit_notes.find_one({"id": "cn-2"})
        if d["status"] != "pending":
            raise ConflictError("x")
        await db.credit_notes.update_one({"id": "cn-2"}, {"$set": {"status": "approved"}})
        effects.append(1)

    async def go():
        await db.credit_notes.insert_one({"id": "cn-2", "status": "pending", "deleted_at": None})
        return await race(naive(), naive())

    run(go())
    assert len(effects) == 2


def test_claim_rejects_deleted_wrong_status_and_extra_filter(db):
    async def go():
        await db.credit_notes.insert_many([
            {"id": "a", "status": "pending", "deleted_at": "2026-01-01"},
            {"id": "b", "status": "void", "deleted_at": None},
            {"id": "c", "status": "pending", "deleted_at": None, "outlet_id": "o1"},
        ])
        for did, extra in (("a", None), ("b", None), ("c", {"outlet_id": "o2"}), ("zzz", None)):
            with pytest.raises(ConflictError):
                await claim_transition("credit_notes", did, "pending", "approved", extra_filter=extra)
        doc = await claim_transition("credit_notes", "c", ["draft", "pending"], "approved", set_fields={"by": "u1"},
                                     extra_filter={"outlet_id": "o1"})
        assert doc["status"] == "approved" and doc["by"] == "u1" and doc["updated_at"]

    run(go())


def test_claimed_rolls_back_when_side_effect_fails(db):
    async def go():
        await db.credit_notes.insert_one({"id": "d", "status": "approved", "deleted_at": None})
        with pytest.raises(RuntimeError):
            async with claimed("credit_notes", "d", "approved", "posting", "posted"):
                raise RuntimeError("jurnal gagal")
        doc = await db.credit_notes.find_one({"id": "d"})
        assert doc["status"] == "approved" and "claimed_at" not in doc and "claim_from" not in doc
        async with claimed("credit_notes", "d", ["draft", "approved"], "posting", "posted",
                           done_fields={"je_id": "je-1"}) as cur:
            assert cur["status"] == "posting"
        doc = await db.credit_notes.find_one({"id": "d"})
        assert doc["status"] == "posted" and doc["je_id"] == "je-1" and "claimed_at" not in doc

    run(go())


def test_claimed_multi_origin_restores_actual_origin(db):
    async def go():
        await db.credit_notes.insert_one({"id": "e", "status": "partial", "deleted_at": None})
        with pytest.raises(ValueError):
            async with claimed("credit_notes", "e", ["sent", "partial", "overdue"], "writing_off", "written_off"):
                raise ValueError("x")
        assert (await db.credit_notes.find_one({"id": "e"}))["status"] == "partial"

    run(go())


def test_concurrent_claimed_runs_side_effect_once(db, monkeypatch):
    yield_db_ops(monkeypatch)
    effects = []

    async def post():
        async with claimed("credit_notes", "f", "approved", "posting", "posted"):
            effects.append(1)
            await asyncio.sleep(0)

    async def go():
        await db.credit_notes.insert_one({"id": "f", "status": "approved", "deleted_at": None})
        return await race(post(), post(), post())

    ok, errs = run(go())
    assert len(effects) == 1 and len(ok) == 1 and len(errs) == 2
