"""Comparatives (MoM / YoY) + 12-month rolling trend.

M-022: batas akhir periode = hari terakhir bulan (`core.clock.month_bounds`), karena `period_to` report builder ikut
dihitung. M-023: bulan berjalan dibandingkan dengan rentang hari yang sama (`services/period_compare.py`)."""
from typing import Any, Optional

from core.clock import month_bounds, shift_period
from core.exceptions import ValidationError
from services.period_compare import compare_window

from services._reports_analytics._common import SUPPORTED_METRICS
from services._reports_analytics.report_builder import report_builder

# Metrik yang mengikuti laporan penjualan harian: bulan berjalan berhenti di hari terakhir yang sudah divalidasi.
_SALES_METRICS = frozenset({"sales", "transaction_count", "cogs", "gross_profit"})


async def _metric_between(metric: str, date_from: str, date_to: str,
                          outlet_ids: Optional[list[str]],
                          brand_ids: Optional[list[str]]) -> float:
    """Satu angka metrik untuk rentang tanggal (kedua ujung ikut dihitung)."""
    result = await report_builder(
        dimensions=["month"],  # ensure month-aggregated
        metrics=[metric],
        period_from=date_from, period_to=date_to,
        outlet_ids=outlet_ids, brand_ids=brand_ids,
        limit=100,
    )
    return float(result["totals"].get(metric, 0) or 0)


async def comparatives(
    *,
    metric: str,
    period: str,  # YYYY-MM
    compare_to: str = "mom",  # mom | yoy
    outlet_ids: Optional[list[str]] = None,
    brand_ids: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Compare metric value between current period and previous (mom) or last year (yoy).
    Also returns 12-month rolling trend.
    """
    if metric not in SUPPORTED_METRICS:
        raise ValidationError(f"Metrik tidak didukung: {metric}")
    if compare_to not in ("mom", "yoy"):
        raise ValidationError("compare_to harus 'mom' atau 'yoy'")
    try:
        prev_period = shift_period(period, -1 if compare_to == "mom" else -12)
    except ValueError as e:
        raise ValidationError("period harus YYYY-MM") from e

    window = await compare_window(period, prev_period, outlet=list(outlet_ids) if outlet_ids else None,
                                  brand=list(brand_ids) if brand_ids else None, follow_sales=metric in _SALES_METRICS)
    cur = await _metric_between(metric, window.date_from, window.date_to, outlet_ids, brand_ids)
    prev = await _metric_between(metric, window.prev_from, window.prev_to, outlet_ids, brand_ids)

    # 12-month rolling (current and 11 before) — selalu bulan penuh (bulan berjalan: s.d. data yang ada)
    rolling: list[dict[str, Any]] = []
    for i in range(11, -1, -1):
        per = shift_period(period, -i)
        v = await _metric_between(metric, *month_bounds(per), outlet_ids, brand_ids)
        rolling.append({"period": per, "value": round(v, 2)})

    delta = cur - prev
    delta_pct = round((delta / prev) * 100, 2) if prev and window.comparable else None

    return {
        "metric": metric,
        "period": period,
        "compare_to": compare_to,
        "current": round(cur, 2),
        "previous_period": prev_period,
        "previous": round(prev, 2),
        "delta": round(delta, 2) if window.comparable else None,
        "delta_pct": delta_pct,
        **window.as_dict(),
        "rolling_12m": rolling,
        "filters": {"outlet_ids": outlet_ids, "brand_ids": brand_ids},
    }
