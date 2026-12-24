"""Paket perbaikan G (uji pemilik): laporan & angka analisa. Tanpa jaringan (mongomock), data lewat produsen asli.

- M-022: batas akhir bulan = hari terakhir bulan itu. Dulu Perbandingan mengirim tanggal 1 bulan berikut ke fungsi baca
  yang batas atasnya ikut dihitung, jadi angka 1 Desember masuk ke November juga.
- M-023: bulan yang masih berjalan dibandingkan dengan rentang hari yang sama pada bulan pembanding (Perbandingan,
  Profit & Loss, fluktuasi tutup buku, briefing), dan rentangnya disebut di label. Bulan penuh vs bulan penuh tetap.
"""
import asyncio
from datetime import date, datetime

import mongomock_motor
import pytest

from core import clock
from core import db as core_db
from tests.test_p2_finance_controls import A, B, _base
from tests.test_p3_money_f3 import _sales


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["uat_g"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


@pytest.fixture()
def at(monkeypatch):
    """`at("2026-12-23")` membekukan hari bisnis (semua fungsi `core.clock`)."""
    def _set(day: str):
        now = datetime.combine(date.fromisoformat(day), datetime.min.time().replace(hour=10), clock.TZ)
        monkeypatch.setattr(clock, "now_local", lambda: now)
    return _set


async def _sale(db, day: str, amount, outlet: str = "o-1"):
    return await _sales(db, outlet, day, (amount, 0, 0), [("CASH", amount)])


async def _journal(ctx, day: str, code: str, amount):
    """Jurnal manual terposting lewat produsen asli: Dr `code`, Cr kas."""
    from services._finance.journals import post_manual_journal
    from tests.test_p2_finance_controls import SOLO
    return await post_manual_journal(
        {"entry_date": day, "description": f"Uji {code} {day}", "lines": [
            {"coa_id": ctx["coa"][code], "dr": amount, "cr": 0, "dim_outlet": "o-1"},
            {"coa_id": ctx["coa"]["1101"], "dr": 0, "cr": amount, "dim_outlet": "o-1"}]}, user=SOLO)


# ─────────────────────────── batas & rentang bulan (core/clock) ───────────────────────────
def test_month_helpers():
    assert clock.month_bounds("2026-11") == ("2026-11-01", "2026-11-30")
    assert clock.month_bounds("2026-12") == ("2026-12-01", "2026-12-31")
    assert clock.month_bounds("2028-02") == ("2028-02-01", "2028-02-29")
    assert (clock.shift_period("2026-01", -1), clock.shift_period("2026-12", 1)) == ("2025-12", "2027-01")
    assert clock.shift_period("2026-12", -12) == "2025-12"
    assert clock.same_day_in("2026-02", "2026-03-31") == "2026-02-28"      # tanggal 31 tidak meluber ke bulan berikut
    assert clock.same_day_in("2026-11", "2026-12-23") == "2026-11-23"
    for bad in ("2026", "2026-13", "", None, "2026-00", "abcd-ef"):
        with pytest.raises(ValueError):
            clock.month_bounds(bad)


# ─────────────────────────── M-022 ───────────────────────────
def test_m022_first_day_of_next_month_not_counted(db, at):
    from services._reports_analytics.comparatives import comparatives
    at("2027-01-05")

    async def go():
        await _base(db)
        await _sale(db, "2026-11-10", 1_000_000)
        await _sale(db, "2026-11-30", 200_000)
        await _sale(db, "2026-12-01", 5_000_000)
        r = await comparatives(metric="sales", period="2026-11")
        assert r["current"] == 1_200_000, r["current"]                       # kode lama: 6.200.000 (1 Des ikut)
        by = {x["period"]: x["value"] for x in r["rolling_12m"]}
        assert by["2026-11"] == 1_200_000
        dec = await comparatives(metric="sales", period="2026-12")
        assert (dec["current"], dec["previous"]) == (5_000_000, 1_200_000)

    run(go())


# ─────────────────────────── M-023: Perbandingan ───────────────────────────
def test_m023_running_month_compared_with_same_days(db, at):
    from services._reports_analytics.comparatives import comparatives
    at("2026-12-24")

    async def go():
        await _base(db)
        for day, amount in (("2025-12-05", 400_000), ("2025-12-28", 9_000_000), ("2026-11-05", 1_000_000),
                            ("2026-11-23", 1_000_000), ("2026-11-24", 3_000_000), ("2026-11-30", 5_000_000),
                            ("2026-12-05", 1_100_000), ("2026-12-23", 1_100_000)):
            await _sale(db, day, amount)
        r = await comparatives(metric="sales", period="2026-12")
        # hari ini (24 Des) belum dilaporkan → pembanding berhenti di hari terakhir yang penjualannya sudah divalidasi
        assert (r["current"], r["previous"], r["delta_pct"]) == (2_200_000, 2_000_000, 10.0), r
        assert r["partial"] is True and r["comparable"] is True
        assert r["label"] == "1–23 Des vs 1–23 Nov"
        assert (r["current_label"], r["previous_label"]) == ("1–23 Des 2026", "1–23 Nov 2026")
        assert (r["range"], r["previous_range"]) == (
            {"from": "2026-12-01", "to": "2026-12-23"}, {"from": "2026-11-01", "to": "2026-11-23"})
        y = await comparatives(metric="sales", period="2026-12", compare_to="yoy")
        assert (y["previous"], y["label"]) == (400_000, "1–23 Des 2026 vs 1–23 Des 2025")
        # bulan yang sudah lewat tetap bulan penuh vs bulan penuh
        full = await comparatives(metric="sales", period="2026-11")
        assert full["partial"] is False and full["current"] == 10_000_000
        assert full["label"] == "Nov 2026 vs Okt 2026"
        # tren 12 bulan tidak dipotong
        assert {x["period"]: x["value"] for x in r["rolling_12m"]}["2026-11"] == 10_000_000

    run(go())


def test_m023_no_data_yet_is_not_minus_100_percent(db, at):
    """Awal bulan sebelum ada penjualan tervalidasi, dan bulan yang belum berjalan → tanpa persentase, dengan alasan."""
    from services._reports_analytics.comparatives import comparatives
    at("2026-12-02")

    async def go():
        await _base(db)
        await _sale(db, "2026-11-01", 1_000_000)
        r = await comparatives(metric="sales", period="2026-12")
        assert r["comparable"] is False and r["delta_pct"] is None and r["delta"] is None
        assert "Belum ada penjualan tervalidasi" in r["note"]
        nxt = await comparatives(metric="sales", period="2027-01")
        assert nxt["comparable"] is False and nxt["delta_pct"] is None and "belum berjalan" in nxt["note"]

    run(go())


def test_m023_last_day_of_shorter_month(db, at):
    """30 Maret vs Februari: pembanding berhenti di 28 Februari, tidak meluber ke Maret."""
    from services.period_compare import compare_window
    at("2026-03-31")

    async def go():
        await _base(db)
        await _sale(db, "2026-02-28", 100_000)
        await _sale(db, "2026-03-30", 100_000)
        w = await compare_window("2026-03", "2026-02")
        assert (w.date_to, w.prev_to, w.partial) == ("2026-03-30", "2026-02-28", True)
        await _sale(db, "2026-03-31", 100_000)                # bulan sudah lengkap → bulan penuh vs bulan penuh
        w = await compare_window("2026-03", "2026-02")
        assert (w.date_to, w.prev_to, w.partial) == ("2026-03-31", "2026-02-28", False)

    run(go())


# ─────────────────────────── M-023: Profit & Loss, tutup buku, briefing ───────────────────────────
async def _two_months(db):
    ctx = await _base(db)
    for day, amount in (("2026-11-10", 2_000_000), ("2026-11-23", 2_000_000), ("2026-11-28", 6_000_000),
                        ("2026-12-10", 2_200_000), ("2026-12-23", 2_200_000)):
        await _sale(db, day, amount)
    await _journal(ctx, "2026-11-15", "5301", 1_000_000)
    await _journal(ctx, "2026-11-30", "5301", 8_000_000)       # beban akhir bulan lalu
    await _journal(ctx, "2026-12-15", "5301", 3_000_000)
    return ctx


def test_m023_profit_loss_compares_same_days(db, at):
    from services._finance.reports import profit_loss
    at("2026-12-24")

    async def go():
        ctx = await _two_months(db)
        await _journal(ctx, "2026-12-24", "5301", 7_000_000)   # sesudah hari pembanding: tetap di total, tidak di Δ
        r = await profit_loss(period="2026-12")
        assert (r["revenue"]["total"], r["expense"]["total"]) == (4_400_000, 10_000_000)
        assert (r["revenue"]["prev_total"], r["expense"]["prev_total"]) == (4_000_000, 1_000_000)
        c = r["compare"]
        assert c["label"] == "1–23 Des vs 1–23 Nov" and c["partial"] and c["comparable"]
        assert (c["current"]["revenue"], c["previous"]["revenue"]) == (4_400_000, 4_000_000)
        assert (c["current"]["expense"], c["previous"]["expense"]) == (3_000_000, 1_000_000)
        assert (c["current"]["net_income"], c["previous"]["net_income"]) == (1_400_000, 3_000_000)
        full = await profit_loss(period="2026-11")
        assert full["compare"]["partial"] is False and full["compare"]["label"] == "Nov 2026 vs Okt 2026"
        assert full["compare"]["current"]["revenue"] == full["revenue"]["total"] == 10_000_000
        assert (await profit_loss(period="2026-12", compare_prev=False))["compare"] is None

    run(go())


def test_m023_close_flux_compares_same_days(db, at):
    from services.ai_finance.close import checklist
    at("2026-12-24")

    async def go():
        await _two_months(db)
        res = await checklist("2026-12", A)
        assert res["pembanding"]["label"] == "1–23 Des vs 1–23 Nov"
        rows = {f["akun"][:4]: f for f in res["fluktuasi"]}
        assert "4001" not in rows, rows                       # kode lama: 4,4 jt vs 10 jt = −56%
        assert (rows["5301"]["periode_ini"], rows["5301"]["periode_lalu"]) == (3_000_000, 1_000_000)
        assert (await checklist("2026-11", A))["pembanding"]["partial"] is False

    run(go())


def test_m023_briefing_month_to_date_same_days(db, at):
    from services.daily_briefing_service import _aggregate_briefing_data
    at("2026-03-31")

    async def go():
        await _base(db)
        for day, amount in (("2026-02-10", 1_000_000), ("2026-02-28", 1_000_000), ("2026-03-01", 700_000),
                            ("2026-03-30", 800_000)):
            await _sale(db, day, amount)
        d = await _aggregate_briefing_data(None)
        # kode lama: "tanggal yang sama bulan lalu" = 3 Maret → penjualan 1 Maret ikut ke Februari (2.700.000)
        assert (d["mtd_revenue"], d["last_mtd_revenue"]) == (1_500_000, 2_000_000)
        assert round(d["mtd_delta_pct"], 1) == -25.0

    run(go())


# ─────────────────────────── Report builder / pivot: cakupan toko & brand ───────────────────────────
async def _second_outlet(db):
    """Toko kedua di brand lain."""
    ctx = await _base(db)
    await db.brands.insert_many([{"id": f"b-{i}", "code": f"B{i}", "name": f"Brand {i}", "deleted_at": None} for i in (1, 2)])
    await db.outlets.insert_one({"id": "o-2", "code": "T2", "name": "Toko Dua", "brand_id": "b-2", "active": True,
                                 "deleted_at": None})
    return ctx


def test_pivot_respects_outlet_scope(db, at):
    from services._reports_analytics.pivot import pivot_matrix
    at("2026-12-24")

    async def go():
        await _second_outlet(db)
        await _sale(db, "2026-12-10", 1_000_000)
        await _sale(db, "2026-12-10", 4_000_000, outlet="o-2")
        args = {"dim_x": "month", "dim_y": "outlet", "metric": "sales"}
        assert (await pivot_matrix(**args))["grand_total"] == 5_000_000            # None = tidak dibatasi
        one = await pivot_matrix(**args, outlet_ids=["o-1"])
        assert (one["grand_total"], one["y_labels"]) == (1_000_000, ["Toko Satu"])
        none = await pivot_matrix(**args, outlet_ids=[])                           # daftar kosong = fail-closed
        assert (none["grand_total"], none["cells"], none["x_labels"], none["y_labels"]) == (0, [], [], [])

    run(go())


def test_purchase_metrics_follow_brand_filter(db, at):
    """Nilai pembelian per brand dulu 0 (peta toko tidak dimuat), jumlah PO per brand dulu menghitung semua brand."""
    from services import procurement_service as ps
    from services._reports_analytics.comparatives import comparatives
    from services._reports_analytics.report_builder import report_builder
    at("2026-12-24")

    async def go():
        await _second_outlet(db)
        for outlet, qty in (("o-1", 1), ("o-2", 2)):
            line = {"item_id": "i-1", "item_name": "Tepung Terigu", "unit": "kg"}
            po = await ps.create_po({"vendor_id": "v-1", "outlet_id": outlet, "expected_delivery_date": "2026-12-20",
                                     "lines": [{**line, "qty": qty, "unit_cost": 10_000}]}, user=A)
            await ps.send_po(po["id"], user=A)
            await ps.post_gr({"vendor_id": "v-1", "outlet_id": outlet, "po_id": po["id"], "invoice_no": f"INV-{outlet}",
                              "receive_date": "2026-12-20", "lines": [{"po_line_index": 0, "qty_received": qty}]}, user=A)
        r = await comparatives(metric="purchase_value", period="2026-12", brand_ids=["b-2"])
        assert r["current"] == 20_000, r["current"]
        assert r["label"] == "1–24 Des vs 1–24 Nov"                                # tidak bergantung laporan penjualan
        assert (await comparatives(metric="po_count", period="2026-12", brand_ids=["b-2"]))["current"] == 1
        rows = (await report_builder(dimensions=["brand"], metrics=["purchase_value"]))["rows"]
        assert {x["dim_brand"]: x["purchase_value"] for x in rows} == {"Brand 1": 10_000, "Brand 2": 20_000}

    run(go())
