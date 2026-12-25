"""/api/reports — Phase 7B advanced reports.

Endpoints:
- GET  /api/reports/catalog                       — list of supported dims/metrics
- GET  /api/reports/vendor-scorecard              — multi-vendor ranked scorecard
- GET  /api/reports/vendor-scorecard/{vendor_id}  — single vendor detail
- POST /api/reports/builder/run                   — ad-hoc report run
- GET  /api/reports/pivot                         — 2D matrix
- GET  /api/reports/comparatives                  — MoM/YoY metric comparison
- CRUD /api/reports/saved                         — saved report definitions

Excel Exports (Phase 4.1):
- GET  /api/reports/sales/daily-sales             — Daily Sales preview (JSON, same rows as Excel)
- GET  /api/reports/sales/daily-sales.xlsx        — Daily Sales Summary Excel
- GET  /api/reports/outlet/performance.xlsx       — Outlet Performance Excel
- GET  /api/reports/outlet/fdo-history.xlsx       — FDO History Excel
"""
from typing import Optional
from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from core.exceptions import ok_envelope
from core.money import HALF_UP, cents_to_float, to_cents
from core.security import current_user, require_any_perm, resolve_outlet_filter, scoped_outlet_ids
from core.validators import (
    validate_date_range,
    validate_id_list,
    validate_iso_date,
    validate_period,
)
from models.reports_in import ReportBuilderRunIn, SavedReportIn  # G9 (P3)
from services import reports_service
from services._finance.scope import ledger_scope
from services._finance.store_results import outside_daily_sales
from services.executive_service import brand_limit
from services.excel_export_service import workbook_to_bytes

router = APIRouter(prefix="/api/reports", tags=["reports"])

# A single permission gate for all reports — Finance / Procurement / Executive personas already
# carry one of these; reuse for simplicity.
_REPORT_READ_PERMS = (
    "finance.report.profit_loss",
    "executive.dashboard.read",
    "procurement.vendor.scorecard",
)


# Cakupan laporan: None = tingkat Group (tanpa batas). Lingkup atau irisan yang KOSONG menjadi `_NOTHING` (id yang tidak
# cocok apa pun), bukan `[]` — report builder, comparatives & ekspor membaca daftar kosong sebagai "tanpa filter".
_NOTHING = ["__none__"]


async def _scope_brands(user: dict, requested: Optional[list[str]]) -> Optional[list[str]]:
    """Filter brand yang diminta ∩ brand pengguna. Pengguna tanpa daftar brand, atau yang brand-nya mencakup semua toko,
    tidak dibatasi per brand — batas tokonya tetap dari `_scope_outlets`; brand di luar daftar → kosong, bukan diganti
    brand sendiri."""
    allowed = await brand_limit(user)
    if not requested:
        return allowed
    return requested if allowed is None else [b for b in requested if b in allowed] or _NOTHING


def _scope_outlets_user(user: dict, requested: Optional[list[str]]) -> Optional[list[str]]:
    """Toko yang diminta ∩ lingkup pengguna (`core.security.scoped_outlet_ids`); tanpa toko → kosong (fail-closed)."""
    scope = scoped_outlet_ids(user)
    if scope is None:
        return requested or None
    return [o for o in (requested or scope) if o in scope] or _NOTHING


def _brand_narrow(outlets: Optional[list[str]]) -> Optional[list[str]]:
    """Konteks brand global (`?brand_id=`, core/scope.py): hanya toko brand itu."""
    from core.scope import request_brand_outlets

    brand = request_brand_outlets()
    if brand is None:
        return outlets
    narrowed = brand if outlets is None else [o for o in outlets if o in brand]
    return narrowed or _NOTHING


def _scope_outlets(user: dict, requested: Optional[list[str]]) -> Optional[list[str]]:
    """Akses user ∩ permintaan ∩ konteks brand."""
    return _brand_narrow(_scope_outlets_user(user, requested))


@router.get("/catalog")
async def catalog(user: dict = Depends(current_user)):
    """Return supported dims + metrics + comparatives. No special perm needed beyond auth."""
    return ok_envelope(reports_service.get_catalog())


# -------- Vendor Scorecard --------
@router.get("/vendor-scorecard")
async def vendor_scorecard_list(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    top: int = Query(20, ge=1, le=200),
    user: dict = Depends(require_any_perm("procurement.vendor.scorecard", *_REPORT_READ_PERMS)),
):
    return ok_envelope(await reports_service.vendor_scorecard(
        vendor_id=None, date_from=date_from, date_to=date_to, top=top,
    ))


@router.get("/vendor-scorecard/{vendor_id}")
async def vendor_scorecard_detail(
    vendor_id: str,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    user: dict = Depends(require_any_perm("procurement.vendor.scorecard", *_REPORT_READ_PERMS)),
):
    return ok_envelope(await reports_service.vendor_scorecard(
        vendor_id=vendor_id, date_from=date_from, date_to=date_to, top=1,
    ))


# -------- Report Builder --------
@router.post("/builder/run")
async def builder_run(
    body: ReportBuilderRunIn,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    payload = body.to_payload()
    return ok_envelope(await reports_service.report_builder(
        dimensions=payload.get("dimensions", []),
        metrics=payload.get("metrics", []),
        period_from=payload.get("period_from"),
        period_to=payload.get("period_to"),
        outlet_ids=_scope_outlets(user, payload.get("outlet_ids")),
        brand_ids=await _scope_brands(user, payload.get("brand_ids")),
        vendor_ids=payload.get("vendor_ids"),
        category_ids=payload.get("category_ids"),
        sort_by=payload.get("sort_by"),
        sort_dir=payload.get("sort_dir", "desc"),
        limit=int(payload.get("limit", 100)),
    ))


# -------- Pivot --------
@router.get("/pivot")
async def pivot(
    dim_x: str,
    dim_y: str,
    metric: str,
    period_from: Optional[str] = None,
    period_to: Optional[str] = None,
    outlet_id: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    # M-063: konteks Brand/Toko ∩ lingkup pembaca (dulu semua toko untuk siapa pun); None = Group
    return ok_envelope(await reports_service.pivot_matrix(
        dim_x=dim_x, dim_y=dim_y, metric=metric,
        period_from=period_from, period_to=period_to,
        outlet_ids=resolve_outlet_filter(user, outlet_id),
    ))


# -------- Comparatives --------
@router.get("/comparatives")
async def comparatives(
    metric: str,
    period: str,
    compare_to: str = "mom",
    outlet_ids: Optional[str] = None,
    brand_ids: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    o_ids = [s for s in outlet_ids.split(",") if s] if outlet_ids else None
    b_ids = [s for s in brand_ids.split(",") if s] if brand_ids else None
    return ok_envelope(await reports_service.comparatives(
        metric=metric, period=period, compare_to=compare_to,
        outlet_ids=_scope_outlets(user, o_ids), brand_ids=await _scope_brands(user, b_ids),
    ))


# -------- Saved Reports CRUD --------
@router.get("/saved")
async def list_saved(user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS))):
    return ok_envelope(await reports_service.list_saved_reports(user_id=user["id"]))


@router.get("/saved/{saved_id}")
async def get_saved(saved_id: str,
                     user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS))):
    return ok_envelope(await reports_service.get_saved(saved_id, user_id=user["id"]))


@router.post("/saved")
async def save_report(body: SavedReportIn,
                       user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS))):
    payload = body.to_payload()
    return ok_envelope(await reports_service.save_report(
        user_id=user["id"],
        name=payload.get("name", ""),
        description=payload.get("description"),
        config=payload.get("config", {}),
        saved_id=payload.get("id"),
        public=bool(payload.get("public", False)),
    ))


@router.patch("/saved/{saved_id}")
async def update_saved(saved_id: str, body: SavedReportIn,
                        user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS))):
    payload = body.to_payload()
    return ok_envelope(await reports_service.save_report(
        user_id=user["id"],
        name=payload.get("name", ""),
        description=payload.get("description"),
        config=payload.get("config", {}),
        saved_id=saved_id,
        public=bool(payload.get("public", False)),
    ))


@router.delete("/saved/{saved_id}")
async def delete_saved(saved_id: str,
                        user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS))):
    return ok_envelope(await reports_service.delete_saved(saved_id, user_id=user["id"]))


# ============================================================
# EXCEL EXPORTS (Phase 4.1 — Sales & Outlet Reports)
# ============================================================

def _pl_amounts(user: dict, outlets: Optional[list[str]], brands: Optional[list[str]] = None) -> Optional[bool]:
    """Keterangan "pendapatan yang tidak termasuk" (M-042) hanya untuk laporan semua toko tingkat Group (None = tidak ada);
    nominalnya hanya untuk pembaca yang memang boleh melihat revenue Laba Rugi."""
    if outlets is not None or brands is not None:
        return None
    return bool({"*", "finance.report.profit_loss", "executive.dashboard.read"} & set(user.get("permissions") or []))


@router.get("/sales/daily-sales")
async def daily_sales_preview(
    date_from: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    outlet_ids: Optional[str] = None,
    brand_ids: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500, description="Jumlah baris pratinjau; total dihitung atas semua baris"),
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Pratinjau Daily Sales di layar — baris & filter sama persis dengan daily-sales.xlsx."""
    o_ids = [s.strip() for s in outlet_ids.split(",") if s.strip()] if outlet_ids else None
    b_ids = [s.strip() for s in brand_ids.split(",") if s.strip()] if brand_ids else None
    outlets, brands = _scope_outlets(user, o_ids), await _scope_brands(user, b_ids)
    rows = await reports_service.daily_sales_rows(date_from=date_from, date_to=date_to, outlet_ids=outlets, brand_ids=brands)
    totals = {k: sum(to_cents(r[k], rounding=HALF_UP) for r in rows)   # Σ sen
              for k in ("net_sales", "service_charge", "tax_amount", "grand_total")}
    amounts = _pl_amounts(user, outlets, brands)
    return ok_envelope(rows[:limit], {
        "total": len(rows),
        "limit": limit,
        **{k: cents_to_float(v) for k, v in totals.items()},
        "outside_note": None if amounts is None else await outside_daily_sales(
            date_from, date_to, reported_sen=totals["net_sales"], amounts=amounts),
        "transaction_count": sum(r["transaction_count"] for r in rows),
    })


@router.get("/sales/daily-sales.xlsx")
async def daily_sales_excel(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    outlet_ids: Optional[str] = None,
    brand_ids: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate Daily Sales Summary Excel report."""
    o_ids = [s.strip() for s in outlet_ids.split(",") if s.strip()] if outlet_ids else None
    b_ids = [s.strip() for s in brand_ids.split(",") if s.strip()] if brand_ids else None
    
    outlets, brands = _scope_outlets(user, o_ids), await _scope_brands(user, b_ids)
    wb = await reports_service.generate_daily_sales_excel(
        date_from=date_from, date_to=date_to, outlet_ids=outlets, brand_ids=brands,
        pl_amounts=_pl_amounts(user, outlets, brands),
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"daily_sales_{date_from or 'all'}_{date_to or 'all'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/outlet/performance.xlsx")
async def outlet_performance_excel(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    outlet_ids: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate Outlet Performance Excel report."""
    o_ids = [s.strip() for s in outlet_ids.split(",") if s.strip()] if outlet_ids else None
    
    outlets = _scope_outlets(user, o_ids)
    wb = await reports_service.generate_outlet_performance_excel(
        date_from=date_from, date_to=date_to, outlet_ids=outlets, pl_amounts=_pl_amounts(user, outlets),
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"outlet_performance_{date_from or 'all'}_{date_to or 'all'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/outlet/fdo-history.xlsx")
async def fdo_history_excel(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    outlet_ids: Optional[str] = None,
    status: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate FDO History Excel report."""
    o_ids = [s.strip() for s in outlet_ids.split(",") if s.strip()] if outlet_ids else None
    
    wb = await reports_service.generate_fdo_history_excel(
        date_from=date_from,
        date_to=date_to,
        outlet_ids=_scope_outlets(user, o_ids),
        status=status,
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"fdo_history_{date_from or 'all'}_{date_to or 'all'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )



# ============================================================
# INVENTORY REPORTS (Phase 4.2)
# ============================================================

@router.get("/inventory/stock-balance.xlsx")
async def stock_balance_excel(
    outlet_ids: Optional[str] = None,
    category_ids: Optional[str] = None,
    as_of_date: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate Stock Balance Excel report."""
    o_ids = [s.strip() for s in outlet_ids.split(",") if s.strip()] if outlet_ids else None
    c_ids = [s.strip() for s in category_ids.split(",") if s.strip()] if category_ids else None
    
    wb = await reports_service.generate_stock_balance_excel(
        outlet_ids=_scope_outlets(user, o_ids),
        category_ids=c_ids,
        as_of_date=as_of_date,
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"stock_balance_{as_of_date or 'current'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/inventory/stock-movement.xlsx")
async def stock_movement_excel(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    outlet_ids: Optional[str] = None,
    movement_type: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate Stock Movement Excel report."""
    o_ids = [s.strip() for s in outlet_ids.split(",") if s.strip()] if outlet_ids else None
    
    wb = await reports_service.generate_stock_movement_excel(
        date_from=date_from,
        date_to=date_to,
        outlet_ids=_scope_outlets(user, o_ids),
        movement_type=movement_type,
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"stock_movement_{date_from or 'all'}_{date_to or 'all'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/inventory-valuation/excel")
async def inventory_valuation_excel_canonical(
    outlet_ids: Optional[str] = None,
    category_ids: Optional[str] = None,
    as_of: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """DUP-10: canonical path used by the Reports portal (it returned 404 — only the deprecated
    alias existed). Same report as /inventory/valuation.xlsx."""
    return await inventory_valuation_excel(outlet_ids=outlet_ids, category_ids=category_ids,
                                           as_of_date=as_of, user=user)


@router.get("/inventory/valuation.xlsx", deprecated=True)
async def inventory_valuation_excel(
    outlet_ids: Optional[str] = None,
    category_ids: Optional[str] = None,
    as_of_date: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """[DEPRECATED] Generate Inventory Valuation Excel report.

    DEPRECATED: use GET /api/reports/inventory-valuation/excel (the path the
    frontend Reports portal uses). Kept for backward compatibility."""
    o_ids = [s.strip() for s in outlet_ids.split(",") if s.strip()] if outlet_ids else None
    c_ids = [s.strip() for s in category_ids.split(",") if s.strip()] if category_ids else None
    
    wb = await reports_service.generate_inventory_valuation_excel(
        outlet_ids=_scope_outlets(user, o_ids),
        category_ids=c_ids,
        as_of_date=as_of_date,
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"inventory_valuation_{as_of_date or 'current'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )



# ============================================================
# PROCUREMENT REPORTS (Phase 4.3)
# ============================================================

@router.get("/procurement/po-summary.xlsx")
async def po_summary_excel(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    vendor_ids: Optional[str] = None,
    status: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate PO Summary Excel report."""
    v_ids = [s.strip() for s in vendor_ids.split(",") if s.strip()] if vendor_ids else None
    
    wb = await reports_service.generate_po_summary_excel(
        date_from=date_from,
        date_to=date_to,
        vendor_ids=v_ids,
        status=status,
        outlet_ids=scoped_outlet_ids(user),   # P1-16
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"po_summary_{date_from or 'all'}_{date_to or 'all'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/procurement/gr-summary.xlsx")
async def gr_summary_excel(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    vendor_ids: Optional[str] = None,
    po_ids: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate GR Summary Excel report."""
    v_ids = [s.strip() for s in vendor_ids.split(",") if s.strip()] if vendor_ids else None
    p_ids = [s.strip() for s in po_ids.split(",") if s.strip()] if po_ids else None
    
    wb = await reports_service.generate_gr_summary_excel(
        date_from=date_from,
        date_to=date_to,
        vendor_ids=v_ids,
        po_ids=p_ids,
        outlet_ids=scoped_outlet_ids(user),   # P1-16
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"gr_summary_{date_from or 'all'}_{date_to or 'all'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/procurement/vendor-performance.xlsx")
async def vendor_performance_excel(
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    vendor_ids: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate Vendor Performance Excel report."""
    v_ids = [s.strip() for s in vendor_ids.split(",") if s.strip()] if vendor_ids else None
    
    wb = await reports_service.generate_vendor_performance_excel(
        date_from=date_from,
        date_to=date_to,
        vendor_ids=v_ids,
        outlet_ids=scoped_outlet_ids(user),   # P1-16
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"vendor_performance_{date_from or 'all'}_{date_to or 'all'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )



# ============================================================
# FINANCE REPORTS (Phase 4.4)
# ============================================================

@router.get("/finance/journal-ledger.xlsx")
async def journal_ledger_excel(
    period_from: Optional[str] = None,
    period_to: Optional[str] = None,
    coa_id: Optional[str] = None,
    outlet_ids: Optional[str] = None,
    source_type: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate Journal Ledger Excel report."""
    pf, pt = validate_date_range(period_from, period_to)
    o_ids = validate_id_list(outlet_ids, field="outlet_ids")
    scope = await ledger_scope(user)
    if not scope.is_all:  # user terbatas: hanya toko miliknya, permintaan di luar akses tidak ikut
        o_ids = [o for o in (o_ids or scope.outlet_ids) if o in scope.outlet_ids] or _NOTHING
    
    wb = await reports_service.generate_journal_ledger_excel(
        period_from=pf,
        period_to=pt,
        coa_id=coa_id,
        outlet_ids=_brand_narrow(o_ids),  # akses user sudah lewat ledger_scope (Group tetap memuat jurnal pusat)
        source_type=source_type,
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"journal_ledger_{pf or 'all'}_{pt or 'all'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/finance/trial-balance.xlsx")
async def trial_balance_excel(
    period: str = Query(..., description="Period in YYYY-MM format"),
    dim_outlet: Optional[str] = None,
    brand_id: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate Trial Balance Excel report for given period."""
    period = validate_period(period, field="period", required=True)
    
    wb = await reports_service.generate_trial_balance_excel(
        period=period,
        dim_outlet=dim_outlet,
        scope=await ledger_scope(user, outlet_id=dim_outlet, brand_id=brand_id),
        brand_name=await reports_service.brand_name(brand_id),
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"trial_balance_{period}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/finance/ap-aging.xlsx")
async def ap_aging_excel(
    as_of_date: Optional[str] = None,
    vendor_ids: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate AP Aging Excel report."""
    as_of_date = validate_iso_date(as_of_date, field="as_of_date")
    v_ids = validate_id_list(vendor_ids, field="vendor_ids")
    
    wb = await reports_service.generate_ap_aging_excel(
        as_of_date=as_of_date,
        vendor_ids=v_ids,
        outlet_ids=scoped_outlet_ids(user),   # P1-16
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"ap_aging_{as_of_date or 'current'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )



# ============================================================
# PHASE 4.5 — REPORT BUILDER EXCEL EXPORT
# ============================================================

class _BuilderXlsxRequest(BaseModel):
    dimensions: list[str]
    metrics: list[str]
    period_from: Optional[str] = None
    period_to: Optional[str] = None
    outlet_ids: Optional[list[str]] = None
    brand_ids: Optional[list[str]] = None
    vendor_ids: Optional[list[str]] = None
    category_ids: Optional[list[str]] = None
    sort_by: Optional[str] = None
    sort_dir: str = "desc"
    limit: int = Field(1000, ge=1, le=5000)
    title: Optional[str] = None


@router.post("/builder/run.xlsx")
async def report_builder_excel(
    payload: _BuilderXlsxRequest,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Excel export for Report Builder (Phase 4.5)."""
    wb = await reports_service.generate_report_builder_excel(
        dimensions=payload.dimensions,
        metrics=payload.metrics,
        period_from=payload.period_from,
        period_to=payload.period_to,
        outlet_ids=_scope_outlets(user, payload.outlet_ids),     # dulu tanpa batas lingkup, beda dengan /builder/run
        brand_ids=await _scope_brands(user, payload.brand_ids),
        vendor_ids=payload.vendor_ids,
        category_ids=payload.category_ids,
        sort_by=payload.sort_by,
        sort_dir=payload.sort_dir,
        limit=payload.limit,
        title=payload.title,
    )
    
    file_bytes = workbook_to_bytes(wb)
    safe_title = (payload.title or "report-builder").replace(" ", "_").replace("/", "_")[:60]
    filename = f"{safe_title}_{payload.period_from or 'all'}_{payload.period_to or 'all'}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ============================================================
# PHASE 2 ITEM 3 — CUSTOM P&L FNB GROUP FORMAT
# ============================================================

@router.get("/finance/pl-group.xlsx")
async def pl_group_excel(
    period_from: str = Query(..., description="YYYY-MM"),
    period_to: str = Query(..., description="YYYY-MM"),
    dim_outlet: Optional[str] = None,
    brand_id: Optional[str] = None,
    user: dict = Depends(require_any_perm(*_REPORT_READ_PERMS)),
):
    """Generate Custom Profit & Loss in FnB Group format (multi-month layout)."""
    wb = await reports_service.generate_pl_group_excel(
        period_from=period_from,
        period_to=period_to,
        dim_outlet=dim_outlet,
        scope=await ledger_scope(user, outlet_id=dim_outlet, brand_id=brand_id),
        brand_name=await reports_service.brand_name(brand_id),
    )
    
    file_bytes = workbook_to_bytes(wb)
    filename = f"profit_loss_group_{period_from}_to_{period_to}.xlsx"
    
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
