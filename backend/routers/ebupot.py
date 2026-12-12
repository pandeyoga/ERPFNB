"""e-Bupot Unifikasi (PPh 23 & PPh 4 ayat (2)) router — P1-1 (audit data 2026-12-12 L-14).

Endpoints:
  GET  /api/ebupot/preview   — pratinjau baris bukti potong masa pajak (tanpa efek samping)
  POST /api/ebupot/export    — berkas CSV kerja + nomor rujukan bukti potong persisten
  GET  /api/ebupot/exports   — riwayat ekspor
PPh 21/26 → e-Bupot 21 di modul payroll.
"""
from typing import Optional
from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope, require_fields
from core.security import require_perm
from services import ebupot_service as svc

router = APIRouter(prefix="/api/ebupot", tags=["ebupot"])


@router.get("/preview")
async def preview(
    period: str = Query(..., description="YYYY-MM"),
    wh_type: Optional[str] = Query(None, description="pph23 | pph42 | all"),
    user: dict = Depends(require_perm("tax.ebupot.read")),
):
    return ok_envelope(await svc.preview_ebupot(period, wh_type))


@router.post("/export")
async def export(payload: dict, user: dict = Depends(require_perm("tax.ebupot.export"))):
    """Payload: { period: "YYYY-MM", wh_type?: "pph23" | "pph42" | "all" }."""
    require_fields(payload, "period")
    return ok_envelope(await svc.export_ebupot(str(payload["period"]), user["id"], payload.get("wh_type")))


@router.get("/exports")
async def list_exports(
    period: Optional[str] = Query(None),
    user: dict = Depends(require_perm("tax.ebupot.read")),
):
    return ok_envelope(await svc.list_ebupot_jobs(period))
