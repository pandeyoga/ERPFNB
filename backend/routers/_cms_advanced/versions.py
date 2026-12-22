"""Content versioning endpoints (list / get / restore). Data lewat `services/cms/versions.py` (P3 / G8)."""
from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope, NotFoundError
from core.security import require_perm
from services.cms import content as cms_content
from services.cms import versions as cms_versions

from routers._cms_advanced._common import _serialize_doc

router = APIRouter()


@router.get("/{content_type}/{item_id}/versions")
async def list_versions(
    content_type: str,
    item_id: str,
    limit: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """List version history for a CMS item."""
    cms_content.require_content_type(content_type, list_valid=True)
    versions = await cms_versions.list_versions(content_type, item_id, limit)
    return ok_envelope([_serialize_doc(v) for v in versions])


@router.get("/{content_type}/{item_id}/versions/{version_num}")
async def get_version_detail(
    content_type: str,
    item_id: str,
    version_num: int,
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """Get full snapshot data for a specific version."""
    cms_content.require_content_type(content_type)
    version = await cms_versions.get_version(content_type, item_id, version_num)
    if not version:
        raise NotFoundError("Version tidak ditemukan")
    return ok_envelope(_serialize_doc(version))


@router.post("/{content_type}/{item_id}/versions/{version_num}/restore")
async def restore_version(
    content_type: str,
    item_id: str,
    version_num: int,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Restore a CMS item to a previous version snapshot."""
    cms_content.require_content_type(content_type)
    await cms_content.restore_version(content_type, item_id, version_num, saved_by=user.get("email", "system"))
    return ok_envelope({"message": f"Restored to version {version_num}", "restored_version": version_num})
