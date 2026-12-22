"""Seed demo seimbang & reset tanpa data yatim (P2-4 / L-53, audit data 2026-12-12: B-17, B-18, E-72, E-73). Tanpa jaringan.

Seed dijalankan apa adanya (modul `seed.*`, `init_db`/`close_db` diganti mongomock + TxDb replica set) lalu diperiksa
dengan pemeriksa produksi `services/data_invariants.run_invariants()` — bukan cek buatan tes:
- Trial Balance & tiap jurnal seimbang; GL hutang = Σ AP ledger; GL persediaan = nilai stok; GL piutang = Σ invoice.
- Tidak ada dokumen "posted/validated" tanpa jurnal (GR, daily sales, payroll, kasbon, mutasi stok).
- `seed_reset_db` mengosongkan DB demo (seed ulang tidak meninggalkan cuti/payroll yatim atau anomali ganda) dan menolak
  DB berisi pengguna non-demo.
"""
import asyncio
import random

import mongomock_motor
import pytest

from core import db as core_db
from core import tx
from tests.fake_tx import TxDb


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def rs(monkeypatch):
    fake = TxDb(mongomock_motor.AsyncMongoMockClient()["p2seed"], supports_tx=True)
    monkeypatch.setattr(core_db, "_db", fake)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.setattr(tx, "_warned", False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return fake


def _offline(monkeypatch, *modules) -> None:
    """Modul seed memakai DB tes (bukan koneksi baru) dan hash cepat (bcrypt tidak relevan di sini)."""
    async def _noop():
        return None
    for m in modules:
        for name in ("init_db", "close_db"):
            if hasattr(m, name):
                monkeypatch.setattr(m, name, _noop)
        if hasattr(m, "hash_password"):
            monkeypatch.setattr(m, "hash_password", lambda _pw: "hash-uji")


async def _seed_all(monkeypatch, *, days: int) -> dict:
    from seed import seed_ar_demo, seed_demo, seed_hr_demo, seed_ledger_demo, seed_missing_demo, seed_reset_db
    from services import gl_mapping
    _offline(monkeypatch, seed_demo, seed_hr_demo, seed_ledger_demo, seed_missing_demo, seed_ar_demo, seed_reset_db)
    random.seed(53)                     # seed lama memakai `random` global → dua kali seed = data sebanding
    await seed_reset_db.reset_database()
    await seed_demo.seed()
    gl_mapping.invalidate_cache()
    res = await seed_ledger_demo.run(days=days)
    await seed_missing_demo.main()
    await seed_hr_demo.main()
    await seed_ar_demo.main()
    return res


def test_l53_demo_seed_books_balanced_and_subledgers_match_gl(rs, monkeypatch):
    """B-18: dulu GL persediaan bersaldo kredit −1,5 M, 39 GR & 14 payroll posted tanpa JE, AP hanya di subledger
    (ditambal JE `backfill_ap_opening`). Kini semua lewat produsen → pemeriksa invarian bawaan hijau."""
    from services.data_invariants import run_invariants

    async def go():
        res = await _seed_all(monkeypatch, days=6)
        assert res["goods_receipts"] > 0 and res["daily_sales"] > 0 and res["payroll_cycles"] > 0
        assert res["opname_sessions"] > 0 and res["transfers"] > 0
        out = await run_invariants(trigger="manual", alert=False)
        st = {c["id"]: (c["status"], c["detail"]) for c in out["checks"]}
        assert all(v[0] in ("ok", "skip") for v in st.values()), st
        assert all(st[k][0] == "ok" for k in ("tb_balanced", "je_balanced", "ar_control", "ap_control",
                                              "inventory_control")), st

        db = core_db.get_db()
        assert await db.goods_receipts.count_documents({"status": "posted", "journal_entry_id": None}) == 0
        assert await db.daily_sales.count_documents({"status": "validated", "journal_entry_id": None}) == 0
        assert await db.daily_sales.count_documents({"status": "validated"}) == res["daily_sales"]
        assert await db.payroll_cycles.count_documents({"status": "posted", "journal_entry_id": None}) == 0
        assert await db.employee_advances.count_documents(
            {"status": {"$in": ["repaying", "settled"]}, "journal_entry_id": None}) == 0
        assert await db.inventory_movements.count_documents({"journal_entry_id": None}) == 0
        assert await db.ap_ledgers.count_documents({}) == await db.goods_receipts.count_documents({})
        assert await db.journal_entries.count_documents({"source_type": "ap_opening"}) == 0   # tanpa JE tambal
        # UI_UX_AUDIT procurement.7: baris PR demo ber-harga estimasi `est_cost` (field PRForm/PR detail), bukan
        # `estimated_price` → total estimasi PR tidak lagi Rp 0.
        lines = [ln async for pr in db.purchase_requests.find({}, {"lines": 1}) for ln in (pr.get("lines") or [])]
        assert lines and all(float(ln.get("est_cost") or 0) > 0 for ln in lines)
        assert not any("estimated_price" in ln for ln in lines)

    run(go())


def test_l53_reseed_leaves_no_orphans_or_duplicate_anomalies(rs, monkeypatch):
    """B-17: seed ulang tanpa drop membuat cuti/payroll yatim 100 % dan anomali berlipat. Kini `seed_reset_db`
    mengosongkan DB dulu → hasil seed kedua sama dengan seed pertama, tanpa referensi yatim."""
    async def counts():
        db = core_db.get_db()
        return {c: await db[c].count_documents({}) for c in
                ("leave_requests", "payroll_cycles", "anomaly_events", "employees", "journal_entries")}

    async def orphans():
        db = core_db.get_db()
        emp = {e["id"] async for e in db.employees.find({}, {"id": 1})}
        n = 0
        async for lv in db.leave_requests.find({}, {"employee_id": 1}):
            n += lv["employee_id"] not in emp
        async for p in db.payroll_cycles.find({}, {"employees": 1}):
            n += sum(1 for e in p.get("employees") or [] if e.get("employee_id") not in emp)
        return n

    async def go():
        await _seed_all(monkeypatch, days=2)
        first = await counts()
        await _seed_all(monkeypatch, days=2)
        assert await counts() == first
        assert await orphans() == 0

    run(go())


def test_l53_reset_refuses_database_with_non_demo_users(rs):
    """Pengaman: DB yang punya pengguna non-demo (produksi) tidak di-drop tanpa SEED_RESET_FORCE=1."""
    from seed import seed_reset_db

    async def go():
        db = core_db.get_db()
        await db.users.insert_one({"id": "u-1", "email": "owner@perusahaan.co.id", "deleted_at": None})
        with pytest.raises(seed_reset_db.ResetRefused):
            await seed_reset_db.reset_database()
        assert await db.users.count_documents({}) == 1
        await seed_reset_db.reset_database(force=True)
        assert await db.users.count_documents({}) == 0

    run(go())
