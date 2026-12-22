"""Executive services: KPI dashboards, drill-down, sales trend."""
import logging
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from core.clock import today_local
from datetime import datetime, timezone, timedelta
from typing import Optional

from core.db import get_db
from core.money import HALF_UP, cents_to_float, prorate, to_cents
from services import executive_service as _self_module  # noqa: F401  # for self ref
from services import inventory_service, outlet_reads
from services._finance import reads as finance_reads
from services._inventory import reads as inventory_reads
from services.cache_service import cache_or_compute

logger = logging.getLogger("aurora.executive")


async def executive_home():
    """Executive dashboard home - quick summary."""
    # Return aggregated KPIs for home dashboard
    kpi_data = await kpis(period=None, brand_ids=None, outlet_ids=None)
    
    return {
        "summary": kpi_data,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "quick_stats": {
            "total_revenue": kpi_data.get('sales_mtd', 0),
            "ap_exposure": kpi_data.get('ap_exposure', 0),
            "inventory_value": kpi_data.get('inventory_value', 0),
        }
    }


def _today() -> str:
    return _biz_today()


async def shown_outlet_ids(brand_id: Optional[str] = None) -> set[str]:
    """Toko aktif yang tercakup tampilan eksekutif tingkat Group (atau satu brand) — dasar cek CTL-02 di
    `routers/executive.py` (lingkup pengguna harus mencakup semuanya). P3 / G8: dulu query langsung di router."""
    q: dict = {"deleted_at": None, "active": {"$ne": False}}
    if brand_id:
        q["brand_id"] = brand_id
    return {o["id"] async for o in get_db().outlets.find(q, {"id": 1})}


@cache_or_compute("exec_kpis", ttl_sec=60)
async def kpis(
    *,
    period: Optional[str] = None,
    brand_ids: Optional[list[str]] = None,
    outlet_ids: Optional[list[str]] = None,
) -> dict:
    """Top-level executive KPIs:
    - sales MTD / WTD (validated daily sales grand_total)
    - inventory_value (latest valuation)
    - ap_exposure (sum unpaid GR)
    - opname_pending (in_progress sessions)
    - submitted_validations
    - top outlets by sales MTD

    Phase 9A: optional brand_ids / outlet_ids filters.
    """
    db = get_db()
    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    period = period or today.strftime("%Y-%m")
    period_start = f"{period}-01"
    next_period = _next_period(period)
    next_start = f"{next_period}-01"

    # Resolve effective outlet filter (brand_ids → expand to outlet_ids)
    effective_outlets: Optional[list[str]] = None
    if brand_ids:
        outlet_ids_from_brand = []
        async for o in db.outlets.find({"brand_id": {"$in": brand_ids}, "deleted_at": None}):
            outlet_ids_from_brand.append(o["id"])
        if outlet_ids:
            effective_outlets = [o for o in outlet_ids if o in outlet_ids_from_brand]
        else:
            effective_outlets = outlet_ids_from_brand
    elif outlet_ids:
        effective_outlets = outlet_ids

    # Sales MTD (validated)
    validated = {"status": outlet_reads.SALES_VALIDATED, "outlet": effective_outlets}
    by_outlet: list[dict] = []
    sales_mtd = 0      # P3/F7a (ADR-0012): total KPI dalam integer sen, rupiah hanya di respons
    for d in await outlet_reads.sales_totals(group_by="outlet_id", order="total_desc", date_from=period_start,
                                             date_before=next_start, **validated):
        sales_mtd += int(d["total"])
        by_outlet.append({
            "outlet_id": d["_id"],
            "total": cents_to_float(int(d["total"])),   # ADR-0012 F3: Σ integer sen → rupiah tepat
            "trx": d["trx"], "days": d["days"],
        })

    # Sales WTD (Mon–today)
    weekday = today.weekday()  # 0=Mon
    week_start = (today - timedelta(days=weekday)).isoformat()
    week_end = today.isoformat()
    wtd_total = await outlet_reads.total_sales_sen(date_from=week_start, date_to=week_end, **validated)

    # Today
    today_total = await outlet_reads.total_sales_sen(on=today.isoformat(), **validated)

    # Inventory value — satu fungsi valuasi (L-15); lingkup = toko efektif (dulu >1 toko → nilai seluruh grup, E-21)
    val = await inventory_service.valuation(outlet_ids=effective_outlets)
    inv_value = to_cents(val.get("total_value", 0) or 0, rounding=HALF_UP)   # rupiah valuasi (Σ sen F4) → sen
    inv_count = int(val.get("item_count", 0))

    # AP exposure
    # SSOT-03: AP exposure = open balance of AP ledger (same source as AP aging); P3/F2: saldo dalam sen
    ap_total = await finance_reads.ap_open_balance_sen(outlet=effective_outlets)

    # B13 fix: asyncio.gather for independent count queries (was sequential) — antrean validasi & opname berjalan
    import asyncio as _aio
    pending_validations, opname_pending = await _aio.gather(
        outlet_reads.count_awaiting_validation(outlet=effective_outlets),
        inventory_reads.count_opname(status="in_progress", outlet=effective_outlets),
    )

    # Outlet name resolve — batch from DB (already 1 query, improve projection)
    outlets_by_id = {}
    async for o in db.outlets.find({}, {"id": 1, "name": 1, "_id": 0}):
        outlets_by_id[o["id"]] = o.get("name", o["id"])
    for r in by_outlet:
        r["outlet_name"] = outlets_by_id.get(r["outlet_id"], r["outlet_id"])

    return {
        "period": period,
        "today_iso": today.isoformat(),
        "week_start": week_start,
        "sales_today": cents_to_float(today_total),
        "sales_wtd": cents_to_float(wtd_total),
        "sales_mtd": cents_to_float(sales_mtd),
        "top_outlets": by_outlet[:5],
        "inventory_value": cents_to_float(inv_value),
        "inventory_item_count": inv_count,
        "ap_exposure": cents_to_float(ap_total),
        "pending_validations": pending_validations,
        "opname_pending": opname_pending,
    }


@cache_or_compute("exec_sales_trend", ttl_sec=60)
async def sales_trend(
    *,
    days: int = 30,
    dim_outlet: Optional[str] = None,
    brand_ids: Optional[list[str]] = None,
    outlet_ids: Optional[list[str]] = None,
) -> dict:
    """Daily sales trend, last `days` days. Returns {dates:[], totals:[]}.

    Phase 9A: optional brand_ids / outlet_ids multi-select filters.
    """
    db = get_db()
    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    start = today - timedelta(days=days - 1)
    match: dict = {"status": outlet_reads.SALES_VALIDATED, "date_from": start.isoformat(), "date_to": today.isoformat()}
    # Resolve filters: dim_outlet (legacy single) > outlet_ids > brand_ids
    if dim_outlet:
        match["outlet"] = dim_outlet
    elif outlet_ids:
        match["outlet"] = list(outlet_ids)
    elif brand_ids:
        # Expand brands to outlets
        outlet_ids_from_brand = []
        async for o in db.outlets.find({"brand_id": {"$in": brand_ids}, "deleted_at": None}):
            outlet_ids_from_brand.append(o["id"])
        if outlet_ids_from_brand:
            match["outlet"] = outlet_ids_from_brand
        else:
            # No outlet for these brands → empty
            return {
                "days": days,
                "start": start.isoformat(),
                "end": today.isoformat(),
                "series": [{"date": (start + timedelta(days=i)).isoformat(), "total": 0.0, "trx": 0}
                           for i in range(days)],
                "total": 0.0,
                "avg_daily": 0.0,
            }
    by_date = {}
    for d in await outlet_reads.sales_totals(group_by="sales_date", order="key", **match):
        by_date[d["_id"]] = {"total": int(d["total"]), "trx": int(d["trx"] or 0)}
    series = []
    total = 0      # P3/F7a (ADR-0012): Σ integer sen; rata-rata harian dibulatkan sekali (HALF_UP)
    cursor_date = start
    while cursor_date <= today:
        iso = cursor_date.isoformat()
        rec = by_date.get(iso, {"total": 0, "trx": 0})
        total += rec["total"]
        series.append({"date": iso, "total": cents_to_float(rec["total"]), "trx": rec["trx"]})
        cursor_date += timedelta(days=1)
    return {
        "days": days,
        "start": start.isoformat(),
        "end": today.isoformat(),
        "series": series,
        "total": cents_to_float(total),
        "avg_daily": cents_to_float(prorate(total, 1, len(series))) if series else 0.0,
    }


def _next_period(period: str) -> str:
    y, m = [int(x) for x in period.split("-")]
    m += 1
    if m > 12:
        m = 1
        y += 1
    return f"{y:04d}-{m:02d}"


@cache_or_compute("exec_sales_heatmap", ttl_sec=300)
async def sales_heatmap(
    *,
    period: Optional[str] = None,
    brand_ids: Optional[list[str]] = None,
    outlet_ids: Optional[list[str]] = None,
    metric: str = "revenue",
) -> dict:
    """Phase 4B: Generate sales heatmap (day-of-week × week matrix).
    
    Returns:
        {
            "period": "2024-05",
            "metric": "revenue",
            "weeks": ["Week 1", "Week 2", ...],
            "matrix": [
                {"day": "Mon", "values": [100000, 200000, ...]},
                {"day": "Tue", "values": [...]},
                ...
            ],
            "min": 0,
            "max": 500000,
        }
    """
    db = get_db()
    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    period = period or today.strftime("%Y-%m")
    period_start = f"{period}-01"
    next_period = _next_period(period)
    next_start = f"{next_period}-01"

    # Resolve effective outlet filter
    effective_outlets: Optional[list[str]] = None
    if brand_ids:
        outlet_ids_from_brand = []
        async for o in db.outlets.find({"brand_id": {"$in": brand_ids}, "deleted_at": None}):
            outlet_ids_from_brand.append(o["id"])
        if outlet_ids:
            effective_outlets = [o for o in outlet_ids if o in outlet_ids_from_brand]
        else:
            effective_outlets = outlet_ids_from_brand
    elif outlet_ids:
        effective_outlets = outlet_ids

    # Build match query
    # Aggregate by date
    daily_data = {}
    for d in await outlet_reads.sales_totals(group_by="sales_date", order="key", status=outlet_reads.SALES_VALIDATED,
                                             date_from=period_start, date_before=next_start, outlet=effective_outlets):
        date_str = d["_id"]
        daily_data[date_str] = {
            "revenue": cents_to_float(int(d["total"])),
            "trx": d["trx"],
        }

    # Build matrix: day-of-week (rows) × week (columns)
    start_date = datetime.strptime(period_start, "%Y-%m-%d").date()
    end_date = datetime.strptime(next_start, "%Y-%m-%d").date() - timedelta(days=1)

    # Determine week boundaries (start from first Monday of period or before)
    current = start_date
    while current.weekday() != 0:  # 0 = Monday
        current -= timedelta(days=1)

    # Build weeks
    weeks = []
    week_start = current
    while week_start <= end_date:
        week_end = week_start + timedelta(days=6)
        weeks.append({
            "start": week_start.isoformat(),
            "end": week_end.isoformat(),
            "label": f"W{len(weeks) + 1}",
        })
        week_start = week_end + timedelta(days=1)

    # Build matrix (7 days × N weeks)
    day_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    matrix = []
    min_val = float("inf")
    max_val = 0

    for day_idx in range(7):
        row = {"day": day_names[day_idx], "values": []}
        for week in weeks:
            week_start_date = datetime.fromisoformat(week["start"]).date()
            target_date = week_start_date + timedelta(days=day_idx)
            date_str = target_date.isoformat()
            
            # Only include if within actual period
            if start_date <= target_date <= end_date:
                value = daily_data.get(date_str, {}).get(metric, 0)
                row["values"].append({
                    "date": date_str,
                    "value": value,
                    "revenue": daily_data.get(date_str, {}).get("revenue", 0),
                    "trx": daily_data.get(date_str, {}).get("trx", 0),
                })
                if value > 0:
                    min_val = min(min_val, value)
                    max_val = max(max_val, value)
            else:
                row["values"].append(None)
        matrix.append(row)

    if min_val == float("inf"):
        min_val = 0

    return {
        "period": period,
        "metric": metric,
        "weeks": [w["label"] for w in weeks],
        "matrix": matrix,
        "min": min_val,
        "max": max_val,
    }
