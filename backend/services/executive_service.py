"""Executive services: KPI dashboards, drill-down, sales trend."""
import logging
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from core.clock import month_bounds, today_local
from datetime import datetime, timezone, timedelta
from typing import Optional

from core.db import get_db
from core.money import HALF_UP, cents_to_float, prorate, to_cents
from services import executive_service as _self_module  # noqa: F401  # for self ref
from services import inventory_service, outlet_reads, sales_days
from services._finance import reads as finance_reads, store_results
from services._inventory import reads as inventory_reads
from services.cache_service import cache_or_compute

logger = logging.getLogger("aurora.executive")


async def executive_home(*, outlet_ids: Optional[list[str]] = None):
    """Executive dashboard home - quick summary. `outlet_ids` = toko dalam konteks & lingkup (None = Group)."""
    kpi_data = await kpis(period=None, brand_ids=None, outlet_ids=outlet_ids)
    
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


def _rp(sen: Optional[int]) -> Optional[float]:
    return None if sen is None else cents_to_float(sen)


async def shown_outlet_ids(brand_id: Optional[str] = None) -> set[str]:
    """Toko aktif yang tercakup tampilan eksekutif tingkat Group (atau satu brand) — dasar cek CTL-02 di
    `routers/executive.py` (lingkup pengguna harus mencakup semuanya). P3 / G8: dulu query langsung di router."""
    q: dict = {"deleted_at": None, "active": {"$ne": False}}
    if brand_id:
        q["brand_id"] = brand_id
    return {o["id"] async for o in get_db().outlets.find(q, {"id": 1})}


async def outlets_of_brands(brand_ids: list[str]) -> list[str]:
    return [o["id"] async for o in get_db().outlets.find({"brand_id": {"$in": list(brand_ids)}, "deleted_at": None},
                                                         {"_id": 0, "id": 1})]


async def effective_outlets(*, brand_ids: Optional[list[str]] = None, outlet_ids: Optional[list[str]] = None,
                            ) -> Optional[list[str]]:
    """Toko yang ditampilkan = irisan semua pembatas; None = tanpa batas (Group). Irisan kosong → sentinel yang tidak
    cocok dengan toko mana pun (dulu daftar kosong dianggap "tanpa filter" = semua toko; M-062)."""
    picked = None if outlet_ids is None else list(outlet_ids)
    if brand_ids is not None:
        of_brand = await outlets_of_brands(brand_ids)
        picked = of_brand if picked is None else [o for o in picked if o in set(of_brand)]
    return picked if picked is None else (picked or ["__none__"])


async def brand_limit(user: dict) -> Optional[list[str]]:
    """Brand yang membatasi pengguna ini, atau None bila brand pada akunnya sudah mencakup semua toko (= tingkat Group:
    pendapatan & biaya Pusat yang tanpa brand ikut terhitung, sama dengan Laba Rugi)."""
    own = [b for b in user.get("brand_ids") or [] if b]
    if not own or "*" in own or "*" in (user.get("permissions") or []):
        return None
    return own if await shown_outlet_ids() - set(await outlets_of_brands(own)) else None


async def context_outlets(user: dict, *, brand_ids: Optional[list[str]] = None, outlet_ids: Optional[list[str]] = None,
                          outlet_id: Optional[str] = None) -> Optional[list[str]]:
    """Toko untuk layar eksekutif: konteks Brand/Toko yang diminta ∩ lingkup pengguna, fail-closed (M-062/M-063).

    Permintaan di luar lingkup → kosong; dulu diam-diam diperluas menjadi "semua toko saya", dan brand yang dipilih
    diabaikan bila pengguna punya daftar toko. Brand pada akun (`user.brand_ids`) tetap ikut membatasi bila diisi."""
    from core.security import resolve_outlet_filter
    allowed = resolve_outlet_filter(user, outlet_id)      # lingkup ∩ `outlet_id` ∩ konteks `brand_id` request
    if outlet_ids is not None:
        allowed = [o for o in outlet_ids if allowed is None or o in allowed]
    own = await brand_limit(user)
    if own:
        mine = set(await outlets_of_brands(own))
        allowed = sorted(mine if allowed is None else mine & set(allowed))
    return await effective_outlets(brand_ids=brand_ids, outlet_ids=allowed)


@cache_or_compute("exec_kpis", ttl_sec=60)
async def kpis(
    *,
    period: Optional[str] = None,
    brand_ids: Optional[list[str]] = None,
    outlet_ids: Optional[list[str]] = None,
) -> dict:
    """Top-level executive KPIs:
    - sales_mtd: Revenue bulan itu = pendapatan Laba Rugi untuk cakupan yang sama (M-042); hari ini/kemarin/WTD =
      penjualan harian tervalidasi. Semuanya tanpa service charge & pajak
    - inventory_value (latest valuation)
    - ap_exposure (sum unpaid GR)
    - opname_pending (in_progress sessions)
    - submitted_validations
    - top outlets by Revenue MTD
    - opname: tanda toko yang HPP bulan itu belum dibukukan (M-030)

    Phase 9A: optional brand_ids / outlet_ids filters.
    """
    db = get_db()
    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    period = period or today.strftime("%Y-%m")
    period_start = f"{period}-01"
    period_end = month_bounds(period)[1]

    shown = await effective_outlets(brand_ids=brand_ids, outlet_ids=outlet_ids)

    # Revenue MTD = Laba Rugi (jurnal tiap Daily Sales tervalidasi + pendapatan lain, mis. invoice pelanggan). Sen.
    validated = {"status": outlet_reads.SALES_VALIDATED, "outlet": shown}
    scope = store_results.outlets_scope(shown)
    rows = await store_results.pl_rows(period_start, period_end, scope=scope)
    revenue: dict[Optional[str], int] = {}
    for r in rows:
        if r["section"] == "revenue":
            revenue[r["outlet_id"]] = revenue.get(r["outlet_id"], 0) + r["amount"]
    days = {d["_id"]: d for d in await outlet_reads.sales_totals(group_by="outlet_id", date_from=period_start,
                                                                 date_to=period_end, **validated)}
    by_outlet = [{"outlet_id": oid, "total": cents_to_float(v), "trx": days.get(oid, {}).get("trx", 0),
                  "days": days.get(oid, {}).get("days", 0)}
                 for oid, v in sorted(revenue.items(), key=lambda x: -x[1]) if oid]

    # Sales WTD (Mon–today)
    weekday = today.weekday()  # 0=Mon
    week_start = (today - timedelta(days=weekday)).isoformat()
    week_end = today.isoformat()
    wtd_days = await outlet_reads.sales_totals(group_by="sales_date", date_from=week_start, date_to=week_end, **validated)
    wtd_total = sum(int(d["total"]) for d in wtd_days)

    # Hari ini & kemarin + berapa toko yang sudah melapor (M-061: belum ada laporan ≠ Rp 0)
    yesterday = today - timedelta(days=1)
    recent = await sales_days.load(shown, yesterday, today)
    today_total, yesterday_total = recent.total_sen(today), recent.total_sen(yesterday)
    expected = (recent.expected(today) | recent.reported(today)) or recent.active

    # Inventory value — satu fungsi valuasi (L-15); lingkup = toko efektif (dulu >1 toko → nilai seluruh grup, E-21)
    val = await inventory_service.valuation(outlet_ids=shown)
    inv_value = to_cents(val.get("total_value", 0) or 0, rounding=HALF_UP)   # rupiah valuasi (Σ sen F4) → sen
    inv_count = int(val.get("item_count", 0))

    # AP exposure
    # SSOT-03: AP exposure = open balance of AP ledger (same source as AP aging); P3/F2: saldo dalam sen
    ap_total = await finance_reads.ap_open_balance_sen(outlet=shown)

    # B13 fix: asyncio.gather for independent count queries (was sequential) — antrean validasi & opname berjalan
    import asyncio as _aio
    pending_validations, today_awaiting, opname_pending = await _aio.gather(
        outlet_reads.count_awaiting_validation(outlet=shown),
        outlet_reads.count_awaiting_validation(outlet=shown, on=today.isoformat()),
        inventory_reads.count_opname(status="in_progress", outlet=shown),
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
        "sales_today": _rp(today_total),            # None = belum ada toko yang melapor
        "today_reported_outlets": len(recent.reported(today)),
        "today_awaiting_validation": today_awaiting,
        "sales_yesterday": _rp(yesterday_total),
        "yesterday_iso": yesterday.isoformat(),
        "yesterday_reported_outlets": len(recent.reported(yesterday)),
        "outlets_expected": len(expected),          # toko yang ditunggu laporannya hari ini
        "wtd_reported_days": len(wtd_days),
        "sales_wtd": cents_to_float(wtd_total),
        "sales_mtd": cents_to_float(sum(revenue.values())),
        "opname": await store_results.opname_note(period_start, period_end, scope=scope, rows=rows),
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
    brand_ids: Optional[list[str]] = None,
    outlet_ids: Optional[list[str]] = None,
) -> dict:
    """Tren penjualan harian `days` hari s.d. hari LENGKAP terakhir (`sales_days`), beserta pembandingnya.

    M-059: hari yang belum dilaporkan = `total: None` (bukan 0) dan tidak ikut total/rata-rata/persen; hari sesudah
    `end` yang belum lengkap tetap ada di `series` (`complete: False`) supaya layar bisa menandainya.
    M-060: `comparison` = `days` hari tepat sebelum `start` (sama panjang); `delta_pct` None bila tidak sebanding."""
    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    shown = await effective_outlets(brand_ids=brand_ids, outlet_ids=outlet_ids)
    sd = await sales_days.load(shown, today - timedelta(days=sales_days.MAX_LAG + 2 * days), today)
    last = sd.last_complete(today)
    end = last or today
    start = end - timedelta(days=days - 1)
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    series = []
    for i in range((today - start).days + 1):
        d = start + timedelta(days=i)
        series.append({"date": d.isoformat(), "total": _rp(sd.total_sen(d)), "trx": sd.trx(d),
                       "reported_outlets": len(sd.reported(d)), "expected_outlets": len(sd.expected(d) | sd.reported(d)),
                       "complete": sd.complete(d)})
    cur, prev = sd.window(start, end), sd.window(prev_start, prev_end)      # P3/F7a (ADR-0012): Σ integer sen
    return {
        "days": days,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "last_complete_date": last.isoformat() if last else None,
        "series": series,
        "total": cents_to_float(cur[0]),
        "reported_days": cur[1],
        "avg_daily": cents_to_float(prorate(cur[0], 1, cur[1])) if cur[1] else 0.0,   # per hari yang dilaporkan
        "comparison": {
            "start": prev_start.isoformat(), "end": prev_end.isoformat(), "total": cents_to_float(prev[0]),
            "reported_days": prev[1],
            # tanpa satu pun hari lengkap, jendelanya berisi hari yang belum selesai → tidak dibandingkan
            "delta_pct": sales_days.delta_pct(cur, prev) if last else None,
        },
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
    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    period = period or today.strftime("%Y-%m")
    period_start = f"{period}-01"
    next_period = _next_period(period)
    next_start = f"{next_period}-01"

    shown = await effective_outlets(brand_ids=brand_ids, outlet_ids=outlet_ids)

    # Build match query
    # Aggregate by date
    daily_data = {}
    for d in await outlet_reads.sales_totals(group_by="sales_date", order="key", status=outlet_reads.SALES_VALIDATED,
                                             date_from=period_start, date_before=next_start, outlet=shown):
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
                rec = daily_data.get(date_str, {})       # M-059: hari tanpa laporan = None, bukan 0
                value = rec.get(metric)
                row["values"].append({
                    "date": date_str,
                    "value": value,
                    "revenue": rec.get("revenue"),
                    "trx": rec.get("trx"),
                })
                if value and value > 0:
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
