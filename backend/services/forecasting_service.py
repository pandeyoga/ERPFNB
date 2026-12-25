"""Phase 7C — Forecasting Service.

Provides 3-month (or N-month) forecasts for:
- Daily/Monthly sales (per outlet, per brand, or consolidated)
- Daily/Monthly expense (filtered by COA account or category)

Methods:
- linear : least-squares linear regression (trend extrapolation)
- ewma   : exponentially weighted moving average (recency-biased flat forecast)
- hybrid : weighted blend (default 50/50) — usually more robust

Outputs include:
- history_daily[]      (per-day actual values, last N days s.d. kemarin; `value: null` = hari tanpa laporan penjualan)
- forecast_daily[]     (per-day predicted values, mulai hari ini)
- monthly_history[]    (aggregated per month, last 6 months; `days` = hari yang ada datanya)
- monthly_forecast[]   (aggregated per month, seluruh horizon; bulan pertama & terakhir bisa sebagian, lihat `days`)
- confidence_band      (±2σ residual on daily series)
- accuracy_mape        (Mean Absolute Percentage Error on last 30-day holdout)
- data_quality         (hari pertama/terakhir berdata, jumlah hari berdata & yang dilewati, catatan untuk layar)
- method, params       (metadata for transparency)

M-027 (uji pemilik 2026-12): hari tanpa data bukan Rp 0.
- Penjualan: hanya hari yang laporannya sudah divalidasi yang dipakai. Hari tanpa laporan (sebelum data pertama, bolong di
  tengah) dilewati; posisi harinya tetap dipakai sehingga tren tidak bergeser.
- Beban: tidak dicatat tiap hari, jadi hari sepi memang Rp 0, tetapi hitungan mulai dari hari pertama ada beban.
- Hari ini belum selesai: tidak masuk histori, melainkan hari pertama yang diramal.
- Data < 30 hari: tanpa kemiringan tren (rata-rata datar) dan tanpa persentase pertumbuhan.
- Pertumbuhan = rata-rata per hari ramalan vs histori (tidak bergantung panjang horizon).

GKM-11 (uji layar 2026-12-25):
- Satu horizon untuk semua angka: hari ini s.d. sehari sebelum tanggal yang sama N bulan lagi (`_horizon_days`). Dulu total
  di kartu = N x 31 hari, total di perbandingan metode = N bulan kalender pertama (Desember hanya sisanya).
- Penjualan: hari sesudah hari lengkap terakhir (`sales_days`) belum dipakai. Satu dari tujuh toko yang melapor dulu terbaca
  sebagai penjualan anjlok.
- Beban dibukukan beberapa kali sebulan (gaji mingguan, HPP bulanan), jadi modelnya membaca rata-rata 28 hari, bukan
  angka per hari; akurasinya dihitung dari jumlah 30 hari. Dulu satu jurnal besar kemarin diteruskan ke setiap hari.
"""
from __future__ import annotations

import math
import statistics
from datetime import date, timedelta
from typing import Any, Optional

from core.db import get_db
from core.clock import period_label, period_of, same_day_in, shift_period, today_local
from core.money import cents_to_float, read_cents, sum_cents, to_cents
from core.exceptions import ValidationError
from services.cache_service import cache_or_compute

MIN_GROWTH_DAYS = 30       # di bawah ini persentase pertumbuhan tidak ditampilkan
IDEAL_HISTORY_DAYS = 90    # di bawah ini layar memberi peringatan
_STALE_DAYS = 7            # laporan terakhir lebih lama dari ini → diperingatkan (toko tutup / laporan macet)
_EXPENSE_WINDOW = 28       # beban: rata-rata bergulir 4 minggu penuh
_LOOKBACK_DAYS = 31        # beban: ada pembukuan sebulan sebelum jendela histori → jendela dihitung penuh

# ----------------------------- Algorithms -----------------------------

def _linear_regression(values: list[float], xs: list[int]) -> dict[str, float]:
    """Least squares y = a + b*t; `xs` = posisi hari tiap nilai (boleh bolong). Returns {a, b, rmse, r2}."""
    n = len(values)
    if n < 2:
        return {"a": values[0] if values else 0.0, "b": 0.0, "rmse": 0.0, "r2": 0.0}
    mean_x = sum(xs) / n
    mean_y = sum(values) / n
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, values))
    den = sum((x - mean_x) ** 2 for x in xs)
    b = num / den if den != 0 else 0.0
    a = mean_y - b * mean_x
    # residuals
    preds = [a + b * x for x in xs]
    residuals = [y - p for y, p in zip(values, preds)]
    rmse = math.sqrt(sum(r ** 2 for r in residuals) / n) if n else 0.0
    ss_res = sum(r ** 2 for r in residuals)
    ss_tot = sum((y - mean_y) ** 2 for y in values)
    r2 = (1 - ss_res / ss_tot) if ss_tot > 0 else 0.0
    return {"a": a, "b": b, "rmse": rmse, "r2": round(r2, 3)}


def _trend(values: list[float], xs: list[int]) -> dict[str, float]:
    """Garis tren; data < `MIN_GROWTH_DAYS` hari → rata-rata datar. Kemiringan dari beberapa hari pertama yang diteruskan
    berbulan-bulan memberi angka liar (toko baru: 5 hari naik → ramalan berkali lipat)."""
    if len(values) >= MIN_GROWTH_DAYS or not values:
        return _linear_regression(values, xs)
    return {"a": statistics.mean(values), "b": 0.0, "rmse": statistics.pstdev(values), "r2": 0.0}


def _fit(target: str, values: list[float], xs: list[int], alpha: float) -> tuple[dict, dict]:
    """(garis tren, EWMA) untuk satu deret harian. Beban: dari rata-rata bergulir `_EXPENSE_WINDOW` hari; kemiringannya
    baru dipakai setelah `IDEAL_HISTORY_DAYS` hari data, sebelum itu rata-rata datar."""
    if target == "sales" or not values:
        return _trend(values, xs), _ewma(values, alpha=alpha)
    w = min(_EXPENSE_WINDOW, len(values))
    rolling = [statistics.mean(values[i - w:i]) for i in range(w, len(values) + 1)]
    if len(values) >= IDEAL_HISTORY_DAYS:
        linear = _linear_regression(rolling, xs[w - 1:])
    else:
        linear = {"a": statistics.mean(values), "b": 0.0, "rmse": statistics.pstdev(rolling), "r2": 0.0}
    return linear, _ewma(rolling, alpha=alpha)


def _horizon_days(today: date, months: int) -> int:
    """Jumlah hari dari hari ini s.d. sehari sebelum tanggal yang sama `months` bulan lagi (25 Des + 3 bulan → 24 Mar)."""
    end = same_day_in(shift_period(period_of(today), months), today.isoformat())
    return (date.fromisoformat(end) - today).days


def _linear_predict(model: dict, xs: list[int]) -> list[float]:
    """Nilai garis tren di posisi hari `xs`."""
    return [model["a"] + model["b"] * x for x in xs]


def _ewma(values: list[float], alpha: float = 0.3) -> dict[str, float]:
    """Returns {level: last EWMA, residual_std: stddev of residuals}."""
    if not values:
        return {"level": 0.0, "residual_std": 0.0}
    level = values[0]
    residuals: list[float] = []
    for v in values[1:]:
        residuals.append(v - level)
        level = alpha * v + (1 - alpha) * level
    rstd = statistics.pstdev(residuals) if len(residuals) > 1 else 0.0
    return {"level": level, "residual_std": rstd}


def _ewma_predict(model: dict, steps: int) -> list[float]:
    """EWMA forecast is flat at the last level."""
    return [model["level"]] * steps


def _hybrid_predict(linear_pred: list[float], ewma_pred: list[float], weight: float = 0.5) -> list[float]:
    """Weighted blend of linear and EWMA forecasts."""
    return [weight * a + (1 - weight) * b for a, b in zip(linear_pred, ewma_pred)]


def _mape(actual: list[float], predicted: list[float]) -> Optional[float]:
    """Mean Absolute Percentage Error. Returns % (0-100+). None if all-zero actuals."""
    pairs = [(a, p) for a, p in zip(actual, predicted) if a != 0]
    if not pairs:
        return None
    return round(
        sum(abs(a - p) / abs(a) for a, p in pairs) / len(pairs) * 100, 2,
    )


# ----------------------------- Data Loaders -----------------------------

async def _load_daily_sales(
    outlet_id: Optional[str], brand_id: Optional[str],
    date_from: str, date_to: str,
) -> dict[str, float]:
    """Return {date_iso: penjualan tanpa service charge & pajak (M-042)} for the given filters, only validated."""
    from services import outlet_reads
    out: dict[str, int] = {}   # ADR-0012: Σ per hari dalam integer sen, rupiah di akhir
    for d in await outlet_reads.find_sales(status=outlet_reads.SALES_VALIDATED, date_from=date_from, date_to=date_to,
                                           outlet=outlet_id or None, brand=brand_id or None):
        day = d.get("sales_date")
        out[day] = out.get(day, 0) + outlet_reads.net_sales_sen(d)
    return {k: cents_to_float(v) for k, v in out.items()}


async def _load_daily_expense(
    outlet_id: Optional[str], coa_ids: Optional[list[str]],
    date_from: str, date_to: str, scope=None,
) -> dict[str, float]:
    """Sum expense (Dr - Cr on expense/cogs accounts) per day."""
    db = get_db()
    # Resolve expense account IDs if not given
    if not coa_ids:
        coa_ids = []
        async for c in db.chart_of_accounts.find(
            {"type": {"$in": ["expense", "cogs"]}, "is_postable": True, "deleted_at": None},
        ):
            coa_ids.append(c["id"])
    if not coa_ids:
        return {}
    from services._finance import reads as finance_reads
    out: dict[str, int] = {}   # ADR-0012: Σ (Dr − Cr) per hari dalam integer sen
    for je in await finance_reads.find_posted_journals(date_from=date_from, date_to=date_to):
        day = je.get("entry_date")
        for ln in je.get("lines", []):
            if ln.get("coa_id") not in coa_ids:
                continue
            if scope is not None:  # LedgerScope: brand/toko/akses user (services/_finance/scope.py)
                if not scope.has_line(je, ln):
                    continue
            elif outlet_id and ln.get("dim_outlet") != outlet_id:
                continue
            amt = read_cents(ln, "dr") - read_cents(ln, "cr")
            if amt == 0:
                continue
            out[day] = out.get(day, 0) + amt
    return {k: cents_to_float(v) for k, v in out.items()}


def _calendar(series: dict[str, float], first: date, last: date, fill: Optional[float]) -> list[tuple[str, Optional[float]]]:
    """(tanggal, nilai) tiap hari dari `first` s.d. `last`; hari tanpa data = `fill` (0 = memang tidak ada, None = tidak
    dilaporkan)."""
    days = (last - first).days + 1
    return [(iso, series.get(iso, fill)) for iso in ((first + timedelta(days=i)).isoformat() for i in range(days))]


def _data_quality(target: str, observed: list[tuple[str, float]], calendar_days: int, history_days: int,
                  yesterday: date) -> dict[str, Any]:
    """Seberapa layak histori dipakai + catatan siap tampil (None = tidak ada yang perlu diperingatkan)."""
    n = len(observed)
    missing = calendar_days - n
    stale = (yesterday - date.fromisoformat(observed[-1][0])).days if observed else 0   # hari sejak laporan terakhir
    first = observed[0][0] if observed else None
    notes = []
    if not n:
        what = "penjualan tervalidasi" if target == "sales" else "beban yang dibukukan"
        notes.append(f"Belum ada {what} dalam {history_days} hari terakhir, jadi belum ada dasar untuk ramalan.")
    elif n < MIN_GROWTH_DAYS:
        notes.append(f"Baru {n} hari data (sejak {_day_label(first)}). Pertumbuhan ditampilkan setelah {MIN_GROWTH_DAYS} "
                     "hari data; ramalan ini hanya meneruskan rata-ratanya.")
    elif calendar_days < min(IDEAL_HISTORY_DAYS, history_days):
        notes.append(f"Data baru mulai {_day_label(first)}, kurang dari {IDEAL_HISTORY_DAYS} hari. Ramalan masih bisa banyak "
                     "berubah.")
    if stale >= _STALE_DAYS:
        notes.append(f"Laporan penjualan terakhir {_day_label(observed[-1][0])}; ramalan menganggap toko tetap berjualan.")
    if n and missing:
        notes.append(f"{missing} hari yang laporannya belum lengkap dilewati, tidak dihitung Rp 0.")
    return {"first_date": first, "last_date": observed[-1][0] if observed else None, "reported_days": n,
            "missing_days": missing, "sufficient": n >= MIN_GROWTH_DAYS and stale < MIN_GROWTH_DAYS, "note": " ".join(notes) or None}


def _day_label(iso: str) -> str:
    return f"{int(iso[8:10])} {period_label(iso[:7])}"


def _aggregate_monthly(daily: list[tuple[str, float]]) -> list[dict[str, Any]]:
    """Aggregate daily series → monthly. Returns [{period:'YYYY-MM', value:..., days:...}]."""
    months: dict[str, dict[str, Any]] = {}
    for day, v in daily:
        m = day[:7]
        if m not in months:
            months[m] = {"period": m, "value": 0.0, "days": 0}
        months[m]["value"] += v
        months[m]["days"] += 1
    out = sorted(months.values(), key=lambda r: r["period"])
    for r in out:
        r["value"] = round(r["value"], 2)
    return out


# ----------------------------- Public API -----------------------------

async def forecast_series(
    *,
    target: str,  # "sales" | "expense"
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    coa_ids: Optional[list[str]] = None,
    scope=None,
    months: int = 3,
    method: str = "hybrid",  # linear | ewma | hybrid
    history_days: int = 90,
    backtest_days: int = 30,
    ewma_alpha: float = 0.3,
    hybrid_weight: float = 0.5,
) -> dict[str, Any]:
    """Run a forecast on the chosen target and return full payload for UI."""
    if method not in ("linear", "ewma", "hybrid"):
        raise ValidationError("Method harus 'linear', 'ewma', atau 'hybrid'")
    if months <= 0 or months > 12:
        raise ValidationError("months harus 1..12")
    if target not in ("sales", "expense"):
        raise ValidationError("target harus 'sales' atau 'expense'")

    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    window_start, yesterday = today - timedelta(days=history_days), today - timedelta(days=1)

    # M-027: hari ini belum selesai → histori berhenti kemarin; hari tanpa laporan bukan Rp 0 (lihat kepala modul)
    if target == "sales":
        raw = await _load_daily_sales(outlet_id, brand_id, window_start.isoformat(), yesterday.isoformat())
        from services import sales_days
        reports = await sales_days.load([outlet_id] if outlet_id else None, yesterday - timedelta(days=sales_days.MAX_LAG),
                                        yesterday, brand=brand_id or None)
        if last := reports.last_complete(yesterday):
            raw = {d: v for d, v in raw.items() if d <= last.isoformat()}
        first = min(raw, default=None)
    else:
        raw = await _load_daily_expense(outlet_id, coa_ids, (window_start - timedelta(days=_LOOKBACK_DAYS)).isoformat(),
                                        yesterday.isoformat(), scope=scope)
        first = max(min(raw), window_start.isoformat()) if raw else None
    daily = (_calendar(raw, date.fromisoformat(first), yesterday, None if target == "sales" else 0.0) if first else [])
    points = [(i, d, v) for i, (d, v) in enumerate(daily) if v is not None]
    xs, observed, values = [p[0] for p in points], [(p[1], p[2]) for p in points], [p[2] for p in points]

    # Forecast horizon (days) — mulai hari ini
    future = list(range(len(daily), len(daily) + _horizon_days(today, months)))

    def _predict(mname: str, linear: dict, ewma: dict, at: list[int]) -> list[float]:
        if mname == "linear":
            return _linear_predict(linear, at)
        if mname == "ewma":
            return _ewma_predict(ewma, len(at))
        return _hybrid_predict(_linear_predict(linear, at), _ewma_predict(ewma, len(at)), weight=hybrid_weight)

    # Backtest: train on first (n-backtest), predict last `backtest_days`, compute MAPE
    accuracy_mape: Optional[float] = None
    if len(values) > backtest_days + 7:
        actual = values[-backtest_days:]
        predicted = _predict(method, *_fit(target, values[:-backtest_days], xs[:-backtest_days], ewma_alpha), xs[-backtest_days:])
        if target == "expense":     # per hari tidak berarti: beban hanya dibukukan di sebagian hari
            actual, predicted = [sum(actual)], [sum(predicted)]
        accuracy_mape = _mape(actual, predicted)

    # Final fit on full data
    linear_model, ewma_model = _fit(target, values, xs, ewma_alpha)
    forecast_vals = _predict(method, linear_model, ewma_model, future)

    if method == "linear":
        residual_std = linear_model["rmse"]
        params = {"a": linear_model["a"], "b": linear_model["b"], "r2": linear_model["r2"]}
    elif method == "ewma":
        residual_std = ewma_model["residual_std"]
        params = {"alpha": ewma_alpha, "level": ewma_model["level"]}
    else:  # hybrid
        # Combined residual ≈ avg of the two (rough)
        residual_std = (linear_model["rmse"] * hybrid_weight
                        + ewma_model["residual_std"] * (1 - hybrid_weight))
        params = {
            "alpha": ewma_alpha, "weight": hybrid_weight,
            "linear_a": linear_model["a"], "linear_b": linear_model["b"],
            "ewma_level": ewma_model["level"], "r2": linear_model["r2"],
        }

    # Clamp negative forecasts to 0 (sales/expense can't be negative for our purposes)
    forecast_vals = [max(0.0, v) for v in forecast_vals]

    # Build forecast daily list with dates
    forecast_daily: list[tuple[str, float]] = []
    for i, v in enumerate(forecast_vals):
        d = (today + timedelta(days=i)).isoformat()
        forecast_daily.append((d, round(v, 2)))

    # Monthly aggregations
    monthly_history = _aggregate_monthly(observed)
    monthly_forecast = _aggregate_monthly(forecast_daily)

    # Confidence band (±2σ residual_std)
    band = round(2 * residual_std, 2)

    # Method comparison (always include all 3 for UI side-by-side)
    comparison: dict[str, list[dict[str, Any]]] = {}
    for mname in ("linear", "ewma", "hybrid"):
        preds = [max(0.0, p) for p in _predict(mname, linear_model, ewma_model, future)]
        m_daily = [((today + timedelta(days=i)).isoformat(), p) for i, p in enumerate(preds)]
        comparison[mname] = _aggregate_monthly(m_daily)

    quality = _data_quality(target, observed, len(daily), history_days, yesterday)
    history_avg = statistics.mean(values) if values else 0.0
    forecast_avg = statistics.mean(forecast_vals) if forecast_vals else 0.0

    return {
        "target": target,
        "method": method,
        "params": params,
        "filters": {
            "outlet_id": outlet_id, "brand_id": brand_id,
            "history_days": history_days, "months_ahead": months,
        },
        "history_daily": [{"date": d, "value": None if v is None else round(v, 2)} for d, v in daily],
        "forecast_daily": [{"date": d, "value": v} for d, v in forecast_daily],
        "monthly_history": monthly_history[-6:],   # last 6 months
        "monthly_forecast": monthly_forecast,       # next N months
        "confidence_band": band,
        "accuracy_mape": accuracy_mape,
        "data_quality": quality,
        "totals": {
            "history_total": cents_to_float(sum_cents(to_cents(v) for v in values)),   # aktual: Σ sen
            "history_avg_daily": round(history_avg, 2),   # money-ok: rata-rata statistik per hari berdata
            "forecast_total": round(sum(forecast_vals), 2),  # money-ok: estimasi forecast (statistik), bukan nominal ledger
            "forecast_avg_daily": round(forecast_avg, 2),
            # rata-rata per hari vs rata-rata per hari: jumlah 3 bulan ramalan vs 90 hari histori tidak sebanding
            "growth_pct": (
                round((forecast_avg - history_avg) / history_avg * 100, 2) + 0.0   # + 0.0: −0,0 → 0,0
                if quality["sufficient"] and history_avg > 0 else None
            ),
        },
        "comparison_methods": comparison,
    }


@cache_or_compute("forecast_dashboard", ttl_sec=120)
async def forecast_dashboard(*, months: int = 3, method: str = "hybrid", history_days: int = 90) -> dict[str, Any]:
    """Run forecast for all 4 outlets + group consolidated, return summary cards data."""
    db = get_db()
    outlets = await db.outlets.find({"deleted_at": None}).to_list(None)

    rows: list[dict[str, Any]] = []
    # Per outlet sales
    for o in outlets:
        try:
            r = await forecast_series(
                target="sales", outlet_id=o["id"], months=months, method=method, history_days=history_days,
            )
            rows.append({
                "outlet_id": o["id"],
                "outlet_name": o.get("name", o["id"]),
                "outlet_code": o.get("code", ""),
                "history_total": r["totals"]["history_total"],
                "forecast_total": r["totals"]["forecast_total"],
                "growth_pct": r["totals"]["growth_pct"],
                "accuracy_mape": r["accuracy_mape"],
                "data_quality": r["data_quality"],
                "monthly_forecast": r["monthly_forecast"],
                "confidence_band": r["confidence_band"],
            })
        except Exception:  # noqa: BLE001
            continue

    # Group consolidated
    consolidated = await forecast_series(
        target="sales", outlet_id=None, months=months, method=method, history_days=history_days,
    )

    return {
        "method": method,
        "months_ahead": months,
        "consolidated": {
            "history_total": consolidated["totals"]["history_total"],
            "forecast_total": consolidated["totals"]["forecast_total"],
            "growth_pct": consolidated["totals"]["growth_pct"],
            "accuracy_mape": consolidated["accuracy_mape"],
            "data_quality": consolidated["data_quality"],
            "monthly_forecast": consolidated["monthly_forecast"],
            "confidence_band": consolidated["confidence_band"],
        },
        "outlets": rows,
    }


def get_methods_catalog() -> dict[str, Any]:
    return {
        "methods": [
            {"key": "linear", "label": "Linear Regression",
             "description": "Trend extrapolation by least squares — bagus untuk data dengan tren konsisten"},
            {"key": "ewma", "label": "EWMA",
             "description": "Exponentially Weighted Moving Average — bagus untuk data volatil dengan emphasis pada nilai terbaru"},
            {"key": "hybrid", "label": "Hybrid (Linear + EWMA)",
             "description": "Blend 50/50 — biasanya lebih robust di rentang 60-90 hari data"},
        ],
        "targets": [
            {"key": "sales", "label": "Sales (validated daily_sales)"},
            {"key": "expense", "label": "Expense (JE postings ke COA expense/cogs)"},
        ],
    }
