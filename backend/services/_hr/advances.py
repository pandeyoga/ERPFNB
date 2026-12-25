"""HR sub-module: Employee Advances (Kasbon).

Auto-extracted from former monolithic hr_service.py for maintainability.
"""
import uuid
from datetime import datetime, timezone
from fractions import Fraction
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition, short_lock
from core.clock import today_str
from core.scope import outlet_condition, and_outlet_scope
from core.db import get_db, serialize
from core.exceptions import (
    ConflictError, NotFoundError, ValidationError,
)
from core.money import MoneyError, cents_to_float, dual, legacy_to_cents, read_cents, require_cents, round_sen
from services._money.spec import mark as money_mark
from core.status_labels import moved_on, status_label
from core.tx import run_in_transaction, tx_active
from services import approval_service
from utils.rupiah import rp as rupiah
from services.hr_constants import _now, _today
from utils.number_series import next_doc_no


def _on_screen(status: str) -> str:
    """Status kasbon menurut layar (`advanceStatus`): disetujui HR = uangnya masih menunggu keuangan."""
    return "to_disburse" if status == "approved" else status


def _unpaid_sen(adv: dict) -> int:
    return sum(read_cents(x, "amount") for x in adv.get("schedule") or [] if not x.get("paid"))


def _build_schedule(principal: int, terms_months: int, start_date: str) -> tuple[int, list[dict]]:
    """Build flat amortization schedule (equal installments). P3/F5 (ADR-0012): `principal` & cicilan dalam integer sen
    (cicilan = pokok/bulan HALF_UP; cicilan terakhir menyerap selisih → Σ jadwal = pokok tepat)."""
    if terms_months <= 0:
        terms_months = 1
    monthly = round_sen(Fraction(require_cents(principal, "Pokok kasbon"), terms_months))
    # Last installment absorbs rounding diff
    schedule: list[dict] = []
    remaining = principal
    try:
        anchor = datetime.strptime(start_date, "%Y-%m-%d")
    except Exception:
        anchor = datetime.now(timezone.utc)
    for i in range(terms_months):
        # Due date: same day next i+1 months (clip to month end if needed)
        y = anchor.year
        m = anchor.month + i + 1
        while m > 12:
            m -= 12
            y += 1
        d = anchor.day
        # Clip d to last day of month
        if m == 2 and d > 28:
            d = 28
        elif m in (4, 6, 9, 11) and d > 30:
            d = 30
        try:
            due = datetime(y, m, d).strftime("%Y-%m-%d")
        except Exception:
            due = f"{y:04d}-{m:02d}-28"
        amount = monthly if i < terms_months - 1 else remaining
        remaining -= amount
        schedule.append({
            "period": f"{y:04d}-{m:02d}",
            "due_date": due,
            **dual("amount", amount),
            "paid": False,
            "paid_at": None,
        })
    return monthly, schedule


async def list_advances(
    *, employee_id: Optional[str] = None, outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    page: int = 1, per_page: int = 20, outlet_ids: Optional[list[str]] = None,
):
    db = get_db()
    q: dict = and_outlet_scope({"deleted_at": None}, outlet_ids)  # lingkup pembaca (S-09)
    if employee_id:
        q["employee_id"] = employee_id
    if outlet_condition(outlet_id) is not None:  # konteks brand/toko (core/scope.py)
        q["outlet_id"] = outlet_condition(outlet_id)
    if status:
        q["status"] = status
    skip = (page - 1) * per_page
    items = await db.employee_advances.find(q).sort([("advance_date", -1), ("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.employee_advances.count_documents(q)
    # Enrich with employee name
    emp_ids = list({d.get("employee_id") for d in items if d.get("employee_id")})
    emp_map: dict = {}
    if emp_ids:
        async for e in db.employees.find({"id": {"$in": emp_ids}}):
            emp_map[e["id"]] = e.get("full_name", e["id"])
    out = []
    for d in items:
        s = serialize(d)
        s["employee_name"] = emp_map.get(s.get("employee_id"))
        out.append(s)
    return out, {"page": page, "per_page": per_page, "total": total}


async def get_advance(adv_id: str) -> dict:
    db = get_db()
    d = await db.employee_advances.find_one({"id": adv_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Employee advance tidak ditemukan")
    s = serialize(d)
    if s.get("employee_id"):
        emp = await db.employees.find_one({"id": s["employee_id"]})
        if emp:
            s["employee_name"] = emp.get("full_name")
    return s


# Uang sudah / sedang cair, dan pengajuan yang masih menunggu keputusan (M-341). `approved` = disetujui HR, uangnya belum
# dikeluarkan keuangan (M-357): belum bisa dipotong, tetapi sudah menghabiskan jatah kasbon karyawan itu.
OUTSTANDING_STATUSES = ("disbursing", "repaying")
TO_PAY_STATUS = "approved"
PENDING_STATUSES = ("draft", "submitted", "awaiting_approval")


async def open_advances_of(employee_id: str) -> dict:
    """Kasbon seorang karyawan yang belum selesai: jumlah kasbon cair yang belum lunas, sisa pokoknya (sen; cicilan yang
    belum ditandai dibayar), yang disetujui tetapi belum dicairkan, dan pengajuan yang belum diputuskan."""
    out = {"open": 0, "remaining_sen": 0, "to_pay": 0, "to_pay_sen": 0, "pending": 0}
    async for d in get_db().employee_advances.find(
            {"employee_id": employee_id, "deleted_at": None,
             "status": {"$in": [*OUTSTANDING_STATUSES, TO_PAY_STATUS, *PENDING_STATUSES]}}):
        if d["status"] in PENDING_STATUSES:
            out["pending"] += 1
        elif d["status"] == TO_PAY_STATUS:
            out["to_pay"] += 1
            out["to_pay_sen"] += _unpaid_sen(d)
        else:
            out["open"] += 1
            out["remaining_sen"] += _unpaid_sen(d)
    return out


async def describe_open_advances(employee_id: str) -> str:
    """Kalimat sisa kasbon untuk pesan galat & jejak audit ("" = tidak ada)."""
    a = await open_advances_of(employee_id)
    parts = []
    if a["open"]:
        rp = f"{cents_to_float(a['remaining_sen']):,.0f}".replace(",", ".")
        parts.append(f"{a['open']} kasbon belum lunas (sisa Rp{rp})")
    if a["to_pay"]:
        parts.append(f"{a['to_pay']} kasbon disetujui yang belum dicairkan")
    if a["pending"]:
        parts.append(f"{a['pending']} pengajuan kasbon belum diputuskan")
    return " dan ".join(parts)


async def _assert_within_cap(emp: dict, principal_sen: int) -> None:
    """Batas kasbon (keputusan pemilik 2026-12-25): kasbon ini + sisa kasbon lain yang belum lunas ≤ N × gaji pokok; N =
    `advance_max_salary_multiple` di Control limits (kosong = tanpa batas). Diperiksa saat dibuat dan saat disetujui."""
    from services._hr_payroll.salary_master import get_salary_master
    from services.control_limits import get_limits
    multiple = (await get_limits(outlet_id=emp.get("outlet_id"), on_date=today_str()))["advance_max_salary_multiple"]
    if multiple is None:
        return
    name = emp.get("full_name") or "Karyawan ini"
    salary = read_cents(await get_salary_master(emp["id"]), "basic_salary")
    if salary <= 0:
        raise ValidationError(f"Gaji pokok {name} belum diisi, jadi batas kasbonnya tidak bisa dihitung. HR perlu mengisi gajinya "
                              "di SDM › Payroll › Salary Master dulu.", code="ADVANCE_SALARY_MISSING", field="employee_id")
    a = await open_advances_of(emp["id"])
    used = a["remaining_sen"] + a["to_pay_sen"]
    cap = round_sen(Fraction(str(multiple)) * salary)
    if principal_sen + used <= cap:
        return
    times = f"{multiple:g}".replace(".", ",")
    left = f" {name} masih punya kasbon belum lunas {rupiah(cents_to_float(used))}, jadi sisa jatahnya " \
           f"{rupiah(cents_to_float(max(cap - used, 0)))}." if used else ""
    raise ValidationError(f"Kasbon {rupiah(cents_to_float(principal_sen))} melebihi batas {times} × gaji pokok, yaitu "
                          f"{rupiah(cents_to_float(cap))}.{left}", code="ADVANCE_LIMIT_EXCEEDED", field="principal")


async def create_advance(payload: dict, *, user: dict) -> dict:
    db = get_db()
    employee_id = payload.get("employee_id")
    if not employee_id:
        raise ValidationError("employee_id wajib")
    emp = await db.employees.find_one({"id": employee_id, "deleted_at": None})
    if not emp:
        raise ValidationError("Employee tidak ditemukan")

    try:
        principal = legacy_to_cents(payload.get("principal")) or 0
    except MoneyError:
        raise ValidationError("principal harus berupa angka", field="principal")
    if principal <= 0:
        raise ValidationError("principal harus > 0")
    terms_months = int(payload.get("terms_months", 1) or 1)
    if terms_months < 1 or terms_months > 24:
        raise ValidationError("terms_months 1..24")
    await _assert_within_cap(emp, principal)
    advance_date = payload.get("advance_date") or _today()
    monthly, schedule = _build_schedule(principal, terms_months, advance_date)
    doc_no = await next_doc_no("EA")
    doc = {
        "id": str(uuid.uuid4()),
        "doc_no": doc_no,
        "employee_id": employee_id,
        "outlet_id": payload.get("outlet_id") or emp.get("outlet_id"),
        "advance_date": advance_date,
        **dual("principal", principal),
        "terms_months": terms_months,
        **dual("monthly_installment", monthly),
        "schedule": schedule,
        "status": "draft",
        "reason": payload.get("reason"),
        "approved_by": None, "approved_at": None,
        "disbursed_at": None,
        "journal_entry_id": None,
        "settled_at": None,
        "notes": payload.get("notes"),
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"], **money_mark("employee_advances"),
    }
    await db.employee_advances.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="employee_advance",
                    entity_id=doc["id"], action="create")
    return await get_advance(doc["id"])


async def submit_advance_for_approval(adv_id: str, *, user: dict) -> dict:
    """Move EA from draft → awaiting_approval (engine flow starts)."""
    db = get_db()
    d = await db.employee_advances.find_one({"id": adv_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Employee advance tidak ditemukan")
    if d["status"] != "draft":
        raise ValidationError(moved_on("Kasbon ini", _on_screen(d["status"]), "tidak bisa diajukan lagi"))
    # P1-7 (audit data 2026-12-12, L-27): transisi atomik — submit ganda tidak memberi notifikasi ganda
    await claim_transition("employee_advances", adv_id, "draft", "awaiting_approval",
                           set_fields={"submitted_at": _now()})
    await audit_log(user_id=user["id"], entity_type="employee_advance",
                    entity_id=adv_id, action="submit")
    fresh = await db.employee_advances.find_one({"id": adv_id})
    fresh_s = serialize(fresh)
    try:
        state = await approval_service.evaluate("employee_advance", fresh_s)
        await approval_service.notify_pending_approvers(
            "employee_advance", fresh_s, state=state, triggered_by=user,
        )
        await _tell_owner(fresh_s, user)
    except Exception:  # noqa: BLE001
        pass
    return await get_advance(adv_id)


async def _tell_owner(adv: dict, user: dict) -> None:
    """Kasbon orang yang biasa menyetujui kasbon (manajer HR) → pemilik dikabari, karena ia tidak boleh memutus kasbonnya sendiri."""
    from services._approval.authority import APPROVER_ADVANCE_PERM, approver_borrows
    from services._hr.request_notices import account_of
    from services._hr.staff_pay_notices import tell_holders
    if not await approver_borrows(adv):
        return
    full = await get_advance(adv["id"])
    await tell_holders(APPROVER_ADVANCE_PERM, title=f"Perlu persetujuan: Kasbon {full['doc_no']}",
                       body=f"{full.get('employee_name') or 'Manajer HR'} mengajukan kasbon {rupiah(cents_to_float(read_cents(adv, 'principal')))}",
                       link="/my-approvals", source_type="employee_advance", source_id=adv["id"],
                       outlet_id=adv.get("outlet_id"), skip=(user["id"], await account_of(adv)))


async def approve_advance(adv_id: str, *, user: dict, note: str | None = None) -> dict:
    """Persetujuan HR (matriks atau satu langkah). Putusan terakhir → `approved`: menunggu dicairkan keuangan, TANPA jurnal
    (M-357; uangnya keluar lewat `advance_payout.disburse_advance`)."""
    db = get_db()
    d = await db.employee_advances.find_one({"id": adv_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Employee advance tidak ditemukan")
    # Engine accepts draft / submitted / awaiting_approval
    if d["status"] not in ("submitted", "awaiting_approval"):
        raise ValidationError(moved_on("Kasbon ini", _on_screen(d["status"]), "tidak sedang menunggu persetujuan"))
    # P0-12 / SEC-04: wewenang diperiksa di service (juga untuk quick-action & jalur tanpa matriks) — satu aturan dengan
    # antrean dan mesin persetujuan (`_approval/authority.decide`): izin/langkah matriks/delegasi, pembuat ≠ penyetuju.
    from core.exceptions import ForbiddenError
    state = await approval_service.evaluate("employee_advance", serialize(d))
    verdict = await approval_service.decide("employee_advance", serialize(d), user, state=state, warn=False)
    if not verdict["can_approve"]:
        raise ForbiddenError(verdict["reason"], code=verdict["code"])
    has_wf = bool(state.get("has_workflow"))      # tanpa matriks: satu langkah oleh pemegang hr.advance.approve
    emp = await db.employees.find_one({"id": d["employee_id"]}) or {"id": d["employee_id"]}

    # Dua kasbon karyawan yang sama disetujui bersamaan tidak boleh sama-sama memakai sisa jatah yang sama
    async with short_lock(f"advance-cap:{d['employee_id']}",
                          message="Kasbon lain karyawan ini sedang diproses. Coba lagi sebentar."):
        await _assert_within_cap(emp, read_cents(d, "principal"))
        if has_wf:
            done = (await approval_service.approve("employee_advance", adv_id, user=user, note=note))["completed"]
            if done:
                await db.employee_advances.update_one({"id": adv_id, "status": TO_PAY_STATUS},
                                                      {"$set": {"approved_by": user["id"]}})
        else:
            await claim_transition("employee_advances", adv_id, ("submitted", "awaiting_approval"), TO_PAY_STATUS,
                                   set_fields={"approved_at": _now(), "approved_by": user["id"]},
                                   message="Kasbon ini sudah diputuskan pengguna lain. Muat ulang halaman.")
            done = True
    await audit_log(user_id=user["id"], entity_type="employee_advance",
                    entity_id=adv_id, action="approve_step" if has_wf else "approve")
    if not done:
        return await get_advance(adv_id)
    if not has_wf:   # mesin persetujuan tidak dipakai di jalur ini → pembuatnya (bila HR yang membuatkan) dikabari dari sini
        await approval_service.notify_creator("employee_advance", serialize(d), kind="approved", actor=user)
    adv = await _announce(adv_id, approved=True, user=user)
    from services._hr.advance_payout import tell_finance
    await tell_finance(adv, actor=user)
    return adv


async def _announce(adv_id: str, *, approved: bool, user: dict, reason: str | None = None) -> dict:
    """Kabari karyawan pemilik kasbon; pembuat sudah dikabari mesin persetujuan (`notify_creator`). → kasbon terbaru."""
    from services._hr.request_notices import tell_employee
    adv = await get_advance(adv_id)
    amount = rupiah(cents_to_float(read_cents(adv, "principal")))
    detail = f"{amount}, dipotong dari gaji {adv.get('terms_months') or 1} bulan. Uangnya menunggu dicairkan keuangan" \
        if approved else amount
    await tell_employee("employee_advance", adv, approved=approved, actor=user, reason=reason, detail=detail,
                        already_told=adv.get("created_by"))
    return adv


async def reject_advance(adv_id: str, *, user: dict, reason: str) -> dict:
    res = await approval_service.reject("employee_advance", adv_id, user=user, reason=reason)
    await _announce(adv_id, approved=False, user=user, reason=reason)
    return res["entity"]


async def cancel_own_advance(adv_id: str, *, employee_id: str, user: dict) -> dict:
    """Karyawan menarik kasbonnya sendiri selama belum disetujui; sesudah cair hanya bisa dilunasi."""
    d = await get_db().employee_advances.find_one({"id": adv_id, "employee_id": employee_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Kasbon")
    await claim_transition("employee_advances", adv_id, ("draft", "submitted", "awaiting_approval"), "cancelled",
                           message="Kasbon ini sudah diputuskan, jadi tidak bisa dibatalkan. Muat ulang halaman.",
                           code="INVALID_STATE")
    await audit_log(user_id=user["id"], entity_type="employee_advance", entity_id=adv_id, action="cancel")
    return await get_advance(adv_id)


async def get_advance_approval_state(adv_id: str, *, user: dict | None = None) -> dict:
    db = get_db()
    d = await db.employee_advances.find_one({"id": adv_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Employee advance tidak ditemukan")
    return await approval_service.with_viewer("employee_advance", serialize(d), user)


async def mark_advance_installment_paid(adv_id: str, period: str, *, user: dict) -> dict:
    """Manual installment repayment (cash). FIN-13: posts Dr Cash / Cr EA Receivable."""
    db = get_db()
    d = await db.employee_advances.find_one({"id": adv_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Employee advance tidak ditemukan")
    if d.get("status") != "repaying":
        raise ValidationError("Kasbon ini tidak sedang dicicil, jadi belum ada yang bisa dicatat lunas")
    from services._hr_payroll import own_pay     # impor lokal: hindari siklus
    await own_pay.assert_not_own(await db.employees.find_one({"id": d.get("employee_id")}) or {}, user,
                                 "Ini kasbon Anda sendiri, jadi pelunasannya harus dicatat orang lain.", ("hr.advance.approve",))
    schedule = d.get("schedule", [])
    found = None
    for line in schedule:
        if line.get("period") == period and not line.get("paid"):
            found = line
            break
    if not found:
        raise ValidationError(f"Schedule line {period} tidak ditemukan / sudah paid")
    # the same installment must not be collected twice (cash + payroll deduction)
    pay = await db.payroll_cycles.find_one({
        "status": {"$in": ["draft", "approved", "posting"]}, "deleted_at": None,
        "employees.advance_lines": {"$elemMatch": {"advance_id": adv_id, "period": period}}}, {"doc_no": 1, "status": 1})
    if pay:
        raise ValidationError(
            f"Cicilan {period} sudah dijadwalkan dipotong di payroll {pay.get('doc_no')} ({status_label(pay.get('status'))}). "
            "Batalkan payroll tersebut dulu jika ingin dibayar tunai.")
    amount = read_cents(found, "amount")

    async def _write() -> None:
        # A3-14 (P1-2): baris jadwal diklaim per elemen dengan compare-and-set (`$elemMatch` belum paid) SEBELUM jurnal
        # — dulu seluruh array `schedule` ditimpa tanpa CAS (pelunasan payroll bersamaan bisa hilang / ditagih 2×).
        # Klaim + JE + status = satu transaksi; tanpa replica set klaim dikembalikan bila jurnal gagal.
        now = _now()
        line = {"period": period, "paid": {"$ne": True}}
        res = await db.employee_advances.update_one(
            {"id": adv_id, "schedule": {"$elemMatch": line}},
            {"$set": {"schedule.$.paid": True, "schedule.$.paid_at": now, "schedule.$.paid_via": "manual",
                      "updated_at": now}})
        if not res.modified_count:
            raise ConflictError(f"Cicilan {period} sudah dibayar oleh proses lain — muat ulang data")
        je = None
        if amount > 0:
            from services import gl_mapping
            from services._journal._common import _post_journal
            try:
                je = await _post_journal(
                    entry_date=today_str(),  # L-37: hari bisnis WIB, bukan tanggal UTC
                    description=f"Cicilan kasbon {d.get('doc_no', '')} {period} (manual)",
                    source_type="employee_advance_repayment",
                    source_id=f"{adv_id}:{period}",
                    lines=[
                        {"coa_id": await gl_mapping.resolve("cash_on_hand"), "dr_sen": amount, "cr_sen": 0,
                         "memo": "Cicilan kasbon"},
                        {"coa_id": await gl_mapping.resolve("employee_advance_receivable"), "dr_sen": 0, "cr_sen": amount,
                         "memo": "Pelunasan piutang kasbon", "dim_employee": d.get("employee_id")},
                    ],
                    user_id=user["id"],
                    dim_outlet=d.get("outlet_id"),
                )
            except Exception:
                if not tx_active():   # fallback standalone: kembalikan klaim baris
                    await db.employee_advances.update_one(
                        {"id": adv_id, "schedule": {"$elemMatch": {"period": period, "paid_via": "manual",
                                                                   "paid_at": now}}},
                        {"$set": {"schedule.$.paid": False, "schedule.$.paid_at": None, "schedule.$.paid_via": None}})
                raise
        if je and je.get("id"):
            await db.employee_advances.update_one(
                {"id": adv_id, "schedule": {"$elemMatch": {"period": period, "paid_via": "manual", "paid_at": now}}},
                {"$set": {"schedule.$.journal_entry_id": je["id"]}})
        cur = await db.employee_advances.find_one({"id": adv_id})
        if cur and cur.get("status") == "repaying" and all(item.get("paid") for item in cur.get("schedule", [])):
            await db.employee_advances.update_one({"id": adv_id, "status": "repaying"},
                                                  {"$set": {"status": "settled", "settled_at": now, "updated_at": now}})

    await run_in_transaction(_write)
    await audit_log(user_id=user["id"], entity_type="employee_advance",
                    entity_id=adv_id, action="mark_paid",
                    after={"period": period})
    return await get_advance(adv_id)
