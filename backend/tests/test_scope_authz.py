"""Lingkup toko/brand pada baca per-id dan tulis (audit 12 Des, P0-10: S-04, S-07, S-08, S-09, S-23; R3-01, R6-01).

Tanpa jaringan: mongomock + app FastAPI in-process (httpx.ASGITransport). Master data & dokumen dibuat lewat
produsen asli (seed produksi, /api/master, fungsi service create_*); pengguna memakai peran bawaan seed produksi
(+ GRANTS rbac_sync) dengan daftar toko dibatasi, persis seperti akun back-office per toko di produksi.

Toko A = lingkup pengguna uji; Toko B/C = toko lain. Dokumen tanpa toko = tingkat Group (hanya pengguna Group,
yaitu izin '*', toko '*', atau daftar toko yang mencakup SEMUA toko aktif)."""
import asyncio
import io
import secrets

import httpx
import mongomock_motor
import pytest

from core import db as core_db
from tests.kasbon import no_advance_cap


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["scope_authz"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.setattr(core_db, "STRICT_COLLECTIONS", True)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.internal", timeout=60)


def _h(uid: str) -> dict:
    from core.security import create_access_token
    return {"Authorization": f"Bearer {create_access_token(uid, {'email': f'{uid}@uji.test'})}"}


async def _setup(db, app) -> dict:
    """Seed produksi + toko A/B/C (lewat /api/master) + karyawan A/B + pengguna berperan bawaan per toko."""
    from seed import seed_production as sp
    from services import rbac_sync
    await sp.init_production(email="owner@uji.test", password=secrets.token_urlsafe(18))
    await rbac_sync.ensure_rbac_grants()
    owner = await db.users.find_one({"email": "owner@uji.test"})
    roles = {r["code"]: r["id"] async for r in db.roles.find({}, {"_id": 0, "code": 1, "id": 1})}
    # peran khusus untuk modul Kas (izin baca/ubah rekening) — peran bawaan tidak memberinya ke staf keuangan
    await db.roles.insert_one({"id": "r-kas", "code": "KAS_TOKO", "name": "Kas Toko", "permissions":
                               ["finance.cash.read", "finance.cash.update"], "deleted_at": None})
    roles["KAS_TOKO"] = "r-kas"
    ids: dict = {"owner": owner["id"]}
    async with _client(app) as c:
        oh = _h(owner["id"])
        r = await c.post("/api/master/brands", json={"code": "BRD", "name": "Brand Uji"}, headers=oh)
        assert r.status_code == 200, r.text
        ids["brand"] = r.json()["data"]["id"]
        for k in ("A", "B", "C"):
            r = await c.post("/api/master/outlets", json={"code": f"TK{k}", "name": f"Toko {k}",
                                                          "brand_id": ids["brand"]}, headers=oh)
            assert r.status_code == 200, r.text
            ids[k] = r.json()["data"]["id"]
        for k in ("A", "B"):
            r = await c.post("/api/master/employees", json={"code": f"EMP{k}", "full_name": f"Karyawan {k}",
                                                            "email": f"emp{k.lower()}@uji.test",
                                                            "outlet_id": ids[k]}, headers=oh)
            assert r.status_code == 200, r.text
            ids[f"emp{k}"] = r.json()["data"]["id"]
    # P2-3: dokumen hanya boleh merujuk master yang ada & aktif — item "it-1" yang dipakai PR/penyesuaian di bawah
    await db.items.insert_one({"id": "it-1", "code": "GULA", "name": "Gula", "unit_default": "kg", "active": True,
                               "deleted_at": None})

    async def user(uid, role_codes, outlets, email=None):
        await db.users.insert_one({"id": uid, "email": email or f"{uid}@uji.test", "full_name": uid,
                                   "status": "active", "is_active": True, "deleted_at": None,
                                   "role_ids": [roles[c] for c in role_codes], "outlet_ids": outlets})
    A, B, C = ids["A"], ids["B"], ids["C"]
    await user("mgr_a", ["OUTLET_MANAGER"], [A])
    await user("inv_a", ["INVENTORY_STAFF"], [A])
    await user("invmgr_a", ["INVENTORY_MANAGER"], [A])
    await user("proc_a", ["PROCUREMENT_STAFF"], [A])
    await user("hr_a", ["HR_OFFICER"], [A])
    await user("kas_a", ["KAS_TOKO"], [A])
    await user("kas_all", ["KAS_TOKO"], [A, B, C])          # daftar eksplisit semua toko = tingkat Group
    await user("noperm", [], [A])
    await user("emp_a", [], [], email="empa@uji.test")       # tertaut ke Karyawan A lewat email
    await user("emp_b", [], [], email="empb@uji.test")
    return ids


async def _as(db, uid: str) -> dict:
    """Pengguna seperti hasil `current_user` (izin + penanda lingkup) — untuk memanggil service langsung."""
    from core.security import attach_outlet_scope, get_user_permissions
    u = await db.users.find_one({"id": uid}, {"_id": 0})
    u["permissions"] = sorted(await get_user_permissions(u))
    return await attach_outlet_scope(u)


# ── item 5: enforce_outlet_scope fail-closed ──────────────────────────────────────────────────────────────────────
def test_enforce_outlet_scope_fail_closed(db):
    """P0-10 / R6-02: `enforce_outlet_scope` dulu lolos bila outlet kosong (fail-open). Sekarang dokumen tanpa toko
    = tingkat Group: pengguna terbatas ditolak; pengguna Group ('*' atau mencakup semua toko aktif) tetap boleh."""
    from core.exceptions import ForbiddenError, NotFoundError
    from core.security import attach_outlet_scope, doc_in_scope, enforce_outlet_scope, ensure_doc_scope

    async def go():
        await db.outlets.insert_many([{"id": "o1", "name": "Satu", "deleted_at": None},
                                      {"id": "o2", "name": "Dua", "deleted_at": None},
                                      {"id": "o9", "name": "Tutup", "deleted_at": "2026-01-01"}])
        scoped = await attach_outlet_scope({"id": "u", "permissions": ["finance.cash.read"], "outlet_ids": ["o1"]})
        for bad in (None, "", "o2"):
            with pytest.raises(ForbiddenError):
                enforce_outlet_scope(scoped, bad)
        enforce_outlet_scope(scoped, "o1")
        assert doc_in_scope(scoped, {"outlet_id": "o1"}) and not doc_in_scope(scoped, {"outlet_id": None})
        with pytest.raises(NotFoundError):
            ensure_doc_scope(scoped, {"outlet_id": "o2"})
        with pytest.raises(NotFoundError):
            ensure_doc_scope(scoped, None)
        # transfer: dalam lingkup bila salah satu sisi milik pengguna
        assert doc_in_scope(scoped, {"from_outlet_id": "o2", "to_outlet_id": "o1"}, ("from_outlet_id", "to_outlet_id"))

        full = await attach_outlet_scope({"id": "f", "permissions": ["finance.cash.read"], "outlet_ids": ["o1", "o2"]})
        star_perm = await attach_outlet_scope({"id": "s", "permissions": ["*"], "outlet_ids": []})
        star_outlet = await attach_outlet_scope({"id": "t", "permissions": ["x"], "outlet_ids": ["*"]})
        for g in (full, star_perm, star_outlet):
            enforce_outlet_scope(g, None)                 # dokumen tingkat Group
            enforce_outlet_scope(g, "o2")
            assert doc_in_scope(g, {"outlet_id": None})
        # tanpa penanda (pemuat pengguna di luar HTTP) → diperlakukan terbatas (aman)
        with pytest.raises(ForbiddenError):
            enforce_outlet_scope({"id": "f", "permissions": ["x"], "outlet_ids": ["o1", "o2"]}, None)
    run(go())


# ── S-04 / R3-01: dataset AI ─────────────────────────────────────────────────────────────────────────────────────
def test_ai_dataset_scope_is_applied_last_and_cannot_be_overridden(db, app):
    """S-04 / R3-01 (V2): filter `outlet_id` (eq/in/ne/nin) atau `outlet_ids` di spesifikasi pin/otomasi/agen dulu
    MENIMPA lingkup {"$in": tokoSaya} → staf gudang toko A (INVENTORY_STAFF bawaan) membaca transfer toko lain.
    Lingkup kini dirangkai $and paling akhir; manajer toko juga hanya melihat lembur tokonya."""
    from services import inventory_service, self_service
    from services.ai.agent import datasets

    async def go():
        ids = await _setup(db, app)
        A, B, C = ids["A"], ids["B"], ids["C"]
        owner = await _as(db, ids["owner"])
        line = [{"item_id": "it-1", "item_name": "Gula", "qty": 2, "unit": "kg"}]
        await inventory_service.create_transfer({"from_outlet_id": A, "to_outlet_id": C, "lines": line}, user=owner)
        await inventory_service.create_transfer({"from_outlet_id": B, "to_outlet_id": C, "lines": [dict(x) for x in line]},
                                                user=owner)
        inv = await _as(db, "inv_a")
        specs = [
            {"filters": [{"field": "outlet_id", "op": "eq", "value": B}]},
            {"filters": [{"field": "outlet_id", "op": "in", "value": [A, B]}]},
            {"filters": [{"field": "outlet_id", "op": "ne", "value": A}]},
            {"filters": [{"field": "outlet_id", "op": "nin", "value": [A]}]},
            {"outlet_ids": [B]},
            {},
        ]
        seen = []
        for extra in specs:
            out = await datasets.run(inv, {"dataset": "transfers", "fields": ["doc_no", "outlet_id"], **extra})
            seen.append(sorted({r["outlet_id"] for r in out["rows"]}))
        assert all(s in ([], [A]) for s in seen), seen
        assert seen[-1] == [A]                         # tanpa filter: hanya transfer dari tokonya

        await self_service.request_overtime(await _as(db, "emp_a"), date="2026-12-05", start_time="18:00",
                                            end_time="21:00", reason="Stock opname")
        await self_service.request_overtime(await _as(db, "emp_b"), date="2026-12-05", start_time="18:00",
                                            end_time="20:00", reason="Event")
        mgr = await _as(db, "mgr_a")
        for extra in ({"filters": [{"field": "outlet_id", "op": "ne", "value": A}]}, {"outlet_ids": [B]}, {}):
            out = await datasets.run(mgr, {"dataset": "overtime", "fields": ["doc_no", "outlet_id"], **extra})
            assert {r["outlet_id"] for r in out["rows"]} <= {A}, (extra, out["rows"])
    run(go())


# ── S-08: lembur ─────────────────────────────────────────────────────────────────────────────────────────────────
def test_overtime_store_manager_only_decides_own_outlet(db, app):
    """S-08: OUTLET_MANAGER toko A dulu bisa melihat & menyetujui lembur karyawan toko B (daftar, ringkasan,
    approve, quick-action, antrean). Keputusan pemilik: lembur diputus manajer yang berwenang atas toko karyawan."""
    from services import self_service

    async def go():
        ids = await _setup(db, app)
        A = ids["A"]
        ot_a = await self_service.request_overtime(await _as(db, "emp_a"), date="2026-12-05", start_time="18:00",
                                                   end_time="21:00", reason="Stock opname")
        ot_b = await self_service.request_overtime(await _as(db, "emp_b"), date="2026-12-05", start_time="18:00",
                                                   end_time="20:00", reason="Event")
        h = _h("mgr_a")
        async with _client(app) as c:
            r = await c.get("/api/hr/overtime", headers=h)
            assert r.status_code == 200, r.text
            assert {x["id"] for x in r.json()["data"]} == {ot_a["id"]}
            r = await c.get("/api/approvals/queue", headers=h)
            assert r.status_code == 200, r.text
            assert ot_b["id"] not in r.text
            r = await c.post(f"/api/hr/overtime/{ot_b['id']}/approve", json={}, headers=h)
            assert r.status_code == 404, r.text
            r = await c.post("/api/approvals/quick-action", json={"entity_type": "overtime", "entity_id": ot_b["id"],
                                                                  "action": "approve"}, headers=h)
            assert r.status_code == 404, r.text
            assert (await db.overtime_requests.find_one({"id": ot_b["id"]}))["status"] == "submitted"
            r = await c.post(f"/api/hr/overtime/{ot_a['id']}/approve", json={}, headers=h)
            assert r.status_code == 200 and r.json()["data"]["status"] == "approved", r.text
        # ringkasan penggajian hanya toko A
        await self_service.decide_overtime(ot_b["id"], user=await _as(db, ids["owner"]), approve=True)
        async with _client(app) as c:
            r = await c.get("/api/hr/overtime/summary", params={"period": "2026-12"}, headers=h)
            assert r.status_code == 200, r.text
            assert [x["employee_id"] for x in r.json()["data"]] == [ids["empA"]]
        assert A
    run(go())


# ── S-09 / R6-01: baca/tulis per-id ──────────────────────────────────────────────────────────────────────────────
def test_by_id_routes_hide_other_outlets(db, app):
    """S-09 / R6-01: route per-id dulu mengembalikan/mengubah dokumen toko lain (rekening kas, PR + approval-state
    yang cukup login, kasbon HR). Kini satu jalur `load_scoped`: di luar lingkup = 404, tanpa izin = 403; pengguna yang
    daftar tokonya mencakup semua toko tetap membuka dokumen tingkat Group (rekening HQ tanpa toko)."""
    from services import cash_position_service, hr_service, procurement_service

    async def go():
        ids = await _setup(db, app)
        A, B = ids["A"], ids["B"]
        owner = await _as(db, ids["owner"])
        acc = {k: (await cash_position_service.create_account(
            {"name": f"Kas {k}", "type": "petty_cash", "outlet_id": ids.get(k)}, user=owner))["id"] for k in ("A", "B", "HQ")}
        pr = {k: (await procurement_service.create_pr(
            {"outlet_id": ids[k], "status": "draft", "lines": [{"item_id": "it-1", "name": "Gula", "qty": 3, "unit": "kg"}]},
            user=owner))["id"] for k in ("A", "B")}
        await no_advance_cap()
        adv = {k: (await hr_service.create_advance({"employee_id": ids[f"emp{k}"], "principal": 500000,
                                                     "terms_months": 2}, user=owner))["id"] for k in ("A", "B")}
        async with _client(app) as c:
            kas = _h("kas_a")
            assert (await c.get(f"/api/finance/cash/accounts/{acc['A']}", headers=kas)).status_code == 200
            for k in ("B", "HQ"):
                assert (await c.get(f"/api/finance/cash/accounts/{acc[k]}", headers=kas)).status_code == 404, k
                assert (await c.get(f"/api/finance/cash/accounts/{acc[k]}/history", headers=kas)).status_code == 404
            r = await c.patch(f"/api/finance/cash/accounts/{acc['B']}", json={"name": "Dibajak"}, headers=kas)
            assert r.status_code == 404, r.text
            assert (await c.delete(f"/api/finance/cash/accounts/{acc['B']}", headers=kas)).status_code == 404
            got = await db.cash_accounts.find_one({"id": acc["B"]})
            assert got["name"] == "Kas B" and got["deleted_at"] is None
            r = await c.get("/api/finance/cash/accounts", headers=kas)
            assert {x["id"] for x in r.json()["data"]} == {acc["A"]}, r.text
            r = await c.get(f"/api/finance/cash/accounts/{acc['HQ']}", headers=_h("kas_all"))
            assert r.status_code == 200, r.text                                   # cakup semua toko = Group

            assert (await c.get(f"/api/procurement/prs/{pr['B']}/approval-state", headers=_h("noperm"))).status_code == 403
            proc = _h("proc_a")
            assert (await c.get(f"/api/procurement/prs/{pr['B']}/approval-state", headers=proc)).status_code == 404
            assert (await c.get(f"/api/procurement/prs/{pr['B']}", headers=proc)).status_code == 404
            assert (await c.get(f"/api/procurement/prs/{pr['A']}/approval-state", headers=proc)).status_code == 200

            hr = _h("hr_a")
            assert (await c.get(f"/api/hr/advances/{adv['B']}", headers=hr)).status_code == 404
            assert (await c.get(f"/api/hr/advances/{adv['B']}/approval-state", headers=hr)).status_code == 404
            assert (await c.get(f"/api/hr/advances/{adv['A']}", headers=hr)).status_code == 200
            r = await c.get("/api/hr/advances", headers=hr)
            assert {x["id"] for x in r.json()["data"]} == {adv["A"]}, r.text
        assert A and B
    run(go())


# ── S-07: tulis persediaan ───────────────────────────────────────────────────────────────────────────────────────
def test_inventory_writes_require_outlet_scope(db, app):
    """S-07: transfer/penyesuaian/opname dulu tanpa cek toko — staf gudang toko A bisa mengirim stok toko B,
    membuat penyesuaian di toko B, dan membaca approval-state penyesuaian siapa pun (cukup login)."""
    from services import inventory_service

    async def go():
        ids = await _setup(db, app)
        A, B, C = ids["A"], ids["B"], ids["C"]
        owner = await _as(db, ids["owner"])
        line = [{"item_id": "it-1", "item_name": "Gula", "qty": 2, "unit": "kg"}]
        trf_b = await inventory_service.create_transfer({"from_outlet_id": B, "to_outlet_id": C, "lines": line},
                                                        user=owner)
        adj_b = await inventory_service.create_adjustment(
            {"outlet_id": B, "reason": "rusak", "lines": [{"item_id": "it-1", "qty_delta": -1, "unit_cost": 1000}]},
            user=owner)
        inv = _h("inv_a")
        async with _client(app) as c:
            r = await c.post("/api/inventory/transfers", json={"from_outlet_id": B, "to_outlet_id": A,
                                                               "lines": [dict(x) for x in line]}, headers=inv)
            assert r.status_code == 403, r.text
            r = await c.post("/api/inventory/transfers", json={"from_outlet_id": A, "to_outlet_id": B,
                                                               "lines": [dict(x) for x in line]}, headers=inv)
            assert r.status_code == 200, r.text
            assert (await c.post(f"/api/inventory/transfers/{trf_b['id']}/send", headers=inv)).status_code == 404
            assert (await db.transfers.find_one({"id": trf_b["id"]}))["status"] == "draft"
            assert (await c.get(f"/api/inventory/transfers/{trf_b['id']}", headers=inv)).status_code == 404

            body = {"reason": "rusak", "lines": [{"item_id": "it-1", "qty_delta": -1, "unit_cost": 1000}]}
            assert (await c.post("/api/inventory/adjustments", json={**body, "outlet_id": B}, headers=inv)).status_code == 403
            r = await c.post("/api/inventory/adjustments", json=body, headers=inv)       # tanpa toko → 4xx, bukan 500
            assert 400 <= r.status_code < 500, r.text
            assert (await c.get(f"/api/inventory/adjustments/{adj_b['id']}/approval-state",
                                headers=_h("noperm"))).status_code == 403
            assert (await c.get(f"/api/inventory/adjustments/{adj_b['id']}/approval-state", headers=inv)).status_code == 404
            r = await c.post(f"/api/inventory/adjustments/{adj_b['id']}/approve", json={}, headers=_h("invmgr_a"))
            assert r.status_code == 404, r.text
            assert (await db.adjustments.find_one({"id": adj_b["id"]}))["status"] == "submitted"
            r = await c.post("/api/inventory/opname/start", json={"outlet_id": B}, headers=inv)
            assert r.status_code == 403, r.text
    run(go())


# ── S-23: ekspor PR & rekonsiliasi AI ────────────────────────────────────────────────────────────────────────────
def test_pr_export_and_ai_reconcile_are_scoped(db, app):
    """S-23 (E-42, A2-06, R3-06): ekspor PR (.xlsx) dan rekonsiliasi AI kas kecil/transfer dulu memuat semua toko."""
    from openpyxl import load_workbook

    from services import inventory_service, outlet_service, procurement_service
    from services.ai_finance import reconcile

    async def go():
        ids = await _setup(db, app)
        A, B, C = ids["A"], ids["B"], ids["C"]
        owner = await _as(db, ids["owner"])
        prs = {k: (await procurement_service.create_pr(
            {"outlet_id": ids[k], "status": "draft", "lines": [{"item_id": "it-1", "name": "Gula", "qty": 1, "unit": "kg"}]},
            user=owner))["doc_no"] for k in ("A", "B")}
        async with _client(app) as c:
            r = await c.get("/api/procurement/prs/export/xlsx", headers=_h("mgr_a"))
            assert r.status_code == 200, r.text
            cells = {str(v) for row in load_workbook(io.BytesIO(r.content)).active.iter_rows(values_only=True)
                     for v in row if v is not None}
            assert prs["A"] in cells and prs["B"] not in cells
            r = await c.get("/api/procurement/prs/export/xlsx", params={"outlet_id": B}, headers=_h("mgr_a"))
            assert r.status_code == 403, r.text

        for k in ("A", "B"):
            await outlet_service.add_petty_cash({"outlet_id": ids[k], "type": "replenish", "amount": 100000,
                                                 "txn_date": "2026-12-01", "description": "isi"}, user=owner)
        line = [{"item_id": "it-1", "item_name": "Gula", "qty": 2, "unit": "kg"}]
        for oid in (A, B):                                   # stok awal (penyesuaian langsung diposting)
            await inventory_service.create_adjustment(
                {"outlet_id": oid, "reason": "stok awal", "lines": [{"item_id": "it-1", "qty_delta": 10, "unit_cost": 1000}]},
                user=owner, auto_approve=True)
        for src, dst in ((A, C), (B, C)):
            t = await inventory_service.create_transfer({"from_outlet_id": src, "to_outlet_id": dst,
                                                         "lines": [dict(x) for x in line]}, user=owner)
            await inventory_service.send_transfer(t["id"], user=owner)
        mgr = await _as(db, "mgr_a")
        pc = await reconcile.petty_cash(mgr)
        assert {r["outlet_id"] for r in pc["rows"]} == {A}
        assert (await reconcile.petty_cash(mgr, outlet_id=B))["rows"] == []
        tr = await reconcile.transfers(mgr)
        assert tr["rows"] and {r["dari"] for r in tr["rows"]} == {"Toko A"}
        assert len((await reconcile.petty_cash(owner))["rows"]) == 2           # Group tetap melihat semua
    run(go())


# ── S-09: aset tetap (cek lingkup di router; logika aset = area W1) ──────────────────────────────────────────────
def test_fixed_asset_by_id_hides_other_outlets(db, app):
    """S-09: GET/PUT/DELETE/schedule/revalue aset dulu membuka & mengubah aset toko lain bagi staf keuangan toko A."""
    from services import fixed_asset_service

    async def go():
        ids = await _setup(db, app)
        await db.roles.insert_one({"id": "r-aset", "code": "ASET_TOKO", "name": "Aset Toko", "deleted_at": None,
                                   "permissions": ["finance.asset.read", "finance.asset.update", "finance.asset.delete",
                                                   "finance.asset.revalue"]})
        await db.users.update_one({"id": "kas_a"}, {"$push": {"role_ids": "r-aset"}})
        a = {k: (await fixed_asset_service.create_asset(
            {"name": f"Oven {k}", "purchase_date": "2026-01-10", "purchase_cost": 12_000_000, "category": "MACH",
             "outlet_id": ids[k]}, user_id=ids["owner"]))["id"] for k in ("A", "B")}
        h = _h("kas_a")
        async with _client(app) as c:
            assert (await c.get(f"/api/assets/{a['A']}", headers=h)).status_code == 200
            assert (await c.get(f"/api/assets/{a['B']}", headers=h)).status_code == 404
            assert (await c.get(f"/api/assets/{a['B']}/schedule", headers=h)).status_code == 404
            assert (await c.put(f"/api/assets/{a['B']}", json={"name": "Dibajak"}, headers=h)).status_code == 404
            assert (await c.put(f"/api/assets/{a['A']}", json={"outlet_id": ids["B"]}, headers=h)).status_code == 403
            r = await c.post(f"/api/assets/{a['B']}/revalue", json={"revaluation_date": "2026-12-01",
                                                                    "new_fair_value": 1}, headers=h)
            assert r.status_code == 404, r.text
            assert (await c.delete(f"/api/assets/{a['B']}", headers=h)).status_code == 404
        b = await db.fixed_assets.find_one({"id": a["B"]})
        assert b["name"] == "Oven B" and b["deleted_at"] is None
    run(go())
