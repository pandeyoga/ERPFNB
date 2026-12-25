"""reports_excel_sales_service — Excel export functions."""
from __future__ import annotations
import logging
from datetime import datetime, timezone
from typing import Optional
from core.db import get_db
from core.money import cents_to_float, read_cents, to_cents
from core.exceptions import ValidationError
logger = logging.getLogger("aurora.reports")


def _parse_date(s, *, fallback_today=False):
    if not s:
        return datetime.now(timezone.utc) if fallback_today else None
    try:
        return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError as e:
        raise ValidationError(f"Invalid date format: {s}") from e

async def daily_sales_rows(
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None,
    brand_ids: Optional[list[str]] = None,
) -> list[dict]:
    """Baris laporan Daily Sales (sales tervalidasi, urut tanggal lalu outlet).

    Satu sumber untuk ekspor Excel dan pratinjau di layar (/api/reports/sales/daily-sales).
    """
    from services import outlet_reads
    db = get_db()
    outlet_map = {o["id"]: o.get("name", o["id"])
                  async for o in db.outlets.find({"deleted_at": None}, {"id": 1, "name": 1})}
    brand_map = {b["id"]: b.get("name", b["id"])
                 async for b in db.brands.find({"deleted_at": None}, {"id": 1, "name": 1})}

    rows = []
    for doc in await outlet_reads.find_sales(status=outlet_reads.SALES_VALIDATED, date_from=date_from or None,
                                             date_to=date_to or None, outlet=list(outlet_ids) if outlet_ids else None,
                                             brand=list(brand_ids) if brand_ids else None,
                                             sort=[("sales_date", 1), ("outlet_id", 1)]):
        rows.append({
            "id": doc.get("id"),
            "sales_date": doc.get("sales_date"),
            "outlet_id": doc.get("outlet_id"),
            "outlet_name": outlet_map.get(doc.get("outlet_id"), doc.get("outlet_id") or ""),
            "brand_id": doc.get("brand_id"),
            "brand_name": brand_map.get(doc.get("brand_id"), doc.get("brand_id") or ""),
            # M-042: penjualan tanpa service charge & pajak = revenue; grand_total = total diterima dari tamu
            "net_sales": cents_to_float(outlet_reads.net_sales_sen(doc)),
            "service_charge": cents_to_float(read_cents(doc, "service_charge")),
            "tax_amount": cents_to_float(read_cents(doc, "tax_amount")),
            "grand_total": cents_to_float(read_cents(doc, "grand_total")),
            "transaction_count": int(doc.get("transaction_count", 0) or 0),
            "status": doc.get("status", ""),
        })
    return rows


async def _write_outside_note(ws, row: int, *, date_from, date_to, reported_sen: int, pl_amounts: Optional[bool]) -> None:
    """Baris keterangan di bawah total laporan semua toko: pendapatan Laba Rugi yang tidak termasuk (M-042). Ditulis sesudah
    lebar kolom diatur. `pl_amounts` None = laporan disaring atau pembaca berlingkup toko, tanpa keterangan."""
    from services._finance.store_results import outside_daily_sales
    if pl_amounts is not None:
        ws.cell(row=row, column=1).value = await outside_daily_sales(date_from or None, date_to or None, reported_sen=reported_sen,
                                                                     amounts=pl_amounts)


async def generate_daily_sales_excel(
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None,
    brand_ids: Optional[list[str]] = None,
    pl_amounts: Optional[bool] = None,
):
    """Generate Daily Sales Summary Excel report.
    
    Columns: Date, Outlet, Brand, Revenue, Service Charge, Tax, Total diterima, Transaction Count, Status
    Features: Subtotals per outlet, Grand total row, Styling
    """
    from services.excel_export_service import (
        create_workbook,
        add_report_header,
        write_table_headers,
        write_data_row,
        write_total_row,
        autosize_columns,
        freeze_header_row,
        apply_currency_format,
        format_date,
    )
    
    sales_rows = await daily_sales_rows(
        date_from=date_from, date_to=date_to, outlet_ids=outlet_ids, brand_ids=brand_ids,
    )

    # Create workbook
    wb = create_workbook("Daily Sales")
    ws = wb.active
    
    # Add header
    subtitle = f"Period: {format_date(date_from) if date_from else 'All'} - {format_date(date_to) if date_to else 'All'}"
    current_row = add_report_header(
        ws,
        title="Daily Sales Summary Report",
        subtitle=subtitle,
    )
    
    # Table headers
    headers = ["Date", "Outlet", "Brand", "Revenue", "Service Charge", "Tax", "Total diterima", "Transaction Count", "Status"]
    current_row = write_table_headers(ws, headers, current_row)
    
    # Data rows
    money_keys = ("net_sales", "service_charge", "tax_amount", "grand_total")
    totals_sen = dict.fromkeys(money_keys, 0)   # Σ dalam sen (baris sudah rupiah dari sen → to_cents eksak)
    grand_trx_count = 0
    
    for r in sales_rows:
        trx_count = r["transaction_count"]

        row_data = [
            format_date(r["sales_date"]),
            r["outlet_name"],
            r["brand_name"],
            *(r[k] for k in money_keys),
            trx_count,
            r["status"],
        ]
        write_data_row(ws, row_data, current_row, number_cols=[4, 5, 6, 7, 8])

        for k in money_keys:
            totals_sen[k] += to_cents(r[k])
        grand_trx_count += trx_count
        current_row += 1
    
    # Total row
    if sales_rows:
        total_row = ["", "", "TOTAL", *(cents_to_float(totals_sen[k]) for k in money_keys), grand_trx_count, ""]
        write_total_row(ws, total_row, current_row, number_cols=[4, 5, 6, 7, 8])
    
    # Styling
    for col in range(4, 8):
        apply_currency_format(ws, col, current_row - len(sales_rows), current_row, currency="Rp")
    autosize_columns(ws)
    freeze_header_row(ws, header_row=current_row - len(sales_rows) - 1)
    await _write_outside_note(ws, current_row + 2, date_from=date_from, date_to=date_to, reported_sen=totals_sen["net_sales"],
                              pl_amounts=pl_amounts)
    
    return wb


async def generate_outlet_performance_excel(
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None,
    pl_amounts: Optional[bool] = None,
):
    """Generate Outlet Performance Excel report.
    
    Columns: Outlet, Revenue (tanpa service charge & pajak), Days Active, Avg Daily Revenue, Transaction Count
    Features: Bar chart comparison, Conditional formatting
    """
    from services.excel_export_service import (
        create_workbook,
        add_report_header,
        write_table_headers,
        write_data_row,
        write_total_row,
        autosize_columns,
        freeze_header_row,
        apply_currency_format,
        format_date,
        add_bar_chart,
    )
    
    from services import outlet_reads
    db = get_db()

    # Aggregate per outlet (Σ penjualan tanpa service charge & pajak, integer sen)
    results = []
    for doc in await outlet_reads.sales_totals(group_by="outlet_id", order="total_desc", status=outlet_reads.SALES_VALIDATED,
                                               date_from=date_from or None, date_to=date_to or None,
                                               outlet=list(outlet_ids) if outlet_ids else None):
        sen = int(doc.get("total") or 0)
        results.append({"_id": doc["_id"], "total_sales_sen": sen, "total_sales": cents_to_float(sen),
                        "trx_count": doc["trx"], "days_count": doc["days"]})
    
    # Load outlet names
    outlet_map = {}
    async for o in db.outlets.find({"deleted_at": None}):
        outlet_map[o["id"]] = o.get("name", o["id"])
    
    # Create workbook
    wb = create_workbook("Outlet Performance")
    ws = wb.active
    
    # Add header
    subtitle = f"Period: {format_date(date_from) if date_from else 'All'} - {format_date(date_to) if date_to else 'All'}"
    current_row = add_report_header(
        ws,
        title="Outlet Performance Report",
        subtitle=subtitle,
    )
    
    # Table headers
    headers = ["Outlet", "Revenue", "Days Active", "Avg Daily Revenue", "Transaction Count"]
    current_row = write_table_headers(ws, headers, current_row)
    data_start_row = current_row
    
    # Data rows
    grand_total_sen = 0
    grand_trx = 0
    
    for doc in results:
        outlet_name = outlet_map.get(doc["_id"], doc["_id"] or "Unknown")
        total_sales = cents_to_float(doc["total_sales_sen"])
        days = int(doc.get("days_count", 0) or 0)
        avg_daily = total_sales / days if days > 0 else 0
        trx_count = int(doc.get("trx_count", 0) or 0)
        
        row_data = [
            outlet_name,
            total_sales,
            days,
            avg_daily,
            trx_count,
        ]
        write_data_row(ws, row_data, current_row, number_cols=[2, 3, 4, 5])
        
        grand_total_sen += doc["total_sales_sen"]
        grand_trx += trx_count
        current_row += 1
    
    # Total row
    if results:
        total_days = sum(int(r.get("days_count", 0) or 0) for r in results)
        grand_total = cents_to_float(grand_total_sen)
        total_row = ["TOTAL", grand_total, total_days, grand_total / total_days if total_days > 0 else 0, grand_trx]
        write_total_row(ws, total_row, current_row, number_cols=[2, 3, 4, 5])
    
    # Styling
    apply_currency_format(ws, 2, data_start_row, current_row, currency="Rp")
    apply_currency_format(ws, 4, data_start_row, current_row, currency="Rp")
    autosize_columns(ws)
    freeze_header_row(ws, header_row=data_start_row - 1)
    await _write_outside_note(ws, current_row + 2, date_from=date_from, date_to=date_to, reported_sen=grand_total_sen,
                              pl_amounts=pl_amounts)
    
    # Add bar chart (Total Sales)
    if results and len(results) > 1:
        data_range = f"B{data_start_row}:B{current_row - 1}"
        cats_range = f"A{data_start_row}:A{current_row - 1}"
        add_bar_chart(ws, "Revenue by Outlet", data_range, cats_range, position="G2")
    
    return wb


async def generate_fdo_history_excel(
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None,
    status: Optional[str] = None,
):
    """Generate FDO History Excel report (riwayat order harian KDO/BDO/FDO).

    Columns: Doc No, Date, Outlet, Items Summary, Status, Approved By
    Features: Status color coding
    """
    from services.excel_export_service import (
        create_workbook,
        add_report_header,
        write_table_headers,
        write_data_row,
        autosize_columns,
        freeze_header_row,
        format_date,
        format_datetime,
    )
    from openpyxl.styles import PatternFill
    from services import kdo_bdo_service

    db = get_db()

    # Data dari fungsi baca resmi domain KDO (order tersimpan di purchase_requests, source kdo/bdo/fdo).
    # Dulu membaca `kdo_bdo_orders` (koleksi seed lama) sehingga order nyata tidak pernah muncul (audit B2).
    fdo_docs = [row async for row in kdo_bdo_service.iter_orders(
        outlet_ids=outlet_ids, status=status, date_from=date_from, date_to=date_to)]

    # Load lookups
    outlet_map = {}
    async for o in db.outlets.find({"deleted_at": None}):
        outlet_map[o["id"]] = o.get("name", o["id"])
    
    user_map = {}
    async for u in db.users.find({"deleted_at": None}):
        user_map[u["id"]] = u.get("full_name") or u.get("name") or u.get("email") or u["id"]  # users menyimpan full_name
    
    # Create workbook
    wb = create_workbook("FDO History")
    ws = wb.active
    
    # Add header
    subtitle = f"Period: {format_date(date_from) if date_from else 'All'} - {format_date(date_to) if date_to else 'All'}"
    current_row = add_report_header(
        ws,
        title="FDO History Report",
        subtitle=subtitle,
    )
    
    # Table headers
    headers = ["Doc No", "Request Date", "Outlet", "Items Count", "Status", "Approved By", "Approved At"]
    current_row = write_table_headers(ws, headers, current_row)
    data_start_row = current_row
    
    # Data rows
    for doc in fdo_docs:
        outlet_name = outlet_map.get(doc.get("outlet_id"), doc.get("outlet_id") or "")
        items_count = doc["items_count"]
        status_val = doc.get("status") or "draft"
        approved_by_name = user_map.get(doc.get("approved_by"), "") if doc.get("approved_by") else ""
        approved_at = format_datetime(doc.get("approved_at")) if doc.get("approved_at") else ""

        row_data = [
            doc.get("doc_no") or "",
            format_date(doc.get("request_date")),
            outlet_name,
            items_count,
            status_val,
            approved_by_name,
            approved_at,
        ]
        write_data_row(ws, row_data, current_row, number_cols=[4])
        
        # Color code status cell
        status_cell = ws.cell(row=current_row, column=5)
        if status_val == "approved":
            status_cell.fill = PatternFill(start_color="D4EDDA", end_color="D4EDDA", fill_type="solid")
        elif status_val == "rejected":
            status_cell.fill = PatternFill(start_color="F8D7DA", end_color="F8D7DA", fill_type="solid")
        elif status_val == "pending":
            status_cell.fill = PatternFill(start_color="FFF3CD", end_color="FFF3CD", fill_type="solid")
        
        current_row += 1
    
    # Styling
    autosize_columns(ws)
    freeze_header_row(ws, header_row=data_start_row - 1)
    
    return wb



# ============================================================
# 8. INVENTORY REPORTS (Phase 4.2)
# ============================================================

