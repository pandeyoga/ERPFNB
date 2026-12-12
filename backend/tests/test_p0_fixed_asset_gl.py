"""P0-4 (audit data 2026-12-12; L-01 / E-02 / A1-04 / R4-17): aset tetap wajib terhubung ke buku besar.

Dulu: akun aset/akumulasi/beban ditulis literal (1601/6101/1001/8001/7001/3300) dan tidak ada di COA produksi, galat
jurnal ditelan (`logger.warning`) lalu entri penyusutan, akumulasi, status "disposed"/"revalued" tetap ditulis → register
≠ GL tanpa alarm; klik ganda membuat entri penyusutan ganda; checklist tutup buku mencari `source_type` yang tidak pernah
ditulis sehingga selalu "penyusutan belum dijalankan".
Tes kontrak: COA/mapping dari installer produksi asli, aset dibuat seperti UI (tanpa field COA). Tanpa jaringan.
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db
from tests.race import race, yield_db_ops

USER = {"id": "u-fm", "email": "fm@contoh.com", "outlet_ids": ["*"], "role_ids": [], "permissions": ["*"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p0_fixed_asset"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def _period(months_back: int = 0) -> str:
    from core.clock import today_local
    t = today_local()
    y, m = t.year, t.month - months_back
    while m <= 0:
        y, m = y - 1, m + 12
    return f"{y}-{m:02d}"


async def _setup(db):
    from seed import seed_production as sp
    from services import fixed_asset_service as fa, gl_mapping
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    # seperti FixedAssetForm.jsx: tanpa coa_asset_id / coa_accum_dep_id / coa_dep_exp_id
    asset = await fa.create_asset({"name": "Meja Makan Jati", "category": "FURN", "purchase_date": f"{_period(3)}-05",
                                   "purchase_cost": 12_000_000, "salvage_value": 0, "useful_life_years": 5,
                                   "dep_method": "straight_line"}, user_id=USER["id"])
    return coa, asset


def _lines(je, coa_id, side):
    return round(sum(float(x.get(side) or 0) for x in je["lines"] if x["coa_id"] == coa_id), 2)


def test_asset_created_like_ui_gets_accounts_from_mapping(db):
    async def go():
        coa, asset = await _setup(db)
        assert asset["coa_asset_id"] == coa["1514"]                 # akun kategori FURN
        assert asset["coa_accum_dep_id"] == coa["1601"]             # gl_mapping accumulated_depreciation
        assert asset["coa_dep_exp_id"] == coa["6101"]               # gl_mapping depreciation_expense
    run(go())


def test_depreciation_posts_exactly_one_je_and_is_idempotent(db):
    from services import fixed_asset_service as fa

    async def go():
        coa, asset = await _setup(db)
        p = _period(0)
        entry = await fa.post_depreciation(asset["id"], p, user_id=USER["id"])
        assert entry and entry["je_id"] and entry["dep_amount"] == 200_000
        je = await db.journal_entries.find_one({"id": entry["je_id"]})
        assert je["source_type"] == fa.SOURCE_DEP == "fixed_asset_dep" and je["status"] == "posted"
        assert _lines(je, coa["6101"], "dr") == 200_000 and _lines(je, coa["1601"], "cr") == 200_000
        again = await fa.post_depreciation(asset["id"], p, user_id=USER["id"])
        assert again["id"] == entry["id"]
        assert await db.depreciation_entries.count_documents({"asset_id": asset["id"]}) == 1
        assert await db.journal_entries.count_documents({"source_type": "fixed_asset_dep"}) == 1
        a = await db.fixed_assets.find_one({"id": asset["id"]})
        assert a["accumulated_dep"] == 200_000 and a["book_value"] == 11_800_000 and a["status"] == "active"
    run(go())


def test_depreciation_without_je_changes_nothing(db, monkeypatch):
    """Injeksi galat JE / mapping kosong / periode closed → 4xx dan register tidak berubah (dulu 200 + je_id None)."""
    from core.exceptions import AuroraException
    from services import fixed_asset_service as fa, gl_mapping, journal_service

    async def snapshot(aid):
        a = await db.fixed_assets.find_one({"id": aid}, {"_id": 0})
        return ({k: a.get(k) for k in ("status", "accumulated_dep", "book_value", "last_dep_period")},
                await db.depreciation_entries.count_documents({"asset_id": aid}))

    async def go():
        _coa, asset = await _setup(db)
        before = await snapshot(asset["id"])

        async def boom(**_kw):
            raise RuntimeError("disk penuh")
        orig = journal_service._post_journal
        monkeypatch.setattr(journal_service, "_post_journal", boom)
        with pytest.raises(Exception):
            await fa.post_depreciation(asset["id"], _period(0), user_id=USER["id"])
        assert await snapshot(asset["id"]) == before
        monkeypatch.setattr(journal_service, "_post_journal", orig)

        # aset lama tanpa akun (40/40 aset seed) + kunci mapping kosong → 4xx, tanpa perubahan
        await db.fixed_assets.update_one({"id": asset["id"]}, {"$set": {"coa_dep_exp_id": None}})
        s = await db.system_settings.find_one({"key": "gl_mapping"})
        await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {
            "value": {k: v for k, v in s["value"].items() if k != "depreciation_expense"}}})
        gl_mapping.invalidate_cache()
        with pytest.raises(AuroraException) as ei:
            await fa.post_depreciation(asset["id"], _period(0), user_id=USER["id"])
        assert 400 <= ei.value.status_code < 500
        assert await snapshot(asset["id"]) == before
        await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {"value": s["value"]}})
        gl_mapping.invalidate_cache()

        # periode sudah ditutup
        await db.accounting_periods.insert_one({"id": "per-x", "period": _period(1), "status": "closed"})
        with pytest.raises(AuroraException) as ei:
            await fa.post_depreciation(asset["id"], _period(1), user_id=USER["id"])
        assert 400 <= ei.value.status_code < 500
        with pytest.raises(AuroraException):                       # periode tidak valid
            await fa.post_depreciation(asset["id"], "abc", user_id=USER["id"])
        assert await snapshot(asset["id"]) == before
        assert not await db.journal_entries.count_documents({"source_type": "fixed_asset_dep"})

        # akun aset lama terisi otomatis dari mapping saat posting berhasil
        entry = await fa.post_depreciation(asset["id"], _period(0), user_id=USER["id"])
        assert entry["je_id"]
        assert (await db.fixed_assets.find_one({"id": asset["id"]}))["coa_dep_exp_id"]
    run(go())


def test_concurrent_depreciation_posts_once(db, monkeypatch):
    """R4-17: 3 klik "Posting penyusutan" bersamaan → 1 entri, 1 JE, akumulasi naik sekali."""
    from services import fixed_asset_service as fa

    async def go():
        _coa, asset = await _setup(db)
        yield_db_ops(monkeypatch)
        ok, _errs = await race(*(fa.post_depreciation(asset["id"], _period(0), user_id=USER["id"]) for _ in range(3)))
        assert ok
        assert await db.depreciation_entries.count_documents({"asset_id": asset["id"]}) == 1
        assert await db.journal_entries.count_documents({"source_type": "fixed_asset_dep"}) == 1
        a = await db.fixed_assets.find_one({"id": asset["id"]})
        assert a["accumulated_dep"] == 200_000 and a["status"] == "active"
    run(go())


def test_depreciation_unique_per_asset_period_index(db):
    from pymongo.errors import DuplicateKeyError

    async def go():
        await core_db.ensure_indexes()
        await db.depreciation_entries.insert_one({"id": "d1", "asset_id": "a1", "period": "2026-11"})
        with pytest.raises(DuplicateKeyError):
            await db.depreciation_entries.insert_one({"id": "d2", "asset_id": "a1", "period": "2026-11"})
        await db.depreciation_entries.insert_one({"id": "d3", "asset_id": "a1", "period": "2026-12"})
    run(go())


def test_disposal_posts_je_or_changes_nothing(db, monkeypatch):
    from services import fixed_asset_service as fa, journal_service

    async def go():
        coa, asset = await _setup(db)
        await fa.post_depreciation(asset["id"], _period(0), user_id=USER["id"])
        today = f"{_period(0)}-01"

        async def boom(**_kw):
            raise RuntimeError("timeout")
        orig = journal_service._post_journal
        monkeypatch.setattr(journal_service, "_post_journal", boom)
        with pytest.raises(Exception):
            await fa.dispose_asset(asset["id"], {"disposal_date": today, "disposal_proceeds": 5_000_000}, user_id="u")
        monkeypatch.setattr(journal_service, "_post_journal", orig)
        a = await db.fixed_assets.find_one({"id": asset["id"]})
        assert a["status"] == "active" and a["book_value"] == 11_800_000
        assert not await db.asset_events.count_documents({})

        # UI mengirim disposal_date "" → tanggal hari ini
        out = await fa.dispose_asset(asset["id"], {"disposal_date": "", "disposal_proceeds": 5_000_000}, user_id="u")
        je = await db.journal_entries.find_one({"id": out["je_id"]})
        assert je["source_type"] == "fixed_asset_disposal"
        assert _lines(je, coa["1601"], "dr") == 200_000                # akumulasi dihapus
        assert _lines(je, coa["1110"], "dr") == 5_000_000              # hasil penjualan ke bank (bank_default)
        assert _lines(je, coa["6510"], "dr") == 6_800_000              # rugi pelepasan = 11,8 jt − 5 jt
        assert _lines(je, coa["1514"], "cr") == 12_000_000             # aset dikeluarkan
        a = await db.fixed_assets.find_one({"id": asset["id"]})
        assert a["status"] == "disposed" and a["book_value"] == 0
        ev = await db.asset_events.find_one({"asset_id": asset["id"], "event_type": "disposal"})
        assert ev["je_id"] == je["id"]
        from core.exceptions import ConflictError
        with pytest.raises(ConflictError):
            await fa.dispose_asset(asset["id"], {"disposal_proceeds": 0}, user_id="u")
    run(go())


def test_revaluation_je_matches_register(db):
    from services import fixed_asset_service as fa

    async def go():
        coa, asset = await _setup(db)
        await fa.post_depreciation(asset["id"], _period(0), user_id=USER["id"])
        out = await fa.revalue_asset(asset["id"], {"new_fair_value": 15_000_000,
                                                   "revaluation_date": f"{_period(0)}-02"}, user_id="u")
        je = await db.journal_entries.find_one({"id": out["je_id"]})
        assert _lines(je, coa["1601"], "dr") == 200_000                 # akumulasi dieliminasi (register → 0)
        assert _lines(je, coa["1514"], "dr") == 3_000_000               # biaya 12 jt → 15 jt
        assert _lines(je, coa["3004"], "cr") == 3_200_000               # surplus = 15 jt − nilai buku 11,8 jt
        a = await db.fixed_assets.find_one({"id": asset["id"]})
        assert a["status"] == "revalued" and a["current_cost"] == 15_000_000 and a["accumulated_dep"] == 0
    run(go())


def test_close_checklist_reads_depreciation_from_producer(db):
    """E-37 / R4-17: checklist tutup buku memakai data yang ditulis post_depreciation (dulu selalu 'belum dijalankan')."""
    from services import fixed_asset_service as fa
    from services.ai_finance.close import checklist

    async def go():
        _coa, asset = await _setup(db)
        p = _period(0)
        item = next(i for i in (await checklist(p, USER))["checklist"] if i["key"] == "depreciation")
        assert item["status"] != "beres" and item["jumlah"] == 1
        await fa.post_depreciation(asset["id"], p, user_id=USER["id"])
        item = next(i for i in (await checklist(p, USER))["checklist"] if i["key"] == "depreciation")
        assert item["status"] == "beres" and item["jumlah"] == 0, item
    run(go())
