"""Hak subjek data & ledger persetujuan (KP-23; UU 27/2022 PDP) — logika di `services/consent_service.py`.

- GET  /api/privacy/purposes            tujuan pemrosesan + teks persetujuan + dasar hukum      (crm.consent.read)
- GET  /api/privacy/consents            status & riwayat persetujuan satu subjek (tanpa PII)    (crm.consent.read)
- POST /api/privacy/consents            catat pemberian / penarikan persetujuan (append-only)   (crm.consent.manage)
- POST /api/privacy/subjects/erase      hapus (anonimkan) PII subjek; dokumen pajak & uang utuh (crm.data_subject.erase)
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope
from core.security import require_perm
from models.privacy_in import ConsentRecordIn, SubjectEraseIn  # body bermodel (P1-10 / G9)
from services import consent_service

router = APIRouter(prefix="/api/privacy", tags=["privacy"])


@router.get("/purposes", summary="Tujuan pemrosesan data pribadi & teks persetujuan (UU PDP)")
async def purposes(user: dict = Depends(require_perm("crm.consent.read"))):
    return ok_envelope(consent_service.purposes_catalog())


@router.get("/consents", summary="Status & riwayat persetujuan satu subjek")
async def consents(
    subject_type: str = Query(..., description="customer | contact | job_applicant"),
    subject_id: Optional[str] = Query(None),
    phone: Optional[str] = Query(None, description="untuk subject_type=contact"),
    email: Optional[str] = Query(None, description="untuk subject_type=contact"),
    user: dict = Depends(require_perm("crm.consent.read")),
):
    return ok_envelope(await consent_service.subject_status(subject_type, subject_id, phone=phone, email=email))


@router.post("/consents", summary="Catat pemberian / penarikan persetujuan (UU PDP)")
async def record_consent(body: ConsentRecordIn, user: dict = Depends(require_perm("crm.consent.manage"))):
    return ok_envelope(await consent_service.record_api(body.to_payload(), user=user))


@router.post("/subjects/erase", summary="Hapus data pribadi subjek atas permintaan (UU PDP) — tidak dapat dibatalkan")
async def erase_subject(body: SubjectEraseIn, user: dict = Depends(require_perm("crm.data_subject.erase"))):
    return ok_envelope(await consent_service.erase_subject(body.to_payload(), user=user))
