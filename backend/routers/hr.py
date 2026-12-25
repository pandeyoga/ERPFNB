"""/api/hr router — Phase 5 + Sprint G: advances, service charge, incentive, voucher, FOC, LB fund, payroll, salary master."""
from typing import Optional
from fastapi import APIRouter, Body, Depends, Query, UploadFile, File

from core.exceptions import ok_envelope
from core.scope import narrow_to_brand
from core.security import (
    enforce_outlet_scope,
    load_scoped,
    require_any_perm,
    require_group_scope,
    require_perm,
    scoped_outlet_ids,
)
from models.money_in import AdvanceCreateIn, AdvanceDisburseIn, VoucherIssueIn, VoucherRedeemIn  # P1-10: body bermodel (validasi di batas)
from models.hr_in import (  # P3 / G9: body bermodel (daftar-putih bertipe)
    ApplicationStatusIn, FocIn, IncentiveCalcIn, IncentiveSchemeIn, IncentiveSchemePatchIn, JobApplicationUpdateIn,
    JobListingIn, NoteIn,
    PayrollCreateIn, PayrollDecisionIn, ReasonIn, SalaryMasterIn, ServiceChargeCalcIn, StaffPayPostIn, WorkdaysIn,
    WorkdaysReturnIn,
)
from services import approval_service, hr_service
from services._hr import workdays

router = APIRouter(prefix="/api/hr", tags=["hr"])


# S-09 / A3-13 / R6-02 (audit 2026-12-12): dokumen HR per id hanya dalam lingkup toko pengguna; di luar lingkup = 404.
# Dokumen tanpa toko (mis. siklus payroll semua toko) hanya untuk pengguna tingkat Group.
async def _advance(adv_id: str, user: dict) -> dict:
    return await load_scoped("employee_advances", adv_id, user, label="Kasbon")


async def _service_charge(sc_id: str, user: dict) -> dict:
    return await load_scoped("service_charge_periods", sc_id, user, label="Service charge")


async def _incentive_run(run_id: str, user: dict) -> dict:
    return await load_scoped("incentive_runs", run_id, user, label="Incentive run")


async def _payroll(p_id: str, user: dict) -> dict:
    return await load_scoped("payroll_cycles", p_id, user, label="Payroll cycle")


async def _employee(employee_id: str, user: dict) -> dict:
    return await load_scoped("employees", employee_id, user, label="Karyawan")



# ============================================================
# HOME & EMPLOYEES
# ============================================================
@router.get("/home")
async def hr_home(user: dict = Depends(require_perm("hr.read"))):
    """HR home dashboard - alias for /dashboard."""
    return ok_envelope(await hr_service.hr_dashboard(outlet_ids=scoped_outlet_ids(user)))  # P1-16


@router.get("/employees")
async def list_employees(
    q: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("hr.read")),
):
    """List employees with search and filters (A3-13: hanya karyawan toko dalam lingkup)."""
    items, meta = await hr_service.list_employees(q=q, status=status, page=page, per_page=per_page,
                                                  outlet_ids=scoped_outlet_ids(user))
    return ok_envelope(items, meta)


@router.get("/employee-accounts")
async def employee_accounts(user: dict = Depends(require_any_perm("hr.write", "admin.master_data.manage"))):
    """Akun aktif untuk pilihan "Akun login" di formulir karyawan, beserta karyawan yang sudah memakainya (M-339)."""
    return ok_envelope(await hr_service.list_accounts(outlet_ids=scoped_outlet_ids(user)))


# ============================================================
# DASHBOARD
# ============================================================
@router.get("/dashboard")
async def hr_dashboard(user: dict = Depends(require_any_perm(
    "hr.advance.read", "hr.lb_fund.read",
    "finance.report.profit_loss", "executive.dashboard.read",
))):
    return ok_envelope(await hr_service.hr_dashboard(outlet_ids=scoped_outlet_ids(user)))  # P1-16


# ============================================================
# EMPLOYEE ADVANCES
# ============================================================
@router.get("/advances")
async def list_advances(
    employee_id: Optional[str] = None,
    outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("hr.advance.read")),
):
    items, meta = await hr_service.list_advances(
        employee_id=employee_id, outlet_id=outlet_id, status=status,
        page=page, per_page=per_page, outlet_ids=scoped_outlet_ids(user),
    )
    return ok_envelope(await approval_service.attach_viewer("employee_advance", items, user), meta)


@router.get("/advances/to-pay")
async def list_advances_to_pay(paid: bool = False,
                               user: dict = Depends(require_perm("finance.advance.disburse"))):
    """Untuk keuangan: kasbon yang disetujui HR dan menunggu dicairkan (`paid=true`: yang terakhir dicairkan)."""
    return ok_envelope(await hr_service.list_to_pay(user=user, paid=paid, outlet_ids=scoped_outlet_ids(user)))


@router.get("/advances/{adv_id}")
async def get_advance(adv_id: str,
                      user: dict = Depends(require_perm("hr.advance.read"))):
    await _advance(adv_id, user)
    return ok_envelope(await hr_service.get_advance(adv_id))


@router.post("/advances")
async def create_advance(body: AdvanceCreateIn,
                         user: dict = Depends(require_perm("hr.advance.create"))):
    payload = body.to_payload()
    if payload.get("employee_id"):  # kasbon untuk karyawan toko dalam lingkup saja
        await _employee(payload["employee_id"], user)
    return ok_envelope(await hr_service.create_advance(payload, user=user))


@router.post("/advances/{adv_id}/submit")
async def submit_advance(adv_id: str,
                         user: dict = Depends(require_perm("hr.advance.create"))):
    await _advance(adv_id, user)
    return ok_envelope(await hr_service.submit_advance_for_approval(adv_id, user=user))


@router.post("/advances/{adv_id}/approve")
async def approve_advance(adv_id: str, body: NoteIn = Body(default=NoteIn()),
                          user: dict = Depends(approval_service.require_approver("employee_advance"))):
    await _advance(adv_id, user)
    return ok_envelope(await hr_service.approve_advance(
        adv_id, user=user, note=body.note))


@router.post("/advances/{adv_id}/disburse")
async def disburse_advance(adv_id: str, body: AdvanceDisburseIn,
                           user: dict = Depends(require_perm("finance.advance.disburse"))):
    """M-357: keuangan memilih rekening & tanggal lalu menandai kasbon dibayar (jurnal + jadwal potongan)."""
    await _advance(adv_id, user)
    return ok_envelope(await hr_service.disburse_advance(adv_id, body.to_payload(), user=user))


@router.post("/advances/{adv_id}/cancel")
async def cancel_approved_advance(adv_id: str, body: ReasonIn,
                                  user: dict = Depends(require_any_perm("hr.advance.approve", "finance.advance.disburse"))):
    """Batalkan kasbon yang sudah disetujui tetapi uangnya belum keluar."""
    await _advance(adv_id, user)
    return ok_envelope(await hr_service.cancel_approved_advance(adv_id, user=user, reason=body.reason))


@router.post("/advances/{adv_id}/reject")
async def reject_advance(adv_id: str, body: ReasonIn,
                         user: dict = Depends(approval_service.require_approver("employee_advance"))):
    await _advance(adv_id, user)
    return ok_envelope(await hr_service.reject_advance(
        adv_id, user=user, reason=body.reason or ""))


@router.get("/advances/{adv_id}/approval-state")
async def advance_approval_state(adv_id: str,
                                 user: dict = Depends(approval_service.require_reader_or_approver(
                                     "employee_advance", "hr.advance.read", "hr.advance.approve"))):
    await _advance(adv_id, user)  # R6-01: dulu cukup login (nominal kasbon terbaca siapa saja)
    return ok_envelope(await hr_service.get_advance_approval_state(adv_id, user=user))


@router.post("/advances/{adv_id}/installments/{period}/mark-paid")
async def mark_advance_installment_paid(
    adv_id: str, period: str,
    user: dict = Depends(require_perm("hr.advance.approve")),
):
    await _advance(adv_id, user)
    return ok_envelope(await hr_service.mark_advance_installment_paid(adv_id, period, user=user))


# ============================================================
# HARI KERJA (dasar pembagian service charge, M-362): diisi manajer toko, diperiksa & dibetulkan HR
# ============================================================
_PERIOD = r"^\d{4}-(0[1-9]|1[0-2])$"


@router.get("/workdays")
async def get_workdays(outlet_id: str = Query(...), period: str = Query(..., pattern=_PERIOD),
                       user: dict = Depends(require_any_perm("outlet.manager", "hr.service_charge.calculate"))):
    enforce_outlet_scope(user, outlet_id)
    return ok_envelope(await workdays.get_sheet(period, outlet_id))


@router.get("/workdays/summary")
async def workdays_summary(period: str = Query(..., pattern=_PERIOD),
                           user: dict = Depends(require_perm("hr.service_charge.calculate"))):
    """Per toko: hari kerja sudah dikirim atau belum, dan berapa orang yang belum diisi."""
    return ok_envelope(await workdays.summary(period, outlet_ids=scoped_outlet_ids(user)))


@router.put("/workdays")
async def save_workdays(body: WorkdaysIn,
                        user: dict = Depends(require_any_perm("outlet.manager", "hr.service_charge.calculate"))):
    enforce_outlet_scope(user, body.outlet_id)
    held = user.get("permissions") or []
    return ok_envelope(await workdays.save_sheet(
        body.period, body.outlet_id, [r.model_dump() for r in body.rows], submit=body.submit, user=user,
        by_hr="*" in held or workdays.REVIEW_PERM in held))


@router.post("/workdays/return")
async def return_workdays(body: WorkdaysReturnIn, user: dict = Depends(require_perm("hr.service_charge.calculate"))):
    """HR mengembalikan hari kerja ke manajer toko untuk dibetulkan."""
    enforce_outlet_scope(user, body.outlet_id)
    return ok_envelope(await workdays.return_sheet(body.period, body.outlet_id, body.reason, user=user))


# ============================================================
# SERVICE CHARGE — HR menghitung, manajer keuangan (orang lain) menyetujui & membukukan
# ============================================================
@router.get("/service-charges")
async def list_service_charge(
    period: Optional[str] = None, outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_any_perm("hr.service_charge.calculate", "finance.staff_pay.approve")),
):
    items, meta = await hr_service.list_service_charge(
        period=period, outlet_id=outlet_id, status=status,
        page=page, per_page=per_page, outlet_ids=scoped_outlet_ids(user),
    )
    return ok_envelope(items, meta)


@router.get("/service-charges/policy")
async def service_charge_policy(outlet_id: str = Query(...), period: str = Query(..., pattern=_PERIOD),
                                user: dict = Depends(require_perm("hr.service_charge.calculate"))):
    """Potongan L&B/L&D dari aturan admin untuk toko & periode ini, beserta asal aturannya (M-383)."""
    enforce_outlet_scope(user, outlet_id)
    d = await hr_service.service_charge_policy(outlet_id, period)
    return ok_envelope({k: v for k, v in d.items() if k != "rule"})


@router.get("/service-charges/{sc_id}")
async def get_service_charge(sc_id: str,
                              user: dict = Depends(require_any_perm("hr.service_charge.calculate", "finance.staff_pay.approve"))):
    await _service_charge(sc_id, user)
    return ok_envelope(await hr_service.get_service_charge(sc_id))


@router.post("/service-charges/calculate")
async def calculate_service_charge(body: ServiceChargeCalcIn,
                                    user: dict = Depends(require_perm("hr.service_charge.calculate"))):
    if body.outlet_id:  # wajib & divalidasi di servis
        enforce_outlet_scope(user, body.outlet_id)
    return ok_envelope(await hr_service.calculate_service_charge(body.to_payload(), user=user))


@router.post("/service-charges/{sc_id}/approve")
async def approve_service_charge(sc_id: str,
                                  user: dict = Depends(require_perm("finance.staff_pay.approve"))):
    await _service_charge(sc_id, user)
    return ok_envelope(await hr_service.approve_service_charge(sc_id, user=user))


@router.post("/service-charges/{sc_id}/reject")
async def reject_service_charge(sc_id: str, body: ReasonIn = Body(default=ReasonIn()),
                                user: dict = Depends(require_perm("finance.staff_pay.approve"))):
    """Kembalikan ke HR beserta alasannya; HR membetulkan lalu menghitung ulang."""
    await _service_charge(sc_id, user)
    return ok_envelope(await hr_service.reject_service_charge(sc_id, user=user, reason=body.reason))


@router.post("/service-charges/{sc_id}/post")
async def post_service_charge(sc_id: str, body: StaffPayPostIn = Body(default=StaffPayPostIn()),
                               user: dict = Depends(require_perm("finance.staff_pay.approve"))):
    await _service_charge(sc_id, user)
    return ok_envelope(await hr_service.post_service_charge(sc_id, user=user, confirm_incomplete=body.confirm_incomplete))


@router.post("/service-charges/{sc_id}/cancel")
async def cancel_service_charge(sc_id: str, body: ReasonIn = Body(default=ReasonIn()),
                                user: dict = Depends(require_any_perm("hr.service_charge.post", "finance.staff_pay.approve"))):
    """Batalkan yang sudah diposting: jurnal & dana L&B dibalik, lalu bisa dihitung ulang (M-363)."""
    await _service_charge(sc_id, user)
    return ok_envelope(await hr_service.cancel_service_charge(sc_id, user=user, reason=body.reason))


# ============================================================
# INCENTIVE
# ============================================================
@router.get("/incentive-schemes")
async def list_schemes(
    page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_perm("hr.incentive.calculate")),
):
    items, meta = await hr_service.list_schemes(page=page, per_page=per_page)
    return ok_envelope(items, meta)


@router.post("/incentive-schemes")
async def create_scheme(body: IncentiveSchemeIn,
                         user: dict = Depends(require_perm("hr.incentive.calculate"))):
    return ok_envelope(await hr_service.create_scheme(body.to_payload(), user=user))


@router.patch("/incentive-schemes/{scheme_id}")
async def update_scheme(scheme_id: str, body: IncentiveSchemePatchIn,
                        user: dict = Depends(require_perm("hr.incentive.calculate"))):
    return ok_envelope(await hr_service.update_scheme(scheme_id, body.to_payload(), user=user))


@router.get("/incentive-runs")
async def list_runs(
    scheme_id: Optional[str] = None, period: Optional[str] = None,
    status: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_any_perm("hr.incentive.calculate", "finance.staff_pay.approve")),
):
    items, meta = await hr_service.list_runs(
        scheme_id=scheme_id, period=period, status=status,
        page=page, per_page=per_page, outlet_ids=scoped_outlet_ids(user),
    )
    return ok_envelope(items, meta)


@router.get("/incentive-runs/{run_id}")
async def get_run(run_id: str,
                   user: dict = Depends(require_any_perm("hr.incentive.calculate", "finance.staff_pay.approve"))):
    await _incentive_run(run_id, user)
    return ok_envelope(await hr_service.get_run(run_id))


@router.post("/incentive-runs/calculate")
async def calculate_incentive(body: IncentiveCalcIn,
                                user: dict = Depends(require_perm("hr.incentive.calculate"))):
    return ok_envelope(await hr_service.calculate_incentive(body.to_payload(), user=user))


@router.post("/incentive-runs/{run_id}/approve")
async def approve_incentive(run_id: str,
                              user: dict = Depends(require_perm("finance.staff_pay.approve"))):
    await _incentive_run(run_id, user)
    return ok_envelope(await hr_service.approve_incentive(run_id, user=user))


@router.post("/incentive-runs/{run_id}/reject")
async def reject_incentive(run_id: str, body: ReasonIn = Body(default=ReasonIn()),
                           user: dict = Depends(require_perm("finance.staff_pay.approve"))):
    await _incentive_run(run_id, user)
    return ok_envelope(await hr_service.reject_incentive(run_id, user=user, reason=body.reason))


@router.post("/incentive-runs/{run_id}/post")
async def post_incentive(run_id: str, body: StaffPayPostIn = Body(default=StaffPayPostIn()),
                          user: dict = Depends(require_perm("finance.staff_pay.approve"))):
    await _incentive_run(run_id, user)
    return ok_envelope(await hr_service.post_incentive(run_id, user=user, confirm_incomplete=body.confirm_incomplete))


@router.post("/incentive-runs/{run_id}/cancel")
async def cancel_incentive(run_id: str, body: ReasonIn = Body(default=ReasonIn()),
                           user: dict = Depends(require_any_perm("hr.service_charge.post", "finance.staff_pay.approve"))):
    """Batalkan yang sudah diposting: jurnal dibalik, lalu penjualannya bisa dibuka kembali dan dihitung ulang."""
    await _incentive_run(run_id, user)
    return ok_envelope(await hr_service.cancel_incentive(run_id, user=user, reason=body.reason))


# ============================================================
# VOUCHER
# ============================================================
@router.get("/vouchers")
async def list_vouchers(
    status: Optional[str] = None, batch_id: Optional[str] = None,
    search: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_perm("hr.voucher.issue")),
):
    items, meta = await hr_service.list_vouchers(
        status=status, batch_id=batch_id, search=search,
        page=page, per_page=per_page, outlet_ids=scoped_outlet_ids(user),  # P1-16
    )
    return ok_envelope(items, meta)


@router.post("/vouchers/issue")
async def issue_voucher_batch(body: VoucherIssueIn,
                                user: dict = Depends(require_perm("hr.voucher.issue"))):
    return ok_envelope(await hr_service.issue_vouchers(body.to_payload(), user=user))


@router.post("/vouchers/{code}/redeem")
async def redeem_voucher(code: str, body: Optional[VoucherRedeemIn] = Body(None),
                          user: dict = Depends(require_perm("hr.voucher.redeem"))):
    return ok_envelope(await hr_service.redeem_voucher(code, body.to_payload() if body else {}, user=user))


# ============================================================
# FOC
# ============================================================
@router.get("/foc")
async def list_foc(
    outlet_id: Optional[str] = None, foc_type: Optional[str] = None,
    date_from: Optional[str] = None, date_to: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("hr.foc.create")),
):
    outlet_ids = narrow_to_brand([outlet_id] if outlet_id else None)  # konteks brand (core/scope.py)
    items, meta = await hr_service.list_foc(
        outlet_ids=outlet_ids, foc_type=foc_type,
        date_from=date_from, date_to=date_to,
        page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.post("/foc")
async def create_foc(body: FocIn,
                      user: dict = Depends(require_perm("hr.foc.create"))):
    return ok_envelope(await hr_service.create_foc(body.to_payload(), user=user))


# ============================================================
# LB FUND
# ============================================================
@router.get("/lb-fund")
async def list_lb_fund(
    page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_perm("hr.lb_fund.read")),
):
    items, meta = await hr_service.list_lb_fund(page=page, per_page=per_page, outlet_ids=scoped_outlet_ids(user))
    return ok_envelope(items, meta)


# ============================================================
# PAYROLL
# ============================================================
@router.get("/payroll")
async def list_payroll(
    period: Optional[str] = None, status: Optional[str] = None,
    page: int = Query(1, ge=1), per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_any_perm("hr.payroll.read", "hr.advance.approve")),
):
    items, meta = await hr_service.list_payroll(
        period=period, status=status, page=page, per_page=per_page, outlet_ids=scoped_outlet_ids(user),
    )
    return ok_envelope(items, meta)


@router.get("/payroll/export/xlsx")
async def export_payroll_xlsx(
    period: Optional[str] = None,
    user: dict = Depends(require_any_perm("hr.payroll.read", "hr.advance.approve")),
):
    """Export payroll cycles as Excel (.xlsx)."""
    from fastapi.responses import Response
    require_group_scope(user, "Ekspor payroll semua toko")  # S-09: ekspor tanpa filter toko
    from services.excel_reports_service import generate_payroll_xlsx
    file_bytes = await generate_payroll_xlsx(period=period)
    fname = f"payroll_{period or 'all'}.xlsx"
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={fname}"},
    )


@router.get("/payroll/{p_id}")
async def get_payroll(p_id: str,
                       user: dict = Depends(require_any_perm("hr.payroll.read", "hr.advance.approve"))):
    await _payroll(p_id, user)
    return ok_envelope(await hr_service.get_payroll(p_id, user=user))


@router.post("/payroll")
async def create_payroll(body: PayrollCreateIn,
                          user: dict = Depends(require_any_perm("hr.payroll.manage", "hr.advance.approve"))):
    enforce_outlet_scope(user, body.outlet_id)  # payroll semua toko (tanpa outlet) = tingkat Group
    return ok_envelope(await hr_service.create_payroll(body.to_payload(), user=user))


@router.post("/payroll/{p_id}/approve")
async def approve_payroll(p_id: str, body: PayrollDecisionIn = Body(default=PayrollDecisionIn()),
                           user: dict = Depends(require_any_perm("hr.payroll.approve", "hr.advance.approve"))):
    await _payroll(p_id, user)
    return ok_envelope(await hr_service.approve_payroll(
        p_id, user=user, confirm_unposted_variable=body.confirm_unposted_variable))


@router.post("/payroll/{p_id}/post")
async def post_payroll(p_id: str, body: PayrollDecisionIn = Body(default=PayrollDecisionIn()),
                        user: dict = Depends(require_any_perm("hr.payroll.approve", "hr.advance.approve"))):
    await _payroll(p_id, user)
    return ok_envelope(await hr_service.post_payroll(
        p_id, user=user, confirm_unposted_variable=body.confirm_unposted_variable))


@router.post("/payroll/{p_id}/cancel")
async def cancel_payroll(p_id: str, body: ReasonIn = Body(default=ReasonIn()),
                         user: dict = Depends(require_any_perm("hr.payroll.manage", "hr.payroll.approve", "hr.advance.approve"))):
    await _payroll(p_id, user)
    return ok_envelope(await hr_service.cancel_payroll(p_id, body.reason or "", user=user))



# ============================================================
# SALARY MASTER (Sprint G)
# ============================================================

@router.get("/salary-master")
async def list_salary_masters(
    outlet_id: Optional[str] = Query(None),
    per_page: int = Query(200),
    user: dict = Depends(require_any_perm("hr.payroll.read", "hr.advance.approve")),
):
    """List all employees with their salary master (or defaults)."""
    return ok_envelope(await hr_service.list_salary_masters(outlet_id=outlet_id, per_page=per_page,
                                                            outlet_ids=scoped_outlet_ids(user), user=user))


@router.get("/salary-master/{employee_id}")
async def get_salary_master(employee_id: str,
                             user: dict = Depends(require_any_perm("hr.payroll.read", "hr.advance.approve"))):
    await _employee(employee_id, user)
    return ok_envelope(await hr_service.get_salary_master(employee_id))


@router.put("/salary-master/{employee_id}")
async def set_salary_master(employee_id: str,
                             body: SalaryMasterIn,
                             user: dict = Depends(require_any_perm("hr.payroll.manage", "hr.advance.approve"))):
    await _employee(employee_id, user)
    return ok_envelope(await hr_service.set_salary_master(employee_id, body.to_payload(), user=user))


@router.post("/salary-master/import")
async def import_salary_master(
    file: UploadFile = File(...),
    user: dict = Depends(require_any_perm("hr.payroll.manage", "hr.advance.approve")),
):
    """Import salary master from Excel (.xlsx) or CSV."""
    require_group_scope(user, "Impor gaji pokok semua karyawan")  # S-09: baris bisa menyentuh karyawan toko mana pun
    content = await file.read()
    result = await hr_service.import_salary_excel(content, user=user)
    return ok_envelope(result)


@router.get("/payroll/{cycle_id}/payslip/{employee_id}")
async def get_payslip_data(
    cycle_id: str, employee_id: str,
    user: dict = Depends(require_any_perm("hr.payroll.read", "hr.advance.approve")),
):
    """Return payslip data for one employee in a cycle (for PDF generation)."""
    await _employee(employee_id, user)  # S-09: lingkup = toko karyawan (siklus bisa tingkat Group)
    return ok_envelope(await hr_service.get_payroll_payslip_data(cycle_id, employee_id))


# ============================================================
# JOB APPLICATIONS (Careers Portal)
# ============================================================
# SEC-13: data pelamar & lowongan punya izin sendiri (dulu menumpang izin kasbon / `hr.read`)
RECRUITMENT_MANAGE = "hr.recruitment.manage"
RECRUITMENT_READ = ("hr.recruitment.read", RECRUITMENT_MANAGE)

@router.get("/job-applications")
async def list_job_applications(
    status: Optional[str] = Query(None),
    job_id: Optional[str] = Query(None),
    department: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_any_perm(*RECRUITMENT_READ)),
):
    """List all job applications for HR review (lingkup: tingkat Group — sisa BOCOR P1-16)."""
    from services import job_application_service
    res = await job_application_service.list_applications(user, status=status, job_id=job_id, department=department,
                                                          q=q, limit=per_page, offset=(page - 1) * per_page)
    total = res["total"]
    return ok_envelope({"items": res["items"], "status_counts": res["status_counts"], "total": total, "page": page,
                        "per_page": per_page, "pages": (total + per_page - 1) // per_page})


@router.get("/job-applications/{app_id}")
async def get_job_application(
    app_id: str,
    user: dict = Depends(require_any_perm(*RECRUITMENT_READ)),
):
    """Get single job application (di luar lingkup = 404)."""
    from services import job_application_service
    return ok_envelope(await job_application_service.get_application(user, app_id))


@router.patch("/job-applications/{app_id}")
async def update_job_application(
    app_id: str,
    body: JobApplicationUpdateIn,
    user: dict = Depends(require_perm(RECRUITMENT_MANAGE)),
):
    """Update job application status and notes (lingkup dicek sebelum validasi)."""
    from services import job_application_service
    return ok_envelope(await job_application_service.update_application(
        user, app_id, status=body.status, notes=body.notes, reviewer=body.reviewer))


@router.get("/job-listings")
async def list_job_listings_hr(
    user: dict = Depends(require_any_perm(*RECRUITMENT_READ)),
):
    """List all job listings (HR view — includes inactive)."""
    from core.db import serialize
    from services import job_listing_service
    return ok_envelope([serialize(j) for j in await job_listing_service.list_all_listings(limit=200)])


@router.post("/job-listings")
async def create_job_listing(
    body: JobListingIn,
    user: dict = Depends(require_perm(RECRUITMENT_MANAGE)),
):
    """Create a new job listing."""
    from core.exceptions import require_fields
    from services import job_listing_service
    require_fields(body.to_payload(), "title")
    job = {
        "title": body.title,
        "department": body.department or "",
        "brand": body.brand or "",
        "location": body.location or "",
        "job_type": body.job_type if body.job_type is not None else "Full-time",
        "description": body.description or "",
        "requirements": body.requirements or "",
        "application_email": body.application_email if body.application_email is not None else "hr@fnbgroup.id",
        "is_active": body.is_active if body.is_active is not None else True,
    }
    return ok_envelope(await job_listing_service.create_listing(job, user=user))


@router.patch("/job-listings/{job_id}")
async def update_job_listing(
    job_id: str,
    body: JobListingIn,
    user: dict = Depends(require_perm(RECRUITMENT_MANAGE)),
):
    """Update a job listing (e.g., toggle is_active) — hanya field form lowongan (P3 / G9: dulu field apa pun)."""
    from core.db import serialize
    from core.exceptions import NotFoundError
    from services import job_listing_service
    job = await job_listing_service.update_listing(job_id, body.model_dump(exclude_unset=True))
    if job is None:
        raise NotFoundError("Lowongan tidak ditemukan.")
    return ok_envelope(serialize(job))




# ============================================================
# JOB APPLICATIONS (Sprint C/D)
# ============================================================
@router.get("/applications")
async def list_applications(
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=100),
    user: dict = Depends(require_any_perm(*RECRUITMENT_READ)),
):
    """List all job applications with optional status filter (lingkup: tingkat Group)."""
    from services import job_application_service
    return ok_envelope(await job_application_service.list_applications(user, status=status, limit=per_page,
                                                                       offset=(page - 1) * per_page))


@router.get("/applications/stats")
async def get_application_stats(user: dict = Depends(require_any_perm(*RECRUITMENT_READ))):
    """Get application statistics by status."""
    from services import job_application_service
    return ok_envelope(await job_application_service.get_application_stats(user))


@router.get("/applications/{application_id}")
async def get_application(
    application_id: str,
    user: dict = Depends(require_any_perm(*RECRUITMENT_READ)),
):
    """Get single application detail (di luar lingkup = 404)."""
    from services import job_application_service
    return ok_envelope(await job_application_service.get_application(user, application_id))


@router.patch("/applications/{application_id}")
async def update_application(
    application_id: str,
    body: ApplicationStatusIn,
    user: dict = Depends(require_perm(RECRUITMENT_MANAGE)),
):
    """Update application status and notes."""
    from services import job_application_service
    return ok_envelope(await job_application_service.update_application_status(
        user, application_id, body.status, body.notes))
