"""P4 / F8 bertahap (ADR-0015, lanjutan ADR-0012; docs/money/RENCANA_INTEGER_SEN.md §6 F8): uang DIBACA dari `*_sen`,
cermin rupiah tetap ditulis (`money.dual`/`money.inc_pipeline`), selisih ditolak saat tulis & dialarmkan.

- Hidrasi baca di lapisan DB (`core/money_guard.py` lewat `core/db._bind`): find_one / find (async for, to_list, next,
  sort/skip/limit berantai) / find_one_and_* — di dalam & luar transaksi; cermin basi → nilai sen; dokumen tanpa sen apa
  adanya; aggregate tidak dihidrasi. `serialize()` juga mengganti cermin dengan sen sebelum `*_sen` dibuang.
- Penjaga tulis: (a) cermin tanpa sen, (b) cermin ≠ sen/100, (c) `$inc`/`$mul` pada cermin/sen, (d) `$unset` sebelah —
  ditolak (`MoneyMirrorError` → HTTP 500 `MONEY_MIRROR_VIOLATION`); `dual`/`inc_pipeline` lolos; mode warn/off; bypass
  eksplisit beralasan hanya di konteksnya.
- Kontrak produsen → konsumen: buku kecil F2 dibangun lewat produsen asli, cermin di database DIRUSAK langsung → pembaca
  & respons API tetap sama persis (golden F2) karena dibaca dari sen.
- Validator `$jsonSchema` (pembangun skema, gabung validator lain, pemasangan lewat db palsu; mongomock → dilewati).
- Detektor gerbang G19 (filter/sort/proyeksi/aggregate pada cermin rupiah).
Tanpa jaringan (mongomock).
"""
import asyncio
import importlib.util
import json
import logging
import os
import textwrap

import mongomock_motor
import pytest
from pymongo import InsertOne, ReturnDocument, UpdateOne

from core import db as core_db
from core import money, money_guard, tx
from core.money_guard import MoneyMirrorError, money_guard_bypass


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def mdb(monkeypatch):
    m = mongomock_motor.AsyncMongoMockClient()["p4_f8"]
    monkeypatch.setattr(core_db, "_db", m)
    monkeypatch.delenv(money_guard.ENV, raising=False)
    return m


def _je(**kw) -> dict:
    """JE ber-sen persis (lewat money.dual) — bentuk penulis asli."""
    doc = {"id": "je-1", "status": "posted", **money.dual("total_dr", 1_234_567), **money.dual("total_cr", 1_234_567),
           "lines": [{"account_id": "a1", **money.dual("dr", 1_234_567), **money.dual("cr", 0)},
                     {"account_id": "a2", "dr_sen": 0, **money.dual("cr", 1_234_567)}]}
    doc.update(kw)
    return doc


async def _stale(mdb) -> None:
    """Cermin basi ditulis LANGSUNG ke mongomock (melewati penjaga) + dokumen lama tanpa sen."""
    d = _je()
    d.update(total_dr=1.0, total_cr=2.0)
    d["lines"][0]["dr"] = 9.99
    d["lines"][1]["cr"] = 0.5
    await mdb.journal_entries.insert_one(d)
    await mdb.journal_entries.insert_one({"id": "je-old", "total_dr": 50.5, "lines": [{"dr": 50.5}]})


def _ok_je(d: dict) -> None:
    assert (d["total_dr"], d["total_cr"]) == (12_345.67, 12_345.67)
    assert d["lines"][0]["dr"] == 12_345.67 and d["lines"][1]["cr"] == 12_345.67
    assert "dr" not in d["lines"][1], "sen 0 tanpa cermin (zero_default F2) tidak ditambah — bentuk respons tetap"


# ── hidrasi baca ─────────────────────────────────────────────────────────────────────────────────────────────────
def test_read_hydrates_mirror_from_sen_all_read_paths(mdb):
    async def go():
        await _stale(mdb)
        db = core_db.get_db()
        assert isinstance(db.journal_entries, money_guard.MoneyCollection)
        _ok_je(await db.journal_entries.find_one({"id": "je-1"}))
        docs = await db.journal_entries.find({}).sort("id", 1).skip(0).limit(5).batch_size(2).to_list(None)
        assert [d["id"] for d in docs] == ["je-1", "je-old"]
        _ok_je(docs[0])
        assert docs[1] == {**docs[1], "total_dr": 50.5, "lines": [{"dr": 50.5}]}, "dokumen lama tanpa sen apa adanya"
        got = [d async for d in db.journal_entries.find({"id": "je-1"})]
        _ok_je(got[0])
        cur = db.journal_entries.find({"id": "je-1"}).sort([("id", 1)])
        _ok_je(await cur.next())
        _ok_je(await db["journal_entries"].find_one_and_update({"id": "je-1"}, {"$set": {"status": "x"}},
                                                               return_document=ReturnDocument.AFTER))
        _ok_je(await db.get_collection("journal_entries").find_one({"id": "je-1"}))
        # aggregate TIDAK dihidrasi (pipeline wajib memakai *_sen — gerbang G18/G19)
        agg = await db.journal_entries.aggregate([{"$match": {"id": "je-1"}}]).to_list(None)
        assert agg[0]["total_dr"] == 1.0
        with money_guard_bypass("uji: baca mentah"):
            assert (await db.journal_entries.find_one({"id": "je-1"}))["total_dr"] == 1.0
            assert (await db.journal_entries.find({"id": "je-1"}).to_list(1))[0]["total_dr"] == 1.0
        _ok_je(await db.journal_entries.find_one_and_delete({"id": "je-1"}))
        # koleksi di luar MONEY_SPEC tidak dibungkus
        assert not isinstance(db.outlets, money_guard.MoneyCollection)
    run(go())


def test_hydration_nested_arrays_and_projection_without_sen(mdb):
    async def go():
        emp = {"employee_id": "e1", **money.dual("basic", 500_000_00),
               "allowances": [{"code": "T", **money.dual("amount", 12_345)}]}
        await mdb.payroll_cycles.insert_one({"id": "pc-1", "employees": [emp]})
        await mdb.payroll_cycles.update_one({"id": "pc-1"}, {"$set": {"employees.0.allowances.0.amount": 1,
                                                                      "employees.0.basic": 2}})
        db = core_db.get_db()
        d = await db.payroll_cycles.find_one({"id": "pc-1"})
        assert d["employees"][0]["basic"] == 500_000.0 and d["employees"][0]["allowances"][0]["amount"] == 123.45
        # proyeksi tanpa *_sen → hidrasi tidak bisa jalan (itu sebabnya G19 menandai proyeksi semacam ini)
        p = await db.payroll_cycles.find_one({"id": "pc-1"}, {"employees.basic": 1})
        assert p["employees"][0]["basic"] == 2
    run(go())


@pytest.fixture()
def tdb(monkeypatch):
    from tests.fake_tx import TxDb
    fake = TxDb(mongomock_motor.AsyncMongoMockClient()["p4_f8_tx"])
    monkeypatch.setattr(core_db, "_db", fake)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.setattr(tx, "_warned", False)
    monkeypatch.delenv(money_guard.ENV, raising=False)
    return fake


def test_hydration_and_guard_inside_transaction(tdb):
    async def go():
        await _stale(tdb._mdb)

        async def write():
            db = core_db.get_db()
            assert tx.tx_active() and isinstance(db.journal_entries, money_guard.MoneyCollection)
            _ok_je(await db.journal_entries.find_one({"id": "je-1"}))
            _ok_je((await db.journal_entries.find({"id": "je-1"}).to_list(None))[0])
            await db.journal_entries.update_one({"id": "je-1"}, money.inc_pipeline("total_dr", 100))
            await db.journal_entries.update_one({"id": "je-1"}, {"$inc": {"total_dr": 1}})   # (c) → batal semua
        with pytest.raises(MoneyMirrorError):
            await tx.run_in_transaction(write)
        assert tdb.aborts >= 1 and tdb.sessions_for("journal_entries", "find_one"), "sesi transaksi tetap disuntik"
        raw = await tdb._mdb.journal_entries.find_one({"id": "je-1"})
        assert raw["total_dr_sen"] == 1_234_567, "transaksi dibatalkan: inc_pipeline sebelumnya ikut batal"
    run(go())


# ── serialize ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_serialize_takes_mirror_from_sen_before_dropping_it():
    out = core_db.serialize({
        "_id": "x", "_money_v": 1, "total": 1.0, "total_sen": 12_345, "paid": "", "paid_sen": 0,
        "outstanding": "123.40", "outstanding_sen": 12_345, "zero_sen": 0,
        "label": "teks", "label_sen": 5, "flag": True, "flag_sen": 100, "reminders_sent": 3, "x_sen": 1.5, "x": 9.0,
        "lines": [{"dr": 9.99, "dr_sen": 150, "cr_sen": 0}]})
    assert out == {"total": 123.45, "paid": 0.0, "outstanding": 123.45, "label": "teks",
                   "flag": True, "reminders_sent": 3, "x": 9.0, "lines": [{"dr": 1.5}]}


# ── penjaga tulis ────────────────────────────────────────────────────────────────────────────────────────────────
_BAD_UPDATES = {
    "a_cermin_tanpa_sen": {"$set": {"total_dr": 777}},
    "a_sen_tanpa_cermin": {"$set": {"total_dr_sen": 77_700}},
    "b_selisih": {"$set": {"total_dr": 777, "total_dr_sen": 77_701}},
    "b_sen_float": {"$set": {"total_dr": 777, "total_dr_sen": 77_700.0}},
    "c_inc_cermin": {"$inc": {"total_dr": 1}},
    "c_inc_sen": {"$inc": {"total_dr_sen": 100}},
    "c_mul_baris": {"$mul": {"lines.$.dr": 2}},
    "c_rename": {"$rename": {"total_cr": "total_dr"}},
    "d_unset_sebelah": {"$unset": {"total_dr": ""}},
    "d_unset_sen": {"$unset": {"total_dr_sen": ""}},
    "posisional_cermin": {"$set": {"lines.$.dr": 5}},
    "posisional_filter": {"$set": {"lines.$[l].dr": 5, "lines.$[l].dr_sen": 400}},
    "baris_indeks": {"$set": {"lines.0": {"account_id": "a1", "dr": 5}}},
    "larik_utuh": {"$set": {"lines": [{"dr": 5, "dr_sen": 400}]}},
    "push_baris": {"$push": {"lines": {"dr": 5}}},
    "push_each": {"$push": {"lines": {"$each": [money.dual("dr", 500), {"cr": 1, "cr_sen": 1}]}}},
    "set_on_insert": {"$setOnInsert": {"total_cr": 3}},
    "pipeline_ekspresi_cermin": [{"$set": {"total_dr": {"$add": ["$total_dr", 1]}}}],
    "pipeline_sen_tanpa_divide": [{"$set": {"total_dr_sen": {"$add": ["$total_dr_sen", 100]}}}],
    "pipeline_divide_tahap_sama": [{"$set": {"total_dr_sen": {"$add": ["$total_dr_sen", 100]},
                                             "total_dr": {"$divide": ["$total_dr_sen", 100]}}}],
}

_GOOD_UPDATES = {
    "dual": {"$set": {**money.dual("total_dr", 77_700), "status": "posted"}},
    "inc_pipeline": money.inc_pipeline("total_dr", -100),
    "inc_pipeline_plus_status": money.inc_pipeline("total_dr", 100) + [{"$set": {"status": "x"}}],
    "posisional_dual": {"$set": {"lines.$.dr": 5.0, "lines.$.dr_sen": 500}},
    "baris_dual": {"$set": {"lines.0": {"account_id": "a1", **money.dual("dr", 500), **money.dual("cr", 0)}}},
    "push_dual": {"$push": {"lines": {"account_id": "a3", **money.dual("dr", 1)}}},
    "unset_pasangan": {"$unset": {"total_cr": "", "total_cr_sen": ""}},
    "non_uang": {"$set": {"status": "void"}, "$inc": {"print_count": 1}},
}


def test_guard_rejects_bad_updates_and_writes_nothing(mdb):
    async def go():
        await mdb.journal_entries.insert_one(_je())
        db = core_db.get_db()
        for name, upd in _BAD_UPDATES.items():
            for op in ("update_one", "update_many", "find_one_and_update"):
                with pytest.raises(MoneyMirrorError) as e:
                    await getattr(db.journal_entries, op)({"id": "je-1"}, upd)
                assert e.value.code == "MONEY_MIRROR_VIOLATION" and e.value.issues, (name, op)
                assert "777" not in str(e.value), "pesan tanpa nilai uang"
            with pytest.raises(MoneyMirrorError):
                await db.journal_entries.bulk_write([UpdateOne({"id": "je-1"}, upd)])
        raw = await mdb.journal_entries.find_one({"id": "je-1"}, {"_id": 0})
        assert raw == _je(), "tidak ada tulisan yang lolos"
        for name, upd in _GOOD_UPDATES.items():
            r = await db.journal_entries.update_one({"id": "je-1", "lines.account_id": "a1"}, upd)
            assert r.matched_count == 1, name
        raw = await mdb.journal_entries.find_one({"id": "je-1"})
        assert (raw["total_dr"], raw["total_dr_sen"]) == (777.0, 77_700) and "total_cr" not in raw
    run(go())


_BAD_DOCS = {
    "cermin_tanpa_sen": {"id": "x", "total_dr": 777},
    "selisih": {"id": "x", **money.dual("total_dr", 100), "total_cr": 2.0, "total_cr_sen": 100},
    "sen_none_cermin_isi": {"id": "x", "total_dr": 5.0, "total_dr_sen": None},
    "baris": {"id": "x", "lines": [{"dr": 5.0, "dr_sen": 400}]},
    "sen_tanpa_cermin_bukan_nol": {"id": "x", "total_dr_sen": 500},
}


def test_guard_documents_insert_replace_bulk(mdb):
    async def go():
        db = core_db.get_db()
        for name, doc in _BAD_DOCS.items():
            for call in (lambda d: db.journal_entries.insert_one(d),
                         lambda d: db.journal_entries.insert_many([_je(id="ok"), d]),
                         lambda d: db.journal_entries.replace_one({"id": "x"}, d),
                         lambda d: db.journal_entries.find_one_and_replace({"id": "x"}, d),
                         lambda d: db.journal_entries.bulk_write([InsertOne(d)])):
                with pytest.raises(MoneyMirrorError):
                    await call(dict(doc))
        assert await mdb.journal_entries.count_documents({}) == 0
        # sah: dual, dokumen tanpa uang, kosong/None berpasangan, sen 0 tanpa cermin untuk zero_default (lines.dr)
        await db.journal_entries.insert_one(_je())
        await db.journal_entries.insert_many(iter([_je(id="je-2"), {"id": "je-3", "status": "draft"}]))
        await db.budget_increase_requests.insert_one({"id": "b1", **money.dual("requested_amount", 100),
                                                      "approved_amount": None, "approved_amount_sen": None})
        await db.journal_entries.bulk_write([InsertOne(_je(id="je-4")), UpdateOne({"id": "je-4"},
                                                                                  money.inc_pipeline("total_cr", 1))])
        assert await mdb.journal_entries.count_documents({}) == 4
        assert (await mdb.journal_entries.find_one({"id": "je-4"}))["total_cr"] == 12_345.68
    run(go())


def test_guard_modes_and_explicit_bypass(mdb, monkeypatch, caplog):
    async def go():
        db = core_db.get_db()
        caplog.set_level(logging.INFO, logger="aurora.money_guard")
        with pytest.raises(ValueError):
            with money_guard_bypass("  "):
                pass
        with money_guard_bypass("uji: penulis khusus"):
            await db.journal_entries.insert_one({"id": "byp", "total_dr": 777})
        assert "money_guard_bypass: uji: penulis khusus" in caplog.text
        with pytest.raises(MoneyMirrorError):
            await db.journal_entries.insert_one({"id": "byp2", "total_dr": 777})
        caplog.clear()
        monkeypatch.setenv(money_guard.ENV, "warn")
        await db.journal_entries.insert_one({"id": "w", "total_dr": 777})
        assert "MONEY_MIRROR_VIOLATION journal_entries.insert_one (warn)" in caplog.text
        caplog.clear()
        monkeypatch.setenv(money_guard.ENV, "off")
        await db.journal_entries.update_one({"id": "w"}, {"$inc": {"total_dr": 1}})
        assert "MONEY_MIRROR_VIOLATION" not in caplog.text
        await mdb.journal_entries.insert_one(_je(id="h", total_dr=1.0))
        assert (await db.journal_entries.find_one({"id": "h"}))["total_dr"] == 12_345.67, "off: hidrasi tetap jalan"
        monkeypatch.setenv(money_guard.ENV, "salah-ketik")
        assert money_guard.mode() == "error"
        with pytest.raises(MoneyMirrorError):
            await db.journal_entries.insert_one({"id": "e", "total_dr": 777})
    run(go())


def test_with_sen_derives_mirror_from_sen():
    from services._money.migrate import with_sen
    from services._money.spec import MONEY_SPEC
    doc = with_sen({"id": "x", "total_dr": 10.005, "total_dr_sen": 1, "lines": [{"dr": "1.234", "cr": 0}]},
                   MONEY_SPEC["journal_entries"])
    assert (doc["total_dr"], doc["total_dr_sen"]) == (10.01, 1001)
    assert (doc["lines"][0]["dr"], doc["lines"][0]["dr_sen"]) == (1.23, 123)
    assert money_guard.check_document("journal_entries", doc) == []


# ── API: produsen asli → cermin dirusak → respons tetap dari sen; pelanggaran → 500 ──────────────────────────────
@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def fdb(monkeypatch):
    from core import runtime_config
    from services import gl_mapping
    from tests import test_p3_money_f2 as f2
    mdb = mongomock_motor.AsyncMongoMockClient()["p4_f8_api"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    monkeypatch.delenv(money_guard.ENV, raising=False)
    from core import clock
    monkeypatch.setattr(clock, "now_local", lambda: f2.FROZEN.astimezone(clock.TZ))
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


async def _corrupt_mirrors(mdb) -> int:
    """Semua cermin rupiah yang punya `*_sen` int di SEMUA koleksi MONEY_SPEC diubah langsung di database (+7,77)."""
    from services._money.spec import MONEY_SPEC
    n = 0
    for coll in MONEY_SPEC:
        node = money_guard.tree(coll)
        async for d in mdb[coll].find({}):
            def bump(nd, obj):
                nonlocal n
                for f in nd.money:
                    if isinstance(obj.get(f + "_sen"), int) and isinstance(obj.get(f), (int, float)):
                        obj[f] = obj[f] + 7.77
                        n += 1
                for k, ch in nd.children.items():
                    if isinstance(obj.get(k), dict):
                        bump(ch, obj[k])
                for k, ch in nd.arrays.items():
                    for r in obj.get(k) or []:
                        if isinstance(r, dict):
                            bump(ch, r)
            bump(node, d)
            await mdb[coll].replace_one({"_id": d["_id"]}, d)
    return n


_PATHS = ("/api/ar/invoices", "/api/ar/aging", "/api/finance/payments", "/api/finance/payments/kpi",
          "/api/finance/payment-runs", "/api/finance/credit-notes", "/api/finance/ap-ledger", "/api/finance/ap-aging")


def test_producers_then_stale_mirrors_readers_and_api_unchanged(fdb, app):
    """Kontrak: data dibuat produsen asli (F2), cermin di database dirusak langsung → pembaca domain = golden F2 &
    respons API identik dengan sebelum dirusak (semua dibaca dari sen)."""
    from tests import test_p3_money_f2 as f2

    async def go():
        ctx = await f2._build(fdb)
        before = {p: (await f2.call(app, "GET", p)).json() for p in _PATHS}
        assert await _corrupt_mirrors(fdb) > 50
        got = {k: f2._fingerprint(v) for k, v in (await f2._readers(ctx)).items()}
        assert got == f2.GOLDEN
        for p in _PATHS:
            r = await f2.call(app, "GET", p)
            assert r.status_code == 200 and r.json() == before[p], p
        from services.data_invariants import _check_money_mirror
        inv = await _check_money_mirror()
        assert inv["status"] == "fail" and "MONEY_SEN_REPAIR=1" in inv["detail"] and "ADR-0015" in inv["detail"]
    run(go())


def test_guard_violation_in_route_is_500_money_mirror_violation(fdb, app, monkeypatch, caplog):
    from services import payment_service
    from tests import test_p3_money_f2 as f2

    async def bad_kpi():
        await core_db.get_db().payment_requests.update_one({"id": "p"}, {"$inc": {"amount": 1}})
        return {}

    async def go():
        await f2._base(fdb)
        monkeypatch.setattr(payment_service, "payments_kpi", bad_kpi)
        r = await f2.call(app, "GET", "/api/finance/payments/kpi")
        assert r.status_code == 500 and r.json()["errors"][0]["code"] == "MONEY_MIRROR_VIOLATION", r.text
        assert "MONEY_MIRROR_VIOLATION payment_requests.update_one" in caplog.text
    run(go())


# ── validator $jsonSchema ────────────────────────────────────────────────────────────────────────────────────────
def test_sen_schema_builder_scalars_dotted_arrays_nested():
    from services._money import validator as v
    from services._money.spec import MONEY_SPEC, CollSpec
    t = v.SEN_TYPE
    assert v.sen_schema(MONEY_SPEC["journal_entries"]) == {
        "bsonType": "object", "title": v.TITLE,
        "properties": {"total_dr_sen": t, "total_cr_sen": t,
                       "lines": {"items": {"properties": {"dr_sen": t, "cr_sen": t}}}}}
    pc = v.sen_schema(MONEY_SPEC["payroll_cycles"])["properties"]["employees"]["items"]["properties"]
    assert pc["basic_sen"] == t and pc["allowances"]["items"]["properties"] == {"amount_sen": t}
    s = v.sen_schema(CollSpec(1, ("totals.net", "fee"), {"a.b": ("x",)}))["properties"]
    assert s == {"totals": {"properties": {"net_sen": t}}, "fee_sen": t,
                 "a": {"items": {"properties": {"b": {"items": {"properties": {"x_sen": t}}}}}}}
    assert t == {"bsonType": ["int", "long", "null"]}
    assert all(set(v.sen_schema(sp)["properties"]) for sp in MONEY_SPEC.values())


def test_merged_validator_keeps_other_validators():
    from services._money import validator as v
    ours_old = {"$jsonSchema": {"title": v.TITLE, "properties": {}}}
    new = {"title": v.TITLE, "properties": {"a_sen": v.SEN_TYPE}}
    other = {"status": {"$type": "string"}}
    assert v.merged_validator(None, new) == {"$jsonSchema": new}
    assert v.merged_validator(ours_old, new) == {"$jsonSchema": new}
    assert v.merged_validator(other, new) == {"$and": [other, {"$jsonSchema": new}]}
    assert v.merged_validator({"$and": [other, ours_old]}, new) == {"$and": [other, {"$jsonSchema": new}]}
    assert v.merged_validator({"$and": [other, ours_old]}, None) == other
    assert v.merged_validator(ours_old, None) == {}


class _Cur:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, _n):
        return self.rows


class _FakeDb:
    """Server palsu: list_collections / create_collection / command("collMod") dicatat. `exists` = dibuat proses lain
    bersamaan (create → "already exists"), `deny` = collMod ditolak server."""

    def __init__(self, infos, exists=(), deny=()):
        self.infos, self.exists, self.deny, self.calls = infos, set(exists), set(deny), []

    async def list_collections(self, filter=None):
        return _Cur([i for i in self.infos if i["name"] in filter["name"]["$in"]])

    async def create_collection(self, name, **opts):
        self.calls.append(("create", name, opts))
        if name in self.exists:
            raise RuntimeError("collection already exists")

    async def command(self, cmd, name, **opts):
        self.calls.append((cmd, name, opts))
        if name in self.deny:
            raise PermissionError("not authorized")


def test_ensure_validators_install_update_merge_off(monkeypatch):
    from services._money import validator as v
    from services._money.spec import MONEY_SPEC

    async def go():
        assert await v.ensure_validators(mongomock_motor.AsyncMongoMockClient()["p4_val"]) == {"skipped": "unsupported"}
        je = v.sen_schema(MONEY_SPEC["journal_entries"])
        other = {"status": {"$type": "string"}}
        je_opts = {"validator": {"$jsonSchema": je}, "validationLevel": "moderate", "validationAction": "error"}
        infos = [{"name": "journal_entries", "options": je_opts},
                 {"name": "ar_invoices", "options": {"validator": other}},
                 {"name": "customers", "options": {}}]
        monkeypatch.delenv(v.ENV, raising=False)
        fake = _FakeDb(infos, exists={"vouchers"})
        out = await v.ensure_validators(fake)
        assert set(out) == set(MONEY_SPEC) and out["journal_entries"] == "unchanged"
        assert out["ar_invoices"] == out["customers"] == out["vouchers"] == "updated"
        assert out["payroll_cycles"] == "created"
        calls = {(c, n): o for c, n, o in fake.calls}
        assert calls[("collMod", "ar_invoices")] == {
            "validator": {"$and": [other, {"$jsonSchema": v.sen_schema(MONEY_SPEC["ar_invoices"])}]},
            "validationLevel": "moderate", "validationAction": "error"}
        assert calls[("create", "payroll_cycles")]["validationAction"] == "error"
        assert ("collMod", "vouchers") in calls, "dibuat proses lain bersamaan → collMod"
        monkeypatch.setenv(v.ENV, "warn")
        fake = _FakeDb(infos, deny={"customers"})
        out = await v.ensure_validators(fake)
        assert out["journal_entries"] == "updated" and out["customers"] == "error: PermissionError"
        assert {o["validationAction"] for c, n, o in fake.calls if "validationAction" in o} == {"warn"}
        monkeypatch.setenv(v.ENV, "off")
        fake = _FakeDb(infos)
        out = await v.ensure_validators(fake)
        assert out["journal_entries"] == "removed" and out["ar_invoices"] == "unchanged"
        assert out["customers"] == "unchanged" and out["payroll_cycles"] == "absent"
        assert [(c, n, o) for c, n, o in fake.calls] == [("collMod", "journal_entries", {"validator": {}})]
    run(go())


# ── gerbang G19 (detektor di repo palsu) ─────────────────────────────────────────────────────────────────────────
_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts", "audit_data")


@pytest.fixture(scope="module")
def gates_mod():
    spec = importlib.util.spec_from_file_location("audit_gates_p4_f8", os.path.join(_DIR, "gates.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def repo(gates_mod, tmp_path, monkeypatch):
    for sub in ("core", "services", "routers", "utils", "repositories", "seed", "tests"):
        (tmp_path / "backend" / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(gates_mod, "REPO", str(tmp_path))
    monkeypatch.setattr(gates_mod, "BACKEND", str(tmp_path / "backend"))
    monkeypatch.setattr(gates_mod, "_CACHE", {})
    return tmp_path


_SPEC = '''
from dataclasses import dataclass, field


@dataclass(frozen=True)
class CollSpec:
    version: int
    scalars: tuple = ()
    arrays: dict = field(default_factory=dict)
    zero_default: tuple = ()


MONEY_SPEC: dict = {"orders": CollSpec(1, ("total", "paid"), {"lines": ("amount",)})}
'''

_G19_POS = {
    "eq": 'async def f(db, x):\n    return await db.orders.find_one({"total": x})\n',
    "in": 'async def f(db):\n    return await db.orders.find({"paid": {"$in": [0, None]}}).to_list(None)\n',
    "exists": 'async def f(db):\n    return await db.orders.count_documents({"total": {"$exists": True}})\n',
    "ne_upd": ('async def f(db):\n    await db.orders.update_many({"lines.amount": {"$ne": 0}}, '
               '{"$set": {"status": "x"}})\n'),
    "sort_kursor": 'async def f(db):\n    return await db.orders.find({}).sort("total", -1).to_list(5)\n',
    "sort_kw": 'async def f(db):\n    return await db.orders.find_one({}, sort=[("paid", -1)])\n',
    "sort_var": ('async def f(db):\n    cur = db.orders.find({"status": "open"})\n'
                 '    return await cur.limit(3).sort([("lines.amount", 1)]).to_list(3)\n'),
    "proyeksi": 'async def f(db):\n    return await db.orders.find({}, {"total": 1, "id": 1}).to_list(None)\n',
    "proyeksi_fau": ('async def f(db):\n    return await db.orders.find_one_and_update({"id": "1"}, '
                     '{"$set": {"status": "x"}}, {"paid": 1})\n'),
    "distinct": 'async def f(db):\n    return await db.orders.distinct("total")\n',
    "group_max": ('async def f(db):\n    return await db.orders.aggregate([{"$group": {"_id": None, '
                  '"m": {"$max": "$total"}}}]).to_list(1)\n'),
    "expr_eq": ('async def f(db):\n    return await db.orders.find({"$expr": {"$eq": ["$paid", "$total"]}})'
                '.to_list(None)\n'),
    "agg_sort": 'async def f(db):\n    return await db.orders.aggregate([{"$sort": {"total": -1}}]).to_list(9)\n',
    "agg_project": ('async def f(db):\n    return await db.orders.aggregate([{"$project": {"lines.amount": 1}}])'
                    '.to_list(9)\n'),
}

_G19_NEG = {
    "sen": ('async def f(db, x):\n    await db.orders.find_one({"total_sen": x}, sort=[("paid_sen", -1)])\n'
            '    return await db.orders.find({"paid_sen": {"$in": [0]}}).sort("total_sen").to_list(None)\n'),
    "proyeksi_pasangan": ('async def f(db):\n    await db.orders.find({}, {"_id": 0, "total": 0}).to_list(None)\n'
                          '    await db.orders.find({}, {"lines": 1}).to_list(None)\n'
                          '    return await db.orders.find({}, {"total": 1, "total_sen": 1}).to_list(None)\n'),
    "agg_sen": ('async def f(db):\n    return await db.orders.aggregate([{"$group": {"_id": "$status", '
                '"t": {"$sum": "$total_sen"}}}, {"$sort": {"t": -1, "total": 1}}]).to_list(None)\n'),
    "agg_shadow": ('async def f(db):\n    return await db.orders.aggregate([{"$addFields": {"total": {"$divide": '
                   '["$total_sen", 100]}}}, {"$sort": {"total": 1}}]).to_list(None)\n'),
    "project_hitung": ('async def f(db):\n    return await db.orders.aggregate([{"$project": {"amount": {"$divide": '
                       '["$total_sen", 100]}}}]).to_list(None)\n'),
    "koleksi_lain": 'async def f(db):\n    return await db.invoices.find({"total": 1}).sort("total").to_list(None)\n',
    "money_ok": ('async def f(db, x):\n    return await db.orders.find_one({"total": x})  '
                 '# money-ok: diagnostik baca-saja, uji\n'),
}


def test_g19_detector_positive_and_negative(gates_mod, repo):
    (repo / "backend/services/_money").mkdir(parents=True, exist_ok=True)
    (repo / "backend/services/_money/spec.py").write_text(_SPEC, encoding="utf-8")
    for name, src in _G19_POS.items():
        (repo / f"backend/services/p_{name}.py").write_text(textwrap.dedent(src), encoding="utf-8")
    for name, src in _G19_NEG.items():
        (repo / f"backend/services/n_{name}.py").write_text(textwrap.dedent(src), encoding="utf-8")
    got = gates_mod.g19()
    flagged = {e.split(":", 1)[0] for e in got}
    expected = {f"services/p_{n}.py" for n in _G19_POS}
    assert flagged == expected, (sorted(flagged ^ expected), got)
    text = "\n".join(got)
    for frag in ("filter kesamaan pada total", "filter $in pada paid", "filter $exists pada total",
                 "filter $ne pada lines.amount", "sort pada total", "sort pada lines.amount",
                 "proyeksi total tanpa total_sen", "distinct pada total", "referensi $total di $group",
                 "referensi $paid di $expr", "$sort pada total", "$project lines.amount tanpa lines.amount_sen"):
        assert frag in text, (frag, got)
    assert gates_mod.g17() == [] and gates_mod.g18() == [], "G19 tidak menggandakan G17/G18"


def test_g19_registered_baseline_and_core_money_modules(gates_mod):
    assert "G19" in gates_mod.GATES and "G19" in gates_mod.load_baseline()
    assert "backend/core/money_guard.py" in gates_mod.MODUL_INTI_UANG
    assert "backend/core/money_guard.py" in gates_mod.PR_UANG_PATHS
    # situs G19 hanya di domain (core/ & services/_money/ sudah bersih — F8 bertahap)
    assert not [s for s in gates_mod.g19() if s.startswith(("core/", "services/_money/"))]
    base = json.load(open(os.path.join(os.path.dirname(__file__), "audit_gates_baseline.json"), encoding="utf-8"))
    assert base["metrics"]["G19"] >= len(gates_mod.g19())
