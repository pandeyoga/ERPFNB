"""P1-16 — lingkup toko fail-closed di lapisan data untuk daftar/ekspor/agregat + gerbang G3 & S-33 (audit 12 Des:
S-09 sisa, S-23, S-33, S-34).

Tanpa jaringan: mongomock + app FastAPI in-process. Data dibuat lewat produsen asli (seed produksi, /api/master, fungsi
service create_*/post_*); pengguna memakai peran bawaan seed produksi (+ GRANTS rbac_sync) dengan daftar toko dibatasi
(helper bersama `tests/test_scope_authz.py`). Toko A = lingkup pengguna uji; Toko B/C = toko lain; dokumen tanpa toko =
tingkat Group. Pengguna Group (izin '*', atau daftar toko yang mencakup semua toko aktif) tetap melihat semuanya."""
import io
from types import SimpleNamespace

import pytest

from tests.test_scope_authz import _as, _client, _h, _setup, app, db, run  # noqa: F401  (fixture db/app)


async def _users(db, ids: dict) -> None:
    """Pengguna tambahan berperan bawaan: keuangan & HR toko A, keuangan semua toko (= Group)."""
    roles = {r["code"]: r["id"] async for r in db.roles.find({}, {"_id": 0, "code": 1, "id": 1})}
    A, B, C = ids["A"], ids["B"], ids["C"]
    for uid, codes, outlets in (("fin_a", ["FINANCE_MANAGER"], [A]), ("fin_all", ["FINANCE_MANAGER"], [A, B, C]),
                                ("hrm_a", ["HR_MANAGER"], [A])):
        await db.users.insert_one({"id": uid, "email": f"{uid}@uji.test", "full_name": uid, "status": "active",
                                   "is_active": True, "deleted_at": None, "role_ids": [roles[c] for c in codes],
                                   "outlet_ids": outlets})


# ── helper lingkup ─────────────────────────────────────────────────────────────────────────────────────────────
def test_scoped_query_appends_scope_last(db):
    """P1-16: `scoped_query` merangkai lingkup TERAKHIR lewat $and — filter pemanggil (termasuk `outlet_id` toko lain
    atau `$or`) tidak bisa menimpanya; Group = query apa adanya; `outlet_id` di luar lingkup = kosong (bukan semua)."""
    from core.security import attach_outlet_scope, filter_in_scope, scope_clause, scoped_query

    async def go():
        await db.outlets.insert_many([{"id": "o1", "name": "Satu", "deleted_at": None},
                                      {"id": "o2", "name": "Dua", "deleted_at": None}])
        a = await attach_outlet_scope({"id": "a", "permissions": ["x"], "outlet_ids": ["o1"]})
        g = await attach_outlet_scope({"id": "g", "permissions": ["x"], "outlet_ids": ["o1", "o2"]})
        base = {"deleted_at": None, "outlet_id": "o2"}
        assert scoped_query(a, base) == {"$and": [base, {"outlet_id": {"$in": ["o1"]}}]}
        assert scoped_query(g, base) == base
        assert scoped_query(a, None) == {"outlet_id": {"$in": ["o1"]}}
        assert scope_clause(a, outlet_id="o2") == {"outlet_id": {"$in": []}}
        assert scope_clause(a, ("from_outlet_id", "to_outlet_id")) == {
            "$or": [{"from_outlet_id": {"$in": ["o1"]}}, {"to_outlet_id": {"$in": ["o1"]}}]}
        assert scope_clause(g) is None and scope_clause(g, outlet_id="o2") == {"outlet_id": {"$in": ["o2"]}}
        rows = [{"outlet_id": "o1"}, {"outlet_id": "o2"}, {"outlet_id": None}]
        assert filter_in_scope(a, rows) == [{"outlet_id": "o1"}] and filter_in_scope(g, rows) == rows
        await db.goods_receipts.insert_many([{"id": "g1", "outlet_id": "o1"}, {"id": "g2", "outlet_id": "o2"},
                                             {"id": "g3", "outlet_id": None}])
        got = [d["id"] async for d in db.goods_receipts.find(scoped_query(a, {"outlet_id": {"$in": ["o2"]}}))]
        assert got == []
    run(go())


# ── G3: approve/reject hanya untuk penyetuju ─────────────────────────────────────────────────────────────────────
def test_approve_routes_require_an_approver(db, app):
    """G3 / S-33: route approve/reject PR/PO/penyesuaian stok/payment dulu cukup `current_user`; dokumen tanpa workflow
    dievaluasi engine dengan step `any_of_perms: []` → pengguna login TANPA izin apa pun (toko A) bisa menyetujui PR
    toko A. Kini gerbang route `require_approver` (step workflow aktif ATAU izin penyetuju bawaan jenis dokumen,
    termasuk delegasi): 403 sebelum dokumen dimuat."""
    from services import approval_service, procurement_service

    async def go():
        ids = await _setup(db, app)
        owner = await _as(db, ids["owner"])
        await db.business_rules.delete_many({"rule_type": "approval_workflow"})   # skenario: belum ada workflow
        pr = await procurement_service.create_pr(
            {"outlet_id": ids["A"], "lines": [{"item_id": "it-1", "name": "Gula", "qty": 2, "unit": "kg"}]}, user=owner)
        assert (await approval_service.evaluate("purchase_request", pr))["has_workflow"] is False
        before = (await db.purchase_requests.find_one({"id": pr["id"]}))["status"]
        h = _h("noperm")
        async with _client(app) as c:
            for url in (f"/api/procurement/prs/{pr['id']}/approve", f"/api/procurement/prs/{pr['id']}/reject",
                        "/api/procurement/pos/x/approve", "/api/procurement/pos/x/reject",
                        "/api/inventory/adjustments/x/approve", "/api/inventory/adjustments/x/reject",
                        "/api/finance/payments/x/approve", "/api/finance/payments/x/reject"):
                r = await c.post(url, json={"reason": "uji"}, headers=h)
                assert r.status_code == 403, (url, r.text)
        assert (await db.purchase_requests.find_one({"id": pr["id"]}))["status"] == before
        assert await approval_service.may_approve_type(await _as(db, "mgr_a"), "purchase_request") is \
            ("procurement.pr.approve" in (await _as(db, "mgr_a"))["permissions"])
        assert await approval_service.may_approve_type(owner, "purchase_request")
    run(go())


# ── S-33: route bantu yang dulu cukup login ──────────────────────────────────────────────────────────────────────
def test_login_only_helpers_now_need_a_permission(db, app):
    """S-33: NPWP perusahaan, katalog izin, aturan bisnis, status kunci periode, tipe anomali/forecast/transisi PO,
    sumber forecast guard, tipe laporan terjadwal dulu terbuka untuk SEMUA pengguna login. Pemilik tetap boleh."""
    async def go():
        ids = await _setup(db, app)
        urls = ["/api/efaktur/company-tax-info", "/api/admin/permissions", "/api/admin/business-rules",
                "/api/admin/business-rules/timeline", "/api/finance/periods/2026-12/lock-status",
                "/api/anomalies/types", "/api/forecasting/methods", "/api/procurement/workboard/transitions",
                "/api/report-schedules/types", "/api/forecasting/guard/source/purchase_request/x"]
        async with _client(app) as c:
            for url in urls:
                r = await c.get(url, headers=_h("noperm"))
                assert r.status_code == 403, (url, r.text)
            for url in urls:
                r = await c.get(url, headers=_h(ids["owner"]))
                assert r.status_code < 400, (url, r.text)
            # pemegang izin halaman pemanggil tetap lolos (perms_under setara hasPerm frontend)
            assert (await c.get("/api/finance/periods/2026-12/lock-status", headers=_h("proc_a"))).status_code == 200
    run(go())


def test_import_recipe_delete_requires_owner(db, app):
    """S-33: resep impor dipakai bersama; dulu siapa pun pemegang `import.smart.use` bisa menghapus resep orang lain."""
    from services.smart_import import service as si

    async def go():
        ids = await _setup(db, app)
        await _users(db, ids)
        prof = {"mapping": [{"field": "date"}], "table": SimpleNamespace(headers=["Tanggal"])}
        await si._save_recipe({"signature": "sig-1", "target": "sales", "options": {}, "source": "POS X",
                               "filename": "a.csv"}, prof, await _as(db, "mgr_a"), "Resep POS X")
        rid = (await db.import_recipes.find_one({"signature": "sig-1"}))["id"]
        async with _client(app) as c:
            r = await c.delete(f"/api/imports/recipes/{rid}", headers=_h("fin_a"))
            assert r.status_code == 403, r.text
            assert (await db.import_recipes.find_one({"id": rid}))["deleted_at"] is None
            assert (await c.delete(f"/api/imports/recipes/{rid}", headers=_h("mgr_a"))).status_code == 200
            assert (await c.delete(f"/api/imports/recipes/{rid}", headers=_h("mgr_a"))).status_code == 404
    run(go())


# ── karyawan: master, pencarian, dasbor HR ───────────────────────────────────────────────────────────────────────
def test_employee_master_search_and_hr_home_are_scoped(db, app):
    """P1-16 / S-09: HR toko A dulu melihat karyawan toko B (identitas + ringkasan gaji) lewat /api/master/employees,
    detailnya, pencarian global, dan KPI dasbor HR semua toko; HR_MANAGER toko A bisa mengubah karyawan toko B."""
    async def go():
        ids = await _setup(db, app)
        await _users(db, ids)
        async with _client(app) as c:
            for uid in ("hr_a", "hrm_a"):
                r = await c.get("/api/master/employees", headers=_h(uid))
                assert r.status_code == 200, r.text
                assert {x["id"] for x in r.json()["data"]} == {ids["empA"]}, uid
                assert r.json()["meta"]["total"] == 1
                assert (await c.get(f"/api/master/employees/{ids['empB']}", headers=_h(uid))).status_code == 404
                assert (await c.get(f"/api/master/employees/{ids['empA']}", headers=_h(uid))).status_code == 200
            r = await c.patch(f"/api/master/employees/{ids['empB']}", json={"position": "Dibajak"}, headers=_h("hrm_a"))
            assert r.status_code == 404, r.text
            r = await c.post("/api/master/employees", json={"code": "EMPX", "full_name": "Karyawan X",
                                                            "outlet_id": ids["B"]}, headers=_h("hrm_a"))
            assert r.status_code == 403, r.text
            assert (await c.delete(f"/api/master/employees/{ids['empB']}", headers=_h("hrm_a"))).status_code == 404
            assert (await db.employees.find_one({"id": ids["empB"]}))["deleted_at"] is None
            r = await c.get("/api/search", params={"q": "Karyawan"}, headers=_h("hr_a"))
            assert {x["id"] for x in r.json()["data"]["employees"]} == {ids["empA"]}, r.text
            r = await c.get("/api/hr/home", headers=_h("hr_a"))
            assert r.status_code == 200 and r.json()["data"]["active_employees"] == 1, r.text
            # Group tetap semua
            r = await c.get("/api/master/employees", headers=_h(ids["owner"]))
            assert {ids["empA"], ids["empB"]} <= {x["id"] for x in r.json()["data"]}
            r = await c.get("/api/search", params={"q": "Karyawan"}, headers=_h(ids["owner"]))
            assert len(r.json()["data"]["employees"]) == 2
    run(go())


# ── kas & bank ───────────────────────────────────────────────────────────────────────────────────────────────────
def test_cash_bank_lists_and_transfers_are_scoped(db, app):
    """P1-16 / S-23: rekening (saldo GL), pemindahan dana, dan reimburse siap bayar dulu tampil untuk semua toko bagi
    keuangan toko A; pemindahan dana antar rekening pusat bisa disetujui/dibatalkan olehnya."""
    from services import cash_bank_service as cb
    from services import self_service

    async def go():
        ids = await _setup(db, app)
        await _users(db, ids)
        owner = await _as(db, ids["owner"])
        coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
        acc = {}
        for k, oid, gl in (("A", ids["A"], "1110"), ("B", ids["B"], "1111"), ("HQ1", None, "1120"), ("HQ2", None, "1201")):
            acc[k] = (await cb.save_account({"code": f"BK-{k}", "name": f"Bank {k}", "type": "bank", "account_number": k,
                                             "gl_account_id": coa[gl], "outlet_id": oid}, user=owner))["id"]
        trf = await cb.create_transfer({"from_account_id": acc["HQ1"], "to_account_id": acc["HQ2"], "amount": 1000},
                                       user=owner)
        for uid in ("emp_a", "emp_b"):
            rb = await self_service.request_reimbursement(await _as(db, uid), date="2026-12-01", category="transport",
                                                          amount=50_000, description="Parkir")
            await self_service.decide_reimbursement(rb["id"], user=owner, approve=True)
        async with _client(app) as c:
            h = _h("fin_a")
            r = await c.get("/api/finance/cash-bank/accounts", headers=h)
            assert {x["id"] for x in r.json()["data"]} == {acc["A"]}, r.text
            r = await c.get("/api/finance/cash-bank/transfers", headers=h)
            assert r.json()["data"] == [], r.text
            for act in ("approve", "reject", "void"):
                r = await c.post(f"/api/finance/cash-bank/transfers/{trf['id']}/{act}", json={"reason": "uji"}, headers=h)
                assert r.status_code == 404, (act, r.text)
            assert (await db.fund_transfers.find_one({"id": trf["id"]}))["status"] == "submitted"
            r = await c.patch(f"/api/finance/cash-bank/accounts/{acc['B']}", json={"name": "Dibajak"}, headers=h)
            assert r.status_code == 404, r.text
            r = await c.post("/api/finance/cash-bank/accounts", json={"code": "BK-X", "name": "X", "type": "bank",
                                                                       "account_number": "9", "gl_account_id": coa["1110"]},
                             headers=h)
            assert r.status_code == 403, r.text
            r = await c.get("/api/finance/cash-bank/reimbursements-payable", headers=h)
            assert {x["outlet_id"] for x in r.json()["data"]} == {ids["A"]}, r.text
            # Group (semua toko) tetap semua
            g = _h("fin_all")
            assert len((await c.get("/api/finance/cash-bank/accounts", headers=g)).json()["data"]) == 4
            assert [x["id"] for x in (await c.get("/api/finance/cash-bank/transfers", headers=g)).json()["data"]] == [trf["id"]]
            assert len((await c.get("/api/finance/cash-bank/reimbursements-payable", headers=g)).json()["data"]) == 2
    run(go())


# ── budget keuangan ──────────────────────────────────────────────────────────────────────────────────────────────
def test_finance_budgets_are_scoped(db, app):
    """P1-16: modul Budget (`/api/budget/budgets*`) dulu tanpa lingkup: keuangan toko A melihat, mengubah, menghapus
    dan mengajukan budget toko B / brand / Group, serta membuat budget untuk toko lain. Kini daftar memuat budget dalam
    akses saja (brand hanya bila memegang semua toko brand itu), per-id di luar akses 404, buat/impor di luar akses
    403; keuangan semua toko (= Group) tetap semuanya."""
    from services import budget_service

    async def go():
        ids = await _setup(db, app)
        await _users(db, ids)
        b = {}
        for k, payload in (("A", {"outlet_id": ids["A"]}), ("B", {"outlet_id": ids["B"]}),
                           ("brand", {"brand_id": ids["brand"]}), ("group", {})):
            b[k] = (await budget_service.create_budget({"period": "2026-12", "name": f"Budget {k}", **payload},
                                                       user_id=ids["owner"]))["id"]
        async with _client(app) as c:
            h = _h("fin_a")
            r = await c.get("/api/budget/budgets", headers=h)
            assert {x["id"] for x in r.json()["data"]["items"]} == {b["A"]}, r.text
            assert (await c.get(f"/api/budget/budgets/{b['A']}", headers=h)).status_code == 200
            for k in ("B", "brand", "group"):
                assert (await c.get(f"/api/budget/budgets/{b[k]}", headers=h)).status_code == 404, k
            r = await c.put(f"/api/budget/budgets/{b['B']}", json={"name": "Dibajak"}, headers=h)
            assert r.status_code == 404, r.text
            assert (await c.post(f"/api/budget/budgets/{b['B']}/submit", headers=h)).status_code == 404
            assert (await c.delete(f"/api/budget/budgets/{b['group']}", headers=h)).status_code == 404
            doc_b = await db.budgets.find_one({"id": b["B"]})
            assert doc_b["name"] == "Budget B" and doc_b.get("approval_status") == "draft"
            assert (await db.budgets.find_one({"id": b["group"]}))["deleted_at"] is None
            for payload in ({"period": "2026-12", "outlet_id": ids["B"]}, {"period": "2026-12"},
                            {"period": "2026-12", "brand_id": ids["brand"]}):
                r = await c.post("/api/budget/budgets", json=payload, headers=h)
                assert r.status_code == 403, (payload, r.text)
            r = await c.post("/api/budget/budgets", json={"period": "2026-12", "outlet_id": ids["A"]}, headers=h)
            assert r.status_code == 200, r.text
            g = _h("fin_all")
            r = await c.get("/api/budget/budgets", headers=g)
            assert {b["A"], b["B"], b["brand"], b["group"]} <= {x["id"] for x in r.json()["data"]["items"]}, r.text
            assert (await c.get(f"/api/budget/budgets/{b['group']}", headers=g)).status_code == 200
    run(go())


# ── modul tingkat Group ──────────────────────────────────────────────────────────────────────────────────────────
def test_group_level_modules_refuse_outlet_scoped_users(db, app):
    """P1-16: rekonsiliasi bank, piutang (AR), e-Faktur, laporan terjadwal, Owner Cockpit/briefing/digest dan
    rekonsiliasi statement supplier/settlement semua toko merangkum SEMUA toko tanpa field toko → akun keuangan toko A
    (yang memegang izinnya) dulu membaca data seluruh Group. Kini 403; keuangan semua toko tetap boleh."""
    from core.exceptions import ForbiddenError
    from services.ai_finance import reconcile

    async def go():
        ids = await _setup(db, app)
        await _users(db, ids)
        await db.roles.insert_one({"id": "r-own", "code": "COCKPIT", "name": "Cockpit", "deleted_at": None,
                                   "permissions": ["owner.cockpit.access", "owner.digest.manage"]})
        await db.users.update_many({"id": {"$in": ["fin_a", "fin_all"]}}, {"$push": {"role_ids": "r-own"}})
        urls = ["/api/finance/bank-recon/sessions", "/api/ar/invoices", "/api/ar/aging", "/api/efaktur/exports",
                "/api/report-schedules", "/api/owner/cockpit", "/api/owner/daily-briefing", "/api/owner/digest/preview"]
        async with _client(app) as c:
            for url in urls:
                r = await c.get(url, headers=_h("fin_a"))
                assert r.status_code == 403, (url, r.text)
            for url in urls[:5]:
                r = await c.get(url, headers=_h("fin_all"))
                assert r.status_code == 200, (url, r.text)
        fin_a = await _as(db, "fin_a")
        with pytest.raises(ForbiddenError):
            await reconcile.vendor_statement(fin_a, vendor_id="v-x", rows=[])
        with pytest.raises(ForbiddenError):
            await reconcile.non_cash(fin_a, rows=[])
        with pytest.raises(ForbiddenError):
            await reconcile.non_cash(fin_a, rows=[], outlet_id=ids["B"])
    run(go())


# ── hutang (AP), 3-way match, anomali ────────────────────────────────────────────────────────────────────────────
async def _gr(ids: dict, owner: dict, k: str, vendor: str, item: str) -> dict:
    from services import procurement_service as ps
    po = await ps.create_po({"vendor_id": vendor, "outlet_id": ids[k], "lines": [
        {"item_id": item, "item_name": "Tepung", "unit": "kg", "qty": 5, "unit_cost": 10_000}]}, user=owner)
    await ps.send_po(po["id"], user=owner)
    return await ps.post_gr({"po_id": po["id"], "vendor_id": vendor, "outlet_id": ids[k], "invoice_no": f"INV-{k}",
                             "lines": [{"po_line_index": 0, "item_id": item, "qty_received": 5}]}, user=owner)


def test_ap_three_way_and_anomaly_summary_are_scoped(db, app):
    """P1-16 / S-23: buku hutang, daftar invoice AP, AP aging (+ .xlsx dua jalur), 3-way match dan ringkasan anomali
    dulu menjumlahkan semua toko bagi keuangan toko A."""
    from openpyxl import load_workbook

    from services import gl_mapping
    from services._anomaly.storage_notif import upsert_event
    from services.ai_finance import reconcile

    async def go():
        ids = await _setup(db, app)
        await _users(db, ids)
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        owner = await _as(db, ids["owner"])
        async with _client(app) as c:
            oh = _h(ids["owner"])
            vendor = (await c.post("/api/master/vendors", json={"code": "V1", "name": "PT Tepung"}, headers=oh)).json()["data"]["id"]
            item = (await c.post("/api/master/items", json={"code": "TPG", "name": "Tepung", "unit_default": "kg"},
                                 headers=oh)).json()["data"]["id"]
        for k in ("A", "B"):
            await _gr(ids, owner, k, vendor, item)
        for k in ("A", "B"):
            await upsert_event({"type": "price_spike", "source_type": "goods_receipt", "source_id": f"s-{k}",
                                "severity": "severe", "outlet_id": ids[k], "title": f"Harga {k}"})
        async with _client(app) as c:
            h = _h("fin_a")
            r = await c.get("/api/finance/ap-ledger", headers=h)
            assert r.status_code == 200, r.text
            assert "INV-A" in r.text and "INV-B" not in r.text
            r = await c.get("/api/finance/ap-invoices", headers=h)
            assert "INV-B" not in r.text, r.text
            r = await c.get("/api/finance/ap-aging", headers=h)
            assert "INV-A" in r.text and "INV-B" not in r.text, r.text
            for url in ("/api/finance/ap-aging/export/xlsx", "/api/reports/finance/ap-aging.xlsx"):
                r = await c.get(url, headers=h)
                assert r.status_code == 200, (url, r.text)
                cells = {str(v) for row in load_workbook(io.BytesIO(r.content)).active.iter_rows(values_only=True)
                         for v in row if v is not None}
                assert "INV-A" in cells and "INV-B" not in cells, url
            r = await c.get("/api/anomalies/summary", headers=h)
            assert r.json()["data"]["counts"]["total"] == 1, r.text
            r = await c.get("/api/anomalies/summary", headers=_h("fin_all"))
            assert r.json()["data"]["counts"]["total"] == 2, r.text
            r = await c.get("/api/finance/ap-ledger", headers=_h("fin_all"))
            assert "INV-A" in r.text and "INV-B" in r.text
        tw = await reconcile.three_way(await _as(db, "fin_a"))
        assert tw["rows"] and all(x["nilai_gr"] is None or x["gr"] for x in tw["rows"])
        assert len([x for x in tw["rows"] if x.get("gr")]) == 1
        assert len([x for x in (await reconcile.three_way(owner))["rows"] if x.get("gr")]) == 2
        inv = await reconcile.inventory_vs_gl(await _as(db, "fin_a"))
        assert {r.get("outlet_id") for r in inv["rows"]} <= {ids["A"]}, inv["rows"]
    run(go())


# ── jurnal: pembalikan mengikuti lingkup baca ────────────────────────────────────────────────────────────────────
def test_journal_reverse_respects_ledger_scope(db, app):
    """P1-16: detail jurnal toko lain sudah 404 (P0), tetapi POST /journals/{id}/reverse dulu membalik jurnal toko B
    bagi keuangan toko A."""
    from services._finance.journals import post_manual_journal

    async def go():
        ids = await _setup(db, app)
        await _users(db, ids)
        owner = await _as(db, ids["owner"])
        coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
        je = await post_manual_journal({"outlet_id": ids["B"], "description": "Biaya B", "lines": [
            {"coa_id": coa["5101"], "dr": 1000}, {"coa_id": coa["1101"], "cr": 1000}]}, user=owner, sod_exempt="data uji")
        async with _client(app) as c:
            r = await c.post(f"/api/finance/journals/{je['id']}/reverse", json={"reason": "uji"}, headers=_h("fin_a"))
            assert r.status_code == 404, r.text
            assert not (await db.journal_entries.find_one({"id": je["id"]})).get("reversed")
            r = await c.post(f"/api/finance/journals/{je['id']}/reverse", json={"reason": "uji"}, headers=_h("fin_all"))
            assert r.status_code == 200, r.text
    run(go())


def test_forecast_dashboard_hides_consolidated_for_outlet_users(db, app):
    """P1-16: dasbor forecast dulu mengembalikan konsolidasi Group + baris semua toko; sales forecast tanpa toko =
    agregat Group. Pengguna toko A: konsolidasi None, baris hanya tokonya, sales tanpa toko → 403."""
    async def go():
        ids = await _setup(db, app)
        await _users(db, ids)
        await db.roles.insert_one({"id": "r-fc", "code": "FC", "name": "Forecast", "deleted_at": None,
                                   "permissions": ["forecasting.read", "ai.forecast.read"]})
        await db.users.update_many({"id": {"$in": ["fin_a"]}}, {"$push": {"role_ids": "r-fc"}})
        async with _client(app) as c:
            r = await c.get("/api/forecasting/dashboard", headers=_h("fin_a"))
            if r.status_code == 200:
                d = r.json()["data"]
                assert d.get("consolidated") is None
                assert {x.get("outlet_id") for x in d.get("outlets") or []} <= {ids["A"]}
            else:
                assert r.status_code == 403, r.text
            r = await c.get("/api/forecasting/sales", headers=_h("fin_a"))
            assert r.status_code == 403, r.text
            r = await c.get("/api/forecasting/sales", params={"outlet_id": ids["B"]}, headers=_h("fin_a"))
            assert r.status_code == 403, r.text
    run(go())
