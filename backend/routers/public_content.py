"""Sprint D — Public API (read-only, no auth) untuk Compro content.
Sprint I-L additions: analytics tracking, custom pages public endpoints.

Endpoints:
- GET /api/public/brands
- GET /api/public/brands/:id
- GET /api/public/outlets
- GET /api/public/news
- GET /api/public/news/:id
- GET /api/public/menu
- POST /api/public/analytics/track   (new Sprint K)
- GET  /api/public/pages             (new Sprint L)
- GET  /api/public/pages/:slug       (new Sprint L)

P3 / G8: data lewat `services/cms/` (konten) dan `services/job_listing_service.py` (lowongan). Endpoint ini HANYA
menampilkan konten terbit & dalam jadwal tayang (`services/cms/public.py`): parameter `status` selain `published`
→ daftar kosong (dulu `?status=draft` membocorkan draft). Respons hanya field allowlist `services/cms/public_fields.py`
(dulu dokumen utuh: email admin di `submitted_by`/`reviewed_by`/`published_by`/`created_by`, `review_comment`, dst.).
"""
from fastapi import APIRouter, Query
from typing import Optional
from core.exceptions import ok_envelope, NotFoundError
from models.public_forms import PublicContactIn, PublicJobApplicationIn, PublicPageViewIn
from services import job_listing_service
from services.cms import analytics as cms_analytics
from services.cms import instagram as cms_instagram
from services.cms import pages as cms_pages
from services.cms import public as cms_public

router = APIRouter(prefix="/api/public", tags=["public"])


def _ser(doc):
    """Serialize datetime objects to ISO strings."""
    if isinstance(doc, dict):
        return {k: _ser(v) for k, v in doc.items()}
    if isinstance(doc, list):
        return [_ser(i) for i in doc]
    if hasattr(doc, "isoformat"):
        return doc.isoformat()
    return doc


# ============================================================================
# ANALYTICS TRACKING (no auth)
# ============================================================================

@router.post("/analytics/track")
async def track_page_view(payload: PublicPageViewIn):
    """Track a page view event. Fire-and-forget, no auth needed.

    P0-14 / R3-11: skema daftar-putih (teks ketat) — operator Mongo tidak pernah masuk ke filter upsert.
    """
    try:
        await cms_analytics.track_view(payload.content_type, payload.content_id)
    except Exception:  # noqa: BLE001
        pass  # Tracking is best-effort
    return ok_envelope({"tracked": True})


# ============================================================================
# CUSTOM PAGES (Page Builder — public)
# ============================================================================

@router.get("/pages")
async def get_public_pages():
    """Get all published custom pages (tanpa blocks)."""
    return ok_envelope([_ser(p) for p in await cms_pages.list_published_pages()])


@router.get("/pages/{slug}")
async def get_public_page(slug: str):
    """Get a published custom page by slug."""
    page = await cms_pages.get_published_page(slug)
    if not page:
        raise NotFoundError("Halaman tidak ditemukan atau belum dipublish")
    return ok_envelope(_ser(page))


# ============================================================================
# ORIGINAL BRAND/OUTLET/NEWS/MENU ENDPOINTS
# ============================================================================

@router.get("/brands")
async def get_brands(status: str = Query("published")):
    """Get all published brands."""
    return ok_envelope(await cms_public.list_brands(status))


@router.get("/brands/{brand_id}")
async def get_brand_detail(brand_id: str):
    """Get single brand detail (by id or code)."""
    brand = await cms_public.get_brand(brand_id)
    if not brand:
        raise NotFoundError("Brand tidak ditemukan atau belum published")
    return ok_envelope(_ser(brand))


@router.get("/outlets")
async def get_outlets(
    status: str = Query("published"),
    brand_id: Optional[str] = Query(None),
):
    """Get all published outlets (supports brand_id or brand_code); fallback ke outlet operasional ERP."""
    return ok_envelope(await cms_public.list_outlets(status, brand_id))


@router.get("/news")
async def get_news(
    status: str = Query("published"),
    category: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=100),
):
    """Get published news."""
    return ok_envelope(await cms_public.list_news(status, category, limit))


@router.get("/news/{news_id}")
async def get_news_detail(news_id: str):
    """Get single news article (by id or seo_slug)."""
    news = await cms_public.get_news(news_id)
    if not news:
        raise NotFoundError("Artikel tidak ditemukan atau belum published")
    return ok_envelope(_ser(news))


@router.get("/menu")
async def get_menu_items(
    brand_id: Optional[str] = Query(None),
    category: Optional[str] = Query(None),
    status: str = Query("published"),
    available: Optional[bool] = Query(None),
):
    """Get menu items."""
    return ok_envelope(await cms_public.list_menu_items(brand_id, category, status, available))


# ─── Instagram Posts (public) ─────────────────────────────────────────────────
@router.get("/brands/{brand_id}/instagram")
async def get_brand_instagram(
    brand_id: str,
    limit: int = Query(12, ge=1, le=50),
):
    """Get Instagram posts for a brand (by brand id OR code)."""
    posts = await cms_instagram.list_public_brand_posts(brand_id, limit)
    return ok_envelope([_ser(p) for p in posts])


@router.get("/instagram/all")
async def get_all_instagram(limit: int = Query(24, ge=1, le=100)):
    """Get latest IG posts across all brands (for home feed)."""
    return ok_envelope([_ser(p) for p in await cms_instagram.list_public_posts(limit)])


@router.get("/contact-channels")
async def contact_channels():
    """M-258/M-289: situs hanya menjanjikan pesan WhatsApp (konfirmasi reservasi, tautan sandi) bila layanannya aktif."""
    from services import member_password, whatsapp_service
    return ok_envelope({"whatsapp_active": await whatsapp_service.is_configured(),
                        "password_link_active": await member_password.ready()})


@router.post("/contact")
async def send_contact_message(payload: PublicContactIn):
    """Pesan dari formulir kontak (M-309). `saved: true` hanya bila pesannya benar-benar tersimpan."""
    from services import site_message_service
    await site_message_service.submit(payload.model_dump())
    return ok_envelope({"saved": True})


@router.get("/jobs")
async def get_public_jobs(
    department: Optional[str] = Query(None),
    job_type: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
):
    """Get active job listings (public, no auth required)."""
    jobs = await job_listing_service.list_active_listings(department=department, job_type=job_type, limit=limit)
    # Serialize datetime fields
    result = []
    for j in jobs:
        for f in ("created_at", "updated_at"):
            if f in j and hasattr(j[f], "isoformat"):
                j[f] = j[f].isoformat()
        result.append(j)
    return ok_envelope(result)


@router.post("/jobs/apply")
async def apply_for_job(payload: PublicJobApplicationIn):
    """Submit a job application (public, no auth required).

    P0-14 / R3-14: skema daftar-putih — `cv_url`/`status` dari publik diabaikan, email divalidasi, operator → 422.
    """
    from services import job_application_service

    try:
        application = await job_application_service.create_application(payload.model_dump())
        return ok_envelope({
            "message": "Lamaran berhasil dikirim! Tim HR kami akan menghubungi Anda.",
            "id": application["id"]
        })
    except ValueError as e:
        from core.exceptions import ValidationError
        raise ValidationError(str(e))
