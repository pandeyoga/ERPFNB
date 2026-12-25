"""Comparatives (MoM / YoY) + 12-month rolling trend.

M-022: batas akhir periode = hari terakhir bulan (`core.clock.month_bounds`), karena `period_to` report builder ikut
dihitung. M-023: bulan berjalan dibandingkan dengan rentang hari yang sama (`services/period_compare.py`). HPP dicatat saat
stok opname: bila di rentang itu HPP-nya belum ada, yang tampil angka sebulan (sama dengan Laba Rugi) tanpa persentase.
AP Exposure = posisi hutang pada akhir rentang (sama dengan AP Aging), bukan nilai penerimaan bulan itu."""
from dataclasses import replace
from typing import Any, Optional

from core.clock import date_label, month_bounds, shift_period
from core.db import get_db
from core.exceptions import ValidationError
from core.money import cents_to_float
from services._finance import reads as finance_reads, store_results
from services.period_compare import CompareWindow, cogs_gap_note, compare_window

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


async def _without_cogs_gap(window: CompareWindow, outlet_ids: Optional[list[str]],
                            brand_ids: Optional[list[str]]) -> CompareWindow:
    """Jendela untuk HPP & laba kotor: bila HPP salah satu sisi tidak ada di rentangnya, pakai bulan utuh tanpa persentase."""
    if not window.comparable:
        return window
    whole, before = month_bounds(window.period), month_bounds(window.previous)

    async def hpp(first: str, last: str) -> float:
        return await _metric_between("cogs", first, last, outlet_ids, brand_ids)

    note = cogs_gap_note(window, current=await hpp(window.date_from, window.date_to), current_month=await hpp(*whole),
                         previous=await hpp(window.prev_from, window.prev_to), previous_month=await hpp(*before))
    if note is None:
        return window
    return replace(window, date_from=whole[0], date_to=whole[1], prev_from=before[0], prev_to=before[1], partial=False,
                   comparable=False, note=note)


async def _outlets(outlet_ids: Optional[list[str]], brand_ids: Optional[list[str]]) -> Optional[list[str]]:
    """Toko dalam cakupan toko/brand yang diminta; None = semua."""
    outlets = list(outlet_ids) if outlet_ids else None
    if brand_ids:
        mine = [o["id"] async for o in get_db().outlets.find({"brand_id": {"$in": list(brand_ids)}, "deleted_at": None},
                                                             {"_id": 0, "id": 1})]
        outlets = mine if outlets is None else [o for o in outlets if o in mine]
    return outlets


async def _ap_positions(days: list[str], outlet_ids: Optional[list[str]], brand_ids: Optional[list[str]]) -> dict[str, float]:
    """Sisa hutang (rupiah) pada akhir tiap tanggal, dalam cakupan toko/brand."""
    outlets = await _outlets(outlet_ids, brand_ids)
    return {d: cents_to_float(v) for d, v in (await finance_reads.ap_balances_as_of_sen(days, outlet=outlets)).items()}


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
    if metric in ("cogs", "gross_profit"):
        window = await _without_cogs_gap(window, outlet_ids, brand_ids)
    shown = window.as_dict()
    # 12-month rolling (current and 11 before) — selalu bulan penuh (bulan berjalan: s.d. data yang ada)
    months = {shift_period(period, -i): month_bounds(shift_period(period, -i)) for i in range(11, -1, -1)}
    if metric == "ap_exposure":
        ends = {per: last for per, (_, last) in months.items()}
        position = await _ap_positions([window.date_to, window.prev_to, *ends.values()], outlet_ids, brand_ids)
        cur, prev = position[window.date_to], position[window.prev_to]
        values = {per: position[last] for per, last in ends.items()}
        now, before = f"per {date_label(window.date_to)}", f"per {date_label(window.prev_to)}"
        shown.update(current_label=now, previous_label=before, label=f"{now} vs {before}")
    else:
        cur = await _metric_between(metric, window.date_from, window.date_to, outlet_ids, brand_ids)
        prev = await _metric_between(metric, window.prev_from, window.prev_to, outlet_ids, brand_ids)
        values = {per: await _metric_between(metric, *bounds, outlet_ids, brand_ids) for per, bounds in months.items()}
    rolling = [{"period": per, "value": round(v, 2)} for per, v in values.items()]
    opname = None
    if metric in ("cogs", "gross_profit"):       # M-030: bulan yang tokonya belum opname ditandai, bukan dianggap final
        scope = store_results.outlets_scope(await _outlets(outlet_ids, brand_ids))
        gaps = await store_results.opname_gaps(months[shift_period(period, -11)][0], months[period][1], scope=scope)
        for r in rolling:
            if gaps.get(r["period"]):
                r["opname_pending"] = len(gaps[r["period"]])
        opname = {"current": await store_results.opname_note(*month_bounds(period), scope=scope),
                  "previous": await store_results.opname_note(*month_bounds(prev_period), scope=scope)}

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
        **shown,
        "rolling_12m": rolling,
        "opname": opname,
        "filters": {"outlet_ids": outlet_ids, "brand_ids": brand_ids},
    }
