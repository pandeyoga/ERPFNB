"""Model body route SDM, cuti, persetujuan & outlet milik U6 (P3 / G9, audit data 2026-12-12 L-39 / R1-16 / S-21).

Dulu route ini menerima `payload: dict` mentah — field asing ikut ke dokumen/`$set` (mis. PATCH lowongan bisa menimpa
`deleted_at`, FOC menyimpan `items` berisi apa saja), nominal teks/NaN lolos ke `float()`, dan objek operator Mongo bisa
masuk ke field teks. Sekarang setiap body = daftar-putih bertipe:

- Route UANG (`core/money_routes.py`: kasbon, service charge, insentif, FOC, payroll, setujui cepat) memakai `BodyIn`
  (`models/money_in.py`): field asing → 422, nominal `Money` (angka hingga, ≥ 0, dibulatkan ke sen), teks dibatasi.
- Route non-uang yang kliennya mengirim field tambahan yang memang diabaikan server memakai `_LenientIn`
  (`extra="ignore"`): form Cuti mengirim `days_count` (dihitung server dari tanggal, L-17) dan `auto_submit` (dipakai
  frontend untuk memanggil /submit). Field lain tetap bertipe dan dibatasi panjangnya.
- Validasi bisnis (status, kuota, lingkup, kosakata) tetap di service — galat & kode yang sama dengan sebelumnya; model
  hanya menolak bentuk yang salah. `to_payload()` = hanya field yang dikirim & bukan null, rekursif ke sub-objek
  (default service berlaku).

Pemanggil yang dicek agar tetap lolos: frontend `AdvancesList`, `ServiceChargeList`, `IncentiveList`, `FOCList`,
`PayrollFormDialog`, `PayrollDetailDialog`, `SalaryDialogs`, `JobListings`, `JobApplications`, `LeaveRequests`,
`ApprovalDelegations`, `MyApprovals`, `OwnerCockpit`, `DailySalesFormPkg`; petunjuk agen `body_hints.py`
("POST /api/hr/leaves"); tes `test_p1_identity`, `test_self_service`, `test_scope_authz`, `test_p2_scope_leftovers`.
"""
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

from models.money_in import BodyIn, Id, Money, OptDate, Qty, Rate, Short, Text, Url

# ───────────────────────────── tipe bersama ─────────────────────────────


def _blank_none(v):
    return None if isinstance(v, str) and not v.strip() else v


# Periode bisnis YYYY-MM (bulan 01–12); kosong = default service (periode berjalan WIB).
Period = Annotated[Optional[Annotated[str, StringConstraints(strict=True, strip_whitespace=True,
                                                             pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]],
                   BeforeValidator(_blank_none), Field(description="Periode YYYY-MM")]
# Bulan YYYY-MM; teks kosong = dikosongkan (null berarti tidak dikirim)
MonthOrBlank = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, pattern=r"^(\d{4}-(0[1-9]|1[0-2]))?$")]
LongText = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=5000)]
WorkDays = Annotated[float, Field(ge=0, le=31, strict=True, allow_inf_nan=False)]


class _LenientIn(BaseModel):
    """Body non-uang dari klien lama yang mengirim field turunan (diabaikan server): field asing dibuang, bukan 422."""
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    def to_payload(self) -> dict:
        return self.model_dump(exclude_unset=True, exclude_none=True)


# ───────────────────────────── keputusan (setujui / tolak / batal) ─────────────────────────────

class NoteIn(BodyIn):
    """Setujui kasbon / cuti: catatan opsional."""
    note: Optional[Text] = None


class ReasonIn(BodyIn):
    """Tolak kasbon / cuti, batal payroll: alasan (wajib/minimal panjangnya diperiksa service/router seperti dulu)."""
    reason: Optional[Text] = None


# ───────────────────────────── service charge & insentif ─────────────────────────────

class WorkdaysRowIn(BodyIn):
    employee_id: Id
    days: Optional[WorkDays] = None            # kosong = belum diisi (bukan 0)


class WorkdaysIn(BodyIn):
    """PUT /api/hr/workdays — hari kerja karyawan satu toko & bulan; `submit` = kirim ke HR (M-362)."""
    period: Annotated[str, StringConstraints(strict=True, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]
    outlet_id: Id
    rows: list[WorkdaysRowIn] = Field(default_factory=list, max_length=2000)
    submit: bool = False


class WorkdaysReturnIn(BodyIn):
    """POST /api/hr/workdays/return — HR mengembalikan lembar ke toko; alasan (≥ 5 huruf) diperiksa service."""
    period: Annotated[str, StringConstraints(strict=True, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]
    outlet_id: Id
    reason: Optional[Text] = None


class ServiceChargeCalcIn(BodyIn):
    """POST /api/hr/service-charges/calculate — `lb_pct`/`ld_pct` pecahan 0–1 (batas 0,5 dicek service). Hari kerjanya dari
    lembar hari kerja toko (M-362), bukan dari body ini."""
    period: Period = None
    outlet_id: Optional[Id] = None
    lb_pct: Optional[Rate] = None
    ld_pct: Optional[Rate] = None
    notes: Optional[Text] = None


class StaffPayPostIn(BodyIn):
    """Posting service charge & insentif: `confirm_incomplete` = pengguna sadar bulannya belum lengkap (M-363)."""
    confirm_incomplete: bool = False


class IncentiveTierIn(BodyIn):
    min_sales: Optional[Money] = None
    max_sales: Optional[Money] = None
    pct: Optional[Rate] = None
    flat: Optional[Money] = None


class IncentiveRuleDataIn(BodyIn):
    """Parameter rumus skema (`_hr/incentive.calculate_incentive`)."""
    pct: Optional[Rate] = None                 # pct_of_sales
    base: Optional[Short] = None               # pct_of_sales (keterangan basis, tidak dihitung)
    target_sales: Optional[Money] = None       # flat_per_target
    flat_amount: Optional[Money] = None        # flat_per_target
    tiers: Optional[list[IncentiveTierIn]] = Field(None, max_length=50)   # tiered_sales


class IncentiveSchemeIn(BodyIn):
    """POST /api/hr/incentive-schemes — `code` & `name` wajib (dicek service, 400 seperti dulu)."""
    code: Optional[Short] = None
    name: Optional[Short] = None
    scope_type: Optional[Literal["global", "outlet", "brand", "role"]] = None   # models.hr.IncentiveScheme
    scope_id: Optional[Id] = None
    rule_type: Optional[Literal["pct_of_sales", "flat_per_target", "tiered_sales"]] = None
    rule_data: Optional[IncentiveRuleDataIn] = None
    employee_ids: Optional[list[Id]] = Field(None, max_length=1000)
    notes: Optional[Text] = None


class IncentiveSchemePatchIn(BodyIn):
    """PATCH /api/hr/incentive-schemes/{id} — kode, cakupan, dan jenis skema tidak bisa diganti."""
    name: Optional[Short] = None
    rule_data: Optional[IncentiveRuleDataIn] = None
    employee_ids: Optional[list[Id]] = Field(None, max_length=1000)
    notes: Optional[Text] = None
    active: Optional[bool] = None


class IncentiveCalcIn(BodyIn):
    """POST /api/hr/incentive-runs/calculate."""
    scheme_id: Optional[Id] = None
    period: Period = None
    outlet_id: Optional[Id] = None
    brand_id: Optional[Id] = None
    notes: Optional[Text] = None


# ───────────────────────────── FOC ─────────────────────────────

class FocItemIn(BodyIn):
    item_id: Optional[Id] = None
    item_name: Optional[Short] = None
    qty: Optional[Qty] = None
    unit: Optional[Short] = None
    unit_cost: Optional[Money] = None
    total: Optional[Money] = None
    notes: Optional[Text] = None


class FocIn(BodyIn):
    """POST /api/hr/foc — `amount` kosong/0 = Σ `items[].total` (service)."""
    outlet_id: Optional[Id] = None
    foc_date: OptDate = None
    foc_type: Optional[Short] = None          # staff_meal/marketing/customer_comp/other — dicek service
    amount: Optional[Money] = None
    items: Optional[list[FocItemIn]] = Field(None, max_length=200)
    beneficiary: Optional[Short] = None
    gl_account_id: Optional[Id] = None
    receipt_url: Optional[Url] = None
    notes: Optional[Text] = None


# ───────────────────────────── payroll & salary master ─────────────────────────────

class PayrollCreateIn(BodyIn):
    """POST /api/hr/payroll — tanpa `outlet_id` = semua toko (tingkat Group, dicek router)."""
    period: Period = None
    outlet_id: Optional[Id] = None
    payroll_date: OptDate = None
    final_period_employee_ids: Optional[list[Id]] = Field(None, max_length=5000)
    notes: Optional[Text] = None


class PayrollDecisionIn(BodyIn):
    """Setujui/posting payroll: `confirm_unposted_variable` = pengguna sadar ada service charge/insentif periode ini yang
    belum diposting dan tidak ikut dibayar (409 `VARIABLE_PAY_NOT_POSTED` bila tidak dikirim)."""
    confirm_unposted_variable: bool = False


class SalaryComponentIn(BodyIn):
    code: Optional[Short] = None
    name: Optional[Short] = None
    amount: Optional[Money] = None


class SalaryMasterIn(BodyIn):
    """PUT /api/hr/salary-master/{employee_id} — field tidak dikirim = nilai lama (service)."""
    basic_salary: Optional[Money] = None
    components: Optional[list[SalaryComponentIn]] = Field(None, max_length=50)
    bpjs_enrolled: Optional[bool] = Field(None, strict=True)
    bpjs_start_period: Optional[MonthOrBlank] = None      # bulan pertama & terakhir iuran; "" = hapus
    bpjs_end_period: Optional[MonthOrBlank] = None
    ptkp_status: Optional[Short] = None       # dicek terhadap PTKP_BY_STATUS di service
    npwp: Optional[Short] = None
    prior_income: Optional[Literal["", "none", "slip", "no_slip"]] = None     # penghasilan di tempat lama tahun ia masuk
    prior_income_net: Optional[Money] = None
    prior_income_tax: Optional[Money] = None
    prior_income_slip_no: Optional[Short] = None
    notes: Optional[Text] = None


# ───────────────────────────── rekrutmen ─────────────────────────────

class JobListingIn(BodyIn):
    """POST/PATCH /api/hr/job-listings — field form Lowongan (JobListings.jsx). PATCH: hanya field yang dikirim."""
    title: Optional[Short] = None
    department: Optional[Short] = None
    brand: Optional[Short] = None
    location: Optional[Short] = None
    job_type: Optional[Short] = None
    description: Optional[LongText] = None
    requirements: Optional[LongText] = None
    application_email: Optional[Short] = None
    is_active: Optional[bool] = Field(None, strict=True)


class ApplicationStatusIn(BodyIn):
    """PATCH /api/hr/applications/{id} — status (kosakata dicek service) + catatan."""
    status: Optional[Short] = None
    notes: Optional[LongText] = None


class JobApplicationUpdateIn(ApplicationStatusIn):
    """PATCH /api/hr/job-applications/{id}."""
    reviewer: Optional[Short] = None


# ───────────────────────────── cuti ─────────────────────────────

class LeaveCreateIn(_LenientIn):
    """POST /api/hr/leaves — `days_count` (dihitung server, L-17) & `auto_submit` dari form diabaikan."""
    employee_id: Optional[Id] = None
    outlet_id: Optional[Id] = None
    leave_type: Optional[Short] = None
    start_date: OptDate = None
    end_date: OptDate = None
    notes: Optional[Text] = None
    attachment_url: Optional[Url] = None
    allow_over_quota: Optional[bool] = None


class LeaveUpdateIn(_LenientIn):
    """PATCH /api/hr/leaves/{id} — hanya draft; `days_count`/`outlet_id` ditentukan server (diabaikan)."""
    leave_type: Optional[Short] = None
    start_date: OptDate = None
    end_date: OptDate = None
    notes: Optional[Text] = None
    attachment_url: Optional[Url] = None

    def to_payload(self) -> dict:
        """`null` eksplisit tetap diteruskan (mengosongkan catatan/lampiran seperti sebelumnya)."""
        return self.model_dump(exclude_unset=True)
