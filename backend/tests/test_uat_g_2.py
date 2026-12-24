"""Paket perbaikan G bagian 2 (uji pemilik): ramalan, rincian toko, stok menipis. Tanpa jaringan, data dari produsen asli.

- M-027: hari tanpa laporan penjualan bukan penjualan Rp 0. Ramalan melewatinya, hari ini (belum selesai) tidak dipakai,
  dan "Pertumbuhan" membandingkan rata-rata per hari serta hanya tampil bila datanya cukup.
- M-040: laba rugi per toko memuat semua baris beban, jadi angkanya menjumlah sampai Net.
- M-083: "stok menipis" di rincian toko = Low Stock Alert (stok di bawah par), termasuk item yang belum pernah bergerak.
"""
import asyncio
from datetime import date, timedelta

from tests.test_p2_finance_controls import A, _base
from tests.test_uat_g import _journal, _sale, at, db  # noqa: F401 — fixture dipakai ulang


def run(c):
    return asyncio.run(c)


def _days(first: str, last: str):
    d, end = date.fromisoformat(first), date.fromisoformat(last)
    while d <= end:
        yield d.isoformat()
        d += timedelta(days=1)


# ─────────────────────────── M-027 ───────────────────────────
def test_m027_days_without_report_are_not_zero_sales(db, at):  # noqa: F811
    from services.forecasting_service import forecast_series
    at("2026-12-23")

    async def go():
        await _base(db)
        gap = set(_days("2026-11-20", "2026-11-24"))            # 5 hari tidak dilaporkan
        for day in _days("2026-10-25", "2026-12-22"):           # data baru mulai 25 Okt; hari ini belum ada
            if day not in gap:
                await _sale(db, day, 1_000_000)
        r = await forecast_series(target="sales", months=3)
        t, q = r["totals"], r["data_quality"]
        assert t["history_avg_daily"] == 1_000_000, t           # kode lama: ±593 ribu (hari kosong = Rp 0)
        assert abs(t["forecast_avg_daily"] - 1_000_000) < 1, t  # penjualan rata → ramalan rata
        assert t["growth_pct"] == 0, t                          # kode lama: puluhan persen
        assert (q["first_date"], q["last_date"], q["reported_days"], q["missing_days"]) == (
            "2026-10-25", "2026-12-22", 54, 5)
        assert q["sufficient"] is True and "kurang dari 90 hari" in q["note"] and "5 hari" in q["note"]
        hist = {h["date"]: h["value"] for h in r["history_daily"]}
        assert hist["2026-11-21"] is None and hist["2026-11-25"] == 1_000_000
        assert min(hist) == "2026-10-25" and max(hist) == "2026-12-22"
        assert r["forecast_daily"][0]["date"] == "2026-12-23"   # hari ini diramal, bukan dihitung Rp 0
        nov = next(m for m in r["monthly_history"] if m["period"] == "2026-11")
        assert (nov["value"], nov["days"]) == (25_000_000, 25)
        assert r["accuracy_mape"] == 0

    run(go())


def test_m027_growth_hidden_when_data_is_thin(db, at):  # noqa: F811
    from services.forecasting_service import forecast_dashboard, forecast_series
    at("2026-12-23")

    async def go():
        await _base(db)
        empty = await forecast_series(target="sales")
        assert empty["totals"]["growth_pct"] is None and empty["data_quality"]["reported_days"] == 0
        assert empty["totals"]["forecast_total"] == 0 and "Belum ada penjualan" in empty["data_quality"]["note"]
        for i, day in enumerate(_days("2026-12-10", "2026-12-22")):
            await _sale(db, day, 940_000 + i * 10_000)           # naik tiap hari, rata-rata Rp 1 juta
        r = await forecast_series(target="sales", method="linear")
        assert r["totals"]["forecast_avg_daily"] == 1_000_000    # 13 hari terlalu sedikit untuk meneruskan kenaikannya
        assert r["totals"]["growth_pct"] is None and r["data_quality"]["sufficient"] is False
        assert "Baru 13 hari data" in r["data_quality"]["note"], r["data_quality"]
        dash = await forecast_dashboard(months=3, method="hybrid")
        assert dash["outlets"][0]["growth_pct"] is None and dash["outlets"][0]["data_quality"]["reported_days"] == 13
        assert dash["consolidated"]["data_quality"]["sufficient"] is False
        at("2027-01-25")                                        # laporan berhenti sebulan lebih: disebut, tanpa persentase
        old = await forecast_series(target="sales")
        assert "Laporan penjualan terakhir 22 Des 2026" in old["data_quality"]["note"]
        assert old["totals"]["growth_pct"] is None

    run(go())


def test_m027_growth_compares_daily_averages(db, at):  # noqa: F811
    """Horizon tidak mengubah pertumbuhan penjualan yang rata (dulu 1 bulan = −66%, 6 bulan = +100%)."""
    from services.forecasting_service import forecast_series
    at("2026-12-23")

    async def go():
        await _base(db)
        for day in _days("2026-11-10", "2026-12-22"):
            await _sale(db, day, 1_000_000)
        for months in (1, 6):
            assert (await forecast_series(target="sales", months=months))["totals"]["growth_pct"] == 0

    run(go())


def test_m027_expense_quiet_days_stay_zero_but_not_before_first_data(db, at):  # noqa: F811
    """Beban memang tidak dicatat tiap hari: hari sepi tetap Rp 0, tetapi hari sebelum pembukuan mulai tidak dihitung."""
    from services.forecasting_service import forecast_series
    at("2026-12-23")

    async def go():
        ctx = await _base(db)
        await _journal(ctx, "2026-11-01", "5301", 5_200_000)
        await _journal(ctx, "2026-12-01", "5301", 5_200_000)
        r = await forecast_series(target="expense", months=1)
        assert r["data_quality"]["first_date"] == "2026-11-01"
        assert r["totals"]["history_avg_daily"] == 200_000                    # 10,4 jt / 52 hari (1 Nov – 22 Des)
        # pembukuan sudah berjalan sebelum jendela histori → jendela penuh, hari sepi di awal tetap Rp 0
        await _journal(ctx, "2026-09-20", "5301", 1_000_000)
        r = await forecast_series(target="expense", months=1)
        assert r["data_quality"]["first_date"] == "2026-09-24" and len(r["history_daily"]) == 90

    run(go())


def test_m027_guard_current_month_is_actuals_plus_rest_of_month(db, at):  # noqa: F811
    from services.forecast_guard_service import _forecast_for_period
    at("2026-12-23")

    async def go():
        await _base(db)
        for day in _days("2026-11-01", "2026-12-22"):
            await _sale(db, day, 1_000_000)
        fc = await _forecast_for_period("revenue", "o-1", None, "2026-12")
        assert fc["history_portion"] == 22_000_000 and round(fc["forecast_portion"]) == 9_000_000
        assert round(fc["forecast_value"]) == 31_000_000                      # Desember penuh, hari ini tidak hilang

    run(go())
