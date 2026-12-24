"""Reports Excel — Trial Balance Excel.

Auto-extracted from former monolithic reports_excel_finance_service.py.
"""
from __future__ import annotations

import logging
from typing import Optional

from core.db import get_db
from core.money import HALF_UP, cents_to_float, to_cents
from utils.rupiah import rp


logger = logging.getLogger("aurora.reports")


def _sen(v) -> int:
    """Rupiah keluaran `trial_balance` (sudah tepat dari Σ sen) → integer sen (P3/F7a, ADR-0012)."""
    return to_cents(v or 0, rounding=HALF_UP)


async def generate_trial_balance_excel(
    *,
    period: str,
    dim_outlet: Optional[str] = None,
    scope=None,
    brand_name: str = "",
):
    """Generate Trial Balance Excel report for a given period (YYYY-MM).
    
    Columns: COA Code, COA Name, Type, Normal Balance, Opening, Period Dr, Period Cr, Closing
    Features: Balance check (Dr=Cr), grouping by type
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
    )
    from openpyxl.styles import PatternFill, Font, Alignment
    from services import finance_service
    
    # Use existing trial_balance service
    tb_data = await finance_service.trial_balance(period=period, dim_outlet=dim_outlet, scope=scope)
    
    db = get_db()
    
    # Get outlet name if filtered
    outlet_name = ""
    if dim_outlet:
        outlet_doc = await db.outlets.find_one({"id": dim_outlet, "deleted_at": None})
        if outlet_doc:
            outlet_name = outlet_doc.get("name", dim_outlet)
    
    # Create workbook
    wb = create_workbook("Trial Balance")
    ws = wb.active
    
    # Header
    subtitle_parts = [f"Period: {period}"]
    if outlet_name:
        subtitle_parts.append(f"Outlet: {outlet_name}")
    elif brand_name:
        subtitle_parts.append(f"Brand: {brand_name} (semua toko)")
    
    totals = tb_data.get("totals", {})
    is_balanced = totals.get("is_balanced_period", False)
    balance_status = "BALANCED ✓" if is_balanced else "UNBALANCED ✗"
    subtitle_parts.append(f"Status: {balance_status}")
    
    current_row = add_report_header(
        ws,
        title="Trial Balance Report",
        subtitle=" | ".join(subtitle_parts),
    )
    
    # Headers
    headers = ["COA Code", "COA Name", "Type", "Normal", "Opening", "Period Dr", "Period Cr", "Closing"]
    current_row = write_table_headers(ws, headers, current_row)
    data_start_row = current_row
    
    rows = tb_data.get("rows", [])
    
    # Group rows by type for organized display
    type_order = ["asset", "liability", "equity", "revenue", "cogs", "expense", "other"]
    grouped: dict[str, list] = {}
    for r in rows:
        t = (r.get("type") or "other").lower()
        grouped.setdefault(t, []).append(r)
    
    for t in type_order:
        type_rows = grouped.get(t, [])
        if not type_rows:
            continue
        
        # Section header row
        section_cell = ws.cell(row=current_row, column=1)
        section_cell.value = t.upper()
        section_cell.font = Font(name="Manrope", size=11, bold=True, color="1C1510")
        section_cell.fill = PatternFill(start_color="F5E9D5", end_color="F5E9D5", fill_type="solid")
        section_cell.alignment = Alignment(horizontal="left", vertical="center")
        # Merge across columns for visual grouping
        ws.merge_cells(start_row=current_row, start_column=1, end_row=current_row, end_column=8)
        current_row += 1
        
        # Data rows
        for r in sorted(type_rows, key=lambda x: x.get("code") or ""):
            row_data = [
                r.get("code", ""),
                r.get("name", ""),
                r.get("type", ""),
                r.get("normal_balance", ""),
                *(cents_to_float(_sen(r.get(k))) for k in ("opening", "period_dr", "period_cr", "closing")),
            ]
            write_data_row(ws, row_data, current_row, number_cols=[5, 6, 7, 8])
            current_row += 1
    
    # Total row — P3/F7a (ADR-0012): selisih Dr − Cr dalam integer sen, sel = rupiah tepat
    t = {k: _sen(totals.get(k)) for k in ("opening_dr", "opening_cr", "period_dr", "period_cr", "closing_dr",
                                          "closing_cr")}
    total_row = [
        "", "", "", "TOTAL",
        cents_to_float(t["opening_dr"] - t["opening_cr"]),
        cents_to_float(t["period_dr"]),
        cents_to_float(t["period_cr"]),
        cents_to_float(t["closing_dr"] - t["closing_cr"]),
    ]
    write_total_row(ws, total_row, current_row, number_cols=[5, 6, 7, 8])
    current_row += 1
    
    # Balance check row
    balance_cell = ws.cell(row=current_row, column=1)
    balance_cell.value = f"Status: Period Dr ({rp(totals.get('period_dr', 0))}) {'=' if is_balanced else '!='} Period Cr ({rp(totals.get('period_cr', 0))})"
    balance_cell.font = Font(name="Manrope", size=10, bold=True, italic=True,
                              color="1A7F37" if is_balanced else "B91C1C")
    ws.merge_cells(start_row=current_row, start_column=1, end_row=current_row, end_column=8)
    
    # Styling
    apply_currency_format(ws, 5, data_start_row, current_row - 1, currency="Rp")
    apply_currency_format(ws, 6, data_start_row, current_row - 1, currency="Rp")
    apply_currency_format(ws, 7, data_start_row, current_row - 1, currency="Rp")
    apply_currency_format(ws, 8, data_start_row, current_row - 1, currency="Rp")
    autosize_columns(ws)
    freeze_header_row(ws, header_row=data_start_row - 1)
    
    return wb
