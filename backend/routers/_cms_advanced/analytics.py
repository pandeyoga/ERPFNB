"""Analytics tracking + admin overview/popular endpoints. Data lewat `services/cms/analytics.py` (P3 / G8)."""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope
from core.security import require_perm
from models.public_forms import PublicPageViewIn
from services.cms import analytics as cms_analytics

router = APIRouter()


@router.post("/analytics/track")
async def track_page_view_admin(payload: PublicPageViewIn):
    """Track a page view event. No auth required — lightweight fire-and-forget.

    P0-14 / R3-11: skema daftar-putih (teks ketat) — operator Mongo tidak pernah masuk ke filter upsert.
    """
    await cms_analytics.track_view(payload.content_type, payload.content_id)
    return ok_envelope({"tracked": True})


@router.get("/analytics/overview")
async def analytics_overview(
    days: int = Query(30, ge=7, le=365),
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """Analytics overview: total views, daily trend, top content."""
    return ok_envelope(await cms_analytics.overview(days))


@router.get("/analytics/popular")
async def analytics_popular(
    days: int = Query(30, ge=1, le=365),
    content_type: Optional[str] = Query(None),
    limit: int = Query(10, ge=1, le=50),
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """Top content by page views."""
    return ok_envelope(await cms_analytics.popular(days, content_type, limit))
