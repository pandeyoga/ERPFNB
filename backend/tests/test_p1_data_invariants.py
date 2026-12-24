"""Kontrol invarian data keuangan (audit data 2026-12-12: P1-9 / L-25, L-44, KP-15; kueri produksi E-35, E-37, E-02,
KTR-JE-SEIMBANG).

Dulu tidak ada rekonsiliasi otomatis subledger vs GL: jurnal manual ke akun kontrol hutang, penyusutan tanpa jurnal,
atau jurnal tak seimbang dari data lama hanya ketahuan bila seseorang kebetulan membandingkan laporan — tanpa alarm,
tanpa pemilik. Sekarang job harian `data_invariants` + POST /api/finance/invariants/run menyimpan hasil per cek di
`invariant_runs`, mengirim alarm ke Finance Lead (peran FINANCE_MANAGER, KP-15), dan status terakhirnya tampil di
checklist tutup buku (dua-duanya) serta Admin › Monitoring.

Data lewat produsen asli (seed produksi, PO → GR, jurnal manual, aset tetap); satu kasus "data lama" hanya mengubah
satu nilai baris jurnal yang sudah ada. Tanpa jaringan.
"""
import asyncio
import secrets

import httpx
import mongomock_motor
import pytest

from core import db as core_db
from tests.test_tx_money_flows import A, _base, _gr, _today


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1_invariants"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


async def _fm(db) -> str:
    role = await db.roles.find_one({"code": "FINANCE_MANAGER", "deleted_at": None})
    await db.users.insert_one({"id": "u-fm", "email": "fm@contoh.com", "role_ids": [role["id"]], "status": "active",
                               "is_active": True, "deleted_at": None, "outlet_ids": ["*"]})
    return "u-fm"


def _check(run_doc: dict, cid: str) -> dict:
    return next(c for c in run_doc["checks"] if c["id"] == cid)


def test_clean_books_pass_all_invariants(db):
    """Seed produksi + GR (hutang & persediaan terjurnal) → semua cek `ok` (tidak ada alarm palsu)."""
    from services import data_invariants

    async def go():
        await _base()
        await _fm(db)
        await _gr()
        r = await data_invariants.run_invariants(trigger="schedule")
        assert r["status"] == "ok", [(c["id"], c["status"], c["detail"]) for c in r["checks"]]
        assert {c["id"] for c in r["checks"]} == {"tb_balanced", "je_balanced", "ar_control", "ap_control",
                                                  "inventory_control", "fixed_asset_dep", "vat_settlement",
                                                  "money_mirror"}
        ap = _check(r, "ap_control")
        assert ap["values"]["gl"] == ap["values"]["subledger"] == 133_200
        inv = _check(r, "inventory_control")
        assert inv["values"]["gl"] == inv["values"]["subledger"] == 120_000
        assert r["alerted"] == 0 and await db.notifications.count_documents({"user_id": "u-fm"}) == 0
        assert (await data_invariants.latest())["id"] == r["id"]

    run(go())


def test_manual_journal_to_ap_control_fails_and_alerts_finance_manager(db):
    """L-25 / E-37: jurnal manual langsung ke akun kontrol Hutang Usaha → saldo GL ≠ Σ ap_ledgers. Run terjadwal →
    `ap_control` gagal + alarm `warn` ke Finance Manager; run manual dengan kegagalan yang sama tidak mengalarm ulang;
    checklist tutup buku menampilkan status terakhir."""
    from services import data_invariants, finance_service
    from services._period.checks import closing_checks
    from services.ai_finance.close import checklist

    async def go():
        ctx = await _base()
        fm = await _fm(db)
        await _gr()
        await finance_service.post_manual_journal({
            "entry_date": _today(), "description": "Koreksi hutang tanpa dokumen AP",
            "lines": [{"coa_id": ctx["coa"]["5304"], "dr": 500_000}, {"coa_id": ctx["ap_coa"], "cr": 500_000}]},
            user=A, sod_exempt="data uji")
        r = await data_invariants.run_invariants(trigger="schedule")
        ap = _check(r, "ap_control")
        assert r["status"] == "fail" and r["failed"] == ["ap_control"]
        assert ap["status"] == "fail" and ap["values"]["diff"] == 500_000
        assert _check(r, "tb_balanced")["status"] == "ok" and _check(r, "je_balanced")["status"] == "ok"
        notif = await db.notifications.find_one({"user_id": fm})
        assert notif["type"] == "warn" and "1 cek gagal" in notif["title"] and "Hutang" in notif["body"]
        assert r["alerted"] == 1

        r2 = await data_invariants.run_invariants(trigger="manual", user=A)
        assert r2["failed"] == ["ap_control"] and r2["alerted"] == 0
        assert await db.notifications.count_documents({"user_id": fm}) == 1

        period = _today()[:7]
        chk = next(c for c in (await closing_checks(period))["checks"] if c["id"] == "data_invariants")
        assert chk["status"] == "warn" and "Hutang" in chk["detail"] and chk["blocker"] is False
        item = next(i for i in (await checklist(period, A))["checklist"] if i["key"] == "data_invariants")
        assert item["jumlah"] == 1 and item["status"] == "warning"

    run(go())


def test_legacy_unbalanced_journal_and_depreciation_without_journal_are_detected(db):
    """KTR-JE-SEIMBANG & E-02: satu baris jurnal lama yang nilainya berubah (data lama) → `je_balanced` & `tb_balanced`
    gagal; entri penyusutan yang jurnalnya hilang → `fixed_asset_dep` gagal."""
    from services import data_invariants, fixed_asset_service as fa

    async def go():
        await _base()
        gr = await _gr()
        je = await db.journal_entries.find_one({"source_type": {"$in": ["goods_receipt", "gr"]}, "source_id": gr["id"]})
        assert je, "jurnal GR tidak ditemukan"
        lines = je["lines"]
        lines[0]["dr"] = float(lines[0].get("dr") or 0) + 1_000      # data lama: satu baris tidak lagi seimbang
        lines[0]["dr_sen"] += 100_000                                # P3/F1: setelah migrasi sen-nya ikut (cermin = sen)
        await db.journal_entries.update_one({"id": je["id"]}, {"$set": {"lines": lines}})

        asset = await fa.create_asset({"name": "Oven Deck", "category": "EQP", "purchase_date": f"{_today()[:7]}-01",
                                       "purchase_cost": 6_000_000, "salvage_value": 0, "useful_life_years": 5,
                                       "dep_method": "straight_line"}, user_id=A["id"])
        entry = await fa.post_depreciation(asset["id"], _today()[:7], user_id=A["id"])
        await db.journal_entries.update_one({"id": entry["je_id"]}, {"$set": {"deleted_at": "2026-12-01T00:00:00"}})

        r = await data_invariants.run_invariants(trigger="manual", alert=False)
        assert set(r["failed"]) >= {"je_balanced", "tb_balanced", "fixed_asset_dep"}
        je_chk = _check(r, "je_balanced")
        assert je_chk["values"]["unbalanced"] == 1 and je["doc_no"] in je_chk["detail"]
        fa_chk = _check(r, "fixed_asset_dep")
        assert fa_chk["values"]["subledger"] == entry["dep_amount"] and fa_chk["values"]["gl"] == 0

    run(go())


def test_missing_mapping_skips_instead_of_crashing(db):
    """DB kosong (belum ada COA/pemetaan) → cek kontrol `skip`, tidak 500; run tetap tersimpan."""
    from services import data_invariants

    async def go():
        r = await data_invariants.run_invariants(trigger="manual", alert=False)
        assert _check(r, "ar_control")["status"] == "skip" and _check(r, "inventory_control")["status"] == "skip"
        assert r["status"] == "ok" and await db.invariant_runs.count_documents({}) == 1

    run(go())


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


def test_endpoints_are_permission_guarded(db, app):
    """POST /api/finance/invariants/run: Finance Manager (GRANTS) boleh; peran tanpa izin → 403. Executive membaca."""
    from core.security import create_access_token
    from seed import seed_production as sp
    from services import rbac_sync

    def h(uid):
        return {"Authorization": f"Bearer {create_access_token(uid, {'email': f'{uid}@uji.test'})}"}

    async def go():
        await sp.init_production(email="owner@uji.test", password=secrets.token_urlsafe(18))
        await rbac_sync.ensure_rbac_grants()
        roles = {r["code"]: r["id"] async for r in db.roles.find({}, {"_id": 0, "code": 1, "id": 1})}
        for uid, code in (("u-fm", "FINANCE_MANAGER"), ("u-om", "OUTLET_MANAGER"), ("u-own", "EXECUTIVE")):
            await db.users.insert_one({"id": uid, "email": f"{uid}@uji.test", "role_ids": [roles[code]],
                                       "status": "active", "is_active": True, "deleted_at": None, "outlet_ids": ["*"]})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.internal") as c:
            assert (await c.post("/api/finance/invariants/run", headers=h("u-om"))).status_code == 403
            assert (await c.post("/api/finance/invariants/run", headers=h("u-own"))).status_code == 403
            r = await c.post("/api/finance/invariants/run", headers=h("u-fm"))
            assert r.status_code == 200, r.text
            run_id = r.json()["data"]["id"]
            r = await c.get("/api/finance/invariants/latest", headers=h("u-own"))
            assert r.status_code == 200 and r.json()["data"]["id"] == run_id
            assert (await c.get("/api/finance/invariants/runs", headers=h("u-om"))).status_code == 403

    run(go())
