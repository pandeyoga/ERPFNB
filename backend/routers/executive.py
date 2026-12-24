"""/api/executive router — KPIs, trends, drill-down hooks (Phase 9A polish)."""
from typing import Optional
from fastapi import APIRouter, Depends, Query

from core.exceptions import ForbiddenError, ok_envelope
from core.security import require_perm
from models.money_in import BodyIn, Text
from services import executive_service, ai_insights_service, executive_drilldown_service, profit_walk_service
from services._finance.scope import ledger_scope
from utils.query_parts import split_csv


class QaIn(BodyIn):
    """POST /api/executive/qa — pertanyaan bebas (P3 / G9: dulu dict mentah). Kosong/pendek dijawab service."""
    question: Optional[Text] = None

async def _require_group_scope(user: dict, brand_id: str | None = None, outlet_id: str | None = None) -> None:
    """CTL-02: tampilan agregat hanya bila lingkup pengguna mencakup semua toko yang tampil — konteks toko (`outlet_id`),
    konteks brand (`brand_id`), atau seluruh Group."""
    from core.security import enforce_outlet_scope, scoped_outlet_ids
    if outlet_id:
        enforce_outlet_scope(user, outlet_id)
        return
    scope = scoped_outlet_ids(user)
    if scope is None:
        return
    needed = await executive_service.shown_outlet_ids(brand_id)
    if not needed or needed - set(scope):
        raise ForbiddenError("Data ini mencakup outlet di luar akses Anda", code="OUTLET_OUT_OF_SCOPE")


async def _outlets(user: dict, brand_ids: Optional[str] = None, outlet_ids: Optional[str] = None,
                   outlet_id: Optional[str] = None) -> Optional[list[str]]:
    """Konteks Brand/Toko dari TopNav (CSV) ∩ lingkup pengguna; None = Group (M-062/M-063)."""
    return await executive_service.context_outlets(
        user, brand_ids=split_csv(brand_ids), outlet_ids=split_csv(outlet_ids), outlet_id=outlet_id)


router = APIRouter(prefix="/api/executive", tags=["executive"])


@router.get("/home")
async def executive_home(
    brand_id: Optional[str] = None,
    outlet_id: Optional[str] = None,
    user: dict = Depends(require_perm("executive.dashboard.read")),
):
    """Executive dashboard home - aggregated KPIs and insights, mengikuti konteks Brand/Toko (M-063)."""
    await _require_group_scope(user, brand_id, outlet_id)
    return ok_envelope(await executive_service.executive_home(outlet_ids=await _outlets(user, brand_id, outlet_id=outlet_id)))


@router.get("/kpi-summary")
async def kpi_summary(
    period: Optional[str] = None,
    brand_ids: Optional[str] = Query(None),
    outlet_ids: Optional[str] = Query(None),
    user: dict = Depends(require_perm("executive.dashboard.read"))
):
    """Alias for /kpis - backward compatibility."""
    return ok_envelope(await executive_service.kpis(
        period=period, outlet_ids=await _outlets(user, brand_ids, outlet_ids)))


@router.get("/kpis")
async def kpis(
    period: Optional[str] = None,
    brand_ids: Optional[str] = Query(None, description="Comma-separated brand ids"),
    outlet_ids: Optional[str] = Query(None, description="Comma-separated outlet ids"),
    user: dict = Depends(require_perm("executive.dashboard.read")),
):
    return ok_envelope(await executive_service.kpis(
        period=period,
        outlet_ids=await _outlets(user, brand_ids, outlet_ids),
    ))


@router.get("/sales-trend")
async def sales_trend(
    days: int = Query(30, ge=1, le=180),
    outlet_id: Optional[str] = None,
    brand_ids: Optional[str] = Query(None, description="Comma-separated brand ids"),
    outlet_ids: Optional[str] = Query(None, description="Comma-separated outlet ids"),
    user: dict = Depends(require_perm("executive.dashboard.read")),
):
    return ok_envelope(await executive_service.sales_trend(
        days=days,
        outlet_ids=await _outlets(user, brand_ids, outlet_ids, outlet_id),
    ))


@router.get("/insights")
async def insights(
    outlet_id: Optional[str] = None,
    brand_ids: Optional[str] = Query(None, description="Comma-separated brand ids"),
    outlet_ids: Optional[str] = Query(None, description="Comma-separated outlet ids"),
    user: dict = Depends(require_perm("executive.dashboard.read")),
):
    return ok_envelope(await ai_insights_service.insights_pack(
        outlet_ids=await _outlets(user, brand_ids, outlet_ids, outlet_id), user_id=user["id"]))


@router.post("/qa")
async def conversational_qa(
    body: QaIn,
    user: dict = Depends(require_perm("ai.chat.use")),
):
    return ok_envelope(await ai_insights_service.conversational_qa(body.question or "", user=user))


# ====================== Phase 9A — Drilldown & widgets ======================

@router.get("/brand-mix")
async def brand_mix(
    period: Optional[str] = None,
    brand_ids: Optional[str] = Query(None, description="Comma-separated brand ids"),
    outlet_ids: Optional[str] = Query(None, description="Comma-separated outlet ids"),
    user: dict = Depends(require_perm("executive.dashboard.read")),
):
    return ok_envelope(await executive_drilldown_service.brand_mix(
        period=period,
        outlet_ids=await _outlets(user, brand_ids, outlet_ids),
    ))


@router.get("/ap-aging-summary")
async def ap_aging_summary(
    as_of: Optional[str] = Query(None, description="YYYY-MM-DD"),
    top_n: int = Query(5, ge=1, le=20),
    user: dict = Depends(require_perm("executive.dashboard.read")),
):
    await _require_group_scope(user)
    return ok_envelope(await executive_drilldown_service.ap_aging_summary(
        as_of=as_of, top_n=top_n,
    ))


@router.get("/brand/{brand_id}/drilldown")
async def brand_drilldown(
    brand_id: str,
    period: Optional[str] = None,
    user: dict = Depends(require_perm("executive.dashboard.read")),
):
    await _require_group_scope(user, brand_id)
    return ok_envelope(await executive_drilldown_service.brand_drilldown(
        brand_id=brand_id, period=period,
    ))


@router.get("/outlet/{outlet_id}/drilldown")
async def outlet_drilldown(
    outlet_id: str,
    period: Optional[str] = None,
    user: dict = Depends(require_perm("executive.dashboard.read")),
):
    from core.security import enforce_outlet_scope; enforce_outlet_scope(user, outlet_id)
    return ok_envelope(await executive_drilldown_service.outlet_drilldown(
        outlet_id=outlet_id, period=period,
    ))


@router.get("/profit-walk")
async def profit_walk(
    period_kind: str = Query("mtd"),
    compare_kind: Optional[str] = Query("lmtd"),
    brand_id: Optional[str] = None,
    outlet_id: Optional[str] = None,
    user: dict = Depends(require_perm("executive.dashboard.read")),
):
    await _require_group_scope(user, brand_id, outlet_id)
    return ok_envelope(await profit_walk_service.compute_profit_walk(
        period_kind=period_kind, compare_kind=compare_kind,
        scope=await ledger_scope(user, outlet_id=outlet_id, brand_id=brand_id),
    ))


@router.get("/period-compare")
async def period_compare(
    metrics: str = Query("revenue,gross_profit,net_profit"),
    period_kinds: str = Query("mtd,lmtd,yoy"),
    brand_id: Optional[str] = None,
    outlet_id: Optional[str] = None,
    user: dict = Depends(require_perm("executive.dashboard.read")),
):
    await _require_group_scope(user, brand_id, outlet_id)
    metric_list = [m.strip() for m in metrics.split(",") if m.strip()]
    period_list = [p.strip() for p in period_kinds.split(",") if p.strip()]
    return ok_envelope(await profit_walk_service.compute_period_compare(
        metrics=metric_list, period_kinds=period_list,
        scope=await ledger_scope(user, outlet_id=outlet_id, brand_id=brand_id),
    ))


@router.get("/sales-heatmap")
async def sales_heatmap(
    period: Optional[str] = Query(None, description="YYYY-MM"),
    brand_ids: Optional[str] = Query(None, description="Comma-separated brand ids"),
    outlet_ids: Optional[str] = Query(None, description="Comma-separated outlet ids"),
    metric: str = Query("revenue", description="revenue or trx"),
    user: dict = Depends(require_perm("executive.dashboard.read")),
):
    """Phase 4B: Sales heatmap (day-of-week × week matrix)."""
    return ok_envelope(await executive_service.sales_heatmap(
        period=period,
        outlet_ids=await _outlets(user, brand_ids, outlet_ids),
        metric=metric,
    ))
