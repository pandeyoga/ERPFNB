"""Outlet-level drilldown.

Angka domain lain dibaca lewat fungsi resmi pemiliknya (audit skema 11 Des 2026, AK1): order KDO/BDO →
kdo_bdo_service.count_orders, insentif → _hr.incentive.outlet_period_totals, service charge →
hr_service.list_service_charge. Query langsung ke koleksi domain lain yang tersisa di sini adalah utang lama
(tests/collection_access_baseline.json).
"""
from __future__ import annotations

from core.clock import today_str as _biz_today  # SSOT-11: WIB business date
from typing import Optional

from core.db import get_db
from core.exceptions import NotFoundError
from core.money import HALF_UP, cents_to_float, prorate, read_cents, to_cents
from services._exec_drilldown._common import _resolve_period, _period_to_range, daily_sales_window
from services import outlet_reads
from services._inventory import reads as inventory_reads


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
    today_sales_doc = await outlet_reads.get_sales(outlet=outlet_id, on=today_str)
    # Petty cash lewat fungsi resmi modul outlet. Dulu menghitung status "draft" (tidak pernah ditulis → selalu 0)
    # dan saldo dari balance_after transaksi terbaru, bukan dari fungsi saldo pemiliknya.
    from services import outlet_service
    pc_balance = await outlet_service.petty_cash_balance(outlet_id)
    pc_pending = await outlet_service.petty_cash_pending_count(outlet_id)
    opname_active = await inventory_reads.count_opname(outlet=outlet_id, status="in_progress")
    from services import kdo_bdo_service
    kdo_pending = await kdo_bdo_service.count_orders(kinds=["kdo"], outlet_ids=[outlet_id], status="draft")
    bdo_pending = await kdo_bdo_service.count_orders(kinds=["bdo"], outlet_ids=[outlet_id], status="draft")
    from services.daily_close_service import last_close_date
    daily_ops = {"today_sales_status": (today_sales_doc or {}).get("status"), "today_sales": cents_to_float(outlet_reads.net_sales_sen(today_sales_doc or {})), "today_received": cents_to_float(read_cents(today_sales_doc or {}, "grand_total")), "petty_cash_balance": pc_balance, "petty_cash_pending": pc_pending, "opname_active": opname_active, "kdo_pending": kdo_pending, "bdo_pending": bdo_pending, "last_close_date": await last_close_date(outlet_id)}

    # P&L — P3/F7a (ADR-0012): nominal dijumlah dalam integer sen, rupiah hanya di respons
    rp = cents_to_float
    trx = days_count = 0
    service_total = tax_total = pc_expense = up_expense = 0
    for ds in await outlet_reads.find_sales(outlet=outlet_id, status=outlet_reads.SALES_VALIDATED, date_from=period_start,
                                            date_before=next_start):
        trx += int(ds.get("transaction_count", 0) or 0)
        days_count += 1
        service_total += read_cents(ds, "service_charge")
        tax_total += read_cents(ds, "tax_amount")
    for pc in await outlet_reads.find_petty_cash(outlet=outlet_id, date_from=period_start, date_before=next_start,
                                                 status=["approved", "posted", "submitted"]):
        if pc.get("type") in ("purchase", "expense") or pc.get("type") is None:
            pc_expense += read_cents(pc, "amount")
    for up in await outlet_reads.find_urgent_purchases(outlet=outlet_id, date_from=period_start, date_before=next_start,
                                                       status=["approved", "posted"]):
        up_expense += read_cents(up, "total")
    # FIN-17/RPT-08: outlet P&L = GL P&L (net revenue buckets, COGS = usage, not purchases)
    from services._finance.reports import profit_loss as _gl_pl
    gl = await _gl_pl(period=period_start[:7], compare_prev=False, outlet_id=outlet_id)
    revenue, cogs, opex = (to_cents(gl[k]["total"], rounding=HALF_UP) for k in ("revenue", "cogs", "expense"))
    gross_profit = revenue - cogs
    net = gross_profit - opex
    final = gl["opname"]["final"]       # M-030: belum opname → margin tidak ditampilkan sebagai angka biasa
    # money-ok: persentase (rasio dua nominal sen)
    gp_pct, net_pct = (round((x / revenue * 100) if revenue else 0, 2) if final else None for x in (gross_profit, net))
    # M-040: semua akun beban buku besar toko ini — Gross Profit − Σ baris = Net. Petty cash & urgent purchase di bawah
    # hanya keterangan (sudah tercatat di akunnya), bukan pengurang tambahan.
    opex_lines = [{"code": r["code"], "name": r["name"], "amount": r["amount"]} for r in gl["expense"]["rows"]]
    pl = {"revenue": rp(revenue), "cogs": rp(cogs), "gross_profit": rp(gross_profit), "gp_pct": gp_pct, "opex": rp(opex), "opex_lines": opex_lines, "petty_cash_expense": rp(pc_expense), "urgent_purchase_expense": rp(up_expense), "service": rp(service_total), "tax": rp(tax_total), "net": rp(net), "net_margin_pct": net_pct, "opname": gl["opname"], "transaction_count": int(trx), "days_active": int(days_count), "avg_daily_sales": rp(prorate(revenue, 1, days_count)) if days_count else 0.0}

    # Inventory
    from services import inventory_service
    val = await inventory_service.valuation(outlet_id=outlet_id)
    inv_value = to_cents(val.get("total_value", 0) or 0, rounding=HALF_UP)     # F7a: rupiah valuasi → sen
    inv_count = int(val.get("item_count", 0) or 0)
    # M-083/M-172: hitungan yang sama dengan Low Stock Alert (di bawah par atau habis, termasuk item yang belum pernah
    # bergerak). Dulu hanya item yang pernah bergerak dengan stok ≤ 0 → "0, sehat" padahal puluhan item habis.
    from services import inventory_matrix_service
    low_stock = (await inventory_matrix_service.low_stock(outlet_ids=[outlet_id], limit=0))["total_below"]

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

    # Sales trend (30d) — hari tanpa laporan = None
    dates, cells = await daily_sales_window([outlet_id])
    trend_series = []
    for d in dates:
        c = cells.get((outlet_id, d))
        trend_series.append({"date": d, "total": rp(c["total"]) if c else None, "trx": c["trx"] if c else None})

    return {"header": header, "period": period, "daily_ops": daily_ops, "pl": pl, "inventory": {"valuation": rp(inv_value), "item_count": inv_count, "low_stock_count": low_stock}, "staff": staff, "trend": trend_series}
