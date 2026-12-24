"""/api/me — Pengajuan Saya (self-service karyawan) + persetujuan HR untuk reimburse & lembur. Lihat
services/self_service.py. Kasbon memakai alur persetujuan employee_advance yang sudah ada; cuti memakai /api/hr/leaves."""
from typing import Optional

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, Field

from core.exceptions import ok_envelope
from core.security import current_user, require_any_perm, resolve_outlet_filter
from models.money_in import BodyIn, Id, IsoDate, PosMoney, ReqText, Short
from services import self_service as ss

router = APIRouter(tags=["self-service"])


# P1-10 (L-37/L-38/S-21): nominal angka hingga (bukan teks/NaN), tanggal YYYY-MM-DD valid, field asing → 422.
class AdvanceIn(BodyIn):
    principal: PosMoney = Field(..., description="Nominal kasbon (Rp)")
    terms_months: int = Field(1, strict=True, ge=1, le=24, description="Lama cicilan (bulan)")
    reason: ReqText = Field(..., description="Alasan kasbon")


class ReimburseIn(BodyIn):
    date: IsoDate = Field(..., description="Tanggal pengeluaran YYYY-MM-DD")
    category: Short = Field(..., description="transport | makan | belanja | kesehatan | komunikasi | lainnya")
    amount: PosMoney = Field(..., description="Nominal (Rp)")
    description: ReqText = Field(..., description="Keterangan pengeluaran")
    attachment_ids: list[Id] = Field(default_factory=list, max_length=10, description="ID lampiran bukti (unggahan)")


class OvertimeIn(BaseModel):
    date: str = Field(..., description="Tanggal lembur YYYY-MM-DD")
    start_time: str = Field(..., description="Jam mulai HH:MM")
    end_time: str = Field(..., description="Jam selesai HH:MM")
    reason: str = Field(..., min_length=1, description="Pekerjaan / alasan lembur")


class DecisionIn(BaseModel):
    note: Optional[str] = Field(None, description="Catatan (wajib saat menolak)")


@router.get("/api/me/profile")
async def me_profile(user: dict = Depends(current_user)):
    """Data karyawan yang tertaut ke akun saya."""
    return ok_envelope(await ss.profile(user))


@router.get("/api/me/advances")
async def me_advances(user: dict = Depends(current_user)):
    """Kasbon saya."""
    return ok_envelope(await ss.my_advances(user))


@router.post("/api/me/advances")
async def me_request_advance(body: AdvanceIn, user: dict = Depends(current_user)):
    """Ajukan kasbon untuk diri sendiri (langsung masuk alur persetujuan)."""
    return ok_envelope(await ss.request_advance(user, principal=body.principal, terms_months=body.terms_months,
                                                reason=body.reason))


@router.post("/api/me/advances/{adv_id}/cancel")
async def me_cancel_advance(adv_id: str, user: dict = Depends(current_user)):
    """Batalkan kasbon saya yang belum diputuskan."""
    return ok_envelope(await ss.cancel_my_advance(adv_id, user=user))


@router.get("/api/me/reimbursements")
async def me_reimbursements(user: dict = Depends(current_user)):
    """Reimburse saya."""
    return ok_envelope(await ss.list_reimbursements(user_id=user["id"]))


@router.post("/api/me/reimbursements")
async def me_request_reimbursement(body: ReimburseIn, user: dict = Depends(current_user)):
    """Ajukan reimburse (pengeluaran pribadi untuk perusahaan) dengan bukti."""
    return ok_envelope(await ss.request_reimbursement(user, **body.model_dump()))


@router.post("/api/me/reimbursements/{rid}/cancel")
async def me_cancel_reimbursement(rid: str, user: dict = Depends(current_user)):
    """Batalkan reimburse saya yang belum diputuskan."""
    return ok_envelope(await ss.cancel_my("reimbursements", rid, user=user))


@router.get("/api/me/overtime")
async def me_overtime(user: dict = Depends(current_user)):
    """Lembur saya."""
    return ok_envelope(await ss.list_overtime(user_id=user["id"]))


@router.post("/api/me/overtime")
async def me_request_overtime(body: OvertimeIn, user: dict = Depends(current_user)):
    """Ajukan lembur."""
    return ok_envelope(await ss.request_overtime(user, **body.model_dump()))


@router.post("/api/me/overtime/{oid}/cancel")
async def me_cancel_overtime(oid: str, user: dict = Depends(current_user)):
    """Batalkan lembur saya yang belum diputuskan."""
    return ok_envelope(await ss.cancel_my("overtime_requests", oid, user=user))


@router.get("/api/me/payslips")
async def me_payslips(user: dict = Depends(current_user)):
    """Slip gaji saya (periode payroll yang sudah disetujui/diposting)."""
    return ok_envelope(await ss.my_payslips(user))


@router.get("/api/me/payslips/{cycle_id}")
async def me_payslip(cycle_id: str, user: dict = Depends(current_user)):
    """Data slip gaji saya untuk satu periode (untuk PDF)."""
    return ok_envelope(await ss.my_payslip(user, cycle_id))


# ---------------- persetujuan (HR / Finance / atasan) ----------------

@router.get("/api/hr/reimbursements")
async def hr_reimbursements(status: Optional[str] = Query(None, description="submitted,approved,rejected,paid,cancelled"),
                            user: dict = Depends(require_any_perm("hr.reimburse.approve"))):
    """Daftar reimburse karyawan."""
    return ok_envelope(await ss.list_reimbursements(status=status, outlet_ids=resolve_outlet_filter(user)))


@router.post("/api/hr/reimbursements/{rid}/approve")
async def hr_approve_reimbursement(rid: str, body: DecisionIn = Body(default=DecisionIn()),
                                   user: dict = Depends(require_any_perm("hr.reimburse.approve"))):
    """Setujui reimburse (lalu dibayar Finance)."""
    return ok_envelope(await ss.decide_reimbursement(rid, user=user, approve=True, note=body.note))


@router.post("/api/hr/reimbursements/{rid}/reject")
async def hr_reject_reimbursement(rid: str, body: DecisionIn = Body(default=DecisionIn()),
                                  user: dict = Depends(require_any_perm("hr.reimburse.approve"))):
    """Tolak reimburse (alasan wajib)."""
    return ok_envelope(await ss.decide_reimbursement(rid, user=user, approve=False, note=body.note))


@router.get("/api/hr/overtime")
async def hr_overtime(status: Optional[str] = Query(None), period: Optional[str] = Query(None, description="YYYY-MM"),
                      user: dict = Depends(require_any_perm("hr.overtime.approve", "hr.read"))):
    """Daftar lembur karyawan."""
    # S-08: hanya lembur karyawan toko dalam lingkup pengguna
    return ok_envelope(await ss.list_overtime(status=status, period=period, outlet_ids=resolve_outlet_filter(user)))


@router.get("/api/hr/overtime/summary")
async def hr_overtime_summary(period: str = Query(..., description="YYYY-MM"),
                              user: dict = Depends(require_any_perm("hr.overtime.approve", "hr.read", "hr.payroll.read"))):
    """Total jam lembur disetujui per karyawan untuk penggajian."""
    return ok_envelope(await ss.overtime_summary(period, outlet_ids=resolve_outlet_filter(user)))


@router.post("/api/hr/overtime/{oid}/approve")
async def hr_approve_overtime(oid: str, body: DecisionIn = Body(default=DecisionIn()),
                              user: dict = Depends(require_any_perm("hr.overtime.approve"))):
    """Setujui lembur."""
    return ok_envelope(await ss.decide_overtime(oid, user=user, approve=True, note=body.note))


@router.post("/api/hr/overtime/{oid}/reject")
async def hr_reject_overtime(oid: str, body: DecisionIn = Body(default=DecisionIn()),
                             user: dict = Depends(require_any_perm("hr.overtime.approve"))):
    """Tolak lembur (alasan wajib)."""
    return ok_envelope(await ss.decide_overtime(oid, user=user, approve=False, note=body.note))
