"""Brand-level drilldown."""
from __future__ import annotations

from typing import Optional

from core.clock import month_bounds
from core.db import get_db
from core.exceptions import NotFoundError
from core.money import HALF_UP, cents_to_float, read_cents, to_cents
from services._exec_drilldown._common import _resolve_period, _period_to_range, daily_sales_window
from services._finance.store_results import opname_note, outlets_scope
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
    received_total = net_sales = trx_total = service_total = tax_total = 0
    for ds in await outlet_reads.find_sales(status=outlet_reads.SALES_VALIDATED, outlet=list(outlet_ids),
                                            date_from=period_start, date_before=next_start):
        oid = ds.get("outlet_id")
        received, amount = read_cents(ds, "grand_total"), outlet_reads.net_sales_sen(ds)
        if received <= 0:
            continue
        received_total += received
        net_sales += amount
        trx_total += int(ds.get("transaction_count", 0) or 0)
        service_total += read_cents(ds, "service_charge")
        tax_total += read_cents(ds, "tax_amount")
        row = by_outlet.setdefault(oid, {"outlet_id": oid, "outlet_name": outlets_by_id[oid].get("name", oid), "code": outlets_by_id[oid].get("code", ""), "total": 0, "trx": 0, "days": 0})
        row["total"] += amount
        row["trx"] += int(ds.get("transaction_count", 0) or 0)
        row["days"] += 1

    # money-ok: persentase (rasio dua nominal sen)
    outlets_list = [{**r, "total": rp(r["total"]), "share_pct": round((r["total"] / net_sales) * 100, 2) if net_sales else 0.0} for r in sorted(by_outlet.values(), key=lambda x: x["total"], reverse=True)]

    # FIN-17/RPT-08 parity: brand P&L = Σ outlet GL P&L (net revenue, COGS = usage) — the same
    # source as the outlet drilldown. Previously COGS = goods receipts (purchases) and revenue =
    # gross daily sales, so a brand showed GP 95.9% while its only outlet showed 65.1%.
    # Keputusan pemilik 2026-12-23: KPI `revenue_mtd` ikut memakai revenue neto GL ini (dulu penjualan kotor harian, incl.
    # pajak & service, sehingga tidak cocok dengan GP%/Net di sebelahnya); yang dibayar tamu ("Total diterima") tetap di `gross_sales`.
    # M-042: daftar toko & tren harian = penjualan tanpa service charge & pajak, dasar yang sama dengan revenue GL.
    from services._finance.reports import profit_loss as _gl_pl
    gl_revenue = cogs_total = opex_total = 0
    for oid in outlet_ids:
        gl = await _gl_pl(period=period_start[:7], compare_prev=False, outlet_id=oid)
        gl_revenue += to_cents(gl["revenue"]["total"], rounding=HALF_UP)
        cogs_total += to_cents(gl["cogs"]["total"], rounding=HALF_UP)
        opex_total += to_cents(gl["expense"]["total"], rounding=HALF_UP)
    gross_profit = gl_revenue - cogs_total
    net = gross_profit - opex_total
    opname = await opname_note(*month_bounds(period), scope=outlets_scope(outlet_ids))      # M-030
    # money-ok: persentase (rasio dua nominal sen)
    gp_pct = None if not opname["final"] else round(gross_profit / gl_revenue * 100, 2) if gl_revenue else 0

    dates, cells = await daily_sales_window(outlet_ids)      # hari tanpa laporan = None, bukan Rp 0
    trend_series = []
    for o in outlet_docs:
        daily = [cells.get((o["id"], d)) for d in dates]
        trend_series.append({"outlet_id": o["id"], "outlet_name": o.get("name", o["id"]),
                             "daily": [rp(c["total"]) if c else None for c in daily],
                             "total": rp(sum(c["total"] for c in daily if c))})

    return {
        "brand": brand_info, "period": period,
        "kpis": {"revenue_mtd": rp(gl_revenue), "gross_sales": rp(received_total), "trx": trx_total, "outlet_count": len(outlet_docs), "active_outlets": len([o for o in by_outlet.values() if o["total"] > 0]), "cogs": rp(cogs_total), "gp_pct": gp_pct, "net": rp(net), "opname": opname},
        "outlets": outlets_list, "cost_structure": {"revenue": rp(gl_revenue), "cogs": rp(cogs_total), "opex": rp(opex_total), "service": rp(service_total), "tax": rp(tax_total), "net": rp(net)},
        "trends": {"dates": dates, "series": trend_series},
    }
