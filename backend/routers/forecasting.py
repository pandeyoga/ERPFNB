"""/api/forecasting — Phase 7C 3-month sales/expense forecasting.

Endpoints:
- GET  /api/forecasting/methods           — catalog of methods + targets
- GET  /api/forecasting/sales             — sales forecast (per outlet/brand or consolidated)
- GET  /api/forecasting/expense           — expense forecast (per outlet, optional COA filter)
- GET  /api/forecasting/dashboard         — summary across all outlets (executive view)
- POST /api/forecasting/guard/check       — pre-submit guardrail (forecast vs proposed amount)
"""
from typing import Optional
from fastapi import APIRouter, Depends, Query

from core.exceptions import NotFoundError, ok_envelope
from core.security import (
    enforce_outlet_scope,
    ensure_doc_scope,
    filter_in_scope,
    has_group_scope,
    require_any_perm,
    require_group_scope,
    scoped_outlet_ids,
)
from models.analytics_in import GuardCheckIn
from services import executive_service, forecast_guard_service, forecasting_service
from utils.query_parts import split_csv

router = APIRouter(prefix="/api/forecasting", tags=["forecasting"])

_FORECAST_PERMS = (
    "executive.dashboard.read",
    "finance.report.profit_loss",
)


# Pemanggil ForecastGuardBanner (Manual JE, Urgent Purchase) — S-33: dulu cukup login
_GUARD_CHECK_PERMS = (*_FORECAST_PERMS, "ai.forecast.read", "finance.journal_entry.create", "finance.payment.create",
                      "outlet.urgent_purchase.create", "procurement.pr.create")


def _forecast_scope(user: dict, outlet_id: Optional[str], what: str) -> None:
    """P1-16: ramalan satu toko hanya untuk toko dalam lingkup; tanpa toko (brand/konsolidasi) = tingkat Group."""
    if outlet_id:
        enforce_outlet_scope(user, outlet_id)
    else:
        require_group_scope(user, what)


@router.get("/methods")
async def methods(user: dict = Depends(require_any_perm(*_FORECAST_PERMS))):
    return ok_envelope(forecasting_service.get_methods_catalog())


@router.get("/sales")
async def forecast_sales(
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    months: int = Query(3, ge=1, le=12),
    method: str = Query("hybrid"),
    history_days: int = Query(90, ge=14, le=365),
    user: dict = Depends(require_any_perm(*_FORECAST_PERMS)),
):
    _forecast_scope(user, outlet_id, "Ramalan penjualan brand/konsolidasi")
    return ok_envelope(await forecasting_service.forecast_series(
        target="sales", outlet_id=outlet_id, brand_id=brand_id,
        months=months, method=method, history_days=history_days,
    ))


@router.get("/expense")
async def forecast_expense(
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    coa_ids: Optional[str] = None,
    months: int = Query(3, ge=1, le=12),
    method: str = Query("hybrid"),
    history_days: int = Query(90, ge=14, le=365),
    user: dict = Depends(require_any_perm(*_FORECAST_PERMS)),
):
    coa_list = [c for c in coa_ids.split(",") if c] if coa_ids else None
    from services._finance.scope import ledger_scope
    scope = await ledger_scope(user, outlet_id=outlet_id, brand_id=brand_id)
    return ok_envelope(await forecasting_service.forecast_series(
        target="expense", outlet_id=outlet_id, coa_ids=coa_list, scope=scope,
        months=months, method=method, history_days=history_days,
    ))


@router.get("/dashboard")
async def forecast_dashboard(
    months: int = Query(3, ge=1, le=12),
    method: str = Query("hybrid"),
    history_days: int = Query(90, ge=14, le=365),
    user: dict = Depends(require_any_perm(*_FORECAST_PERMS)),
):
    res = await forecasting_service.forecast_dashboard(months=months, method=method, history_days=history_days)
    if not has_group_scope(user):   # P1-16: hasil tercache untuk semua toko → salinan yang dipotong ke lingkup
        res = {**res, "consolidated": None, "outlets": filter_in_scope(user, list(res.get("outlets") or []))}
    return ok_envelope(res)


@router.post("/guard/check")
async def guard_check(
    payload: GuardCheckIn,
    user: dict = Depends(require_any_perm(*_GUARD_CHECK_PERMS)),
):
    """Pre-submit forecast guard. Lightweight — auth required but no specific perm gate.

    Body:
      {
        "amount": float,            # required, ≥0
        "outlet_id": str,           # optional
        "brand_id": str,            # optional
        "kind": "expense"|"revenue",# default "expense"
        "period": "YYYY-MM",        # default current month
        "method": "hybrid"          # forecast method
      }
    """
    _forecast_scope(user, payload.outlet_id, "Forecast guard brand/konsolidasi")
    return ok_envelope(await forecast_guard_service.check_expense(
        amount=payload.amount,
        outlet_id=payload.outlet_id,
        brand_id=payload.brand_id,
        kind=payload.kind,
        period=payload.period,
        method=payload.method,
    ))


@router.get("/guard/source/{source_type}/{source_id}")
async def guard_for_source(
    source_type: str,
    source_id: str,
    user: dict = Depends(require_any_perm(*_GUARD_CHECK_PERMS)),
):
    """Look up a previously-persisted guard verdict for a given entity (e.g., on approval detail)."""
    v = await forecast_guard_service.get_verdict_for_source(source_type, source_id)
    if v is not None:   # G3 / P1-16: verdict toko lain (atau tingkat Group) = tidak ditemukan
        try:
            ensure_doc_scope(user, v, label="Verdict")
        except NotFoundError:
            v = None
    return ok_envelope(v)


@router.get("/guard/logs")
async def guard_logs(
    days: int = Query(7, ge=1, le=180),
    severity: Optional[str] = None,
    outlet_id: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    user: dict = Depends(require_any_perm(*_FORECAST_PERMS)),
):
    if outlet_id:
        enforce_outlet_scope(user, outlet_id)
    return ok_envelope(await forecast_guard_service.list_logs(
        days=days, severity=severity, outlet_id=outlet_id, limit=limit, outlet_ids=scoped_outlet_ids(user),
    ))


@router.get("/guard/activity")
async def guard_activity(
    days: int = Query(7, ge=1, le=90),
    outlet_id: Optional[str] = None,
    brand_ids: Optional[str] = Query(None, description="Comma-separated brand ids"),
    outlet_ids: Optional[str] = Query(None, description="Comma-separated outlet ids"),
    user: dict = Depends(require_any_perm(*_FORECAST_PERMS)),
):
    """Aggregated forecast-guard activity for the executive dashboard widget (konteks Brand/Toko, M-063)."""
    return ok_envelope(await forecast_guard_service.activity_summary(
        days=days, outlet_ids=await executive_service.context_outlets(
            user, brand_ids=split_csv(brand_ids), outlet_ids=split_csv(outlet_ids), outlet_id=outlet_id)))
