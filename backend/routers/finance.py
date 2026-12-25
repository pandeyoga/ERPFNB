"""/api/finance router — JE, manual journal, reversal, TB, P&L, BS, Cashflow, AP aging, validation queue, periods."""
from typing import Optional
from fastapi import APIRouter, Depends, Query

from core.exceptions import NotFoundError, ok_envelope
from core.security import perms_under, require_any_perm, require_perm, resolve_outlet_filter, scoped_outlet_ids
from models.money_in import ManualJournalIn, ReasonIn  # P1-10 / G9: body bermodel (validasi di batas)
from services import balance_sheet_service, cashflow_service, coa_classification, finance_service
from services._finance import journal_requests
from services._finance.scope import journal_in_scope, ledger_scope
from services._period import (
    list_periods as svc_list_periods,
    get_period as svc_get_period,
    closing_checks as svc_closing_checks,
    preview_tax_settlement as svc_preview_tax_settlement,
    close_period as svc_close_period,
    lock_period as svc_lock_period,
    reopen_period as svc_reopen_period,
    is_period_locked as svc_is_period_locked,
    get_tax_settlement as svc_get_tax_settlement,
)

router = APIRouter(prefix="/api/finance", tags=["finance"])


@router.get("/home")
async def home(
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    user: dict = Depends(require_perm("finance.journal_entry.read")),
):
    scope = await ledger_scope(user, outlet_id=outlet_id, brand_id=brand_id)
    data = await finance_service.finance_home(outlet_ids=scope.outlet_ids, scope=scope)
    return ok_envelope({**data, "scope": scope.label})


# ---------------- JOURNAL ENTRIES ----------------
@router.get("/journals")
async def list_je(
    period: Optional[str] = None,
    source_type: Optional[str] = None,
    coa_id: Optional[str] = None,
    dim_outlet: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    status: Optional[str] = None,
    search: Optional[str] = None,
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    unallocated: bool = Query(False, description="Hanya transaksi pusat (tanpa toko & brand)"),
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("finance.journal_entry.read")),
):
    scope = await ledger_scope(user, outlet_id=outlet_id or dim_outlet, brand_id=brand_id, unallocated=unallocated)
    items, meta = await finance_service.list_journals(
        period=period, source_type=source_type, coa_id=coa_id, scope=scope,
        date_from=date_from, date_to=date_to, status=status, search=search,
        page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


# P3 / L-42 (A1-15): pengajuan JE manual (pembuat ≠ pemosting) — path statis sebelum /journals/{je_id}
@router.get("/journals/requests")
async def list_journal_requests(
    status: Optional[str] = Query("submitted", pattern="^(submitted|posting|posted|rejected)$"),
    mine: bool = Query(False, description="hanya pengajuan yang saya buat"),
    user: dict = Depends(require_perm("finance.journal_entry.read")),
):
    return ok_envelope(await journal_requests.list_requests(user=user, status=status, mine=mine))


@router.post("/journals/requests/{rid}/post")
async def post_journal_request(rid: str, user: dict = Depends(require_perm("finance.journal_entry.post"))):
    """Posting pengajuan JE manual milik pengguna lain (pembuat sendiri → 403 SoD kecuali finance.sod.override)."""
    return ok_envelope(await journal_requests.post_request(rid, user=user))


@router.post("/journals/requests/{rid}/reject")
async def reject_journal_request(rid: str, body: ReasonIn,
                                 user: dict = Depends(require_any_perm("finance.journal_entry.post",
                                                                       "finance.journal_entry.create"))):
    """Tolak pengajuan (pemosting) atau tarik pengajuan sendiri (pembuat); alasan wajib."""
    return ok_envelope(await journal_requests.reject_request(rid, user=user, reason=body.reason))


@router.get("/journals/{je_id}")
async def get_je(je_id: str, user: dict = Depends(require_perm("finance.journal_entry.read"))):
    if not await journal_in_scope(je_id, await ledger_scope(user)):
        raise NotFoundError("Journal entry tidak ditemukan")
    return ok_envelope(await finance_service.get_journal(je_id))


@router.post("/journals/manual")
async def post_manual(body: ManualJournalIn,
                       user: dict = Depends(require_perm("finance.journal_entry.create"))):
    """`submit: true` = ajukan (diposting pengguna lain); selain itu posting langsung oleh pembuat — hanya dengan izin
    eksplisit finance.sod.override (P3 / L-42, A1-15), tanpa izin → 403 APPROVAL_SOD_VIOLATION."""
    if body.submit:
        return ok_envelope(await journal_requests.submit_request(body.to_payload(), user=user))
    return ok_envelope(await finance_service.post_manual_journal(body.to_payload(), user=user))


@router.post("/journals/{je_id}/reverse")
async def reverse_je(je_id: str, body: ReasonIn,
                       user: dict = Depends(require_perm("finance.journal_entry.reverse"))):
    if not await journal_in_scope(je_id, await ledger_scope(user)):  # P1-16: sama dengan baca detail — di luar lingkup = 404
        raise NotFoundError("Journal entry tidak ditemukan")
    return ok_envelope(await finance_service.reverse_journal(je_id, user=user, reason=body.reason or ""))


# ---------------- REPORTS ----------------
@router.get("/trial-balance")
async def trial_balance(
    period: str,
    dim_outlet: Optional[str] = None,
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    user: dict = Depends(require_perm("finance.report.profit_loss")),
):
    scope = await ledger_scope(user, outlet_id=outlet_id or dim_outlet, brand_id=brand_id)
    data = await finance_service.trial_balance(period=period, scope=scope)
    return ok_envelope({**data, "scope": scope.label})


@router.get("/profit-loss")
async def profit_loss(
    period: str,
    dim_outlet: Optional[str] = None,
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    compare_prev: bool = True,
    user: dict = Depends(require_perm("finance.report.profit_loss")),
):
    scope = await ledger_scope(user, outlet_id=outlet_id or dim_outlet, brand_id=brand_id)
    data = await finance_service.profit_loss(period=period, scope=scope, compare_prev=compare_prev)
    return ok_envelope({**data, "scope": scope.label})


@router.get("/profit-loss/breakdown")
async def profit_loss_breakdown(
    period: str,
    by: str = Query("brand", pattern="^(brand|outlet)$", description="Kolom per brand atau per toko"),
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    user: dict = Depends(require_perm("finance.report.profit_loss")),
):
    """P&L dengan kolom per brand / per toko dalam konteks (kolom Pusat = transaksi tanpa toko)."""
    scope = await ledger_scope(user, outlet_id=outlet_id, brand_id=brand_id)
    data = await finance_service.profit_loss_breakdown(period=period, by=by, scope=scope)
    return ok_envelope({**data, "scope": scope.label})


@router.get("/ap-aging")
async def ap_aging(
    as_of: Optional[str] = None,
    user: dict = Depends(require_perm("finance.ap.read")),
):
    return ok_envelope(await finance_service.ap_aging(as_of=as_of, outlet_ids=scoped_outlet_ids(user)))  # P1-16


@router.get("/ap-aging/export/xlsx")
async def ap_aging_export_xlsx(
    as_of: Optional[str] = None,
    user: dict = Depends(require_perm("finance.ap.read")),
):
    """Export AP Aging as Excel (.xlsx) — delegates to reports_excel_finance_service."""
    from fastapi.responses import Response
    from services.reports_excel_service import generate_ap_aging_excel
    from services.excel_export_service import workbook_to_bytes
    workbook = await generate_ap_aging_excel(as_of_date=as_of, outlet_ids=scoped_outlet_ids(user))  # P1-16
    file_bytes = workbook_to_bytes(workbook)
    fname = f"ap_aging_{as_of or 'today'}.xlsx"
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={fname}"},
    )


# ---------------- AP LEDGER LIST ----------------
@router.get("/ap-ledger")
async def ap_ledger_list(
    status: Optional[str] = None,
    vendor_id: Optional[str] = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=200),
    user: dict = Depends(require_perm("finance.ap.read")),
):
    """List AP ledger entries (Kontra Bon) with filtering by status / vendor."""
    items, meta = await finance_service.list_ap_ledgers(status=status, vendor_id=vendor_id, page=page,
                                                        per_page=per_page, user=user)
    return ok_envelope(items, meta)


@router.get("/ap-invoices")
async def ap_invoices_alias(
    status: Optional[str] = None,
    vendor_id: Optional[str] = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=200),
    user: dict = Depends(require_perm("finance.ap.read")),
):
    """Alias for /ap-ledger — List AP invoices for compatibility."""
    items, meta = await finance_service.list_ap_ledgers(status=status, vendor_id=vendor_id, page=page,
                                                        per_page=per_page, user=user)
    return ok_envelope(items, meta)


# ---------------- ALIASES (for legacy/UI compatibility) ----------------
@router.get("/journal-entries")
async def list_journal_entries_alias(
    period: Optional[str] = None,
    source_type: Optional[str] = None,
    coa_id: Optional[str] = None,
    dim_outlet: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    status: Optional[str] = None,
    search: Optional[str] = None,
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("finance.journal_entry.read")),
):
    """Alias for /journals — for compatibility with documentation/UI naming."""
    scope = await ledger_scope(user, outlet_id=outlet_id or dim_outlet, brand_id=brand_id)
    items, meta = await finance_service.list_journals(
        period=period, source_type=source_type, coa_id=coa_id,
        scope=scope, date_from=date_from, date_to=date_to,
        status=status, search=search, page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.get("/chart-of-accounts")
async def chart_of_accounts_alias(
    type: Optional[str] = None,
    is_postable: Optional[bool] = None,
    user: dict = Depends(require_perm("finance.journal_entry.read")),
):
    """Alias for /api/master/chart-of-accounts — for finance-module convenience."""
    return ok_envelope(await coa_classification.list_accounts(type=type, is_postable=is_postable))


# ---------------- BALANCE SHEET / CASHFLOW ----------------
@router.get("/balance-sheet")
async def balance_sheet(
    as_of: Optional[str] = None,
    dim_outlet: Optional[str] = None,
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    user: dict = Depends(require_perm("finance.report.balance_sheet")),
):
    scope = await ledger_scope(user, outlet_id=outlet_id or dim_outlet, brand_id=brand_id)
    data = await balance_sheet_service.balance_sheet(as_of=as_of, scope=scope)
    # Di bawah Group, neraca hanya parsial: rekening bank, utang & ekuitas sebagian besar milik pusat.
    return ok_envelope({**data, "scope": scope.label, "partial": not scope.is_all})


@router.get("/cashflow")
async def cashflow(
    period: str,
    dim_outlet: Optional[str] = None,
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    user: dict = Depends(require_perm("finance.report.cashflow")),
):
    scope = await ledger_scope(user, outlet_id=outlet_id or dim_outlet, brand_id=brand_id)
    data = await cashflow_service.cashflow(period=period, scope=scope)
    return ok_envelope({**data, "scope": scope.label})


# ---------------- VALIDATION QUEUE ----------------
@router.get("/validation-queue")
async def validation_queue(
    page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=200),
    status: Optional[str] = Query(None, pattern="^(submitted|validated|rejected)$",
                                  description="Kosong = semua; UI memakai 'submitted' (yang menunggu)"),
    period: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}$"),
    date_from: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    date_to: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    outlet_id: Optional[str] = None,
    sort_by: Optional[str] = Query(None, pattern="^(sales_date|grand_total)$"),
    sort_dir: str = Query("asc", pattern="^(asc|desc)$"),
    user: dict = Depends(require_perm("finance.sales.validate")),
):
    items, meta = await finance_service.sales_validation_queue(
        sort_by=sort_by, sort_dir=sort_dir,
        page=page, per_page=per_page, status=status, period=period, date_from=date_from, date_to=date_to,
        outlet_ids=resolve_outlet_filter(user, outlet_id),
    )
    return ok_envelope(items, meta)


# ---------------- ACCOUNTING PERIODS ----------------
@router.get("/periods")
async def list_periods_endpoint(
    year: Optional[int] = None,
    user: dict = Depends(require_perm("finance.journal_entry.read")),
):
    items = await svc_list_periods(year=year)
    return ok_envelope(items)


@router.get("/periods/{period}")
async def get_period_endpoint(
    period: str,
    user: dict = Depends(require_perm("finance.journal_entry.read")),
):
    return ok_envelope(await svc_get_period(period))


@router.get("/periods/{period}/closing-checks")
async def closing_checks(
    period: str,
    user: dict = Depends(require_perm("finance.period.close_step")),
):
    return ok_envelope(await svc_closing_checks(period))


@router.get("/periods/{period}/tax-settlement/preview")
async def preview_tax_settlement(
    period: str,
    user: dict = Depends(require_perm("finance.journal_entry.read")),
):
    """Preview what tax settlement JE WOULD be created — for pre-close display in wizard."""
    return ok_envelope(await svc_preview_tax_settlement(period))


@router.get("/periods/{period}/tax-settlement")
async def get_tax_settlement(
    period: str,
    user: dict = Depends(require_perm("finance.journal_entry.read")),
):
    """Get tax settlement JE for the period (if exists)."""
    return ok_envelope(await svc_get_tax_settlement(period))


@router.post("/periods/{period}/close")
async def close_period(
    period: str,
    body: Optional[ReasonIn] = None,
    user: dict = Depends(require_perm("finance.period.close_step")),
):
    return ok_envelope(await svc_close_period(period, user=user, reason=body.reason if body else None))


@router.post("/periods/{period}/lock")
async def lock_period(
    period: str,
    body: Optional[ReasonIn] = None,
    user: dict = Depends(require_perm("finance.period.lock")),
):
    return ok_envelope(await svc_lock_period(period, user=user, reason=body.reason if body else None))


@router.post("/periods/{period}/unlock")
async def unlock_period(
    period: str,
    body: ReasonIn,
    user: dict = Depends(require_perm("finance.period.unlock")),
):
    return ok_envelope(await svc_reopen_period(period, user=user, reason=body.reason or ""))


# Phase 3 — quick lock-check endpoint. G3 (audit 2026-12-12): izin = guard halaman pemanggil PeriodLockBanner
# (Daily Sales, GR, Manual JE, Payment, Period Closing) — dulu cukup login.
_LOCK_STATUS_PERMS = perms_under("finance", "outlet.daily_sales", "procurement.gr")


@router.get("/periods/{period}/lock-status")
async def period_lock_status(
    period: str,
    user: dict = Depends(require_any_perm(*_LOCK_STATUS_PERMS)),
):
    """Lightweight status check for UI banners: locked/closed/open + reason.

    Available to any authenticated user so frontend forms (Daily Sales, GR, JE,
    Payment) can show a guard banner before submit. Falls back to
    {open, locked:false, closed:false} if period doesn't exist.
    """
    return ok_envelope(await svc_is_period_locked(period))
