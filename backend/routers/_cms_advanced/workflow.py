"""Approval workflow endpoints (submit / approve / reject / pending / history).

Baca item & riwayat lewat `services/cms/` (P3 / G8); body keputusan = `CmsReviewDecisionIn` (G9).
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.claims import claim_transition
from core.exceptions import ok_envelope, ConflictError, NotFoundError, ValidationError
from core.security import require_perm
from models.cms_in import CmsReviewDecisionIn
from services.cms import content as cms_content
from services.cms.versions import append_workflow_history, list_workflow_history

from services.cms._common import CONTENT_COLLECTION_MAP
from routers._cms_advanced._common import (
    NOW,
    _serialize_doc,
)

router = APIRouter()


def _comment(payload: Optional[CmsReviewDecisionIn], default: str):
    """Komentar peninjau: field tidak dikirim → `default` (perilaku lama `payload.get("comment", default)`)."""
    if payload is None or "comment" not in payload.model_fields_set:
        return default
    return payload.comment


@router.get("/pending-reviews")
async def list_pending_reviews(
    content_type: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """List all CMS items awaiting review across all content types."""
    results = [_serialize_doc(doc) for doc in await cms_content.list_pending_reviews(content_type)]
    total = len(results)
    start = (page - 1) * page_size
    paginated = results[start:start + page_size]
    return ok_envelope({"items": paginated, "total": total, "page": page, "page_size": page_size})


@router.post("/{content_type}/{item_id}/submit-for-review")
async def submit_for_review(
    content_type: str,
    item_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Submit a CMS item for review (changes workflow_status to pending_review)."""
    if content_type not in CONTENT_COLLECTION_MAP:
        raise ValidationError(f"Invalid content type: {content_type}")
    item = await cms_content.get_item(content_type, item_id)
    if not item:
        raise NotFoundError("Item tidak ditemukan")

    old_status = item.get("workflow_status", "draft")
    if old_status == "pending_review":
        raise ValidationError("Item sudah dalam antrian review")

    actor = user.get("email", "unknown")
    # P1-7 (audit data 2026-12-12, L-27): transisi atomik dari status yang dibaca — klik ganda / dua admin → satu menang
    await claim_transition(CONTENT_COLLECTION_MAP[content_type], item_id, item.get("workflow_status"), "pending_review",
                           field="workflow_status", set_fields={"submitted_by": actor, "submitted_at": NOW(),
                                                                "updated_at": NOW()},
                           message="Status konten sudah berubah (diproses admin lain) — muat ulang halaman")
    await append_workflow_history(content_type, item_id, old_status, "pending_review", actor, "Submitted for review")
    return ok_envelope({"workflow_status": "pending_review", "message": "Berhasil dikirim untuk review"})


@router.post("/{content_type}/{item_id}/approve")
async def approve_content(
    content_type: str,
    item_id: str,
    payload: Optional[CmsReviewDecisionIn] = None,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Approve a CMS item and publish it."""
    if content_type not in CONTENT_COLLECTION_MAP:
        raise ValidationError(f"Invalid content type: {content_type}")
    item = await cms_content.get_item(content_type, item_id)
    if not item:
        raise NotFoundError("Item tidak ditemukan")

    old_status = item.get("workflow_status", "draft")
    if old_status != "pending_review":
        raise ConflictError("Hanya konten yang menunggu review yang bisa disetujui", code="INVALID_STATE")
    actor = user.get("email", "unknown")
    comment = _comment(payload, "Approved")

    # P1-7 (L-27): approve ∥ reject / approve ganda → satu keputusan yang menang, sisanya 409 (dulu last-writer-wins)
    await claim_transition(CONTENT_COLLECTION_MAP[content_type], item_id, "pending_review", "published",
                           field="workflow_status", set_fields={
                               "status": "published",
                               "reviewed_by": actor,
                               "reviewed_at": NOW(),
                               "review_comment": comment,
                               "published_by": actor,
                               "updated_at": NOW(),
                           }, message="Konten sudah diputuskan admin lain — muat ulang halaman")
    await append_workflow_history(content_type, item_id, old_status, "published", actor, comment or "Approved and published")
    return ok_envelope({"workflow_status": "published", "status": "published", "message": "Konten disetujui dan dipublish"})


@router.post("/{content_type}/{item_id}/reject")
async def reject_content(
    content_type: str,
    item_id: str,
    payload: Optional[CmsReviewDecisionIn] = None,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Reject a CMS item with a comment. Returns to draft state."""
    if content_type not in CONTENT_COLLECTION_MAP:
        raise ValidationError(f"Invalid content type: {content_type}")
    item = await cms_content.get_item(content_type, item_id)
    if not item:
        raise NotFoundError("Item tidak ditemukan")

    old_status = item.get("workflow_status") or "draft"
    if old_status != "pending_review":
        raise ConflictError("Hanya konten yang menunggu review yang bisa ditolak", code="INVALID_STATE")
    actor = user.get("email", "unknown")
    comment = _comment(payload, "Rejected")

    await claim_transition(CONTENT_COLLECTION_MAP[content_type], item_id, "pending_review", "rejected",
                           field="workflow_status", set_fields={
                               "reviewed_by": actor,
                               "reviewed_at": NOW(),
                               "review_comment": comment,
                               "updated_at": NOW(),
                           }, message="Konten sudah diputuskan admin lain — muat ulang halaman")
    await append_workflow_history(content_type, item_id, old_status, "rejected", actor, comment)
    return ok_envelope({"workflow_status": "rejected", "message": "Konten ditolak"})


@router.get("/{content_type}/{item_id}/workflow-history")
async def get_workflow_history(
    content_type: str,
    item_id: str,
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """Get workflow history for a CMS item."""
    if content_type not in CONTENT_COLLECTION_MAP:
        raise ValidationError(f"Invalid content type: {content_type}")
    docs = await list_workflow_history(content_type, item_id)
    return ok_envelope([_serialize_doc(d) for d in docs])
