"""CRM Advanced Analytics router — Sprint CRM.

Endpoints:
  GET /api/admin/crm/analytics/overview      — KPI summary (retention, churn, CLV, segments, tiers)
  GET /api/admin/crm/analytics/retention     — Monthly retention + churn rate (last N months)
  GET /api/admin/crm/analytics/segments      — Customer segments with counts + %
  GET /api/admin/crm/analytics/cohorts       — Cohort retention matrix (signup month x activity month)
  GET /api/admin/crm/analytics/trends        — Monthly acquisition + transaction volume
  GET /api/admin/crm/analytics/top-customers — Top customers by CLV / spend
  GET /api/admin/crm/analytics/clv           — CLV distribution by tier + spending histogram
  GET /api/admin/crm/analytics/rfm           — RFM (Recency, Frequency, Monetary) segmentation

Perhitungan di `services/crm_analytics_service.py` (P3 / G8 — router tanpa akses DB langsung).
"""
from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope
from core.security import require_any_perm
from services import crm_analytics_service as crm

router = APIRouter(prefix="/api/admin/crm", tags=["crm-analytics"])

_READ = require_any_perm("crm.view", "crm.customer.read", "loyalty.read", "admin.loyalty.manage")


@router.get("/analytics/overview")
async def crm_overview(user: dict = Depends(_READ)):
    """Return high-level CRM KPIs."""
    return ok_envelope(await crm.overview())


@router.get("/analytics/retention")
async def crm_retention(months: int = Query(12, ge=3, le=24), user: dict = Depends(_READ)):
    """Monthly retention rate and churn rate for the last N months."""
    return ok_envelope(await crm.retention(months))


@router.get("/analytics/segments")
async def crm_segments(user: dict = Depends(_READ)):
    """Customer segment breakdown with counts and percentages."""
    return ok_envelope(await crm.segments())


@router.get("/analytics/cohorts")
async def crm_cohorts(months: int = Query(6, ge=3, le=12), user: dict = Depends(_READ)):
    """Cohort retention matrix: signup-month x activity-month-offset."""
    return ok_envelope(await crm.cohorts(months))


@router.get("/analytics/trends")
async def crm_trends(months: int = Query(12, ge=3, le=24), user: dict = Depends(_READ)):
    """Monthly acquisition (new customers) and transaction volume trends."""
    return ok_envelope(await crm.trends(months))


@router.get("/analytics/top-customers")
async def crm_top_customers(limit: int = Query(15, ge=5, le=50), sort_by: str = Query("total_spend"),
                            user: dict = Depends(_READ)):
    """Top customers by total spend, visit count, or CLV."""
    return ok_envelope(await crm.top_customers(limit, sort_by))


@router.get("/analytics/clv")
async def crm_clv(user: dict = Depends(_READ)):
    """CLV distribution by tier and spending histogram."""
    return ok_envelope(await crm.clv())


@router.get("/analytics/rfm")
async def crm_rfm(user: dict = Depends(_READ)):
    """RFM (Recency, Frequency, Monetary) distribution."""
    return ok_envelope(await crm.rfm())
