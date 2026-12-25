"""P3 / F7b (ADR-0012, docs/money/RENCANA_INTEGER_SEN.md §6 F7): AI, impor, ekspor, digest & analisis turunan → sen.

- Golden: buku kecil dibuat lewat produsen asli (penjualan harian, kas kecil, voucher & pemindahan dana, posisi kas,
  jurnal manual, rekon bank — builder F3; PO/GR/AP lewat `procurement_service`; detail POS lewat `_money_opt` Impor
  Cerdas), lalu pembaca F7b (dataset analis AI + ekspor CSV/XLSX, digest pemilik, forecast guard, forecasting, detektor
  anomali, AI Auditor, AI Finance tutup buku/akrual/rekonsiliasi, laporan Excel pengadaan/penjualan, Owner Digest
  terjadwal, briefing toko, menu engineering, e-Faktur digunggung/masukan) dibandingkan dengan sidik angka dari kode
  SEBELUM konversi (angka dibulatkan 2 desimal: hanya drift float sub-sen yang boleh hilang).
- Dataset AI: field uang = `F(path, "money")` membaca `<path>_sen`, agregat atas sen; penjaga: setiap field dataset
  yang menunjuk field MONEY_SPEC bertipe "money" (dan sebaliknya).
- Penulis generik: Impor Cerdas (commit nyata tiap target) / master / impor Excel / Data Steward tidak menulis koleksi
  MONEY_SPEC tanpa sen; impor Data Management ke koleksi sen menghitung ulang `*_sen` dari cermin (atau 422).
- Perubahan sah yang dinyatakan: `_SESUDAH` (median tepat setengah sen → HALF_EVEN eksak).
- Mesin migrasi: dokumen lama tanpa `*_sen` → `migrate_all()` → pembaca = golden. Tanpa jaringan.
"""
import asyncio
import csv
import hashlib
import io
import json
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import mongomock_motor
import pytest

from core import db as core_db
from tests.test_p2_finance_controls import A, B

FROZEN = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("Asia/Jakarta"))
USER = {**A, "permissions": ["*"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_money_f7b"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


class _Dt(datetime):
    @classmethod
    def now(cls, tz=None):
        return FROZEN.astimezone(tz) if tz else FROZEN.replace(tzinfo=None)

    @classmethod
    def utcnow(cls):
        return FROZEN.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


class _Date(date):
    @classmethod
    def today(cls):
        return FROZEN.date()


_FROZEN_MODULES = (
    "services.cash_position_service", "services.forecast_guard_service", "services.owner_digest_service",
    "services.ai_audit.auditor", "services.ai_finance.receipts", "services.ai_finance.recon",
    "services.ai_finance.reconcile", "services._anomaly.helpers", "services._anomaly.queries",
    "services.ai_domain.inventory", "services.ai_domain.outlet_hr", "services.sourcing_service",
    "services.menu_recipe_service", "services.vendor_item_service", "services.vendor_comparison_service",
    "services.inventory_matrix_service", "services.report_schedule_service", "services.ai_insights_service",
    "services.ai_vendor_service", "services.reports_excel_inventory_service", "services.reports_excel_procurement_service",
    "services.reports_excel_sales_service", "services.efaktur_service", "services.ai.agent.datasets",
)


@pytest.fixture()
def frozen(monkeypatch):
    """Jam dibekukan untuk semua pembaca yang memakai `datetime.now`/`date.today`/`clock` → sidik stabil di CI."""
    import importlib
    from core import clock
    monkeypatch.setattr(clock, "now_local", lambda: FROZEN.astimezone(clock.TZ))
    for name in _FROZEN_MODULES:
        mod = importlib.import_module(name)
        if getattr(mod, "datetime", None) is datetime:
            monkeypatch.setattr(mod, "datetime", _Dt)
        if getattr(mod, "date", None) is date:
            monkeypatch.setattr(mod, "date", _Date)
    return FROZEN


def _d(days: int) -> str:
    return (FROZEN.date() - timedelta(days=days)).isoformat()


async def _build(db) -> dict:
    """Builder F3 (penjualan, kas kecil, voucher, transfer dana, posisi kas, JE, rekon bank) + pengadaan + POS."""
    from tests.test_p3_money_f3 import _build as build_f3
    from services import menu_recipe_service as mrs, procurement_service as ps
    from services._money.spec import mark
    from services.smart_import.service import _money_opt
    ctx = await build_f3(db)
    await db.items.insert_one({"id": "i-2", "code": "GLA", "name": "Gula Pasir", "unit_default": "kg", "active": True,
                               "deleted_at": None})
    po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "expected_delivery_date": _d(9), "lines": [
        {"item_id": "i-1", "item_name": "Tepung Terigu", "qty": 12.5, "unit": "kg", "unit_cost": 13_333.33,
         "discount": 1_234.56, "tax_rate": 11},
        {"item_id": "i-2", "item_name": "Gula Pasir", "qty": 7, "unit": "kg", "unit_cost": 21_999.99}]}, user=A)
    await ps.send_po(po["id"], user=A)
    gr1 = await ps.post_gr({"vendor_id": "v-1", "outlet_id": "o-1", "po_id": po["id"], "invoice_no": "INV-7B-1",
                            "receive_date": _d(5), "lines": [
                                {"po_line_index": 0, "qty_received": 10, "invoice_unit_cost": 13_400},
                                {"po_line_index": 1, "qty_received": 7}]}, user=A)
    gr2 = await ps.post_gr({"vendor_id": "v-2", "outlet_id": "o-2", "invoice_no": "INV-7B-2", "tax_rate": 0.11,
                            "receive_date": _d(4), "lines": [
                                {"item_id": "i-1", "item_name": "Tepung Terigu", "qty_received": 3.3, "unit": "kg",
                                 "unit_cost": 14_100.07}]}, user=A)
    po2 = await ps.create_po({"vendor_id": "v-2", "outlet_id": "o-1", "expected_delivery_date": _d(20), "lines": [
        {"item_id": "i-2", "item_name": "Gula Pasir", "qty": 3, "unit": "kg", "unit_cost": 18_765.43}]}, user=A)
    await ps.send_po(po2["id"], user=A)
    # detail POS per menu (Impor Cerdas menulis lewat `_money_opt` + tanda versi)
    m1 = await mrs.create_menu_item({"brand_id": "b-1", "name": "Nasi Goreng", "price": 35_000}, user=A)
    m2 = await mrs.create_menu_item({"brand_id": "b-1", "name": "Es Teh", "bucket": "beverage"}, user=A)
    for i, (mid, qty, amount, day) in enumerate([(m1["id"], 3, 105_000.0, 2), (m1["id"], 2, 69_999.99, 3),
                                                 (m2["id"], 5, 42_500.55, 2), (m2["id"], 1, 8_500.1, 6)]):
        await db.sales_lines.insert_one({"id": f"sl-{i}", "outlet_id": "o-1", "brand_id": "b-1", "menu_item_id": mid,
                                         "business_date": _d(day), "qty": qty, "void": False, "deleted_at": None,
                                         **_money_opt({"price": round(amount / qty, 2), "amount": amount},
                                                      ("price", "amount")), **mark("sales_lines")})
    # Stempel jurnal mengikuti jam nyata mesin tes, sedangkan AI Auditor menilai "di luar jam kerja" darinya: golden dulu hanya
    # cocok bila tes berjalan 22.00–06.00 WIB / Minggu. Dibekukan ke FROZEN (Minggu) = keadaan saat golden diambil.
    await db.journal_entries.update_many({}, {"$set": {"created_at": FROZEN.astimezone(ZoneInfo("UTC")).isoformat()}})
    return {**ctx, "po": po["id"], "gr": [gr1["id"], gr2["id"]]}


_SKIP_KEYS = {"ms", "duration_ms", "generated_at", "as_of", "ran_at", "rev", "schema_version", "created_at",
              "updated_at", "id", "_id"}


def _numbers(x, out: list) -> list:
    if isinstance(x, bool) or x is None:
        return out
    if isinstance(x, (int, float)):
        out.append(round(float(x), 2) + 0.0)
    elif isinstance(x, dict):
        for k, v in x.items():
            if k not in _SKIP_KEYS and not str(k).endswith("_sen") and k != "_money_v":
                _numbers(v, out)
    elif isinstance(x, (list, tuple)):
        for v in x:
            _numbers(v, out)
    return out


def _fingerprint(x) -> str:
    nums = sorted(_numbers(x, []))
    return f"{len(nums)}:{round(sum(nums), 2)}:" + hashlib.sha256(json.dumps(nums).encode()).hexdigest()[:16]


def _xlsx_numbers(data) -> list:
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data)) if isinstance(data, (bytes, bytearray)) else data
    return [c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row
            if isinstance(c.value, (int, float)) and not isinstance(c.value, bool)]


def _csv_numbers(data: bytes) -> list:
    out = []
    for row in csv.reader(io.StringIO(data.decode("utf-8-sig"))):
        for cell in row:
            try:
                out.append(float(cell))
            except ValueError:
                pass
    return out


DATASET_SPECS = {
    "ds_sales": {"dataset": "sales_daily", "group_by": ["outlet_id"], "metrics": [
        {"fn": "sum", "field": "grand_total"}, {"fn": "avg", "field": "grand_total"}, {"fn": "count"},
        {"fn": "min", "field": "service_charge"}, {"fn": "max", "field": "tax_amount"},
        {"fn": "median", "field": "grand_total"}]},
    "ds_sales_month": {"dataset": "sales_daily", "group_by": ["date:month"], "metrics": [
        {"fn": "sum", "field": "grand_total", "as": "omzet"}]},
    "ds_sales_eq": {"dataset": "sales_daily", "filters": [{"field": "grand_total", "op": "eq", "value": 2_000_000.33}]},
    "ds_sales_gt": {"dataset": "sales_daily", "filters": [{"field": "grand_total", "op": "gt", "value": 1_000_000.005}],
                    "metrics": [{"fn": "sum", "field": "grand_total"}]},
    "ds_payments": {"dataset": "sales_payments", "group_by": ["payment_method_id"], "metrics": [
        {"fn": "sum", "field": "amount"}, {"fn": "avg", "field": "amount"}]},
    "ds_channels": {"dataset": "sales_channels", "fields": ["sales_date", "outlet_id", "gross", "discount", "net"]},
    "ds_journal": {"dataset": "journal_lines", "group_by": ["coa_code"], "metrics": [
        {"fn": "sum", "field": "dr"}, {"fn": "sum", "field": "cr"}, {"fn": "sum", "field": "net"}]},
    "ds_journal_raw": {"dataset": "journal_lines", "fields": ["dr", "cr", "net"], "limit": 200},
    "ds_petty": {"dataset": "petty_cash", "filters": [{"field": "amount", "op": "gte", "value": 100_000}]},
    "ds_ap": {"dataset": "ap_invoices", "metrics": [{"fn": "sum", "field": "amount"}, {"fn": "sum", "field": "balance"},
                                                    {"fn": "max", "field": "ppn_amount"}]},
    "ds_po": {"dataset": "purchase_orders", "group_by": ["vendor_id"], "metrics": [
        {"fn": "sum", "field": "grand_total"}, {"fn": "sum", "field": "tax_total"}]},
    "ds_po_lines": {"dataset": "po_lines"},
    "ds_gr_lines": {"dataset": "gr_lines"},
    "ds_moves": {"dataset": "inventory_movements", "group_by": ["outlet_id"], "metrics": [
        {"fn": "sum", "field": "total_cost"}, {"fn": "sum", "field": "qty"}]},
    "ds_vouchers": {"dataset": "cash_vouchers"},
    "ds_fund": {"dataset": "fund_transfers"},
    "ds_lines": {"dataset": "sales_lines", "metrics": [{"fn": "sum", "field": "amount"}, {"fn": "avg", "field": "amount"}]},
}


async def _readers(db, ctx) -> dict:
    from services import efaktur_service, forecast_guard_service as fg, forecasting_service, owner_digest_service
    from services import menu_recipe_service, report_schedule_service as rs
    from services import reports_excel_procurement_service as rxp, reports_excel_sales_service as rxs
    from services._anomaly import detectors
    from services.ai.agent import datasets
    from services.ai_audit import auditor
    from services.ai_domain import outlet_hr
    from services.ai_finance import close, recon, reconcile
    period = FROZEN.strftime("%Y-%m")
    out: dict = {}
    for k, spec in DATASET_SPECS.items():
        out[k] = await datasets.run(USER, spec)
    res = await datasets.run(USER, DATASET_SPECS["ds_sales"], for_export=True)
    out["ds_csv"] = _csv_numbers(datasets.to_file(res, "csv", "Penjualan")[0])
    out["ds_xlsx"] = _xlsx_numbers(datasets.to_file(res, "xlsx", "Penjualan")[0])
    from tests.test_p3_money_f3 import tanpa_status_lapor
    out["digest"] = tanpa_status_lapor(await owner_digest_service.build_digest_payload(None))
    out["fg_exp"] = await fg.check_expense(amount=7_654_321.55, outlet_id="o-1")
    out["fg_rev"] = await fg.check_expense(amount=1_234_567.89, kind="revenue")
    await fg.log_verdict(verdict={**out["fg_exp"], "severity": "mild"}, source_type="petty_cash", source_id="pc-1",
                         user_id=A["id"])
    await fg.log_verdict(verdict={**out["fg_rev"], "severity": "severe"}, source_type="journal_entry",
                         source_id="je-1", user_id=A["id"])
    out["fg_activity"] = await fg.activity_summary(days=7)
    out["forecast_sales"] = await forecasting_service.forecast_series(target="sales", months=3)
    out["forecast_exp"] = await forecasting_service.forecast_series(target="expense", months=3)
    out["anom_sales"] = await detectors.detect_sales_deviation(outlet_id="o-1", sales_date=_d(0), amount=9_999_999.99)
    out["anom_ap"] = await detectors.detect_ap_cash_spike(period=period)
    out["auditor"] = await auditor.run(days=60, user_id=A["id"])
    out["anomaly_events"] = await db.anomaly_events.find({}, {"_id": 0}).sort([("type", 1), ("title", 1)]).to_list(500)
    kartu = await close.checklist(period, USER)
    # M-044 menambah cek lain ke daftar yang sama; sidik angka hanya untuk cek yang sudah ada sebelumnya + fluktuasi
    lama = ("daily_sales", "grni", "ap_due", "bank_recon", "petty_cash", "urgent", "payroll", "depreciation",
            "data_invariants")
    out["close"] = {"checklist": [i for i in kartu["checklist"] if i["key"] in lama], "fluktuasi": kartu["fluktuasi"]}
    out["accrual"] = await close.accrual_proposals(period, USER)
    out["rec_vendor"] = await reconcile.vendor_statement(USER, vendor_id="v-1", closing_balance=150_000.0, rows=[
        {"tanggal": _d(5), "no_dokumen": "INV-7B-1", "nominal": 999_999.99},
        {"tanggal": _d(3), "no_dokumen": "PAY-1", "jenis": "payment", "nominal": 10_000}])
    out["rec_3way"] = await reconcile.three_way(USER, days=60)
    out["rec_inv"] = await reconcile.inventory_vs_gl(USER)
    out["rec_petty"] = await reconcile.petty_cash(USER)
    out["rec_transfer"] = await reconcile.transfers(USER)
    out["rec_noncash"] = await reconcile.non_cash(USER, rows=[
        {"tanggal": _d(1), "kotor": 655_246.5, "mdr": 4_586.73}, {"tanggal": _d(8), "kotor": 1_990_000.01,
                                                                  "mdr": 39_800.0, "bersih": 1_950_200.01}])
    # `batas_langsung` = jatah posting tanpa orang kedua (tetapan, tests/test_uat_o.py), bukan angka bacaan yang dikonversi
    out["recon_ai"] = {k: v for k, v in (await recon.analyze(ctx["session"]["id"], USER, use_ai=False)).items()
                       if k != "batas_langsung"}
    out["sched_ap"] = await rs._build_finance_ap_aging_weekly()
    out["sched_daily"] = await rs._build_owner_daily_digest()
    out["x_po"] = _xlsx_numbers(await rxp.generate_po_summary_excel(date_from=_d(40), date_to=_d(0)))
    out["x_gr"] = _xlsx_numbers(await rxp.generate_gr_summary_excel(date_from=_d(40), date_to=_d(0)))
    out["x_vendor"] = _xlsx_numbers(await rxp.generate_vendor_performance_excel(date_from=_d(40), date_to=_d(0)))
    out["x_sales_rows"] = await rxs.daily_sales_rows(date_from=_d(40), date_to=_d(0))
    out["x_sales"] = _xlsx_numbers(await rxs.generate_daily_sales_excel(date_from=_d(40), date_to=_d(0)))
    out["briefing"] = await outlet_hr.outlet_briefing(USER, outlet_id="o-1", on=_d(1))
    out["labor"] = await outlet_hr.labor_cost(USER, period=period)
    out["menu_eng"] = await menu_recipe_service.menu_engineering(end=_d(1))
    out["efaktur_in"] = await efaktur_service.build_masukan_dataset(period)
    out.update(await _readers_more(db))
    # e-Faktur digunggung hanya outlet ber-PPN (profil toko); ditandai paling akhir agar pembaca lain tak terpengaruh
    await db.daily_sales.update_many({"outlet_id": "o-1"}, {"$set": {"tax_type": "ppn"}})
    out["efaktur_dg"] = await efaktur_service.build_digunggung(period)
    out.update(_pure_readers())
    return out


async def _tren_lama(svc) -> dict:
    """M-059: ringkasan kini berhenti di hari lengkap terakhir. Dihitung ulang dengan jendela lama (7 hari s.d. hari ini,
    hari kosong = 0) dari deret yang sama supaya golden tetap membuktikan angkanya."""
    from services import executive_service
    from tests.test_p3_money_f3 import trend_lama
    new = await svc.trend_summary()
    t14 = await executive_service.sales_trend(days=14)
    t7 = await executive_service.sales_trend(days=7)
    assert (new["last_7_total"], new["delta_pct"]) == (t7["total"], t7["comparison"]["delta_pct"])
    totals = [s["total"] for s in trend_lama(t14, 14)["series"]]
    last, prev = round(sum(totals[-7:]), 2), round(sum(totals[:-7]), 2)
    return {"last_7_total": last, "prev_7_total": prev, "delta_pct": round((last - prev) / prev * 100, 2) if prev else 0}


async def _readers_more(db) -> dict:
    """Pembaca tambahan F7b (matriks stok, saldo GL kas/bank, Excel performa toko, tren AI, PDF/email PO)."""
    import re
    from services import ai_insights_service, cash_bank_service, inventory_matrix_service, po_pdf_service
    from services import reports_excel_sales_service as rxs
    coa_ids = sorted([c["id"] async for c in db.chart_of_accounts.find({}, {"_id": 0, "id": 1})])
    po = await db.purchase_orders.find_one({"vendor_id": "v-1"}, {"_id": 0})
    html = po_pdf_service.build_po_email_html(po, None, "")
    return {
        "inv_matrix": await inventory_matrix_service.stock_balance_matrix(include_zero=True),
        "gl_bal": await cash_bank_service.gl_balances(coa_ids),
        "x_outlet": _xlsx_numbers(await rxs.generate_outlet_performance_excel(date_from=_d(40), date_to=_d(0))),
        "trend": await _tren_lama(ai_insights_service),
        "po_email": [int(x.replace(".", "")) for x in re.findall(r"Rp ([\d.]+)", html)],
    }


# Transaksi POS hasil parsing berkas (Impor Cerdas) — nominal ganjil, item campur food/beverage, split bayar/channel
RECAP_TXS = [
    {"channel": "dine_in", "gross": 125_000.5, "discount": 5_000.25, "net": 120_000.25, "service_charge": 6_000.01,
     "tax": 12_600.03, "total": 138_600.29, "payment_method_id": "pm-cash", "items": [
         {"name": "Nasi Goreng", "category": "makanan", "amount": 70_000.1},
         {"name": "Es Teh Manis", "category": "minuman", "amount": 30_000.3},
         {"name": "Kopi Susu", "category": "minuman", "amount": 25_000.1}]},
    {"channel": "gofood", "gross": 99_999.99, "net": 85_333.33, "total": 85_333.33,
     "payment_split": {"pm-qris": 50_000.11, "pm-cash": 35_333.22}, "items": [
         {"name": "Ayam Bakar", "amount": 1}, {"name": "Jus Jeruk", "category": "minuman", "amount": 2}]},
    {"channel": "dine_in", "channel_split": {"dine_in": 10_000.1, "takeaway": 20_000.2}, "net": 30_000.3,
     "total": 30_000.3, "payment_method_id": "pm-card", "trx_count": 3},
]


def _pure_readers() -> dict:
    from services.smart_import.service import _merge, build_recap
    recap = build_recap(RECAP_TXS, {"default_bucket": "food"})
    existing = {"channels": [{"channel": "dine_in", "gross": 1_000.01, "discount": 0, "net": 1_000.01}],
                "payment_breakdown": [{"payment_method_id": "pm-cash", "amount": 1_000.01}],
                "revenue_buckets": [{"bucket": "food", "amount": 1_000.01}], "service_charge": 0, "tax_amount": 0,
                "transaction_count": 1}
    from services import ai_journal_generator_service as ajg
    from services.procurement_service import _three_way_match
    coas = [{"id": "c-1", "code": "5101", "name": "Beban"}, {"id": "c-2", "code": "1101", "name": "Kas"}]
    je = ajg._validate_and_enrich({"lines": [
        {"coa_code": "5101", "dr": 0.1, "cr": 0}, {"coa_code": "5101", "dr": 0.2, "cr": 0},
        {"coa_code": "1101", "dr": 0, "cr": 0.3}, {"coa_code": "5101", "dr": 1_234_567.891, "cr": 0},
        {"coa_code": "1101", "dr": 0, "cr": 1_234_567.89}]}, coas, [], [])
    lines = [{"po_line_index": 0, "qty_received": 12.5, "unit_cost": 13_333.33, "invoice_unit_cost": 13_400.0},
             {"po_line_index": 1, "qty_received": 7, "unit_cost": 21_999.99, "invoice_unit_cost": 21_999.99}]
    match = _three_way_match({"id": "po"}, lines, 320_666.67, 320_666.55, 0.5)
    return {"recap": recap, "recap_merge": _merge(existing, recap), "je_ai": je, "match": match}


# diambil dari kode SEBELUM konversi (p3-f4 e4c5dfe, jam beku) dengan P3_GOLDEN_PRINT=1
GOLDEN = {
 "accrual": "1:0.0:37aed087d1cfac1a",
 "anom_ap": "1:7586502.77:3c0f1381c1c927d9",
 "anom_sales": "3:11485085.27:770187b784d5727a",
 "anomaly_events": "1:250000.4:c993315c6712ef89",
 "auditor": "3:4.0:9e6e9d7c3a787984",
 "briefing": "11:5546947.3:3a81611e5f66516f",
 "close": "15:10024929.16:779821342502cfe2",
 "digest": "12:23411432.74:9fb3df55883886f9",
 "ds_ap": "5:719664.34:f5be423ed8ee46b7",
 "ds_channels": "20:14019419.32:20a6044984a6f7fd",
 "ds_csv": "12:11518601.43:aab54a7ac76f2faf",
 "ds_fund": "4:5006502.5:68666f377806b3fc",
 "ds_gr_lines": "14:49479.19:ff87b93d52833bba",
 "ds_journal": "50:29988635.62:16f32996bede6f32",
 "ds_journal_raw": "122:29988683.62:2fd4f6e420255152",
 "ds_lines": "4:282502.8:84dc36837d42d235",
 "ds_moves": "6:332900.11:3868fe478cb74d69",
 "ds_payments": "8:10738647.86:5c17fdc373172b4b",
 "ds_petty": "4:2125004.65:0d515851af96762f",
 "ds_po": "6:412127.35:69cdd57e18d1a449",
 "ds_po_lines": "11:448053.07:9163923878b22736",
 "ds_sales": "14:11518605.43:8be94fa9c5bb3d7c",
 "ds_sales_eq": "6:2000009.33:42de409466138d7b",
 "ds_sales_gt": "3:6255248.88:21b65646f1626a67",
 "ds_sales_month": "4:7178707.66:b2175036e29b7e2e",
 "ds_vouchers": "3:150002.75:4a113317bf6d0901",
 "ds_xlsx": "12:11518601.43:aab54a7ac76f2faf",
 "efaktur_dg": "12:8877300.0:d6858bc0642f97b8",
 "efaktur_in": "4:352552.16:933af5a76376482b",
 "fg_activity": "19:26669821.12:c2515d0c8208a0ef",
 "fg_exp": "6:16155561.76:375475da76966d64",
 "fg_rev": "6:28073545.81:8399b7d6acae87c6",
 "forecast_exp": "231:40828391.21:92ba54c0223a614d",
 "forecast_sales": "231:277569048.43:eea5a000daed6e0d",
 "gl_bal": "92:0.0:d0e405323156f7ca",
 "inv_matrix": "25:1380898.77:0ac6cc9127f879bc",
 "je_ai": "11:2469136.88:a95434f7ba108af2",
 "labor": "12:11110524.0:6cc977ed2a20443c",
 "match": "9:668913.05:adb9a4ff100caa18",
 "menu_eng": "11:269651.0:aa501473a4536512",
 "po_email": "1:337630.0:12932a3af541ea97",
 "rec_3way": "12:1099039.14:a7b36312a8ef917a",
 "rec_inv": "15:1331509.24:7bb0b29071eca527",
 "rec_noncash": "21:13226242.93:2e67f24c5e76a37c",
 "rec_petty": "7:3640001.16:5d5fc3c5e8b1b1ac",
 "rec_transfer": "3:0.0:f73279a4a86d135a",
 "rec_vendor": "13:2300005.98:5017664a78eeef1b",
 "recap": "20:1746409.48:1e132f1e6b586d0d",
 "recap_merge": "20:1750410.52:1444e8e6ca661201",
 "recon_ai": "15:2750107.25:1e62c1337aa05819",   # M-489: + ringkasan.pilihan (0); SEC-2: + ringkasan.diajukan (0); angka lain sama
 "sched_ap": "5:352552.16:e2a3443afb8a9331",
 "sched_daily": "5:2755250.5:48838a7f04eae4ac",
 "trend": "3:5555245.23:fcc0105c5d7f4f91",
 "x_gr": "11:1410211.64:2f8d142a25cf3e27",
 "x_outlet": "12:18110434.86:b6cb60d5520f588e",
 "x_po": "5:787854.64:fce67c8a0722080d",
 "x_sales": "12:14110563.76:a2365590f912b526",
 "x_sales_rows": "10:7055281.88:2a711582388ab2a3",
 "x_vendor": "9:787859.64:70f6f2e0ee1eb40d"
}


def test_f7b_golden_readers_identical_after_conversion(db, frozen):
    """§6 F7b: pembaca AI/analisis/ekspor kini atas `*_sen` → angka rupiah identik dengan kode lama."""
    async def go():
        ctx = await _build(db)
        return {k: _fingerprint(v) for k, v in (await _readers(db, ctx)).items()}

    got = run(go())
    if os.environ.get("P3_GOLDEN_PRINT"):
        print("GOLDEN = " + json.dumps(got, indent=1, sort_keys=True))
    assert got == {**GOLDEN, **_SESUDAH}


# Perubahan SAH (dinyatakan, bukan drift): median `grand_total` o-1 = rata-rata dua nilai tengah 1.500.000,05 dan
# 1.655.246,50 = tepat 1.577.623,275 (setengah sen). Kode lama membulatkan float (…,27499… → ,27); kini dihitung
# eksak dari sen dan dibulatkan HALF_EVEN → ,28. Hanya ds_sales & ekspor CSV/XLSX-nya yang memuat median ini.
_SESUDAH = {
    "ds_sales": "14:11518605.44:02bb418f4458d9a4",
    "ds_csv": "12:11518601.44:a174829b3606023d",
    "ds_xlsx": "12:11518601.44:a174829b3606023d",
    # M-027 (uji pemilik 2026-12): hari tanpa laporan & hari ini tidak lagi dihitung Rp 0, histori mulai dari hari pertama
    # berdata, data < 30 hari tanpa tren & tanpa persentase; forecast guard & lognya memakai ramalan yang sama.
    # GKM-11 (uji layar 2026-12-25): satu horizon untuk semua total (bulan terakhir ikut di `monthly_forecast`), dan beban
    # diramal dari rata-rata 28 hari. Penjaga pendapatan (`fg_rev`) tidak berubah.
    "forecast_sales": "145:986584806.26:1950a9d87a3bbb9c",
    "forecast_exp": "142:60185616.36:93467b8c50b49202",
    "fg_exp": "6:17433993.93:91339bf3e1407a3c",
    "fg_rev": "6:53719539.82:462ab55a58596460",
    "fg_activity": "19:26667359.98:1457a9cc2d5a113c",
    # Keputusan pemilik 2026-12-25 (paket F): revenue tanpa service charge & pajak = Laba Rugi (M-042; juga
    # `forecast_sales`, `fg_rev`, `fg_activity` di atas), saldo kas = pembukuan + ringkasan bank (M-005)
    "anom_sales": "3:11460085.27:ce1d31a521eaafd8",
    "briefing": "11:5386232.5:7d8e390a89f9f98e",
    "digest": "14:14344252.69:eb0e01b01ebd36b7",
    "labor": "12:10760524.0:2e57407d990a123a",
    "sched_daily": "5:2580250.5:5654423665b86d88",
    "trend": "3:5380238.98:eb37631cfebadf5f",
    "x_outlet": "12:17606684.86:2af6f398c3049ec9",
    "x_sales": "30:28221057.52:bb508df60b8305cb",
    "x_sales_rows": "25:14110528.76:5c4f40493eb1cd58",
}


def test_f7b_median_setengah_sen_half_even(db, frozen):
    """Satu-satunya angka yang berubah di golden: median tepat setengah sen → HALF_EVEN atas pecahan eksak."""
    from services.ai.agent import datasets

    async def go():
        await _build(db)
        res = await datasets.run(USER, DATASET_SPECS["ds_sales"])
        return {r["outlet_id"]: r for r in res["rows"]}

    rows = run(go())
    med = [v for k, v in rows["o-1"].items() if k.startswith("median")]
    assert med == [1_577_623.28]


# ── konsistensi koleksi sen, penjaga dataset, migrasi ──────────────────────────────────────────────────────────────
def _legacy(x):
    """Bentuk dokumen sebelum konversi: tanpa `*_sen` & tanda versi (rekursif)."""
    if isinstance(x, dict):
        return {k: _legacy(v) for k, v in x.items() if not (k.endswith("_sen") or k == "_money_v")}
    return [_legacy(v) for v in x] if isinstance(x, list) else x


async def _money_clean(db, need=()) -> None:
    """Semua dokumen koleksi MONEY_SPEC bertanda versi & `*_sen` = cermin rupiah (invarian harian `money_mirror`)."""
    from services._money.migrate import mirror_report
    from services._money.spec import MONEY_SPEC
    rep = await mirror_report()
    assert not any(rep.values()), rep
    for coll, spec in MONEY_SPEC.items():
        assert await db[coll].count_documents({"_money_v": {"$ne": spec.version}}) == 0, coll
    for coll in need:
        assert await db[coll].count_documents({}) > 0, coll


def test_f7b_all_producers_and_readers_leave_sen_consistent(db, frozen):
    """Setelah semua produsen + pembaca F7b (termasuk log forecast guard) jalan: setiap koleksi sen konsisten."""
    async def go():
        ctx = await _build(db)
        await _readers(db, ctx)
        await _money_clean(db, need=("forecast_guard_logs", "daily_sales", "purchase_orders", "goods_receipts"))
        logs = await db.forecast_guard_logs.find({}, {"_id": 0}).to_list(10)
        assert {d["amount_sen"] for d in logs} == {765432155, 123456789}
        assert all(isinstance(d["projected_sen"], int) and d["_money_v"] == 1 for d in logs)

    run(go())


def test_f7b_migration_backfills_legacy_docs_then_readers_equal_golden(db, frozen):
    """§3: dokumen produsen yang dibuang `*_sen`-nya (bentuk lama, termasuk forecast_guard_logs) → `migrate_all()`
    mengisi ulang PERSIS nilai yang ditulis produsen; pembaca F7b = golden; forecast guard sama sebelum/sesudah."""
    from services import forecast_guard_service as fg
    from services._money.migrate import migrate_all
    from services._money.spec import MONEY_SPEC

    async def go():
        ctx = await _build(db)
        v = await fg.check_expense(amount=7_654_321.55, outlet_id="o-1")
        await fg.log_verdict(verdict={**v, "severity": "mild"}, source_type="petty_cash", source_id="pc-x",
                             user_id=A["id"])
        fg_before = await fg.activity_summary(days=7)
        before = {}
        for coll in MONEY_SPEC:
            async for d in db[coll].find({}):
                before[(coll, d["_id"])] = d
                await db[coll].replace_one({"_id": d["_id"]}, _legacy(d))
        out = await migrate_all()
        assert out["forecast_guard_logs"]["changed"] == 1
        for (coll, _id), d in before.items():
            got = await db[coll].find_one({"_id": _id})
            assert {k: x for k, x in got.items() if not (k.endswith("_sen") and x is None)} == \
                {k: x for k, x in d.items() if not (k.endswith("_sen") and x is None)}, (coll, d.get("id"))
        assert await fg.activity_summary(days=7) == fg_before
        await db.forecast_guard_logs.delete_many({})
        assert {k: _fingerprint(x) for k, x in (await _readers(db, ctx)).items()} == {**GOLDEN, **_SESUDAH}
        await _money_clean(db)

    run(go())


def test_f7b_dataset_money_fields_guard():
    """Setiap field dataset AI yang menunjuk field MONEY_SPEC bertipe "money" (dibaca dari `*_sen`) — dan sebaliknya,
    "money" hanya untuk field MONEY_SPEC. Field turunan bernilai uang terdaftar di `money_computed`."""
    from services._money.spec import MONEY_SPEC
    from services.ai.agent.datasets import DATASETS
    seen = 0
    for d in DATASETS.values():
        spec = MONEY_SPEC.get(d.collection)
        money_paths = set(spec.fields()) if spec else set()
        for name, f in d.fields.items():
            if f.path in money_paths:
                assert f.type == "money", (d.id, name, f.path)
                seen += 1
            elif f.type == "money":
                pytest.fail(f"{d.id}.{name}: {f.path} bertipe money tetapi tidak di MONEY_SPEC[{d.collection}]")
        assert set(d.money_computed) <= set(d.computed), d.id
    assert seen >= 50


def test_f7b_dataset_reads_sen_not_mirror_and_money_filters(db, frozen):
    """Agregat & filter dataset memakai `*_sen` (cermin rupiah diubah → hasil tetap mengikuti sen); batas filter
    pecahan sen: gt/lte FLOOR, gte/lt CEILING, eq/in hanya nilai sen tepat."""
    from services.ai.agent import datasets
    from services.ai.agent.datasets import _ANY, _NEVER, _money_cond

    assert _money_cond("gt", 1_500_000.049) == {"$gt": 150_000_004}
    assert _money_cond("lte", 1_500_000.049) == {"$lte": 150_000_004}
    assert _money_cond("gte", 1_500_000.041) == {"$gte": 150_000_005}
    assert _money_cond("lt", 1_500_000.041) == {"$lt": 150_000_005}
    assert _money_cond("eq", "1500000.05") == 150_000_005
    assert _money_cond("eq", 1.005) is _NEVER and _money_cond("ne", 1.005) is _ANY
    assert _money_cond("in", [1, 1.005, "2.5"]) == {"$in": [100, 250]}

    async def go():
        await _build(db)
        spec = {"dataset": "sales_daily", "group_by": ["outlet_id"],
                "metrics": [{"fn": "sum", "field": "grand_total"}, {"fn": "count"}]}
        first = await datasets.run(USER, spec)
        await db.daily_sales.update_many({}, {"$set": {"grand_total": 1.0}})     # cermin rusak: sen tetap sumber
        assert await datasets.run(USER, spec) == first
        eq = await datasets.run(USER, {"dataset": "sales_daily", "group_by": ["outlet_id"],
                                       "filters": [{"field": "grand_total", "op": "eq", "value": 1_500_000.05}],
                                       "metrics": [{"fn": "count"}]})
        assert [r["count"] for r in eq["rows"]] == [1]
        gt = await datasets.run(USER, {"dataset": "sales_daily", "group_by": ["outlet_id"],
                                       "filters": [{"field": "grand_total", "op": "gt", "value": 1_500_000.049},
                                                   {"field": "outlet_id", "op": "eq", "value": "o-1"}],
                                       "metrics": [{"fn": "count"}]})
        assert [r["count"] for r in gt["rows"]] == [3]

    run(go())


def test_f7b_forecast_guard_logs_api_rupiah_and_amount_validation(db, frozen):
    """Log forecast guard: tulis-ganda + tanda, respons tanpa `*_sen`; nominal > 2 desimal dibulatkan HALF_UP sekali,
    teks bukan angka → 400 (dulu float() → 500)."""
    from core.exceptions import ValidationError
    from services import forecast_guard_service as fg

    async def go():
        v = await fg.check_expense(amount="1000.005", outlet_id="o-1")
        assert v["amount"] == 1000.01
        logged = await fg.log_verdict(verdict={**v, "severity": "mild"}, source_type="petty_cash", source_id="pc-9",
                                      user_id=A["id"])
        raw = await db.forecast_guard_logs.find_one({"source_id": "pc-9"}, {"_id": 0})
        assert (raw["amount_sen"], raw["_money_v"]) == (100001, 1)
        for out in (logged, await fg.get_verdict_for_source("petty_cash", "pc-9"), *(await fg.list_logs())):
            assert out and not [k for k in out if k.endswith("_sen") or k == "_money_v"], out
        with pytest.raises(ValidationError):
            await fg.check_expense(amount="seratus ribu", outlet_id="o-1")

    run(go())


# ── penulis generik ────────────────────────────────────────────────────────────────────────────────────────────────
def test_f7b_generic_master_writers_never_target_sen_collections():
    """Impor Excel master, route master generik, Data Steward & target master Impor Cerdas hanya menulis koleksi master
    — tidak satu pun di MONEY_SPEC (koleksi sen hanya ditulis produsen domain dengan `dual`)."""
    from routers.master import _ENTITIES
    from services._money.spec import MONEY_SPEC
    from services.ai_steward.duplicates import _ENTITY
    from services.excel_import_service import ENTITY_CONFIGS
    targets = ({c["collection"] for c in ENTITY_CONFIGS.values()} | {c["col"] for c in _ENTITIES.values()}
               | set(_ENTITY.values()) | {"items", "vendors", "ar_customers"})
    assert not targets & set(MONEY_SPEC), targets & set(MONEY_SPEC)


@pytest.fixture()
def si_db(monkeypatch, tmp_path):
    from tests import test_smart_import_records as sir
    return sir.db.__wrapped__(monkeypatch, tmp_path)


@pytest.mark.parametrize("name", ["test_master_items_vendors_customers", "test_purchases_opname_and_budget",
                                  "test_opening_stock_per_batch", "test_opening_balances_gl_ap_ar_stock"])
def test_f7b_smart_import_record_targets_write_sen_complete(si_db, name):
    """Setiap target Impor Cerdas (commit nyata) → koleksi sen yang tersentuh bertanda & `*_sen` = cermin."""
    from tests import test_smart_import_records as sir
    getattr(sir, name)(si_db)
    need = {"test_purchases_opname_and_budget": ("opname_sessions",),
            "test_opening_balances_gl_ap_ar_stock": ("journal_entries", "ap_ledgers", "ar_invoices")}.get(name, ())
    run(_money_clean(si_db, need=need))


def test_f7b_data_management_import_recomputes_sen_or_rejects(db, frozen):
    """Impor JSON Data Management ke koleksi sen (yang tidak legal hold): `*_sen` + tanda dihitung ulang dari cermin
    rupiah (berkas lama tanpa sen / sen palsu), merge parsial menjaga sen field lain; nominal tak terbaca → 422 dan
    koleksi tidak diubah."""
    from core.collections import LEGAL_HOLD
    from core.exceptions import ValidationError
    from routers.data_management import serialize_doc
    from services import data_management_service as dm
    from services._money.spec import MONEY_SPEC

    async def go():
        await _build(db)
        open_colls = [c for c in MONEY_SPEC if c not in LEGAL_HOLD and await db[c].count_documents({})]
        assert {"cash_accounts", "sales_lines", "urgent_purchases"} <= set(open_colls), open_colls
        for coll in open_colls:
            orig = {d["id"]: d async for d in db[coll].find({}, {"_id": 0})}
            records = [_legacy(serialize_doc(d)) for d in orig.values()]       # berkas lama: tanpa *_sen
            records[0] = {**records[0], **{f"{f}_sen": 1 for f in MONEY_SPEC[coll].scalars}}   # sen palsu diabaikan
            await dm.replace_all(db, coll, records)
            for d in await db[coll].find({}, {"_id": 0}).to_list(None):
                assert {k: v for k, v in d.items() if k.endswith("_sen") or k == "_money_v"} == \
                    {k: v for k, v in orig[d["id"]].items() if k.endswith("_sen") or k == "_money_v"}, (coll, d["id"])
        await _money_clean(db)
        acc = await db.cash_accounts.find_one({}, {"_id": 0})
        await dm.merge_by_id(db, "cash_accounts", [{"id": acc["id"], "current_balance": 123.45}])
        got = await db.cash_accounts.find_one({"id": acc["id"]}, {"_id": 0})
        assert (got["current_balance_sen"], got["opening_balance_sen"]) == (12345, acc["opening_balance_sen"])
        await _money_clean(db)
        n = await db.sales_lines.count_documents({})
        with pytest.raises(ValidationError):
            await dm.replace_all(db, "sales_lines", [{"id": "sx", "item_name": "X", "price": "seratus", "amount": 1}])
        with pytest.raises(ValidationError):
            await dm.merge_by_id(db, "sales_lines", [{"id": "sx", "amount": "1.2.3"}])
        assert await db.sales_lines.count_documents({}) == n and n > 0

    run(go())
