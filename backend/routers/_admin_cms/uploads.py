"""Admin CMS sub-router: image upload + schedule + jobs.

Auto-extracted from former monolithic admin_cms.py. Lowongan lewat `services/job_listing_service.py` (pemilik
`job_listings`), publish terjadwal lewat job `cms_schedule_publish` → `services/cms/schedule.py` (P3 / G8).
"""
from fastapi import APIRouter, Depends, Query, HTTPException, UploadFile, File
from pydantic import BaseModel
from typing import Optional

from core.exceptions import ok_envelope, ValidationError
from core.security import require_perm
from services import job_listing_service

from routers._admin_cms._common import (
    UPLOAD_DIR,
    ALLOWED_TYPES,
    MAX_SIZE_MB,
    MAX_SIZE_BYTES,
)

router = APIRouter()


@router.post("/upload-image")
async def upload_image(
    file: UploadFile = File(...),
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """
    Upload an image file for CMS content.
    
    Returns:
        {
            "url": "/api/files/aurora-erpfnb/public/cms/<uuid>.jpg",
            "filename": "original.jpg",
            "content_type": "image/jpeg",
            "size": 12345
        }
    """
    # Tipe & ekstensi dari isi berkas, bukan nama/Content-Type klien (S-05 / R3-03)
    from core.file_safety import validate_public_file
    content = await file.read()
    file_size = len(content)
    mime, file_extension = validate_public_file(content, allowed=ALLOWED_TYPES, max_bytes=MAX_SIZE_BYTES)
    from core.object_storage import store_public
    try:
        url = await store_public(content, folder="cms", ext=file_extension,
                                 content_type=mime, original_filename=file.filename)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to save file: {str(e)}")
    
    # Return file info
    return ok_envelope({
        "url": url,
        "filename": file.filename,
        "content_type": mime,
        "size": file_size,
    })


@router.delete("/delete-image")
async def delete_image(
    filename: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """
    Delete an uploaded image file.
    
    Args:
        filename: Filename to delete (e.g., "abc-123.jpg")
    """
    # Security: ensure filename doesn't contain path traversal
    if ".." in filename or "/" in filename or "\\" in filename:
        raise ValidationError("Invalid filename")
    
    file_path = UPLOAD_DIR / filename
    
    if not file_path.exists():
        raise ValidationError("File not found")
    
    try:
        file_path.unlink()
        return ok_envelope({"message": "File deleted successfully"})
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to delete file: {str(e)}")


@router.post("/schedule/trigger")
async def trigger_cms_schedule_publish(
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Manually trigger the CMS auto-publish/unpublish job (for testing / on-demand)."""
    from services._scheduler.jobs import job_cms_schedule_publish
    result = await job_cms_schedule_publish()
    return ok_envelope(result)


# ─── Sprint Compro-Next: Careers/Jobs CMS ─────────────────────────────────────
class JobListingCreate(BaseModel):
    title: str
    department: str
    location: str
    job_type: str = "Full-time"  # Full-time | Part-time | Contract | Internship
    description: str
    requirements: str = ""
    application_email: str = ""
    brand: str = ""
    is_active: bool = True


class JobListingUpdate(BaseModel):
    title: Optional[str] = None
    department: Optional[str] = None
    location: Optional[str] = None
    job_type: Optional[str] = None
    description: Optional[str] = None
    requirements: Optional[str] = None
    application_email: Optional[str] = None
    brand: Optional[str] = None
    is_active: Optional[bool] = None


@router.get("/jobs")
async def list_job_listings(
    department: Optional[str] = Query(None),
    is_active: Optional[bool] = Query(None),
    search: Optional[str] = Query(None),
    limit: int = Query(100, ge=1, le=500),
    skip: int = Query(0, ge=0),
    user: dict = Depends(require_perm("admin.cms.read")),
):
    """List all job listings (admin view, includes inactive)."""
    jobs, total = await job_listing_service.list_listings(department=department, is_active=is_active, search=search,
                                                          limit=limit, skip=skip)
    return ok_envelope({"items": jobs, "total": total})


@router.post("/jobs", status_code=201)
async def create_job_listing(
    payload: JobListingCreate,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Create a new job listing."""
    return ok_envelope(await job_listing_service.create_listing(payload.dict(), user=user))


@router.put("/jobs/{job_id}")
async def update_job_listing(
    job_id: str,
    payload: JobListingUpdate,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Update an existing job listing."""
    update_data = payload.dict(exclude_unset=True)
    if not update_data:
        existing = await job_listing_service.get_listing(job_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Job listing not found")
        return ok_envelope(existing)
    result = await job_listing_service.update_listing(job_id, update_data)
    if not result:
        raise HTTPException(status_code=404, detail="Job listing not found")
    return ok_envelope(result)


@router.delete("/jobs/{job_id}")
async def delete_job_listing(
    job_id: str,
    user: dict = Depends(require_perm("admin.cms.write")),
):
    """Soft-delete (deactivate) a job listing."""
    result = await job_listing_service.deactivate_listing(job_id)
    if not result:
        raise HTTPException(status_code=404, detail="Job listing not found")
    return ok_envelope({"success": True, "id": job_id})
