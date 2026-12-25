"""P3 / F7a (ADR-0012, docs/money/RENCANA_INTEGER_SEN.md §6 F7): laporan GL/keuangan & turunan keuangan → aritmetika sen.

- Golden: dunia data fase F1–F5 dibangun lewat produsen asli (builder tes fase itu dipakai ulang), lalu pembaca yang
  BELUM dicakup golden F1–F6 (Excel TB/jurnal/P&L Group/AP aging/write-off/payroll/PR, ringkasan AP eksekutif, drill-down
  brand & brand mix, beranda eksekutif, pivot & report builder, scorecard vendor, budget vs actual, cek tutup buku,
  invarian GL, workboard pengadaan, antrean persetujuan, ringkasan rekon bank, jurnal turunan) dibandingkan dengan
  sidik angka dari kode SEBELUM konversi F7a — angka rupiah identik (dibulatkan ke sen untuk membuang derau float lama).
- Snapshot posisi kas (`cash_balance_snapshots`) ditulis-ganda `balance_sen` + cermin; migrasi dokumen lama persis.
Tanpa jaringan (mongomock).
"""
import asyncio
import hashlib
import io
import json
import os
import secrets
from datetime import datetime
from zoneinfo import ZoneInfo

import mongomock_motor
import pytest

from core import db as core_db

FROZEN = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("Asia/Jakarta"))


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_money_f7a"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


@pytest.fixture()
def frozen(monkeypatch):
    from core import clock
    from services import cash_position_service

    class _Dt(datetime):
        @classmethod
        def now(cls, tz=None):
            return FROZEN.astimezone(tz) if tz else FROZEN.replace(tzinfo=None)

    monkeypatch.setattr(clock, "now_local", lambda: FROZEN.astimezone(clock.TZ))
    monkeypatch.setattr(cash_position_service, "datetime", _Dt)
    # procurement_workboard_service: jendela hari kini dari core.clock.days_ago_str (now_local dibekukan di atas)
    return FROZEN


_SKIP_KEYS = {"ms", "duration_ms", "generated_at", "as_of", "ran_at", "rev", "schema_version", "days_overdue",
              "age_days", "age_hours", "sla_hours", "hours_left", "due_in_hours", "overdue_hours", "computed_at"}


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


def _xlsx(wb) -> list:
    """Angka sel workbook (openpyxl Workbook atau bytes .xlsx), urut lembar/baris/kolom."""
    if isinstance(wb, (bytes, bytearray)):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(wb))
    if isinstance(wb, tuple):
        wb = wb[0]
    return [c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row
            if isinstance(c.value, (int, float)) and not isinstance(c.value, bool)]


async def _je_lines(db) -> list:
    """Baris jurnal posted (sumber, akun, Dr, Cr) — jurnal turunan (`services/_journal/*`) tidak boleh berubah."""
    out = []
    async for j in db.journal_entries.find({"status": "posted"}, {"_id": 0, "source_type": 1, "lines": 1}):
        for ln in j.get("lines") or []:
            out.append([j.get("source_type") or "", ln.get("coa_code") or "", ln.get("dr") or 0, ln.get("cr") or 0])
    return sorted(out, key=str)


def _check(got: dict, golden: dict):
    if os.environ.get("P3_GOLDEN_PRINT"):
        print("GOLDEN = " + json.dumps(got, indent=1, sort_keys=True))
    for k in sorted(set(got) | set(golden)):
        assert got.get(k) == golden.get(k), k


def _bva_lama(r: dict) -> dict:
    """Budget vs Actual dengan `total_*` rumus lama (pendapatan + biaya), tanpa `summary` — M-024 mengubah total menjadi
    laba; sidik angka di bawah membuktikan semua angka LAIN tidak berubah (total baru: tests/test_uat_f.py)."""
    if "outlets" in r:
        out = [{**_bva_lama(o), "achievement_pct": None} for o in r["outlets"]]
        for o in out:
            o["achievement_pct"] = round(o["total_actual"] / o["total_budget"] * 100, 1) if o["total_budget"] else None
        return {**r, "outlets": out}
    base = [c for c in r["category_rollup"] if not c.get("derived")]
    lama = {f"total_{k}": round(sum(c[k] for c in base), 2) for k in ("budget", "actual", "variance")}
    return {**{k: v for k, v in r.items() if k not in ("summary", "budget_count")}, **lama}


async def _rb_lama(dims: list, metrics: list) -> dict:
    """Pembuat laporan dengan laba kotor rumus lama (penjualan kotor laporan harian − HPP). Uji layar 2026-12 mengubahnya
    menjadi pendapatan − HPP buku besar (tests/test_uat_s.py); sidik di bawah membuktikan semua angka LAIN tetap."""
    from services._reports_analytics.report_builder import report_builder
    r = await report_builder(dimensions=dims, metrics=[m for m in dict.fromkeys([*metrics, "cogs"]) if m != "gross_profit"])
    for row in (*r["rows"], r["totals"]):
        row["gross_profit"] = round(row["sales"] - row["cogs"], 2)
        for extra in {"cogs"} - set(metrics):
            row.pop(extra)
    return r


# ─────────────────────────── dunia GL (builder F1: jurnal, pembalik, berulang, aset) ───────────────────────────
def _home_lama(h: dict) -> dict:
    """Bentuk lama (sebelum M-061: `sales_today` None + jumlah toko melapor) supaya golden membuktikan angka lain tetap."""
    from tests.test_p3_money_f3 import kpis_lama
    return {**h, "summary": kpis_lama(h["summary"])}


async def _gl_readers(db, ctx) -> dict:
    from services import data_invariants as di
    from services._budget.crud import create_budget
    from services._budget.vs_actual import vs_actual, vs_actual_multi_outlet
    from services._period.checks import closing_checks
    from services._reports_analytics.pivot import pivot_matrix
    from services._reports_analytics.report_builder import report_builder
    from services._reports_excel_finance.journal import generate_journal_ledger_excel
    from services._reports_excel_finance.pl_group import generate_pl_group_excel
    from services._reports_excel_finance.trial_balance import generate_trial_balance_excel
    from services.executive_service import executive_home
    coa, d = ctx["coa"], ctx["d"]
    b = await create_budget({"name": "Budget Des", "period": d["P"], "outlet_id": "o-1", "brand_id": "b-1",
                             "scope": "outlet", "lines": [
                                 {"coa_id": coa["4001"], "amount": 1_500_000.33},
                                 {"coa_id": coa["4002"], "amount": "750000.17"},
                                 {"coa_id": coa["5001"], "amount": 925_000.05},
                                 {"coa_id": coa["5301"], "amount": 3_000_000.5},
                                 {"coa_id": coa["5304"], "amount": 400_000.01, "monthly_amounts": {d["P"]: 410_000.11}}]},
                            user_id="sys")
    return {
        "tb_xlsx": _xlsx(await generate_trial_balance_excel(period=d["P"])),
        "tb_xlsx_prev": _xlsx(await generate_trial_balance_excel(period=d["Pp"], dim_outlet="o-2")),
        "journal_xlsx": _xlsx(await generate_journal_ledger_excel(period_from=d["Pp2"], period_to=d["P"])),
        "pl_group_xlsx": _xlsx(await generate_pl_group_excel(period_from=d["Pp2"], period_to=d["P"])),
        "checks": await closing_checks(d["Pp"]),
        "budget": b,
        "vs_actual": _bva_lama(await vs_actual(d["P"], outlet_id="o-1")),
        "vs_actual_brand": _bva_lama(await vs_actual(d["P"], brand_id="b-1", scope="brand")),
        "vs_actual_multi": _bva_lama(await vs_actual_multi_outlet(d["P"])),
        "rb_cogs": await _rb_lama(["outlet", "month"], ["cogs", "gross_profit", "sales"]),
        "pivot_cogs": await pivot_matrix(dim_x="month", dim_y="outlet", metric="cogs"),
        "inv_tb": await di._check_tb(),
        "inv_fa": await di._check_fixed_asset(),
        "exec_home": _home_lama(await executive_home()),
        "je": await _je_lines(ctx["db"]),
    }


GOLDEN_GL: dict = {   # sidik angka kode SEBELUM konversi F7a (p3-f4 e4c5dfe, jam beku), P3_GOLDEN_PRINT=1
    "budget": "6:6985001.17:76656c22b7acb02b",
    # M-044 (sengaja): daftar cek digabung dengan kartu Kesiapan (16 cek, `count`/`amount` + ringkasan per status), jadi
    # banyaknya angka berubah; angka cek yang sudah ada dibandingkan di F7b `close`. Dulu "10:2.0:fd8e6ffa08bcf03b".
    # Bertambah satu cek (pengajuan jurnal yang belum diposting, tests/test_uat_o.py): 0 temuan, ringkasan ok +1.
    "checks": "22:25.0:9ac3406ddf31eab4",
    "exec_home": "11:0.0:027f28a9324b75b0",
    "inv_fa": "6:1200004.0:445df7a75ab20855",
    "inv_tb": "1:0.0:37aed087d1cfac1a",
    "je": "110:85702528.06:3984a0f1d52dc182",
    "journal_xlsx": "56:104378382.12:fb9104e83c204c3d",
    "pivot_cogs": "12:7482222.4:2aebdbea28eb6a76",
    "pl_group_xlsx": "64:51350999.03:5f5f1b5581737eb1",
    "rb_cogs": "16:4.0:4e88d5d2100e6894",
    "tb_xlsx": "72:87882231.72:3e2313c21b906e83",
    # M-498 (sengaja): penyusutan aset Toko 2 (100.000) kini masuk TB toko itu — 4 kolom × 2 akun, +400.000. Dulu masuk
    # Pusat: "40:17887657.84:c5c4ca49f0a1642c". TB Group (`tb_xlsx`) tidak berubah.
    "tb_xlsx_prev": "48:18287657.84:97c51f33cfa94d39",
    # M-498 (sengaja): beban penyusutan (6101) & rugi pelepasan (6510) aset kini ada di toko/brand asetnya, dulu Pusat:
    # "27:27027028.08:a2847142fe5ff587", "33:27527026.94:2e6881db0fba09fc", "39:23759189.96:4438a3b8eb57904c".
    "vs_actual": "33:27827028.08:673452fc4a8c43e7",
    "vs_actual_brand": "42:29327025.44:cfd1c2684e4d1a65",
    "vs_actual_multi": "45:24359189.96:25e930e861d547f5",
}
# Keputusan pemilik 2026-12-25 (paket F): cek tutup buku +1 (opname, M-030), revenue & laba kotor dari Laba Rugi (M-042).
# `checks`: Toko 2 berjualan dan punya jurnal HPP lain tetapi tidak pernah opname, jadi kini ikut ditandai (M-030, dulu 26.0).
GOLDEN_GL.update({
    "checks": "23:28.0:f7ca3ca0e46cffc9",
    "rb_cogs": "16:18350354.72:67560a1d05e0c2c9",
    "exec_home": "17:7756757.01:a672c6c317713874",
})


def test_f7a_golden_gl_reports_identical(db, frozen):
    """Excel TB/jurnal/P&L Group, cek tutup buku, budget vs actual, report builder/pivot COGS, invarian GL & aset."""
    from tests import test_p3_money_f1 as f1

    async def go():
        ctx = await f1._build(db)
        ctx["db"] = db
        return {k: _fingerprint(v) for k, v in (await _gl_readers(db, ctx)).items()}

    _check(run(go()), GOLDEN_GL)


# ─────────────────────────── dunia AR/AP/payment (builder F2) ───────────────────────────
async def _arap_readers(db, ctx) -> dict:
    from services import excel_reports_service as xr, payment_service as ps
    from services._approval.evaluator import compute_amount
    from services._exec_drilldown.ap_aging import ap_aging_summary
    from services._finance.home import finance_home
    from services._reports_analytics.report_builder import report_builder
    from services._reports_analytics.vendor_scorecard import vendor_scorecard
    from services._reports_excel_finance.ap_aging import generate_ap_aging_excel
    draft = await ps.create_payment({"payee_type": "vendor", "payee_id": "v-1", "amount": 77_777.77,
                                     "description": "Menunggu", "gl_debit_id": ctx["coa"]["5304"],
                                     "bank_account_id": ctx["bank"]["id"], "wh_type": "pph23", "wh_rate": 2},
                                    user=f2_user("a"))
    await ps.submit_payment(draft["id"], user=f2_user("a"))
    return {
        "ap_xlsx": _xlsx(await generate_ap_aging_excel(as_of_date="2026-12-13")),
        "exec_ap": await ap_aging_summary(as_of="2026-12-13"),
        "home": await finance_home(),
        "ar_wo_xlsx": _xlsx(await xr.generate_ar_writeoff_xlsx()),
        "approval_amount": [compute_amount("payment_request", p) for p in (await ps.list_payments())[0]],
        "rb_ap": await report_builder(dimensions=["vendor"], metrics=["ap_exposure", "purchase_value", "gr_count"]),
        "scorecard": await vendor_scorecard(),
        "je": await _je_lines(db),
    }


def f2_user(code: str) -> dict:
    from tests import test_p3_money_f2 as f2
    return f2._user(code)


GOLDEN_ARAP: dict = {   # sidik angka kode SEBELUM konversi F7a (p3-f4 e4c5dfe, jam beku), P3_GOLDEN_PRINT=1
    # M-465 / N1-06 (sengaja): rincian per invoice kini bernominal + baris TOTAL — selisih = 2 × Rp 229.400,24 (= `ap_sub`
    # F2). Dulu semua Amount 0: "16:917621.96:b71819ec367feae9".
    "ap_xlsx": "17:1376422.44:da982115cf6e7216",
    "approval_amount": "7:2682347.06:257f7359a8b38ea9",
    "ar_wo_xlsx": "3:300002.0:72f5ca4042d987db",
    "exec_ap": "19:917703.96:e3173eaffcc71815",
    # W2 (satu angka, satu fungsi): piutang terbuka Finance Home = saldo buku pembantu AR — invoice DRAFT INV-2026-00004
    # (Rp 99,99, belum dijurnal ke piutang) tidak lagi ikut; dulu "9:278163.18:8e3d21b63e7875a0".
    "home": "9:278063.19:6bb96959cd520579",
    "je": "48:4280488.58:b07e2a2833916c54",
    # Uji GKM-12 (sengaja): AP Exposure = sisa hutang di buku pembantu AP (Rp 229.400,24 = AP Aging `exec_ap`), termasuk
    # hutang tanpa GR; dulu nilai GR: "7:1132002.46:63fc0d485343782c".
    "rb_ap": "7:1124803.46:698871aee2d6ec72",
    "scorecard": "0:0:4f53cda18c2baa0c",
}
# Keputusan pemilik 2026-12-25 (paket F): revenue bulan ini = Laba Rugi (M-042).
GOLDEN_ARAP.update({
    "home": "9:600705.15:b4db996a0cd4a43b",
})


def test_f7a_golden_ar_ap_reports_identical(db, frozen):
    """Excel AP aging & write-off AR, ringkasan AP eksekutif, beranda Finance ber-AP, antrean persetujuan (nominal),
    report builder AP, scorecard vendor, jurnal turunan Payment/PPh."""
    from tests import test_p3_money_f2 as f2

    async def go():
        ctx = await f2._build(db)
        return {k: _fingerprint(v) for k, v in (await _arap_readers(db, ctx)).items()}

    _check(run(go()), GOLDEN_ARAP)


# ─────────────────────────── dunia penjualan & kas (builder F3) ───────────────────────────
def _brand_lama(d: dict) -> dict:
    """Keputusan pemilik 2026-12-23: `revenue_mtd` = revenue neto GL, penjualan kotor pindah ke `gross_sales`. Dikembalikan ke
    bentuk lama supaya golden tetap membuktikan SEMUA angka lain (dan penjualan kotornya) tidak berubah."""
    k = dict(d["kpis"])
    assert k["revenue_mtd"] == d["cost_structure"]["revenue"]
    k["revenue_mtd"] = k.pop("gross_sales")
    # K2-22 (uji pemilik 2026-12): hari tanpa laporan kini None di tren, dulu 0
    trends = {**d["trends"], "series": [{**s, "daily": [v or 0.0 for v in s["daily"]]} for s in d["trends"]["series"]]}
    return {**d, "kpis": k, "trends": trends}


async def _sales_readers(db, ctx) -> dict:
    from services import cash_position_service as cps, outlet_service as os_
    from services._bank_recon.session_extras import get_summary
    from services._exec_drilldown.brand_drilldown import brand_drilldown
    from services._exec_drilldown.brand_mix import brand_mix
    from services._reports_analytics.pivot import pivot_matrix
    from services._reports_analytics.report_builder import report_builder
    from services.executive_service import executive_home
    period = ctx["period"]
    prev = f"{int(period[:4]) - (period[5:] == '01'):04d}-{(int(period[5:]) - 2) % 12 + 1:02d}"
    await cps.daily_snapshot_all()
    return {
        "brand": _brand_lama(await brand_drilldown(brand_id="b-1", period=period)),
        "brand_prev": _brand_lama(await brand_drilldown(brand_id="b-1", period=prev)),
        "brand_mix": await brand_mix(period=period),
        "exec_home": _home_lama(await executive_home()),
        "pivot_sales": await pivot_matrix(dim_x="outlet", dim_y="month", metric="sales"),
        "rb_sales": await _rb_lama(["outlet"], ["sales", "transaction_count", "gross_profit"]),
        "recon_summary": await get_summary(ctx["session"]["id"]),
        "projection": await cps.project_position(days=10),
        "history": [h["balance"] for h in await cps.list_history(ctx["acc"]["id"], days=3)],
        "home_summary": await os_.home_summary({}, single=False, today="2026-12-13", yesterday="2026-12-12"),
        "je": await _je_lines(db),
    }


GOLDEN_SALES: dict = {   # sidik angka kode SEBELUM konversi F7a (p3-f4 e4c5dfe, jam beku), P3_GOLDEN_PRINT=1
    "brand": "83:38336990.75:a6f53a81f0311814",
    "brand_mix": "5:11110623.66:d9f80528aefcc3a2",
    "brand_prev": "79:18610711.91:1eb19f3eeae00364",
    "exec_home": "17:19421018.99:6697c6ede2670287",
    "history": "3:34691358.07:07bb4aae5b8aff7d",
    "home_summary": "10:4698712.36:900dfca48115d90e",   # + pending_reservation_count (0), incoming_transfer_count (0); angka lain sama
    "je": "68:29283499.3:e1975457fc954946",
    "pivot_sales": "9:28220987.52:870fbde6c9dc5345",
    # Diubah sengaja (UAT M-001): beban harian dipotong 10 kali (dulu 11, hari ini ikut) + field hutang telat (0 di dunia
    # uji ini). Selisih = 12 × beban harian saja. Lama: "40:159034006.15:b24bf379cc1abee9".
    "projection": "42:159264607.01:d9d174f4b6d05441",
    "rb_sales": "10:28221059.52:d1db3c75ea58da5f",
    "recon_summary": "9:2500056.0:904c332b15c5661c",
}
# Keputusan pemilik 2026-12-25 (paket F): revenue = Laba Rugi (M-042), ramalan kas dua garis (M-002).
GOLDEN_SALES.update({
    "brand": "82:37811890.75:ae8ced6ad23aa8ca",
    "brand_mix": "5:10740623.62:4c83baf098a177f3",
    "brand_prev": "78:18260611.91:1a99eb0d4948acad",
    "exec_home": "17:18691018.93:8b7c1f4dbfd953bc",
    "home_summary": "12:7402415.64:70e041b1f0a7b940",   # + total diterima (M-042) dan incoming_transfer_count (0, M-196)
    "pivot_sales": "9:27480987.44:a1babc4b440cae58",
    "projection": "69:92858706.2:42690ab010aae08e",
    "rb_sales": "10:27481059.44:671bebb223290c30",
})


def test_f7a_golden_sales_reports_identical(db, frozen):
    """Drill-down brand & brand mix, beranda eksekutif, pivot/report builder penjualan, ringkasan rekon bank,
    proyeksi kas & riwayat snapshot, ringkasan beranda toko, jurnal penjualan/kas kecil/urgent purchase."""
    from tests import test_p3_money_f3 as f3

    async def go():
        ctx = await f3._build(db)
        return {k: _fingerprint(v) for k, v in (await _sales_readers(db, ctx)).items()}

    _check(run(go()), GOLDEN_SALES)


# ─────────────────────────── dunia pengadaan (builder F4) ───────────────────────────
async def _f4_seed(mdb):
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    for c in ("PO", "GR", "OPN", "PR", "TRF", "ADJ", "DN"):
        if not await mdb.number_series.find_one({"code": c}):
            await mdb.number_series.insert_one({"id": "ns-" + c, "code": c, "format": c + "-{0000}", "padding": 4,
                                                "current_value": 0, "reset": "never", "deleted_at": None})
    for o in ("o1", "o2"):
        await mdb.outlets.insert_one({"id": o, "code": o.upper(), "name": f"Toko {o}", "active": True,
                                      "deleted_at": None})
    await mdb.vendors.insert_many([
        {"id": "v1", "code": "V1", "name": "PT Pemasok", "active": True, "deleted_at": None},
        {"id": "v2", "code": "V2", "name": "CV Sayur", "active": True, "deleted_at": None}])
    await mdb.items.insert_many([
        {"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True, "deleted_at": None},
        {"id": "minyak", "code": "MYK", "name": "Minyak", "unit_default": "l", "active": True, "deleted_at": None},
        {"id": "susu", "code": "SSU", "name": "Susu UHT", "unit_default": "l", "active": True, "deleted_at": None,
         "track_batch": True, "track_expiry": True}])
    await core_db.ensure_indexes()


async def _proc_readers(db) -> dict:
    from services import excel_reports_service as xr, kdo_bdo_service as kb, procurement_service as ps
    from services import procurement_workboard_service as wb
    from services._approval.queue import build_queue
    from services._reports_analytics.report_builder import report_builder
    from services._reports_analytics.vendor_scorecard import vendor_scorecard
    from services._approval.evaluator import compute_amount
    from services._approval.queue import legacy_amount
    from services._outlet_budget import crud as ob
    from tests.test_p3_money_f4 import A
    await ob.set_budget({"period_type": "monthly", "period_key": "2026-12", "period_start": "2026-12-01",
                         "period_end": "2026-12-31", "outlet_id": "o1", "kdo_budget": 900_000.1,
                         "fdo_budget": 500_000.05, "bdo_budget": 250_000.25}, user=A)
    pr = await ps.create_pr({"outlet_id": "o1", "source": "kdo", "lines": [
        {"item_id": "beras", "item_name": "Beras", "qty": 2.5, "unit": "kg", "est_cost": 13_333.33},
        {"item_id": "minyak", "item_name": "Minyak", "qty": 3, "unit": "l", "unit_cost": 21_999.99}]}, user=A)
    kdo = [kb.normalize(o) async for o in kb.iter_orders(kinds=["kdo"])]
    return {
        "workboard": await wb.get_workboard(),
        "scorecard": await vendor_scorecard(),
        "scorecard_v1": await vendor_scorecard(vendor_id="v1"),
        "rb_proc": await report_builder(dimensions=["vendor", "outlet"], metrics=["purchase_value", "ap_exposure",
                                                                                   "po_count"]),
        "pr_xlsx": _xlsx(await xr.generate_pr_xlsx()),
        "queue": [{k: q.get(k) for k in ("entity_type", "amount")} for q in await build_queue(None)],
        "approval_amount": [[compute_amount(et, d), legacy_amount(et, d)] for et, coll in (
            ("purchase_request", "purchase_requests"), ("purchase_order", "purchase_orders"),
            ("stock_adjustment", "adjustments")) async for d in db[coll].find({}, {"_id": 0})],
        "kdo": [{k: o.get(k) for k in ("est_total",)} for o in kdo],
        "je": await _je_lines(db),
    }


GOLDEN_PROC: dict = {   # sidik angka kode SEBELUM konversi F7a (p3-f4 e4c5dfe, jam beku), P3_GOLDEN_PRINT=1
    # PERBEDAAN DISENGAJA (drift float ≤ 1 sen per angka, lihat test_f7a_pr_estimate_half_sen): PR uji berisi
    # 2,5 kg × 13.333,33 = 33.333,325 dan total 99.333,295 — tepat setengah sen. Float lama menyimpannya 33333.324999…
    # / 99333.294999… sehingga round() turun (.32/.29); estimasi sen (Σ eksak → HALF_UP sekali) naik (.33/.30).
    # Sebelum: approval_amount 6:896256.77, kdo 1:99333.29, queue 1:33333.32, workboard 12:387968.84 (+1 sen tiap
    # nilai setengah-sen: approval 2 nilai, kdo/queue/workboard 1 nilai). Kunci lain identik.
    # Uji layar 2026-12 (paket B): baris PR yang hanya berisi `unit_cost` kini ikut menyimpan `est_cost` (3 × 21.999,99 =
    # 65.999,97 yang dulu terbaca 0 di layar PR). Dulu "6:896256.79:08c6bdc088289f47".
    "approval_amount": "6:962256.76:6f19050722460601",
    "je": "54:2569701.48:b758966ba5e89825",
    "kdo": "1:99333.3:c41e2ccfd4a1d38d",
    "pr_xlsx": "2:3.0:96314fde454a591c",
    "queue": "1:99333.3:c41e2ccfd4a1d38d",   # + 65.999,97 yang sama (baris PR ber-`unit_cost`)
    # Uji GKM-12 (sengaja): AP Exposure dari buku pembantu AP; dulu nilai GR: "13:3404343.56:9d73ea8957c5fedc".
    "rb_proc": "13:3274343.66:793d9bf6670a4e06",
    "scorecard": "12:953740.95:cb558f4adfdbc597",
    "scorecard_v1": "25:1696860.2:5e7bca80d8cbc963",
    "workboard": "12:453968.82:00d8c03ce680320e",   # + 65.999,97 yang sama
}


def test_f7a_golden_procurement_reports_identical(db, frozen):
    """Workboard pengadaan, scorecard vendor, report builder pembelian, Excel PR, antrean persetujuan PR (nominal),
    estimasi KDO, jurnal GR/transfer/opname."""
    from tests import test_p3_money_f4 as f4

    async def go():
        await _f4_seed(db)
        await f4._build(db)
        return {k: _fingerprint(v) for k, v in (await _proc_readers(db)).items()}

    _check(run(go()), GOLDEN_PROC)


# ─────────────────────────── dunia payroll (builder F5) ───────────────────────────
GOLDEN_PAYROLL: dict = {   # sidik angka kode SEBELUM konversi F7a (p3-f4 e4c5dfe, jam beku), P3_GOLDEN_PRINT=1
    "je": "50:136200273.26:e02c8430b328335e",
    "payroll_xlsx": "17:206419893.72:c59616ce5e2ef6eb",
    "payroll_xlsx_nov": "10:104229429.38:682d2d8953dd44ad",
}


def test_f7a_golden_payroll_exports_identical(db, frozen):
    """Excel payroll (total gross/BPJS/PPh 21/take home) & jurnal payroll/insentif/service charge/kasbon."""
    from services import excel_reports_service as xr
    from tests import test_p3_money_f5 as f5

    async def go():
        await f5._payroll_world(db)
        return {"payroll_xlsx": _fingerprint(_xlsx(await xr.generate_payroll_xlsx())),
                "payroll_xlsx_nov": _fingerprint(_xlsx(await xr.generate_payroll_xlsx(period="2026-11"))),
                "je": _fingerprint(await _je_lines(db))}

    _check(run(go()), GOLDEN_PAYROLL)


def test_f7a_pr_estimate_half_sen():
    """Estimasi PR (penjaga anggaran, tier persetujuan, KDO, workboard) = Σ qty × harga satuan EKSAK, dibulatkan sekali
    HALF_UP — nilai tepat setengah sen naik (float lama turun karena 33333.325 tersimpan 33333.324999…)."""
    from services._approval.evaluator import _tier_for_amount, compute_amount, compute_amount_sen
    from services._approval.queue import legacy_amount
    from services._outlet_budget._common import pr_estimate_sen
    lines = [{"qty": 2.5, "est_cost": 13_333.33}, {"qty": 3, "unit_cost": 21_999.99}]
    assert round(2.5 * 13_333.33, 2) == 33_333.32            # perilaku float lama (bukan HALF_UP)
    assert pr_estimate_sen(lines) == 9_933_330               # 99.333,295 → 99.333,30
    assert pr_estimate_sen(lines, price_keys=("est_cost",)) == 3_333_333
    assert compute_amount("purchase_request", {"lines": lines}) == 99_333.30
    assert legacy_amount("purchase_request", {"lines": lines}) == 33_333.33
    # harga per satuan < 1 sen (per gram) tidak dibulatkan per baris
    assert pr_estimate_sen([{"qty": 1500, "unit_cost": 0.125}, {"qty": 3, "unit_cost": 0.333}]) == 18_850
    # cadangan harga acuan hanya untuk baris berharga 0; teks/None tidak melempar (pola `float(x or 0)` lama)
    assert pr_estimate_sen([{"qty": 2, "item_id": "x"}, {"qty": None, "unit_cost": 5}],
                           fallback_price=lambda ln: 1_000.5) == 200_100
    # kasbon: principal (sen didahulukan), cadangan amount lama
    assert compute_amount_sen("employee_advance", {"principal": 0, "amount": 1_250.5}) == 125_050
    assert compute_amount_sen("employee_advance", {"principal_sen": 99, "principal": 0.99}) == 99
    assert compute_amount_sen("payment_request", {"amount": 10.0}, amount_field="amount_sen") == 1_000  # field kosong
    assert compute_amount_sen("payment_request", {"amount_sen": 7}, amount_field="amount_sen") == 7
    # tier: batas [min, max) dibandingkan dalam sen
    wf = {"rule_data": {"tiers": [{"id": "a", "min_amount": 0, "max_amount": 1_000_000},
                                  {"id": "b", "min_amount": 1_000_000, "max_amount": None}]}}
    assert _tier_for_amount(wf, 999_999.99)["id"] == "a"
    assert _tier_for_amount(wf, 1_000_000)["id"] == "b"
    assert _tier_for_amount(wf, 999_999.995)["id"] == "b"    # sampel dibulatkan ke sen dulu (HALF_UP)


def test_f7a_cash_snapshots_dual_written_and_migrated(db, frozen):
    """`cash_balance_snapshots` (koleksi F7a): produsen (buat rekening, catat saldo, snapshot harian) menulis
    `balance_sen`/`delta_sen` + tanda versi — `verify` bersih tanpa backfill. Dokumen lama tanpa `_sen` →
    `migrate_all()` mengisi PERSIS; riwayat saldo & proyeksi kas identik; jalan kedua tidak mengubah apa pun."""
    from core.money import cents_to_float
    from services import cash_position_service as cps
    from services._money.migrate import migrate_all, verify
    from services._money.spec import MONEY_SPEC
    from tests import test_p3_money_f3 as f3
    spec = MONEY_SPEC["cash_balance_snapshots"]

    async def go():
        ctx = await f3._build(db)
        await cps.daily_snapshot_all()
        r = await verify("cash_balance_snapshots", spec)
        assert r["scanned"] > 0 and (r["unmarked"], r["mismatch"]) == (0, 0), r
        docs = await db.cash_balance_snapshots.find({}).to_list(None)
        assert all(isinstance(d["balance_sen"], int) and d["balance"] == cents_to_float(d["balance_sen"])
                   and isinstance(d["delta_sen"], int) for d in docs)
        assert any(d["delta_sen"] for d in docs)                       # update_balance: delta = saldo baru − lama
        hist = await cps.list_history(ctx["acc"]["id"], days=3)
        proj = await cps.project_position(days=10)
        for d in docs:
            await db.cash_balance_snapshots.replace_one(
                {"_id": d["_id"]}, {k: v for k, v in d.items() if not (k.endswith("_sen") or k == "_money_v")})
        out = await migrate_all()
        assert out["cash_balance_snapshots"]["changed"] == len(docs), out["cash_balance_snapshots"]
        for d in docs:
            assert await db.cash_balance_snapshots.find_one({"_id": d["_id"]}) == d
        assert await cps.list_history(ctx["acc"]["id"], days=3) == hist
        assert await cps.project_position(days=10) == proj
        assert all(v is None for v in (await migrate_all()).values())   # ONCE: sudah diterapkan

    run(go())


def test_f7a_ap_aging_weekly_report_matches_ap_aging(db, frozen):
    """Laporan terjadwal "AP Aging Weekly" (Σ sisa hutang `ap_ledgers` per bucket dalam sen) = grand total AP aging
    resmi (`_finance.ap.ap_aging`) — data dibuat lewat produsen F2 asli."""
    from services import report_schedule_service as rs
    from services._exec_drilldown.ap_aging import ap_aging_summary
    from tests import test_p3_money_f2 as f2

    async def go():
        await f2._build(db)
        rep = await rs._build_finance_ap_aging_weekly()
        summ = await ap_aging_summary(as_of="2026-12-13")
        return rep, summ

    rep, summ = run(go())
    stats = rep["stats"]
    assert all(isinstance(v, float) and round(v, 2) == v for v in stats.values())
    assert round(sum(stats.values()), 2) == summ["grand_total"] > 0


def test_f7a_budget_amounts_parsed_and_summed_in_sen(db):
    """Anggaran (dokumen perencanaan, tersimpan rupiah 2 desimal): teks impor → HALF_UP ke sen; Σ bulan eksak;
    teks bukan angka / NaN ditolak per baris (dulu `float("nan")` lolos)."""
    from services._budget._common import budget_sen, norm_rp, parse_rp
    from services._budget.imports import import_csv
    assert parse_rp("1,250,000.005") == 1_250_000.01
    assert parse_rp(1250.5) == 1250.5 and parse_rp(" 7 ") == 7.0
    for bad in ("", "abc", "nan", "inf"):
        with pytest.raises(ValueError):
            parse_rp(bad)
    assert norm_rp(None) == 0.0 and norm_rp(2.675) == 2.68     # round(2.675, 2) lama = 2.67 (biner)
    assert budget_sen("1000.5") == 100_050 and budget_sen(None) == 0

    async def go():
        await db.chart_of_accounts.insert_one({"id": "c-6101", "code": "6101", "name": "Listrik", "type": "expense",
                                               "deleted_at": None})
        r = await import_csv('coa_code,amount\n6101,"1,000.555"\n6101,nan\n6101,0.1\n', "2026-12", user_id="u-1")
        doc = await db.budgets.find_one({"id": r["budget_id"]})
        return r, [ln["amount"] for ln in doc["lines"]]

    r, amounts = run(go())
    assert r["imported"] == 2 and len(r["errors"]) == 1 and "nan" in r["errors"][0]
    assert amounts == [1000.56, 0.1]


def test_f7_cashier_loyalty_amount_and_cap_in_sen(monkeypatch):
    """Kasir loyalty: nominal masuk → sen (HALF_UP); batas `LOYALTY_CASHIER_MAX_AMOUNT` dibandingkan dalam sen. Nominal
    di bawah ½ sen = 0 → ditolak (dulu 0,004 lolos & mencatat transaksi 0 poin); ½ sen di atas batas → ditolak."""
    from tests.inprocess_api import client, fresh_db, make_user

    mdb = fresh_db(monkeypatch, "p3_f7_cashier")
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from routers import outlet as outlet_router
    assert outlet_router._CASHIER_MAX_AMOUNT_SEN == 5_000_000_000          # default Rp 50 jt dalam sen

    async def go():
        await mdb.outlets.insert_one({"id": "o-1", "code": "CFS", "name": "Toko Satu", "brand_id": "b-1",
                                      "active": True, "deleted_at": None})
        kasir = await make_user(mdb, ["loyalty.transaction.create"], outlet_ids=["o-1"])
        url = "/api/outlet/loyalty/cashier/add-points"
        base = {"phone": "0812 3456 7890", "outlet_id": "o-1", "consent_membership": True}
        out = {}
        async with client() as c:
            out["tiny"] = await c.post(url, headers=kasir, json={**base, "amount_idr": 0.004, "order_ref": "S-1"})
            out["over"] = await c.post(url, headers=kasir, json={**base, "amount_idr": 50_000_000.005,
                                                                 "order_ref": "S-2"})
            out["cap"] = await c.post(url, headers=kasir, json={**base, "amount_idr": 50_000_000,
                                                                "order_ref": "S-3"})
        out["tx"] = await mdb.loyalty_transactions.count_documents({})
        return out

    out = run(go())
    assert out["tiny"].status_code == 400 and "harus > 0" in out["tiny"].text
    assert out["over"].status_code == 400 and "melebihi batas" in out["over"].text
    assert out["cap"].status_code == 200, out["cap"].text
    assert out["tx"] == 1
