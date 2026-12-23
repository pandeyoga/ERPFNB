"""Brand-level drilldown."""
from __future__ import annotations

from datetime import timedelta
from typing import Optional

from core.db import get_db
from core.clock import today_local
from core.exceptions import NotFoundError
from core.money import HALF_UP, cents_to_float, read_cents, to_cents
from services._exec_drilldown._common import _resolve_period, _period_to_range
from services import outlet_reads


async def brand_drilldown(*, brand_id: str, period: Optional[str] = None) -> dict:
    db = get_db()
    period = _resolve_period(period)
    period_start, next_start = _period_to_range(period)

    brand = await db.brands.find_one({"id": brand_id, "deleted_at": None})
    if not brand:
        raise NotFoundError(f"Brand {brand_id} tidak ditemukan")
    brand_info = {"id": brand["id"], "name": brand.get("name", brand["id"]), "code": brand.get("code", ""), "color": brand.get("color"), "logo_url": brand.get("logo_url")}

    outlet_docs: list[dict] = []
    async for o in db.outlets.find({"brand_id": brand_id, "deleted_at": None}):
        outlet_docs.append(o)
    outlets_by_id = {o["id"]: o for o in outlet_docs}
    outlet_ids = list(outlets_by_id.keys())

    if not outlet_ids:
        return {"brand": brand_info, "period": period, "kpis": {"revenue_mtd": 0, "gross_sales": 0, "trx": 0, "outlet_count": 0, "active_outlets": 0, "cogs": 0, "gp_pct": 0, "net": 0}, "outlets": [], "cost_structure": {"revenue": 0, "cogs": 0, "opex": 0, "service": 0, "tax": 0, "net": 0}, "trends": {"dates": [], "series": []}}

    # P3/F7a (ADR-0012): nominal dijumlah dalam integer sen, rupiah hanya di respons
    rp = cents_to_float
    by_outlet: dict[str, dict] = {}
    gross_sales = trx_total = service_total = tax_total = 0
    for ds in await outlet_reads.find_sales(status=outlet_reads.SALES_VALIDATED, outlet=list(outlet_ids),
                                            date_from=period_start, date_before=next_start):
        oid = ds.get("outlet_id")
        amount = read_cents(ds, "grand_total")
        if amount <= 0:
            continue
        gross_sales += amount
        trx_total += int(ds.get("transaction_count", 0) or 0)
        service_total += read_cents(ds, "service_charge")
        tax_total += read_cents(ds, "tax_amount")
        row = by_outlet.setdefault(oid, {"outlet_id": oid, "outlet_name": outlets_by_id[oid].get("name", oid), "code": outlets_by_id[oid].get("code", ""), "total": 0, "trx": 0, "days": 0})
        row["total"] += amount
        row["trx"] += int(ds.get("transaction_count", 0) or 0)
        row["days"] += 1

    # money-ok: persentase (rasio dua nominal sen)
    outlets_list = [{**r, "total": rp(r["total"]), "share_pct": round((r["total"] / gross_sales) * 100, 2) if gross_sales else 0.0} for r in sorted(by_outlet.values(), key=lambda x: x["total"], reverse=True)]

    # FIN-17/RPT-08 parity: brand P&L = Σ outlet GL P&L (net revenue, COGS = usage) — the same
    # source as the outlet drilldown. Previously COGS = goods receipts (purchases) and revenue =
    # gross daily sales, so a brand showed GP 95.9% while its only outlet showed 65.1%.
    # Keputusan pemilik 2026-12-23: KPI `revenue_mtd` ikut memakai revenue neto GL ini (dulu penjualan kotor harian, incl.
    # pajak & service, sehingga tidak cocok dengan GP%/Net di sebelahnya); penjualan kotor tetap tersedia di `gross_sales`.
    from services._finance.reports import profit_loss as _gl_pl
    gl_revenue = cogs_total = opex_total = 0
    for oid in outlet_ids:
        gl = await _gl_pl(period=period_start[:7], compare_prev=False, outlet_id=oid)
        gl_revenue += to_cents(gl["revenue"]["total"], rounding=HALF_UP)
        cogs_total += to_cents(gl["cogs"]["total"], rounding=HALF_UP)
        opex_total += to_cents(gl["expense"]["total"], rounding=HALF_UP)
    gross_profit = gl_revenue - cogs_total
    net = gross_profit - opex_total
    gp_pct = (gross_profit / gl_revenue * 100) if gl_revenue else 0

    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    start_30 = today - timedelta(days=29)
    dates = [(start_30 + timedelta(days=i)).isoformat() for i in range(30)]
    series_by_outlet: dict[str, dict[str, int]] = {}      # sen per toko per tanggal
    for ds in await outlet_reads.find_sales(status=outlet_reads.SALES_VALIDATED, outlet=list(outlet_ids),
                                            date_from=start_30.isoformat(), date_to=today.isoformat()):
        oid = ds.get("outlet_id")
        d = ds.get("sales_date")
        if oid and d:
            bucket = series_by_outlet.setdefault(oid, {})
            bucket[d] = bucket.get(d, 0) + read_cents(ds, "grand_total")

    trend_series = [{"outlet_id": o["id"], "outlet_name": o.get("name", o["id"]), "daily": [rp(series_by_outlet.get(o["id"], {}).get(d, 0)) for d in dates], "total": rp(sum(series_by_outlet.get(o["id"], {}).values()))} for o in outlet_docs]

    return {
        "brand": brand_info, "period": period,
        "kpis": {"revenue_mtd": rp(gl_revenue), "gross_sales": rp(gross_sales), "trx": trx_total, "outlet_count": len(outlet_docs), "active_outlets": len([o for o in by_outlet.values() if o["total"] > 0]), "cogs": rp(cogs_total), "gp_pct": round(gp_pct, 2), "net": rp(net)},
        "outlets": outlets_list, "cost_structure": {"revenue": rp(gl_revenue), "cogs": rp(cogs_total), "opex": rp(opex_total), "service": rp(service_total), "tax": rp(tax_total), "net": rp(net)},
        "trends": {"dates": dates, "series": trend_series},
    }
