"""e-Faktur / Coretax router (P1-1; audit data 2026-12-12 L-14).

Endpoints:
  GET  /api/efaktur/company-tax-info               — identitas pajak entitas (Profil Pajak)
  GET  /api/efaktur/preview                        — pratinjau masa pajak (tanpa efek samping)
  POST /api/efaktur/export                         — buat berkas impor (XML Coretax / CSV lama) + job ekspor
  GET  /api/efaktur/exports                        — riwayat job ekspor (tanpa isi berkas)
  GET  /api/efaktur/exports/{export_id}            — job ekspor + isi berkas (unduh ulang)
  GET  /api/efaktur/tax-invoices                   — dokumen Faktur Pajak keluaran (rujukan FK, status, NSFP)
  POST /api/efaktur/tax-invoices/{id}/nsfp         — catat NSFP dari Coretax → approved
Entitas non-PKP → 409 ENTITY_NOT_PKP; Profil Pajak belum diatur → 409 TAX_PROFILE_MISSING.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope, require_fields
from core.security import group_scope_dep, perms_under, require_any_perm, require_perm
from services import efaktur_service

# P1-16: e-Faktur = dokumen tingkat entitas (semua toko, tanpa field toko) → hanya pengguna tingkat Group
router = APIRouter(prefix="/api/efaktur", tags=["efaktur"],
                   dependencies=[Depends(group_scope_dep("e-Faktur"))])

# S-33: identitas pajak entitas (NPWP) hanya untuk halaman pajak (TaxCenter/e-Faktur), bukan semua pengguna login
_TAX_INFO_PERMS = (*perms_under("tax", "finance.tax", "finance.journal_entry", "finance.report"), "system.settings.manage")


@router.get("/company-tax-info")
async def get_company_tax_info(user: dict = Depends(require_any_perm(*_TAX_INFO_PERMS))):
    """Identitas pajak entitas (NPWP, NITKU, nama PKP, alamat, status PKP)."""
    return ok_envelope(await efaktur_service.get_company_tax_info())


@router.get("/preview")
async def preview_dataset(
    period: str = Query(..., description="YYYY-MM"),
    job_type: str = Query("keluaran", description="keluaran | masukan | all"),
    user: dict = Depends(require_perm("tax.efaktur.read")),
):
    """Pratinjau tanpa membuat dokumen atau memakai nomor (keluaran, missing_faktur, digunggung, masukan)."""
    return ok_envelope(await efaktur_service.preview_dataset(period, job_type))


@router.post("/export")
async def create_export_job(payload: dict, user: dict = Depends(require_perm("tax.efaktur.export"))):
    """Buat berkas impor masa pajak. Payload: { period: "YYYY-MM", job_type: "keluaran" | "masukan" | "all" }."""
    require_fields(payload, "period")
    result = await efaktur_service.create_export_job(period=str(payload["period"]),
                                                     job_type=payload.get("job_type") or "keluaran",
                                                     user_id=user["id"])
    return ok_envelope(result)


@router.get("/exports")
async def list_export_jobs(
    period: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("tax.efaktur.read")),
):
    """Riwayat job ekspor (tanpa isi berkas)."""
    items, meta = await efaktur_service.list_export_jobs(period, page, per_page)
    return ok_envelope({"items": items, "meta": meta})


@router.get("/exports/{export_id}")
async def get_export_job(export_id: str, user: dict = Depends(require_perm("tax.efaktur.read"))):
    """Satu job ekspor beserta isi berkasnya (`files`)."""
    return ok_envelope(await efaktur_service.get_export_job(export_id))


@router.get("/tax-invoices")
async def list_tax_invoices(
    period: Optional[str] = Query(None),
    status: Optional[str] = Query(None, description="draft | exported | approved"),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_perm("tax.efaktur.read")),
):
    """Dokumen Faktur Pajak keluaran (satu per AR invoice ber-PPN)."""
    items, meta = await efaktur_service.list_tax_invoices(period=period, status=status, page=page, per_page=per_page)
    return ok_envelope({"items": items, "meta": meta})


@router.post("/tax-invoices/{tax_invoice_id}/nsfp")
async def record_nsfp(tax_invoice_id: str, payload: dict, user: dict = Depends(require_perm("tax.efaktur.export"))):
    """Catat NSFP 17 digit yang diberikan Coretax. Payload: { nsfp: "<NSFP 17 digit>", approved_date?: "YYYY-MM-DD" }."""
    return ok_envelope(await efaktur_service.record_nsfp(tax_invoice_id, payload, user=user))
