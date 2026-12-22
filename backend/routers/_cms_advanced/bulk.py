"""Bulk operations endpoint (publish/unpublish/delete by ids). Logika di `services/cms/content.bulk_action` (P3 / G8)."""
from fastapi import APIRouter, Depends

from core.exceptions import ok_envelope
from core.security import require_perm
from models.cms_in import CmsBulkActionIn
from services.cms import content as cms_content

router = APIRouter()


@router.post("/{content_type}/bulk-action")
async def bulk_action(
    content_type: str,
    payload: CmsBulkActionIn,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Bulk publish/unpublish/delete CMS items. Body `{action, ids}` (G9: id teks ketat — operator Mongo → 422)."""
    return ok_envelope(await cms_content.bulk_action(content_type, payload.action, payload.ids))
