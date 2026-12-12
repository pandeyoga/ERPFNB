"""/api/home — Beranda AI-native (ringkasan perlu tindakan + checklist persiapan)."""
from fastapi import APIRouter, Depends

from core.exceptions import ok_envelope
from core.security import current_user
from services import home_service

router = APIRouter(prefix="/api/home", tags=["home"])


@router.get("/summary")
async def home_summary(user: dict = Depends(current_user)):
    """Perlu tindakan (persetujuan, usulan AI, temuan) & checklist persiapan perusahaan — sesuai izin pengguna."""
    return ok_envelope(await home_service.summary(user))
