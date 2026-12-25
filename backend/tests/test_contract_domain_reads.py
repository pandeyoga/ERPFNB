"""Tes kontrak baca lintas domain (audit skema 11 Des 2026, akar AK1 + AK2 + AK5: bug B2, B7, B8).

Data dibuat HANYA lewat fungsi produsen yang dipakai aplikasi (layanan KDO, CMS lowongan + form karier publik,
kalkulasi insentif HR); konsumen (laporan Excel, dataset AI, lamaran kerja, drilldown outlet) wajib menampilkannya.
Prasyarat master (outlet, item, karyawan) boleh disisipkan langsung; dokumen berbentuk asumsi konsumen tidak.
Pengecualian: data lama `kdo_bdo_orders` disisipkan langsung karena memang data warisan yang dimigrasi.
Tanpa jaringan (mongomock).
"""
import asyncio
import io
from datetime import datetime, timezone

import mongomock_motor
import pytest
from openpyxl import load_workbook

from core import db as core_db

PERIOD = "2026-12"
REQ_DATE = "2026-12-10"
EVERYTHING = {"id": "u-ai", "permissions": ["inventory.view"], "outlet_ids": ["*"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["contract_reads"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


async def _setup(db) -> dict:
    from seed import seed_production as sp
    await sp.init_production(email="owner@contoh.com", password="Rahasia#12345")
    owner = await db.users.find_one({"email": "owner@contoh.com"})
    await db.brands.insert_one({"id": "b1", "code": "BKY", "name": "Bakery", "deleted_at": None})
    await db.outlets.insert_one({"id": "o1", "code": "BKY01", "name": "Bakery Senayan", "brand_id": "b1",
                                 "deleted_at": None})
    await db.outlets.insert_one({"id": "o2", "code": "BKY02", "name": "Bakery Kemang", "brand_id": "b1",
                                 "deleted_at": None})
    await db.items.insert_one({"id": "i1", "code": "FLR", "name": "Tepung Terigu", "unit_default": "kg",
                               "active": True, "deleted_at": None})
    for eid, name in (("e1", "Ani"), ("e2", "Budi")):
        await db.employees.insert_one({"id": eid, "full_name": name, "outlet_id": "o1", "status": "active",
                                       "deleted_at": None})
    return {k: owner.get(k) for k in ("id", "email", "full_name", "role_ids", "outlet_ids")}


async def _excel_rows(**filters) -> list[tuple]:
    from services.excel_export_service import workbook_to_bytes
    from services.reports_excel_sales_service import generate_fdo_history_excel
    wb = await generate_fdo_history_excel(**filters)
    ws = load_workbook(io.BytesIO(workbook_to_bytes(wb))).active
    return [tuple(r) for r in ws.iter_rows(values_only=True)]


def _row_with(rows: list[tuple], doc_no: str):
    return next((r for r in rows if r and r[0] == doc_no), None)


# ── B2: order KDO/BDO/FDO (produsen: kdo_bdo_service.create) ─────────────────────────────────────────────────
def test_kdo_order_reaches_excel_report_and_ai_dataset(db):
    from services import kdo_bdo_service
    from services.ai.agent import datasets

    async def go():
        user = await _setup(db)
        pr = await kdo_bdo_service.create({
            "outlet_id": "o1", "request_date": REQ_DATE, "status": "draft",
            "lines": [{"item_id": "i1", "name": "Tepung Terigu", "qty": 5, "unit": "kg", "unit_cost": 12000}],
        }, kind="kdo", user=user)
        listed, _ = await kdo_bdo_service.list_kdo_bdo(kind="kdo", outlet_ids=None)
        assert [x["id"] for x in listed] == [pr["id"]]

        # Laporan Excel "FDO History" (riwayat KDO/BDO/FDO) — kolom: Doc No, Request Date, Outlet, Items Count, Status…
        rows = await _excel_rows(date_from="2026-12-01", date_to="2026-12-31")
        hit = _row_with(rows, pr["doc_no"])
        assert hit is not None, f"order KDO {pr['doc_no']} tidak ada di laporan Excel: {rows}"
        assert hit[1:5] == ("10/12/2026", "Bakery Senayan", 1, "draft")
        assert _row_with(await _excel_rows(outlet_ids=["o2"]), pr["doc_no"]) is None    # filter toko tetap jalan
        assert _row_with(await _excel_rows(status="submitted"), pr["doc_no"]) is None   # filter status tetap jalan

        # Dataset AI kitchen_orders — alat query_data agen memanggil datasets.run
        res = await datasets.run(EVERYTHING, {"dataset": "kitchen_orders", "date_from": "2026-12-01",
                                              "date_to": "2026-12-31",
                                              "fields": ["req_date", "doc_no", "kind", "outlet_id", "status",
                                                         "item_id", "qty", "subtotal"]})
        assert res["total_rows"] == 1, res
        r = res["rows"][0]
        assert (r["doc_no"], r["kind"], r["outlet_id"], r["item_id"], r["qty"], r["subtotal"]) == \
            (pr["doc_no"], "kdo", "o1", "i1", 5, 60000)
        agg = await datasets.run(EVERYTHING, {"dataset": "kitchen_orders", "group_by": ["kind"],
                                              "metrics": [{"fn": "sum", "field": "subtotal", "as": "nilai"}]})
        assert agg["rows"] == [{"kind": "kdo", "nilai": 60000}]
        scoped = await datasets.run({"id": "u-o2", "permissions": ["inventory.view"], "outlet_ids": ["o2"]},
                                    {"dataset": "kitchen_orders"})
        assert scoped["total_rows"] == 0                                                 # cakupan toko tetap berlaku

        # PR biasa (bukan KDO/BDO/FDO) tidak ikut laporan & dataset order dapur
        from services import procurement_service
        manual = await procurement_service.create_pr({"outlet_id": "o1", "request_date": REQ_DATE, "status": "draft",
                                                      "lines": [{"item_id": "i1", "qty": 1}]}, user=user)
        assert _row_with(await _excel_rows(), manual["doc_no"]) is None
        assert (await datasets.run(EVERYTHING, {"dataset": "kitchen_orders"}))["total_rows"] == 1
        for op, val in (("eq", "manual"), ("in", ["manual"]), ("ne", "kdo")):        # filter tak menembus filter dasar
            leak = await datasets.run(EVERYTHING, {"dataset": "kitchen_orders",
                                                   "filters": [{"field": "kind", "op": op, "value": val}]})
            assert leak["total_rows"] == 0, (op, leak["rows"])

    run(go())


# ── B2 / AK5: migrasi data lama kdo_bdo_orders → purchase_requests ──────────────────────────────────────────
LEGACY = {
    "id": "legacy-kdo-1", "doc_no": "KDO-BKY-261205-01", "kind": "bdo", "outlet_id": "o1", "req_date": "2026-12-05",
    "status": "approved", "total_amount": 80000, "notes": "order lama", "requested_by": None,
    "lines": [{"item_id": "i1", "qty": 4, "unit": "pcs", "unit_price": 20000, "subtotal": 80000, "notes": ""}],
    "created_at": "2026-12-05T02:00:00+00:00", "updated_at": "2026-12-05T02:00:00+00:00",
    "created_by": None, "updated_by": None, "deleted_at": None,
}


def test_legacy_kdo_bdo_orders_migration_is_idempotent(db):
    from services import data_migrations, kdo_bdo_service
    from services.ai.agent import datasets

    async def go():
        await _setup(db)
        await db.kdo_bdo_orders.insert_one(dict(LEGACY))
        await db.kdo_bdo_orders.insert_one({**LEGACY, "id": "legacy-bad", "doc_no": "X-1", "kind": "zzz"})
        first = await data_migrations.legacy_seed_field_names()                         # jalur startup (server.py)
        second = await data_migrations.kdo_bdo_orders_to_purchase_requests()
        assert first["kdo_bdo_orders"] == 1 and second == {"migrated": 0, "skipped": 0}, (first, second)
        assert await db.purchase_requests.count_documents({}) == 1                      # jenis tak dikenal dilewati

        prs = await db.purchase_requests.find({"legacy_id": LEGACY["id"]}).to_list(10)
        assert len(prs) == 1
        pr = prs[0]
        assert (pr["source"], pr["request_date"], pr["doc_no"], pr["migrated_from"]) == \
            ("bdo", "2026-12-05", LEGACY["doc_no"], "kdo_bdo_orders")
        assert pr["lines"][0]["unit_cost"] == 20000 and pr["lines"][0]["name"] == "Tepung Terigu"
        # riwayat lama tidak boleh masuk antrean procurement (persetujuan PR, konversi PR→PO, realisasi budget)
        assert pr["status"] not in ("draft", "submitted", "awaiting_approval", "approved", "converted")
        assert pr["legacy_status"] == "approved"
        legacy = await db.kdo_bdo_orders.find_one({"id": LEGACY["id"]})
        assert legacy is not None and legacy["migrated_to"] == pr["id"]                  # ditandai, tidak dihapus

        listed, meta = await kdo_bdo_service.list_kdo_bdo(kind="bdo", outlet_ids=["o1"])
        assert [x["doc_no"] for x in listed] == [LEGACY["doc_no"]] and meta["total"] == 1
        hit = _row_with(await _excel_rows(date_from="2026-12-01", date_to="2026-12-31"), LEGACY["doc_no"])
        assert hit is not None and hit[1:4] == ("05/12/2026", "Bakery Senayan", 1)
        res = await datasets.run(EVERYTHING, {"dataset": "kitchen_orders", "fields": ["doc_no", "kind", "subtotal"]})
        assert res["rows"] == [{"doc_no": LEGACY["doc_no"], "kind": "bdo", "subtotal": 80000}]

    run(go())


def test_old_demo_payroll_does_not_stop_startup(db):
    """Pasang di server 2026-12-25: data demo lama menulis tunjangan karyawan sebagai angka 0, bukan daftar, sehingga
    `money_sen.payroll_cycles` menolak dan aplikasi tidak menyala. Urutan di sini = urutan server.lifespan."""
    from services import data_migrations
    from services._money.migrate import backfill
    from services._money.spec import MONEY_SPEC

    async def go():
        tunjangan = [{"code": "MKN", "name": "Makan", "amount": 250000.0}]
        await db.payroll_cycles.insert_one({"id": "pc-lama", "period": "2026-10", "total_gross": 5250000.0, "employees": [
            {"employee_id": "e1", "basic": 3000000.0, "allowances_total": 0, "allowances": 0, "gross": 3000000.0},
            {"employee_id": "e2", "basic": 2000000.0, "allowances_total": 250000.0, "allowances": tunjangan, "gross": 2250000.0}]})
        assert (await data_migrations.legacy_seed_field_names())["payroll_cycles"] == 1
        assert (await data_migrations.legacy_seed_field_names())["payroll_cycles"] == 0             # boot berikutnya: tidak ada kerja
        await backfill("payroll_cycles", MONEY_SPEC["payroll_cycles"])
        e1, e2 = (await db.payroll_cycles.find_one({"id": "pc-lama"}))["employees"]
        assert (e1["allowances"], e1["basic_sen"]) == ([], 300000000)
        assert [(a["name"], a["amount_sen"]) for a in e2["allowances"]] == [("Makan", 25000000)]    # daftar asli tidak tersentuh

    run(go())


# ── B7: lowongan (produsen: CMS) → form karier publik → lamaran ──────────────────────────────────────────────
def test_job_application_keeps_listing_title(db):
    from routers._admin_cms.uploads import JobListingCreate, create_job_listing
    from models.public_forms import PublicJobApplicationIn   # P0-14: body divalidasi skema daftar-putih
    from routers.public_content import apply_for_job, get_public_jobs

    async def go():
        user = await _setup(db)
        created = (await create_job_listing(JobListingCreate(
            title="Barista", department="Operations", location="Jakarta", description="Membuat kopi"), user=user))["data"]
        public = (await get_public_jobs(department=None, job_type=None, limit=100))["data"]   # halaman Karier
        assert [j["id"] for j in public] == [created["id"]]
        res = (await apply_for_job(PublicJobApplicationIn(job_id=public[0]["id"], name="Citra",
                                                          email="citra@contoh.com")))["data"]
        app = await db.job_applications.find_one({"id": res["id"]})
        assert app["job_id"] == created["id"]
        assert app["job_title"] == "Barista"
        general = (await apply_for_job(PublicJobApplicationIn(name="Dodi", email="dodi@contoh.com")))["data"]
        assert (await db.job_applications.find_one({"id": general["id"]}))["job_title"] == "General Application"

    run(go())


# ── B8: insentif (produsen: hr_service.create_scheme + calculate_incentive) → drilldown outlet ─────────────────
def test_outlet_drilldown_shows_incentive_total(db):
    from services import executive_drilldown_service, hr_service, kdo_bdo_service

    async def go():
        from services import gl_mapping
        from tests.staff_days import validated_sales
        user = await _setup(db)
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        for oid in ("o1", "o2"):                             # batas insentif 5% dari penjualan (M-365)
            await validated_sales(db, f"{PERIOD}-01", 40_000_000, outlet_id=oid, maker=user, validator={**user, "id": "u-val"})
        scheme = await hr_service.create_scheme({
            "code": "TGT", "name": "Bonus target", "scope_type": "outlet", "scope_id": "o1",
            "rule_type": "flat_per_target", "rule_data": {"target_sales": 0, "flat_amount": 1_500_000},
            "employee_ids": ["e1", "e2"]}, user=user)
        run_doc = await hr_service.calculate_incentive({"scheme_id": scheme["id"], "period": PERIOD}, user=user)
        assert run_doc["total_amount"] == 1_500_000
        other = await hr_service.create_scheme({
            "code": "TGT2", "name": "Bonus toko lain", "scope_type": "outlet", "scope_id": "o2",
            "rule_type": "flat_per_target", "rule_data": {"target_sales": 0, "flat_amount": 999_000},
            "employee_ids": ["e1"]}, user=user)
        await hr_service.calculate_incentive({"scheme_id": other["id"], "period": PERIOD}, user=user)
        await kdo_bdo_service.create({"outlet_id": "o1", "request_date": REQ_DATE, "status": "draft",
                                      "lines": [{"item_id": "i1", "qty": 1, "unit_cost": 1000}]}, kind="kdo", user=user)

        dd = await executive_drilldown_service.outlet_drilldown(outlet_id="o1", period=PERIOD)
        assert dd["staff"]["incentive_period_total"] == 1_500_000, dd["staff"]
        assert dd["daily_ops"]["kdo_pending"] == 1 and dd["daily_ops"]["bdo_pending"] == 0
        empty = await executive_drilldown_service.outlet_drilldown(outlet_id="o1", period="2026-11")
        assert empty["staff"]["incentive_period_total"] == 0

    run(go())


def test_outlet_drilldown_petty_cash_matches_outlet_module(db):
    """Drilldown outlet = modul petty cash: saldo dari petty_cash_balance, 'menunggu' = status yang benar-benar
    ditulis add_petty_cash (pending_approval). Dulu menghitung status 'draft' (tidak pernah ada) → selalu 0."""
    from services import executive_drilldown_service, gl_mapping, outlet_service

    async def go():
        user = await _setup(db)
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        approver = {"id": "u-appr", "email": "appr@contoh.com", "outlet_ids": ["*"], "role_ids": user["role_ids"]}
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        rep = await outlet_service.add_petty_cash({"outlet_id": "o1", "type": "replenish", "amount": 1_000_000,
                                                   "txn_date": today}, user=user)
        assert rep["status"] == "pending_approval"
        dd = await executive_drilldown_service.outlet_drilldown(outlet_id="o1", period=PERIOD)
        assert dd["daily_ops"]["petty_cash_pending"] == 1 and dd["daily_ops"]["petty_cash_balance"] == 0

        await outlet_service.approve_petty_cash(rep["id"], user=approver)
        await outlet_service.add_petty_cash({"outlet_id": "o1", "type": "purchase", "amount": 250_000,
                                             "txn_date": today, "category_id": "bahan"}, user=user)
        dd = await executive_drilldown_service.outlet_drilldown(outlet_id="o1", period=PERIOD)
        assert dd["daily_ops"]["petty_cash_pending"] == 0
        assert dd["daily_ops"]["petty_cash_balance"] == await outlet_service.petty_cash_balance("o1") == 750_000

    run(go())
