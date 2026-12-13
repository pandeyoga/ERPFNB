"""Outlet-level drilldown.

Angka domain lain dibaca lewat fungsi resmi pemiliknya (audit skema 11 Des 2026, AK1): order KDO/BDO →
kdo_bdo_service.count_orders, insentif → _hr.incentive.outlet_period_totals, service charge →
hr_service.list_service_charge. Query langsung ke koleksi domain lain yang tersisa di sini adalah utang lama
(tests/collection_access_baseline.json).
"""
from __future__ import annotations

from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from core.clock import today_local
from datetime import timedelta
from typing import Optional

from core.db import get_db
from core.exceptions import NotFoundError
from core.money import HALF_UP, cents_to_float, prorate, read_cents, to_cents
from services._exec_drilldown._common import _resolve_period, _period_to_range


async def outlet_drilldown(*, outlet_id: str, period: Optional[str] = None) -> dict:
    db = get_db()
    period = _resolve_period(period)
    period_start, next_start = _period_to_range(period)
    today_str = _biz_today()

    outlet = await db.outlets.find_one({"id": outlet_id, "deleted_at": None})
    if not outlet:
        raise NotFoundError(f"Outlet {outlet_id} tidak ditemukan")
    brand = None
    if outlet.get("brand_id"):
        brand = await db.brands.find_one({"id": outlet["brand_id"], "deleted_at": None})

    header = {"outlet_id": outlet["id"], "outlet_name": outlet.get("name", outlet["id"]), "outlet_code": outlet.get("code", ""), "brand_id": outlet.get("brand_id"), "brand_name": (brand or {}).get("name") if brand else None, "address": outlet.get("address"), "open_time": outlet.get("open_time"), "close_time": outlet.get("close_time")}

    # Daily ops
    today_sales_doc = await db.daily_sales.find_one({"outlet_id": outlet_id, "sales_date": today_str, "deleted_at": None})
    # Petty cash lewat fungsi resmi modul outlet. Dulu menghitung status "draft" (tidak pernah ditulis → selalu 0)
    # dan saldo dari balance_after transaksi terbaru, bukan dari fungsi saldo pemiliknya.
    from services import outlet_service
    pc_balance = await outlet_service.petty_cash_balance(outlet_id)
    pc_pending = await outlet_service.petty_cash_pending_count(outlet_id)
    opname_active = await db.opname_sessions.count_documents({"outlet_id": outlet_id, "status": "in_progress", "deleted_at": None})
    from services import kdo_bdo_service
    kdo_pending = await kdo_bdo_service.count_orders(kinds=["kdo"], outlet_ids=[outlet_id], status="draft")
    bdo_pending = await kdo_bdo_service.count_orders(kinds=["bdo"], outlet_ids=[outlet_id], status="draft")
    last_close = await db.daily_close_records.find_one({"outlet_id": outlet_id, "deleted_at": None}, sort=[("close_date", -1)])
    daily_ops = {"today_sales_status": (today_sales_doc or {}).get("status"), "today_grand_total": cents_to_float(read_cents(today_sales_doc or {}, "grand_total")), "petty_cash_balance": pc_balance, "petty_cash_pending": pc_pending, "opname_active": opname_active, "kdo_pending": kdo_pending, "bdo_pending": bdo_pending, "last_close_date": (last_close or {}).get("close_date")}

    # P&L — P3/F7a (ADR-0012): nominal dijumlah dalam integer sen, rupiah hanya di respons
    rp = cents_to_float
    trx = days_count = 0
    service_total = tax_total = pc_expense = up_expense = 0
    async for ds in db.daily_sales.find({"outlet_id": outlet_id, "deleted_at": None, "status": "validated", "sales_date": {"$gte": period_start, "$lt": next_start}}):
        trx += int(ds.get("transaction_count", 0) or 0)
        days_count += 1
        service_total += read_cents(ds, "service_charge")
        tax_total += read_cents(ds, "tax_amount")
    async for pc in db.petty_cash_transactions.find({"outlet_id": outlet_id, "deleted_at": None, "txn_date": {"$gte": period_start, "$lt": next_start}, "status": {"$in": ["approved", "posted", "submitted"]}}):
        if pc.get("type") in ("purchase", "expense") or pc.get("type") is None:
            pc_expense += read_cents(pc, "amount")
    async for up in db.urgent_purchases.find({"outlet_id": outlet_id, "deleted_at": None, "purchase_date": {"$gte": period_start, "$lt": next_start}, "status": {"$in": ["approved", "posted"]}}):
        up_expense += read_cents(up, "total")
    # FIN-17/RPT-08: outlet P&L = GL P&L (net revenue buckets, COGS = usage, not purchases)
    from services._finance.reports import profit_loss as _gl_pl
    gl = await _gl_pl(period=period_start[:7], compare_prev=False, outlet_id=outlet_id)
    revenue, cogs, opex = (to_cents(gl[k]["total"], rounding=HALF_UP) for k in ("revenue", "cogs", "expense"))
    gross_profit = revenue - cogs
    net = gross_profit - opex
    # money-ok: persentase (rasio dua nominal sen)
    gp_pct, net_pct = (round((x / revenue * 100) if revenue else 0, 2) for x in (gross_profit, net))
    pl = {"revenue": rp(revenue), "cogs": rp(cogs), "gross_profit": rp(gross_profit), "gp_pct": gp_pct, "opex": rp(opex), "petty_cash_expense": rp(pc_expense), "urgent_purchase_expense": rp(up_expense), "service": rp(service_total), "tax": rp(tax_total), "net": rp(net), "net_margin_pct": net_pct, "transaction_count": int(trx), "days_active": int(days_count), "avg_daily_sales": rp(prorate(revenue, 1, days_count)) if days_count else 0.0}

    # Inventory
    from services import inventory_service
    val = await inventory_service.valuation(outlet_id=outlet_id)
    inv_value = to_cents(val.get("total_value", 0) or 0, rounding=HALF_UP)     # F7a: rupiah valuasi → sen
    inv_count = int(val.get("item_count", 0) or 0)
    low_stock = 0
    try:
        balances, _ = await inventory_service.stock_balance(outlet_ids=[outlet_id], page=1, per_page=500)
        low_stock = len([b for b in balances if float(b.get("qty", 0) or 0) <= 0])
    except Exception:  # noqa: BLE001
        pass

    # Staff
    employee_count = await db.employees.count_documents({"outlet_id": outlet_id, "deleted_at": None})
    # Dulu membaca koleksi `incentives` (tidak pernah ada) → selalu 0 (audit B8); field SC dulu `distributable_amount`
    # (yang ditulis modul SC: `distributable`) → selalu 0.
    from services import hr_service
    from services._hr.incentive import outlet_period_totals
    incentive_total = to_cents((await outlet_period_totals(period=period, outlet_ids=[outlet_id])).get(outlet_id, 0),
                               rounding=HALF_UP)
    sc_rows, _ = await hr_service.list_service_charge(period=period, outlet_id=outlet_id, per_page=1)
    service_period = sc_rows[0] if sc_rows else None
    staff = {"employee_count": employee_count, "incentive_period_total": rp(incentive_total), "service_charge_distributed": rp(read_cents(service_period or {}, "distributable")), "service_charge_status": (service_period or {}).get("status", "not_calculated")}

    # Sales trend (30d)
    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    start_30 = today - timedelta(days=29)
    dates = [(start_30 + timedelta(days=i)).isoformat() for i in range(30)]
    series_map: dict[str, int] = {}      # sen per tanggal
    async for ds in db.daily_sales.find({"outlet_id": outlet_id, "deleted_at": None, "status": "validated", "sales_date": {"$gte": start_30.isoformat(), "$lte": today.isoformat()}}):
        d = ds.get("sales_date")
        if d:
            series_map[d] = series_map.get(d, 0) + read_cents(ds, "grand_total")
    trend_series = [{"date": d, "total": rp(series_map.get(d, 0))} for d in dates]

    return {"header": header, "period": period, "daily_ops": daily_ops, "pl": pl, "inventory": {"valuation": rp(inv_value), "item_count": inv_count, "low_stock_count": low_stock}, "staff": staff, "trend": trend_series}
