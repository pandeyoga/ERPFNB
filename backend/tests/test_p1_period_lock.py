"""P1-12 (audit data 2026-12-12; L-31 / E-18 / A1-01 / R4-23): kunci periode tanpa celah + tutup berurutan.

Dulu: posting ke periode yang belum terdaftar membuat periode itu `open` otomatis — juga bila lebih lama dari periode
yang sudah ditutup (mis. tahun yang belum pernah dibuka di layar Periode); layar Periode mengisi 12 bulan tahun lama
sebagai `open`; tutup hanya mengecek periode terdaftar; buka kembali boleh periode tertutup mana pun.
Sekarang: periode tertutup membentuk awalan tanpa lubang (tutup berurutan, buka kembali hanya yang terbaru), periode tak
terdaftar yang lebih lama dari periode tertutup terakhir dianggap `closed` di semua jalur (jurnal otomatis, jurnal
manual/cek kunci, layar Periode). Tes kontrak memakai produsen asli (COA dari installer produksi, `_post_journal`,
`post_manual_journal`, `close_period`). Tanpa jaringan.
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import AuroraException, ConflictError, ValidationError
from tests.race import yield_db_ops

USER = {"id": "u-fm", "email": "fm@contoh.com", "outlet_ids": ["*"], "role_ids": [], "permissions": ["*"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1_period_lock"]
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


async def _coa(db) -> tuple[str, str]:
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    return await gl_mapping.resolve("cash_on_hand"), await gl_mapping.resolve("bank_default")


async def _post(period: str, src: str, a: str, b: str):
    from services._journal._common import _post_journal
    return await _post_journal(entry_date=f"{period}-10", description="uji kunci periode", source_type="test_p1",
                               source_id=src, lines=[{"coa_id": a, "dr": 1000}, {"coa_id": b, "cr": 1000}],
                               user_id=USER["id"])


async def _close(period: str):
    from services._period import close_period
    return await close_period(period, user=USER, reason="uji")


# ── celah: periode tak terdaftar yang lebih lama dari periode tertutup ─────────────────────────────────────────────
def test_posting_ke_periode_celah_ditolak_tanpa_jurnal_dan_tanpa_periode_open(db):
    gap, closed = _period(14), _period(2)          # gap = tahun lalu (belum pernah dibuka)

    async def go():
        a, b = await _coa(db)
        await db.accounting_periods.insert_one({"id": "p-c", "period": closed, "status": "closed"})
        with pytest.raises(AuroraException) as ei:
            await _post(gap, "je-gap", a, b)
        assert ei.value.code == "PERIOD_LOCKED"
        assert await db.journal_entries.count_documents({"source_id": "je-gap"}) == 0
        assert await db.accounting_periods.find_one({"period": gap}) is None
        # kueri E-18: tidak ada jurnal di periode tanpa dokumen periode yang lebih lama dari periode tertutup terbaru
        periods = {p["period"] async for p in db.accounting_periods.find({}, {"period": 1})}
        assert [je async for je in db.journal_entries.find({"period": {"$nin": list(periods), "$lt": closed}})] == []
    run(go())


def test_posting_ke_periode_baru_sesudah_periode_tertutup_tetap_jalan(db):
    async def go():
        a, b = await _coa(db)
        await db.accounting_periods.insert_one({"id": "p-c", "period": _period(2), "status": "closed"})
        je = await _post(_period(0), "je-now", a, b)
        assert je["period"] == _period(0)
        p = await db.accounting_periods.find_one({"period": _period(0)})
        assert p["status"] == "open" and p["auto_created"] is True
        je2 = await _post(_period(0), "je-now-2", a, b)        # periode sudah ada → tidak dibuat ulang
        assert je2["period"] == _period(0)
        assert await db.accounting_periods.count_documents({"period": _period(0)}) == 1
    run(go())


def test_cek_kunci_dan_jurnal_manual_menganggap_periode_celah_tertutup(db):
    from services._finance.journals import post_manual_journal
    from services._period import assert_period_unlocked, is_period_locked
    gap = _period(14)

    async def go():
        a, b = await _coa(db)
        await db.accounting_periods.insert_one({"id": "p-c", "period": _period(2), "status": "closed"})
        info = await is_period_locked(gap)
        assert info["closed"] is True and info["status"] == "closed" and info["registered"] is False
        with pytest.raises(ValidationError) as ei:
            await assert_period_unlocked(gap)
        assert ei.value.code == "PERIOD_CLOSED"
        with pytest.raises(ValidationError):
            await post_manual_journal({"entry_date": f"{gap}-05", "description": "x",
                                       "lines": [{"coa_id": a, "dr": 500}, {"coa_id": b, "cr": 500}]}, user=USER, sod_exempt="data uji")
        assert await db.journal_entries.count_documents({}) == 0
        assert (await is_period_locked(_period(0)))["status"] == "open"     # sesudah periode tertutup: tetap open
    run(go())


def test_layar_periode_tahun_lama_tidak_membuka_bulan_yang_sudah_lewat(db):
    from services._period import get_period, list_periods
    closed = _period(2)
    last_year = int(_period(14)[:4])

    async def go():
        await db.accounting_periods.insert_one({"id": "p-c", "period": closed, "status": "closed"})
        rows = await list_periods(year=last_year)
        assert len(rows) == 12
        assert {r["status"] for r in rows} == {"closed"}
        assert all(r.get("gap_closed") for r in rows)
        # get_period periode celah → closed; periode sesudah periode tertutup → open
        assert (await get_period(_period(5)))["status"] == ("closed" if _period(5) < closed else "open")
        assert (await get_period(_period(1)))["status"] == "open"
        # tidak ada periode open yang lebih lama dari periode tertutup terakhir
        assert await db.accounting_periods.count_documents({"period": {"$lt": closed}, "status": "open"}) == 0
    run(go())


# ── tutup berurutan ──────────────────────────────────────────────────────────────────────────────────────────────
def test_tutup_harus_berurutan(db):
    p1, p2, p3 = _period(3), _period(2), _period(1)

    async def go():
        await _coa(db)
        for pid, per in (("a", p1), ("b", p2), ("c", p3)):
            await db.accounting_periods.insert_one({"id": pid, "period": per, "status": "open"})
        with pytest.raises(ValidationError) as ei:
            await _close(p2)                                    # p1 masih open
        assert ei.value.code == "CLOSING_ORDER"
        assert (await db.accounting_periods.find_one({"period": p2}))["status"] == "open"
        assert (await _close(p1))["status"] == "closed"
        assert (await _close(p2))["status"] == "closed"
        with pytest.raises(ConflictError):
            await _close(p2)                                    # sudah closed
    run(go())


def test_tutup_ditolak_bila_bulan_sebelumnya_belum_terdaftar(db):
    p1, p3 = _period(3), _period(1)                          # p2 = _period(2) tidak terdaftar

    async def go():
        await _coa(db)
        await db.accounting_periods.insert_one({"id": "a", "period": p1, "status": "closed"})
        await db.accounting_periods.insert_one({"id": "c", "period": p3, "status": "open"})
        with pytest.raises(ValidationError) as ei:
            await _close(p3)
        assert ei.value.code == "CLOSING_ORDER" and _period(2) in str(ei.value)
        # kunci (lock) dari open juga berurutan
        from services._period import lock_period
        with pytest.raises(ValidationError) as ei:
            await lock_period(p3, user=USER, reason="x")
        assert ei.value.code == "CLOSING_ORDER"
        assert (await _close(_period(2)))["status"] == "closed"  # periode dibuat lalu ditutup → urutan lengkap
        assert (await _close(p3))["status"] == "closed"
    run(go())


def test_periode_pertama_boleh_ditutup_tanpa_riwayat(db):
    async def go():
        await _coa(db)
        assert (await _close(_period(4)))["status"] == "closed"   # belum ada periode lebih lama sama sekali
    run(go())


# ── buka kembali hanya periode tertutup terbaru ─────────────────────────────────────────────────────────────────
def test_buka_kembali_hanya_periode_tertutup_terbaru_dan_tercatat_audit(db):
    from services._period import reopen_period
    p1, p2 = _period(3), _period(2)

    async def go():
        await _coa(db)
        for pid, per in (("a", p1), ("b", p2)):
            await db.accounting_periods.insert_one({"id": pid, "period": per, "status": "open"})
        await _close(p1)
        await _close(p2)
        with pytest.raises(ValidationError) as ei:
            await reopen_period(p1, user=USER, reason="koreksi")
        assert ei.value.code == "REOPEN_ORDER"
        assert (await db.accounting_periods.find_one({"period": p1}))["status"] == "closed"
        with pytest.raises(ValidationError):
            await reopen_period(p2, user=USER, reason="  ")       # alasan wajib
        after = await reopen_period(p2, user=USER, reason="koreksi accrual")
        assert after["status"] == "open" and after["reopened_by"] == USER["id"]
        logs = [x async for x in db.audit_log.find({"entity_type": "accounting_period", "action": "transition_open"})]
        assert len(logs) == 1 and logs[0]["user_id"] == USER["id"]
        assert (await reopen_period(p1, user=USER, reason="koreksi lanjutan"))["status"] == "open"
    run(go())


def test_tutup_bersamaan_hanya_satu_yang_menang(db, monkeypatch):
    from services._period.transitions import _transition
    p1 = _period(3)

    async def go():
        await _coa(db)
        await db.accounting_periods.insert_one({"id": "a", "period": p1, "status": "open"})
        yield_db_ops(monkeypatch)
        res = await asyncio.gather(*[_transition(p1, to_status="closed", user=USER, allowed_from=("open",))
                                     for _ in range(3)], return_exceptions=True)
        assert sum(not isinstance(r, Exception) for r in res) == 1
        assert all(isinstance(r, ConflictError) for r in res if isinstance(r, Exception))
        assert await db.audit_log.count_documents({"action": "transition_closed"}) == 1
    run(go())
