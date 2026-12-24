"""P3 (U1, bagian A) — pemisahan tugas JE manual, jurnal perolehan aset, tes konkurensi route aset/jurnal, body bermodel.

- L-42 / A1-15 / E-32 (sisa P2-5): JE manual dulu langsung `posted` oleh pembuatnya. Kini posting langsung butuh izin
  eksplisit `finance.sod.override` (`*` tidak dihitung); tanpa itu jurnal DIAJUKAN (`submit: true`) dan diposting
  pengguna lain (`manual_journal_requests`, klaim atomik, penyapu klaim).
- E-02 / L-01 (sisa): aset bisa dibuat bersama JE perolehan (satu transaksi); seed demo membuat aset lewat produsen
  asli sehingga register aset = buku besar (dulu `insert_many` tanpa jurnal).
- G12: kode aset dari seri nomor atomik (dulu `count + 1` → aset bersamaan berkode sama); tes konkurensi untuk
  penyusutan/pelepasan/revaluasi/pembalikan JE.
- G8/G9: router finance/aset/jurnal berulang/pemetaan akun memakai service & body bermodel (`models/money_in.py`).
Tanpa jaringan; data dibuat lewat produsen asli (installer produksi, fixed_asset_service, post_manual_journal).
"""
import asyncio
import random
from datetime import datetime, timedelta, timezone

import httpx
import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import ConflictError, ForbiddenError, ValidationError
from tests.race import race, yield_db_ops

STAFF_PERMS = ["finance.journal_entry.read", "finance.journal_entry.create"]
MGR_PERMS = STAFF_PERMS + ["finance.journal_entry.post", "finance.journal_entry.reverse"]
OVERRIDE = "finance.sod.override"


def _user(code: str, perms: list) -> dict:
    return {"id": f"u-p3-{code}", "email": f"p3-{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": [f"r-p3-{code}"], "permissions": perms}


STAFF = _user("staff", STAFF_PERMS)
STAFF2 = _user("staff2", STAFF_PERMS)
MGR = _user("mgr", MGR_PERMS)
MGR2 = _user("mgr2", MGR_PERMS)
OWNER = _user("owner", MGR_PERMS + [OVERRIDE])
ALL = _user("all", ["*"])                       # super admin tanpa izin override eksplisit
ADMIN = _user("admin", ["*", OVERRIDE])
USERS = (STAFF, STAFF2, MGR, MGR2, OWNER, ALL, ADMIN)


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_journal_asset"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


def _today() -> str:
    from core.clock import today_str
    return today_str()


def _in_days(n: int) -> str:
    from core.clock import today_local
    return (today_local() + timedelta(days=n)).isoformat()


def _period(months_back: int = 0) -> str:
    from core.clock import today_local
    t = today_local()
    y, m = t.year, t.month - months_back
    while m <= 0:
        y, m = y - 1, m + 12
    return f"{y}-{m:02d}"


async def _base(db) -> dict:
    """COA & pemetaan dari installer produksi + peran/pengguna uji (izin dari peran, seperti produksi)."""
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    for u in USERS:
        await db.roles.insert_one({"id": u["role_ids"][0], "code": u["id"].upper(), "permissions": u["permissions"],
                                   "deleted_at": None})
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    return {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}


def _je_body(coa: dict, amount: int = 125_000, memo: str = "Koreksi P3") -> dict:
    return {"entry_date": _today(), "description": memo,
            "lines": [{"coa_id": coa["5101"], "dr": amount, "cr": 0}, {"coa_id": coa["1101"], "dr": 0, "cr": amount}]}


async def call(app, method: str, path: str, body=None, *, user=ADMIN):
    from core.security import create_access_token
    h = {"Authorization": f"Bearer {create_access_token(user['id'], {'email': user['email'], 'tv': 0})}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        return await c.request(method, path, headers=h, json=body)


def _code(r) -> str:
    try:
        return ((r.json().get("errors") or [{}])[0]).get("code") or ""
    except ValueError:
        return ""


# ───────────────────────────── L-42 / A1-15: SoD JE manual ─────────────────────────────

def test_l42_maker_direct_post_needs_explicit_override(app, db):
    """Dulu: pembuat langsung memposting JE manualnya sendiri (200). Kini 403 kecuali izin override eksplisit."""
    async def go():
        coa = await _base(db)
        r_staff = await call(app, "POST", "/api/finance/journals/manual", _je_body(coa), user=STAFF)
        r_all = await call(app, "POST", "/api/finance/journals/manual", _je_body(coa), user=ALL)
        n0 = await db.journal_entries.count_documents({"source_type": "manual"})
        r_owner = await call(app, "POST", "/api/finance/journals/manual", _je_body(coa), user=OWNER)
        audit = await db.audit_log.find_one({"action": "sod_override", "user_id": OWNER["id"]})
        return r_staff, r_all, n0, r_owner, audit

    r_staff, r_all, n0, r_owner, audit = run(go())
    assert (r_staff.status_code, _code(r_staff)) == (403, "APPROVAL_SOD_VIOLATION"), r_staff.text
    assert (r_all.status_code, _code(r_all)) == (403, "APPROVAL_SOD_VIOLATION"), r_all.text   # `*` ≠ override
    assert n0 == 0
    assert r_owner.status_code == 200, r_owner.text
    je = r_owner.json()["data"]
    assert je["status"] == "posted" and je["created_by"] == je["posted_by"] == OWNER["id"]
    assert audit and audit["entity_id"] == je["id"] and audit["after"]["action"] == "post_now"


def test_l42_submitted_journal_is_posted_by_another_user(app, db):
    """Pembuat mengajukan (`submit: true`) → tidak ada jurnal; pembuat tidak bisa memposting pengajuannya sendiri;
    pengguna lain berizin posting → jurnal `created_by` pembuat, `posted_by` pemosting, tautan dua arah."""
    async def go():
        coa = await _base(db)
        r_sub = await call(app, "POST", "/api/finance/journals/manual", {**_je_body(coa), "submit": True}, user=STAFF)
        rid = r_sub.json()["data"]["id"]
        n_before = await db.journal_entries.count_documents({})
        r_list = await call(app, "GET", "/api/finance/journals/requests", user=MGR)
        r_own_sub = await call(app, "POST", "/api/finance/journals/manual", {**_je_body(coa), "submit": True}, user=MGR)
        r_own = await call(app, "POST", f"/api/finance/journals/requests/{r_own_sub.json()['data']['id']}/post",
                           {}, user=MGR)
        r_staff_post = await call(app, "POST", f"/api/finance/journals/requests/{rid}/post", {}, user=STAFF2)
        r_post = await call(app, "POST", f"/api/finance/journals/requests/{rid}/post", {}, user=MGR2)
        r_again = await call(app, "POST", f"/api/finance/journals/requests/{rid}/post", {}, user=MGR)
        req = await db.manual_journal_requests.find_one({"id": rid}, {"_id": 0})
        jes = await db.journal_entries.find({"manual_request_id": rid}, {"_id": 0}).to_list(None)
        return r_sub, n_before, r_list, r_own, r_staff_post, r_post, r_again, req, jes

    r_sub, n_before, r_list, r_own, r_staff_post, r_post, r_again, req, jes = run(go())
    assert r_sub.status_code == 200, r_sub.text
    assert r_sub.json()["data"]["submitted"] is True and r_sub.json()["data"]["status"] == "submitted"
    assert n_before == 0                                                   # belum menyentuh buku besar
    rows = r_list.json()["data"]
    assert any(x["id"] == r_sub.json()["data"]["id"] and x["total"] == 125_000 for x in rows)
    assert all("payload" not in x for x in rows)
    assert (r_own.status_code, _code(r_own)) == (403, "APPROVAL_SOD_VIOLATION")
    assert r_staff_post.status_code == 403                                 # staf tanpa izin posting
    assert r_post.status_code == 200, r_post.text
    assert r_again.status_code == 409
    assert len(jes) == 1
    je = jes[0]
    assert je["created_by"] == STAFF["id"] and je["posted_by"] == MGR2["id"] and je["status"] == "posted"
    assert je["source_type"] == "manual" and je["source_id"] == req["id"] and je["total_dr"] == 125_000
    assert req["status"] == "posted" and req["journal_entry_id"] == je["id"] and req["posted_by"] == MGR2["id"]
    assert "claimed_at" not in req


def test_l42_concurrent_post_and_reject_single_outcome(db, monkeypatch):
    """Dua pemosting + satu penolak bersamaan → tepat satu yang menang; paling banyak satu jurnal."""
    from services._finance import journal_requests

    async def go():
        coa = await _base(db)
        req = await journal_requests.submit_request(_je_body(coa), user=STAFF)
        yield_db_ops(monkeypatch)
        ok, errs = await race(journal_requests.post_request(req["id"], user=MGR),
                              journal_requests.post_request(req["id"], user=MGR2),
                              journal_requests.reject_request(req["id"], user=OWNER, reason="dobel"))
        assert len(ok) == 1 and all(isinstance(e, ConflictError) for e in errs), errs
        doc = await db.manual_journal_requests.find_one({"id": req["id"]})
        n = await db.journal_entries.count_documents({"source_type": "manual", "source_id": req["id"]})
        assert (doc["status"], n) in (("posted", 1), ("rejected", 0))
    run(go())


def test_l42_reject_needs_reason_and_rights(app, db):
    from services._finance import journal_requests

    async def go():
        coa = await _base(db)
        req = await journal_requests.submit_request(_je_body(coa), user=STAFF)
        with pytest.raises(ValidationError):
            await journal_requests.reject_request(req["id"], user=MGR, reason="  ")
        with pytest.raises(ForbiddenError):                            # staf lain: bukan pembuat & tanpa izin posting
            await journal_requests.reject_request(req["id"], user=STAFF2, reason="bukan urusan saya")
        r_bad = await call(app, "POST", f"/api/finance/journals/requests/{req['id']}/reject",
                           {"reason": "x", "catatan": 1}, user=MGR)
        out = await journal_requests.reject_request(req["id"], user=STAFF, reason="salah akun")   # tarik sendiri
        with pytest.raises(ConflictError):
            await journal_requests.post_request(req["id"], user=MGR)
        return r_bad, out

    r_bad, out = run(go())
    assert r_bad.status_code == 422                                    # field asing ditolak (BodyIn)
    assert out["status"] == "rejected" and out["rejected_reason"] == "salah akun" and "payload" not in out


def test_l42_stuck_posting_request_is_resolved_by_claim_sweeper(db):
    """Proses mati di tengah posting pengajuan: jurnal sudah ada → `posted`; belum ada → kembali `submitted`."""
    from core.claims import claim_transition
    from services import claim_sweeper
    from services._finance import journal_requests
    from services._finance.journals import post_manual_journal

    async def go():
        coa = await _base(db)
        old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        a = await journal_requests.submit_request(_je_body(coa, memo="A"), user=STAFF)
        b = await journal_requests.submit_request(_je_body(coa, memo="B"), user=STAFF)
        for rid in (a["id"], b["id"]):
            await claim_transition("manual_journal_requests", rid, "submitted", "posting",
                                   set_fields={"claimed_at": old, "claim_from": "submitted"})
        doc_a = await db.manual_journal_requests.find_one({"id": a["id"]})
        je = await post_manual_journal(doc_a["payload"], user=MGR, source_key=a["id"],
                                       extra_fields={"created_by": STAFF["id"], "manual_request_id": a["id"]}, sod_exempt="data uji")
        out = await claim_sweeper.sweep()
        ra = await db.manual_journal_requests.find_one({"id": a["id"]})
        rb = await db.manual_journal_requests.find_one({"id": b["id"]})
        assert out["finished"] >= 1 and out["released"] >= 1
        assert ra["status"] == "posted" and ra["journal_entry_id"] == je["id"]
        assert rb["status"] == "submitted"
        again = await journal_requests.post_request(b["id"], user=MGR)    # pengajuan yang dilepas bisa diposting
        assert again["status"] == "posted"
    run(go())


# ───────────────────────────── E-02 / L-01: jurnal perolehan aset ─────────────────────────────

def test_e02_asset_with_acquisition_credit_posts_journal_atomically(db, monkeypatch):
    from services import fixed_asset_service as fa, journal_service

    async def go():
        coa = await _base(db)
        asset = await fa.create_asset({"name": "Oven Deck", "category": "MACH", "purchase_date": f"{_period(1)}-10",
                                       "purchase_cost": 48_000_000, "useful_life_years": 8,
                                       "acquisition_credit_id": coa["1110"]}, user_id=MGR["id"])
        je = await db.journal_entries.find_one({"id": asset["acquisition_je_id"]})
        assert je["source_type"] == fa.SOURCE_ACQUISITION and je["source_id"] == asset["id"]
        dr = {ln["coa_id"]: ln["dr"] for ln in je["lines"] if ln["dr"]}
        cr = {ln["coa_id"]: ln["cr"] for ln in je["lines"] if ln["cr"]}
        assert dr == {coa["1513"]: 48_000_000} and cr == {coa["1110"]: 48_000_000}
        saved = await db.fixed_assets.find_one({"id": asset["id"]})
        assert saved["acquisition_je_id"] == je["id"] and saved["acquisition_credit_id"] == coa["1110"]

        async def boom(**_kw):
            raise RuntimeError("koneksi putus")
        n = await db.fixed_assets.count_documents({})
        monkeypatch.setattr(journal_service, "_post_journal", boom)
        with pytest.raises(RuntimeError):
            await fa.create_asset({"name": "Kulkas", "category": "MACH", "purchase_date": _today(),
                                   "purchase_cost": 9_000_000, "acquisition_credit_id": coa["1110"]}, user_id="u")
        assert await db.fixed_assets.count_documents({}) == n         # aset tanpa jurnal tidak tertinggal
        with pytest.raises(ValidationError):
            await fa.create_asset({"name": "X", "category": "MACH", "purchase_date": _today(), "purchase_cost": 1_000,
                                   "acquisition_credit_id": coa["1513"]}, user_id="u")
    run(go())


def test_e02_demo_seed_assets_go_through_producer_with_journals(db):
    """Dulu seed demo `insert_many` aset skema lama tanpa jurnal (register ≠ GL). Kini lewat create_asset: tiap aset
    punya JE perolehan, Σ jurnal perolehan = Σ harga perolehan, penyusutan bulan lalu berjurnal, seed ulang tidak
    menggandakan."""
    from seed import seed_compro
    from services.data_invariants import run_invariants

    async def go():
        await _base(db)
        await db.outlets.insert_many([{"id": f"o-{i}", "code": f"T{i}", "name": f"Toko {i}", "active": True,
                                       "deleted_at": None} for i in (1, 2)])
        random.seed(7)
        await seed_compro.seed_fixed_assets(db)
        assets = await db.fixed_assets.find({"deleted_at": None}).to_list(None)
        assert assets and all(a.get("acquisition_je_id") for a in assets)
        acq = await db.journal_entries.find({"source_type": "fixed_asset_acquisition"}).to_list(None)
        assert len(acq) == len(assets)
        assert round(sum(je["total_dr"] for je in acq), 2) == round(sum(a["purchase_cost"] for a in assets), 2)
        assert await db.depreciation_entries.count_documents({"je_id": {"$ne": None}}) == len(assets)
        await seed_compro.seed_fixed_assets(db)                                   # idempoten
        assert await db.fixed_assets.count_documents({}) == len(assets)
        st = {c["id"]: c["status"] for c in (await run_invariants(trigger="manual", alert=False))["checks"]}
        assert st["fixed_asset_dep"] == "ok" and st["je_balanced"] == "ok" and st["tb_balanced"] == "ok", st
    run(go())


# ───────────────────────────── G12: konkurensi aset & jurnal ─────────────────────────────

def test_g12_concurrent_asset_create_gets_unique_codes(db, monkeypatch):
    """POST /api/assets bersamaan (fixed_asset_service.create_asset): dulu `count + 1` → kode aset kembar."""
    from services import fixed_asset_service

    async def go():
        await _base(db)
        await fixed_asset_service.create_asset({"name": "Lama", "category": "FURN", "purchase_date": _today(),
                                                "purchase_cost": 1_000_000}, user_id="u")
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(fixed_asset_service.create_asset(
            {"name": f"Meja {i}", "category": "FURN", "purchase_date": _today(), "purchase_cost": 2_000_000},
            user_id="u") for i in range(4)))
        assert not errs and len(ok) == 4
        codes = [a["asset_code"] async for a in db.fixed_assets.find({"category": "FURN"})]
        assert len(codes) == len(set(codes)) == 5 and sorted(codes)[0] == "FURN-0001"
        with pytest.raises(ConflictError):
            await fixed_asset_service.create_asset({"name": "Kembar", "asset_code": codes[0], "purchase_date": _today(),
                                                    "purchase_cost": 1_000}, user_id="u")
    run(go())


async def _asset(coa, name="Meja Jati", cost=12_000_000, cat="FURN"):
    from services import fixed_asset_service
    return await fixed_asset_service.create_asset({"name": name, "category": cat, "purchase_date": f"{_period(3)}-05",
                                                   "purchase_cost": cost, "useful_life_years": 5}, user_id=MGR["id"])


def test_g12_concurrent_depreciation_all_posts_once_per_asset(db, monkeypatch):
    """POST /api/assets/depreciation/post diklik dua kali bersamaan → satu entri & satu jurnal per aset."""
    from services import fixed_asset_service

    async def go():
        coa = await _base(db)
        a1, a2 = await _asset(coa), await _asset(coa, name="Oven", cat="MACH")
        yield_db_ops(monkeypatch)
        ok, errs = await race(fixed_asset_service.post_all_depreciation(_period(0), user_id=MGR["id"]),
                              fixed_asset_service.post_all_depreciation(_period(0), user_id=MGR["id"]))
        # proses yang kalah klaim melapor 409 DEPRECIATION_PARTIAL (tanpa sukses palsu); hasil gabungan tetap sekali
        assert all(isinstance(e, ConflictError) for e in errs), errs
        for a in (a1, a2):
            assert await db.depreciation_entries.count_documents({"asset_id": a["id"]}) == 1
        assert await db.journal_entries.count_documents({"source_type": "fixed_asset_dep"}) == 2
        again = await fixed_asset_service.post_all_depreciation(_period(0), user_id=MGR["id"])   # ulang = no-op
        assert (again["posted"], again["already_posted"]) == (0, 2)
        assert await db.journal_entries.count_documents({"source_type": "fixed_asset_dep"}) == 2
    run(go())


def test_g12_concurrent_dispose_and_revalue_post_one_journal(db, monkeypatch):
    """POST /api/assets/{id}/dispose & /revalue bersamaan → satu jurnal, satu event, nilai register sekali berubah."""
    from services import fixed_asset_service

    async def go():
        coa = await _base(db)
        a, b = await _asset(coa), await _asset(coa, name="Kompor", cat="MACH")
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(fixed_asset_service.dispose_asset(a["id"], {"disposal_date": _today(),
                                                                            "disposal_proceeds": 5_000_000},
                                                                  user_id=MGR["id"]) for _ in range(2)))
        assert len(ok) == 1 and all(isinstance(e, ConflictError) for e in errs), errs
        assert await db.journal_entries.count_documents({"source_type": "fixed_asset_disposal"}) == 1
        assert await db.asset_events.count_documents({"asset_id": a["id"], "event_type": "disposal"}) == 1
        ok, errs = await race(*(fixed_asset_service.revalue_asset(b["id"], {"revaluation_date": _today(),
                                                                            "new_fair_value": 15_000_000},
                                                                  user_id=MGR["id"]) for _ in range(2)))
        assert len(ok) >= 1 and all(isinstance(e, ConflictError) for e in errs), errs
        jes = await db.journal_entries.count_documents({"source_type": "fixed_asset_revaluation"})
        doc = await db.fixed_assets.find_one({"id": b["id"]})
        assert jes == len(ok) and doc["current_cost"] == 15_000_000 and doc["status"] == "revalued"
    run(go())


def test_g12_concurrent_reverse_journal_creates_one_reversal(db, monkeypatch):
    """POST /api/finance/journals/{je_id}/reverse ×3 bersamaan (finance_service.reverse_journal) → satu pembalik."""
    from services import finance_service

    async def go():
        coa = await _base(db)
        je = await finance_service.post_manual_journal(_je_body(coa), user=OWNER)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(finance_service.reverse_journal(je["id"], user=MGR, reason="salah input")
                                for _ in range(3)))
        assert len(ok) == 1 and all(isinstance(e, ConflictError) for e in errs), errs
        assert await db.journal_entries.count_documents({"source_type": "reversal", "source_id": je["id"]}) == 1
    run(go())


# ───────────────────────────── G8 / G9: router lewat service, body bermodel ─────────────────────────────

def test_g9_models_accept_ui_shapes_and_reject_unknown_fields(app, db):
    async def go():
        coa = await _base(db)
        out = {}
        # aset (FixedAssetList / FixedAssetDetail)
        out["asset_bad"] = await call(app, "POST", "/api/assets", {"name": "X", "purchase_date": _today(),
                                                                   "purchase_cost": 1_000_000, "harga": 1})
        out["asset"] = await call(app, "POST", "/api/assets", {
            "name": "Mixer", "category": "MACH", "purchase_date": _today(), "purchase_cost": 7_500_000,
            "salvage_value": 0, "useful_life_years": 5, "dep_method": "straight_line", "location": "Dapur",
            "notes": "", "acquisition_credit_id": coa["1110"]})
        aid = out["asset"].json()["data"]["id"]
        out["dep_no_period"] = await call(app, "POST", "/api/assets/depreciation/post", {})
        out["dep_bad_period"] = await call(app, "POST", f"/api/assets/{aid}/depreciation/post", {"period": "2026-13"})
        out["upd"] = await call(app, "PUT", f"/api/assets/{aid}", {"name": "Mixer Besar", "location": "Gudang"})
        out["upd_bad"] = await call(app, "PUT", f"/api/assets/{aid}", {"purchase_cost": 1})
        # jurnal: pembalikan & periode
        je = (await call(app, "POST", "/api/finance/journals/manual", _je_body(coa))).json()["data"]
        out["rev_bad"] = await call(app, "POST", f"/api/finance/journals/{je['id']}/reverse", {"reason": 5})
        out["rev"] = await call(app, "POST", f"/api/finance/journals/{je['id']}/reverse", {"reason": "salah akun"})
        out["lock"] = await call(app, "POST", f"/api/finance/periods/{_period(6)}/lock")
        out["unlock_bad"] = await call(app, "POST", f"/api/finance/periods/{_period(6)}/unlock", {"alasan": "x"})
        # pemetaan akun (GLMapping.jsx)
        out["map_empty"] = await call(app, "PUT", "/api/finance/gl-mapping", {"mapping": {}})
        out["map"] = await call(app, "PUT", "/api/finance/gl-mapping", {"mapping": {"bank_default": coa["1110"]}})
        out["autofill"] = await call(app, "POST", "/api/finance/gl-mapping/autofill")
        out["autofill_preview"] = await call(app, "POST", "/api/finance/gl-mapping/autofill", {"apply": False})
        # jurnal berulang (RecurringJournals.jsx: PATCH mengirim null untuk mengosongkan)
        tmpl = {"name": "Sewa", "frequency": "monthly", "day": 5, "start_date": _today(), "end_date": _in_days(180),
                "max_runs": 12, "auto_reverse": False,
                "lines": [{"coa_id": coa["5101"], "dr": 1_000_000, "cr": 0, "memo": ""},
                          {"coa_id": coa["1110"], "dr": 0, "cr": 1_000_000, "memo": ""}]}
        out["rj"] = await call(app, "POST", "/api/finance/recurring-journals", tmpl)
        tid = out["rj"].json()["data"]["id"]
        out["rj_patch"] = await call(app, "PATCH", f"/api/finance/recurring-journals/{tid}",
                                     {"end_date": None, "max_runs": None, "outlet_id": None})
        out["rj_bad"] = await call(app, "PATCH", f"/api/finance/recurring-journals/{tid}", {"jadwal": "x"})
        out["rj_doc"] = await db.recurring_journals.find_one({"id": tid})
        # G8: baca lewat service (respons sama)
        out["coa"] = await call(app, "GET", "/api/finance/chart-of-accounts?type=asset")
        out["ap"] = await call(app, "GET", "/api/finance/ap-ledger?page=1&per_page=5")
        out["tax"] = await call(app, "GET", f"/api/finance/periods/{_period(1)}/tax-settlement")
        return out

    o = run(go())
    for k in ("asset_bad", "dep_no_period", "dep_bad_period", "upd_bad", "rev_bad", "unlock_bad", "map_empty",
              "rj_bad"):
        assert o[k].status_code == 422, (k, o[k].text[:300])
    for k in ("asset", "upd", "rev", "lock", "map", "autofill", "autofill_preview", "rj", "rj_patch", "coa", "ap",
              "tax"):
        assert o[k].status_code == 200, (k, o[k].text[:300])
    assert o["asset"].json()["data"]["acquisition_je_id"]
    assert o["upd"].json()["data"]["name"] == "Mixer Besar"
    assert o["rev"].json()["data"]["source_type"] == "reversal"
    assert o["rj_doc"].get("end_date") is None and o["rj_doc"].get("max_runs") is None
    rows = o["coa"].json()["data"]
    assert rows and all(r["type"] == "asset" for r in rows) and [r["code"] for r in rows] == sorted(r["code"] for r in rows)
    assert o["ap"].json()["meta"] == {"page": 1, "per_page": 5, "total": 0}
    assert o["tax"].json()["data"] is None


def test_g8_my_routers_have_no_direct_db_access():
    """G8: finance/fixed_asset/recurring_journals/gl_mapping tidak lagi memanggil `db.<koleksi>.<op>(` langsung."""
    import re
    from pathlib import Path
    base = Path(__file__).resolve().parents[1] / "routers"
    rx = re.compile(r"\bdb\.\w+\.(find|find_one|insert_one|update_one|update_many|delete_one|count_documents|aggregate)\(")
    for name in ("finance.py", "fixed_asset.py", "recurring_journals.py", "gl_mapping.py"):
        assert not rx.search((base / name).read_text(encoding="utf-8")), name


def test_l42_new_request_collection_is_registered_and_on_legal_hold():
    from core.collections import LEGAL_HOLD, get as coll_get
    assert coll_get("manual_journal_requests").domain == "finance"
    assert "manual_journal_requests" in LEGAL_HOLD
