"""HR Payroll cycle (create, approve, post, cancel).

Satu karyawan = maksimal satu payroll aktif per periode (audit data 2026-12-12 L-08 / E-25 / R4-08 / R2-16): payroll
"semua outlet" ∥ per-outlet yang dibuat bersamaan, atau karyawan yang dimutasi setelah payroll outlet lamanya dibuat,
dulu membuat karyawan digaji 2×. Kunci per karyawan disimpan di `payroll_employee_periods` (index unik
`(period, employee_id)` di core/db.py): dipasang saat generate (karyawan yang sudah punya payroll aktif dikecualikan
dengan peringatan), dilepas saat payroll dibatalkan, diperiksa lagi saat approve/post (termasuk data lama tanpa kunci).
"""
from __future__ import annotations

import calendar
import re
import uuid
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition, release_claim
from core.clock import date_label, period_label, shift_period
from core.db import get_db, serialize
from core.scope import and_outlet_scope
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.status_labels import moved_on, status_label
from core.tx import run_in_transaction, tx_active
from pymongo.errors import BulkWriteError, DuplicateKeyError
from services import journal_service
from utils.number_series import next_doc_no
from services._journal._common import MAX_FUTURE_MONTHS
from services._hr_payroll import overtime as overtime_mod
from services._hr_payroll import net_pay, own_pay, pending_variable
from services._hr_payroll import pph21 as pph21_payroll
from services._hr_payroll.proration import ActiveDays, active_days, employed_in, last_day, prorate_salary
from services._pph21 import engine as pph_engine
from services._pph21 import rules as pph_rules
from core.money import dual, from_cents, legacy_to_cents, read_cents, to_cents
from services._money.spec import mark as money_mark
from services.hr_constants import _now, _period_now, bpjs_cents, bpjs_detail
from utils.rupiah import rp

ACTIVE_CYCLE_STATUSES = ["draft", "approved", "posting", "posted"]


async def _taken_employees(db, period: str, emp_ids: list, *, exclude_cycle: Optional[str] = None) -> dict:
    """{employee_id: no. payroll} karyawan yang sudah ada di payroll AKTIF lain periode ini — dari kunci
    `payroll_employee_periods` maupun isi siklus lama (data sebelum kunci ada)."""
    taken: dict = {}
    if not emp_ids:
        return taken
    async for c in db.payroll_employee_periods.find(
            {"period": period, "employee_id": {"$in": emp_ids}, "deleted_at": None}, {"_id": 0}):
        if c.get("cycle_id") != exclude_cycle:
            taken[c["employee_id"]] = c.get("cycle_doc_no") or c.get("cycle_id")
    q: dict = {"period": period, "status": {"$in": ACTIVE_CYCLE_STATUSES}, "deleted_at": None,
               "employees.employee_id": {"$in": emp_ids}}
    if exclude_cycle:
        q["id"] = {"$ne": exclude_cycle}
    wanted = set(emp_ids)
    async for cyc in db.payroll_cycles.find(q, {"_id": 0, "id": 1, "doc_no": 1, "employees.employee_id": 1}):
        for e in cyc.get("employees", []):
            if e.get("employee_id") in wanted:
                taken.setdefault(e["employee_id"], cyc.get("doc_no") or cyc.get("id"))
    return taken


async def _lock_employees(db, cycle: dict, emp_ids: Optional[list] = None) -> None:
    """Pasang kunci (period, employee_id) → siklus ini. Urutan employee_id tetap (seperti urutan kunci) sehingga dua
    generate bersamaan tidak saling menggagalkan; bentrok → kunci yang sudah dipasang siklus ini dilepas, 409."""
    ids = sorted(set(emp_ids if emp_ids is not None else [e["employee_id"] for e in cycle.get("employees", [])]))
    if not ids:
        return
    rows = [{"id": str(uuid.uuid4()), "period": cycle["period"], "employee_id": eid, "cycle_id": cycle["id"],
             "cycle_doc_no": cycle.get("doc_no"), "created_at": _now(), "deleted_at": None} for eid in ids]
    try:
        await db.payroll_employee_periods.insert_many(rows, ordered=True)
    except (BulkWriteError, DuplicateKeyError):
        await db.payroll_employee_periods.delete_many({"id": {"$in": [r["id"] for r in rows]}})
        raise ConflictError(f"Sebagian karyawan sudah masuk payroll lain periode {cycle['period']} (dibuat bersamaan) "
                            "— muat ulang daftar payroll")


async def _release_employees(db, cycle_id: str) -> None:
    await db.payroll_employee_periods.update_many({"cycle_id": cycle_id, "deleted_at": None},
                                                  {"$set": {"deleted_at": _now()}})


async def _assert_employees_exclusive(db, d: dict) -> None:
    """Approve/post: tidak ada karyawan siklus ini di payroll aktif lain periode yang sama; siklus lama (sebelum kunci
    ada) dipasangi kuncinya sekarang."""
    emp_ids = [e["employee_id"] for e in d.get("employees", []) if e.get("employee_id")]
    taken = await _taken_employees(db, d["period"], emp_ids, exclude_cycle=d["id"])
    if taken:
        names = {e["employee_id"]: e.get("name") or e["employee_id"] for e in d.get("employees", [])}
        sample = ", ".join(f"{names.get(k, k)} ({v})" for k, v in list(taken.items())[:5])
        raise ConflictError(f"Karyawan sudah ada di payroll lain periode {d['period']}: {sample}. "
                            "Batalkan salah satu payroll lalu generate ulang.")
    have = {c["employee_id"] async for c in db.payroll_employee_periods.find(
        {"cycle_id": d["id"], "deleted_at": None}, {"_id": 0, "employee_id": 1})}
    missing = [e for e in emp_ids if e not in have]
    if missing:
        await _lock_employees(db, d, missing)


async def list_payroll(*, period: Optional[str] = None, status: Optional[str] = None, page: int = 1, per_page: int = 20,
                       outlet_ids: Optional[list[str]] = None):
    db = get_db()
    q: dict = and_outlet_scope({"deleted_at": None}, outlet_ids)  # lingkup pembaca (S-09); siklus semua toko = Group
    if period:
        q["period"] = period
    if status:
        q["status"] = status
    skip = (page - 1) * per_page
    items = await db.payroll_cycles.find(q).sort([("period", -1), ("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.payroll_cycles.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


async def get_payroll(p_id: str, *, user: Optional[dict] = None) -> dict:
    db = get_db()
    d = await db.payroll_cycles.find_one({"id": p_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Payroll cycle tidak ditemukan")
    return await _view(db, d, user)


async def _view(db, d: dict, user: Optional[dict] = None) -> dict:
    """Siklus untuk layar, dengan `negative_pay` = karyawan yang gaji bersihnya minus; yang belum diposting ditambah
    `unposted_variable` = service charge/insentif yang tertinggal, `pay_changes` = yang gajinya berubah sejak payroll
    terakhirnya, dan (bila ada pembacanya) `approve_blocked` = mengapa ia tidak boleh menyetujui."""
    out = {**serialize(d), "negative_pay": net_pay.negative_pay(d)}
    if d.get("status") in pending_variable.OPEN_CYCLE_STATUSES:
        out["unposted_variable"] = await pending_variable.unposted_variable(db, d)
        out["pay_changes"] = await own_pay.pay_changes(d)
        if user:
            out["own_employee_id"] = await own_pay.own_employee_id(user)
            out["approve_blocked"] = await own_pay.approve_blocked(d, user, out["pay_changes"])
    return out


async def _variable_sources(db, period: str, outlet_id: Optional[str], emp_ids: set) -> tuple[dict, dict, list, list]:
    """Posted SC/incentive allocations relevant to this payroll → (sc_by_emp, inc_by_emp, sc_ids, inc_ids); porsi per
    karyawan dalam integer sen (P3/F5, ADR-0012)."""
    from services._hr.incentive import posted_runs
    from services._hr.service_charge import posted_service_charge
    sc_by_emp: dict = {}
    sc_ids: list = []
    for sc in await posted_service_charge(period, outlet_id=outlet_id):
        hit = False
        for a in sc.get("allocations", []):
            if a.get("employee_id") in emp_ids:
                sc_by_emp[a["employee_id"]] = sc_by_emp.get(a["employee_id"], 0) + read_cents(a, "amount")
                hit = True
        if hit:
            sc_ids.append(sc["id"])
    inc_by_emp: dict = {}
    inc_ids: list = []
    for r in await posted_runs(period):
        hit = False
        for a in r.get("allocations", []):
            if a.get("employee_id") in emp_ids:
                inc_by_emp[a["employee_id"]] = inc_by_emp.get(a["employee_id"], 0) + read_cents(a, "amount")
                hit = True
        if hit:
            inc_ids.append(r["id"])
    return sc_by_emp, inc_by_emp, sorted(sc_ids), sorted(inc_ids)


async def _assert_sources_unchanged(db, d: dict) -> None:
    refs = d.get("source_refs")
    if refs is None:  # legacy cycle without snapshot
        return
    emp_ids = {e["employee_id"] for e in d.get("employees", [])}
    _, _, sc_ids, inc_ids = await _variable_sources(db, d["period"], d.get("outlet_id"), emp_ids)
    if sc_ids != refs.get("service_charge_ids", []) or inc_ids != refs.get("incentive_run_ids", []):
        raise ValidationError(
            "Service charge / insentif periode ini berubah sejak payroll dibuat. "
            "Batalkan payroll ini lalu generate ulang agar porsi SC/insentif ikut terbayar.")


def _period_end(period: str) -> str:
    y, m = int(period[:4]), int(period[5:7])
    return f"{period}-{calendar.monthrange(y, m)[1]:02d}"


async def _pph21_settings(_get_val, period: str) -> tuple[str, list[str]]:
    """Metode PPh 21 siklus: "ter" (bawaan — keputusan pemilik P1-2: PPh 21 dihitung di ERP) atau "none" bila
    `TAX_PPH21_ENABLED` sengaja dimatikan / periode sebelum TER berlaku. L-03: dulu bawaan mati → PPh 21 = 0."""
    raw = await _get_val("TAX_PPH21_ENABLED")
    enabled = str(raw if raw not in (None, "") else "true").strip().lower() in ("true", "1", "yes")
    warnings: list[str] = []
    if not enabled:
        warnings.append("PPh 21 tidak dihitung: pengaturan TAX_PPH21_ENABLED dimatikan — ekspor e-Bupot 21 untuk "
                        "payroll ini diblokir")
        return "none", warnings
    if pph_rules.ruleset_for(period) is None:
        warnings.append(f"Periode {period} sebelum TER (PP 58/2023) berlaku — PPh 21 tidak dihitung")
        return "none", warnings
    if str(await _get_val("TAX_PPH21_METHOD") or "gross").strip().lower() == "gross_up":
        warnings.append("Metode gross-up (tunjangan PPh) belum didukung — PPh 21 dihitung metode gross (dipotong dari "
                        "gaji); perlu konsultan pajak")
    return pph_rules.METHOD_TER, warnings


async def _payroll_employees(db, period: str, outlet_id: Optional[str]) -> tuple[list[tuple[dict, ActiveDays]], list[str]]:
    """Karyawan yang digaji di `period` beserta hari aktifnya (M-367) + peringatan untuk yang tidak ikut karena Tanggal
    Keluar-nya sudah lewat atau belum diisi."""
    where = {"outlet_id": outlet_id} if outlet_id else {}
    rows = await db.employees.find({"deleted_at": None, **where, **employed_in(period)}).sort("full_name", 1).to_list(None)
    paid, notes = [], []
    for e in rows:
        days = active_days(e, period)
        if days.active:
            paid.append((e, days))
        else:
            notes.append(f"{e.get('full_name') or e.get('code')}: Tanggal Keluar {date_label(str(last_day(e)))} sudah lewat, jadi "
                         "tidak digaji. Betulkan tanggalnya di Karyawan bila masih bekerja")
    # Keluar tanpa tanggal: harinya tidak diketahui. Hanya yang bulan lalu masih digaji yang perlu diperiksa HR.
    prev = await db.payroll_cycles.find({"period": shift_period(period, -1), "status": {"$in": ACTIVE_CYCLE_STATUSES},
                                         "deleted_at": None}, {"_id": 0, "employees.employee_id": 1}).to_list(None)
    ids = [ln["employee_id"] for c in prev for ln in c.get("employees") or []]
    async for e in db.employees.find({"id": {"$in": ids}, "status": "terminated", "deleted_at": None, **where,
                                      "end_date": {"$in": [None, ""]}, "termination_date": {"$in": [None, ""]}}):
        notes.append(f"{e.get('full_name') or e.get('code')}: berstatus keluar tanpa Tanggal Keluar, jadi tidak digaji. Isi "
                     "tanggalnya di Karyawan bila masih bekerja sebagian bulan ini")
    return paid, notes


async def create_payroll(payload: dict, *, user: dict) -> dict:
    """Generate payroll cycle: Salary Master + lembur disetujui + SC/insentif → BPJS, PPh 21 TER (masa terakhir:
    Pasal 17 setahun), cicilan kasbon jatuh tempo. Salary Master is the single pay source.

    P1-2 (audit data 2026-12-12): L-03 (PPh 21 TER, BPJS pemberi kerja di bruto, bawaan aktif), S-08 (lembur disetujui
    dibayar & dikunci sekali), L-45/A3-14 (cicilan kasbon yang terlewat ikut dipotong, tertua dulu)."""
    from services.system_settings_service import get_value as _get_val  # noqa: avoid circular
    from services import self_service
    db = get_db()
    period = payload.get("period") or _period_now()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(period)):
        raise ValidationError("Format period harus YYYY-MM", field="period")
    outlet_id = payload.get("outlet_id") or None
    forced_final = payload.get("final_period_employee_ids") or []
    if not isinstance(forced_final, list) or not all(isinstance(x, str) for x in forced_final):
        raise ValidationError("final_period_employee_ids harus daftar id karyawan", field="final_period_employee_ids")
    # P0-03: block duplicates incl. posted, and overlap between all-outlet vs per-outlet runs
    dup_q: dict = {"period": period, "status": {"$in": ACTIVE_CYCLE_STATUSES}, "deleted_at": None}
    if outlet_id:
        dup_q["outlet_id"] = {"$in": [outlet_id, None]}
    dup = await db.payroll_cycles.find_one(dup_q)
    if dup:
        o = await db.outlets.find_one({"id": dup.get("outlet_id")}, {"_id": 0, "name": 1}) if dup.get("outlet_id") else None
        where = ((o or {}).get("name") or "toko ini") if dup.get("outlet_id") else "semua toko"
        raise ConflictError(f"Payroll {period} untuk {where} sudah ada ({dup.get('doc_no')}, status {status_label(dup.get('status'))}) — "
                            "buka payroll itu, atau batalkan dulu bila ingin membuat ulang")

    pph21_method, pph21_warnings = await _pph21_settings(_get_val, period)

    employed, absent_notes = await _payroll_employees(db, period, outlet_id)
    days_by_emp = {e["id"]: days for e, days in employed}
    emps = [e for e, _ in employed]
    if not emps:
        raise ValidationError("Tidak ada karyawan aktif/cuti untuk periode & outlet ini"
                              + (f". {'; '.join(absent_notes[:5])}" if absent_notes else ""))
    # L-08: karyawan yang sudah ada di payroll aktif lain periode ini (mis. dimutasi setelah payroll outlet lamanya
    # dibuat) tidak digaji lagi — dikecualikan dengan peringatan.
    taken = await _taken_employees(db, period, [e["id"] for e in emps])
    skipped_warnings = [f"{e.get('full_name') or e.get('code') or e['id']}: sudah ada di payroll {taken[e['id']]} "
                        f"periode {period} — tidak digaji ulang" for e in emps if e["id"] in taken]
    emps = [e for e in emps if e["id"] not in taken]
    if not emps:
        raise ConflictError(f"Semua karyawan untuk periode & outlet ini sudah ada di payroll lain periode {period}")
    emp_ids = [e["id"] for e in emps]
    sms = await db.salary_masters.find({"employee_id": {"$in": emp_ids}, "deleted_at": None}).to_list(None)
    sm_by_emp = {s["employee_id"]: s for s in sms}
    missing = [e.get("full_name") or e.get("code") for e in emps if e["id"] not in sm_by_emp]
    if missing:
        more = f" (+{len(missing) - 10} lainnya)" if len(missing) > 10 else ""
        raise ValidationError(
            f"{len(missing)} karyawan belum punya Salary Master: {', '.join(missing[:10])}{more}. "
            "Atur dulu di HR → Payroll → Salary Master.")

    sc_by_emp, inc_by_emp, sc_ids, inc_ids = await _variable_sources(db, period, outlet_id, set(emp_ids))
    # A3-14 / E-54: SEMUA cicilan jatuh tempo ≤ periode yang belum lunas (kasbon disetujui terlambat / bulan terlewat),
    # tertua dulu — dulu hanya baris `period == periode payroll`, sisanya menggantung selamanya.
    # Gaji terakhir memotong semua sisa kasbon, juga cicilan yang belum jatuh tempo: sesudah ini tidak ada payroll lagi.
    leaving = {e["id"] for e in emps if last_day(e) and str(last_day(e)) <= _period_end(period)}
    adv_by_emp: dict = {}
    async for a in db.employee_advances.find({"employee_id": {"$in": emp_ids}, "status": "repaying", "deleted_at": None}):
        for line in a.get("schedule", []):
            lp = str(line.get("period") or "")
            if lp and (lp <= period or a["employee_id"] in leaving) and not line.get("paid"):
                adv_by_emp.setdefault(a["employee_id"], []).append(
                    {"advance_id": a["id"], "doc_no": a.get("doc_no"), "period": lp, "amount_sen": read_cents(line, "amount")})
    for lines in adv_by_emp.values():
        lines.sort(key=lambda x: (x["period"], x.get("doc_no") or "", x["advance_id"]))
    # S-08: lembur disetujui yang belum dibayar (≤ akhir periode) → komponen payroll
    ot_by_emp: dict = {}
    for r in await self_service.overtime_for_payroll(emp_ids, until_date=_period_end(period)):
        ot_by_emp.setdefault(r["employee_id"], []).append(r)
    forced = set(forced_final)
    history: dict = {}
    if pph21_method == pph_rules.METHOD_TER:
        history = await pph21_payroll.year_history(db, emp_ids, period)
        pph21_payroll.assert_year_complete(period, emps, history, forced)                       # M-369
        pph21_payroll.assert_prior_income_known(period, emps, sm_by_emp, forced)

    # P3/F5 (ADR-0012): semua nominal baris dalam integer sen; total = Σ komponen/baris (tanpa pembulatan ulang),
    # cermin rupiah diturunkan lewat `dual`. Rincian hitung pajak/BPJS (`pph21_detail`, `pph21_components`,
    # `bpjs_detail`) tetap snapshot rupiah (masukan & keluaran mesin `services/_pph21`, ekspor e-Bupot 21).
    employees: list[dict] = []
    warnings: list[str] = absent_notes + skipped_warnings + pph21_warnings
    opens = shift_period(period, -MAX_FUTURE_MONTHS)
    if opens > _period_now():
        warnings.append(f"Payroll {period_label(period)} baru bisa diposting mulai {period_label(opens)}. Gaji, kasbon, dan lembur "
                        "yang berubah sampai saat itu tidak ikut, jadi sebaiknya dibuat ulang nanti.")
    totals = dict.fromkeys(("gross", "bpjs_emp", "bpjs_er", "pph21", "ded", "var", "adv", "th", "ot"), 0)
    for e in emps:
        sm = sm_by_emp[e["id"]]
        name = e.get("full_name") or e.get("code") or e["id"]
        # M-367: gaji pokok & tunjangan tetap menurut hari kalender aktif; `monthly` = upah sebulan penuh, dasar upah
        # lembur per jam dan iuran BPJS
        days = days_by_emp[e["id"]]
        monthly = read_cents(sm, "basic_salary") + sum(read_cents(c, "amount") for c in sm.get("components", []))
        basic = prorate_salary(read_cents(sm, "basic_salary"), days)
        allowances_list = [{"code": c.get("code", ""), "name": c.get("name", ""),
                            **dual("amount", prorate_salary(read_cents(c, "amount"), days))} for c in sm.get("components", [])]
        allowances_total = sum(c["amount_sen"] for c in allowances_list)
        fixed = basic + allowances_total
        if days.partial:
            warnings.append(f"{name}: {days.why()}, jadi gaji pokok dan tunjangan dihitung {days.text()}")
        sc_share = sc_by_emp.get(e["id"], 0)
        inc_share = inc_by_emp.get(e["id"], 0)
        ot_rows = ot_by_emp.get(e["id"], [])
        ot = overtime_mod.overtime_pay(from_cents(monthly), ot_rows, name=name) if ot_rows else None
        ot_pay = to_cents(ot["amount"]) if ot else 0          # rupiah penuh (round_rupiah) → sen tepat
        if ot:
            warnings.extend(ot["warnings"])
        gross_total = fixed + sc_share + inc_share + ot_pay
        no_bpjs = net_pay.bpjs_note(sm, period)
        if no_bpjs:
            warnings.append(f"{name}: {no_bpjs}")
        bpjs_sen = bpjs_cents(monthly, sm.get("bpjs_enrolled", True) and not no_bpjs)
        bpjs = {"detail": bpjs_detail(bpjs_sen)}
        tax: dict = {"pph21": 0, "pph21_bruto": None, "pph21_components": None,
                     "ptkp_status": sm.get("ptkp_status", "TK/0"), "is_final_period": False, "tax_id_ok": None,
                     "pph21_detail": {}}
        if pph21_method == pph_rules.METHOD_TER:
            tax_id = pph_engine.has_tax_id(npwp=sm.get("npwp") or e.get("npwp"), nik=e.get("nik"))
            tax = pph21_payroll.compute_line(
                period=period, emp=e, sm=sm, bpjs=bpjs, history=history.get(e["id"]),
                cash={"gaji": from_cents(fixed), "lembur": from_cents(ot_pay), "service_charge": from_cents(sc_share),
                      "insentif": from_cents(inc_share)},
                final=pph21_payroll.is_final_period(period, e, forced), tax_id=tax_id)
            if not tax_id:
                warnings.append(f"{name}: NIK/NPWP belum valid di Master Karyawan — PPh 21 dipotong 20% lebih tinggi "
                                "dan bukti potong e-Bupot 21 tidak bisa dibuat")
            warnings.extend(f"{name}: {n}" for n in tax["pph21_detail"].get("catatan", [])
                            if any(k in n for k in ("K/I", "berbeda", "tempat kerja lama")))
        pph21_amount = legacy_to_cents(tax["pph21"])            # rupiah penuh dari mesin (round_rupiah) → sen tepat
        bruto_sen = legacy_to_cents(tax["pph21_bruto"])
        deductions = bpjs_sen["employee_sen"] + pph21_amount
        net_before = gross_total - deductions
        advance_lines, repay_amount, unpaid = net_pay.cut_advances(adv_by_emp.get(e["id"], []), net_before)
        last_pay = e["id"] in leaving and bool(repay_amount or unpaid)
        short = net_pay.advance_note(repay_amount + unpaid, repay_amount, leaving=last_pay) if unpaid or last_pay else None
        if short:
            warnings.append(f"{name}: {short[0].lower()}{short[1:].rstrip('.')}" + (net_pay.COLLECT if last_pay and unpaid else ""))
        late = [x for x in advance_lines if x["period"] < period]
        if late:
            warnings.append(f"{name}: {len(late)} cicilan kasbon jatuh tempo bulan sebelumnya ikut dipotong")
        take_home = gross_total - deductions - repay_amount
        employees.append({
            "employee_id": e["id"], "name": e.get("full_name"), "code": e.get("code"), "outlet_id": e.get("outlet_id"),
            "employment_status": e.get("status"), "position": e.get("position") or e.get("job_title"),
            "active_days": days.active, "month_days": days.total,
            **({"active_note": days.why()} if days.partial else {}), **({"advance_note": short} if short else {}),
            **({"last_pay": True} if last_pay else {}),
            **dual("basic", basic), **dual("allowances_total", allowances_total), "allowances": allowances_list,
            **dual("monthly_pay", monthly), "pay_changed_by": sm.get("pay_changed_by") or sm.get("updated_by"),
            "pay_changed_at": sm.get("pay_changed_at") or sm.get("updated_at"),
            **dual("service_share", sc_share), **dual("incentive_share", inc_share),
            "overtime_hours": float(ot["hours"]) if ot else 0.0, **dual("overtime_pay", ot_pay),
            "overtime_ids": list(ot["request_ids"]) if ot else [], **dual("gross", gross_total),
            **dual("bpjs_employee", bpjs_sen["employee_sen"]), **dual("bpjs_employer", bpjs_sen["employer_sen"]),
            "bpjs_detail": bpjs["detail"], **dual("pph21", pph21_amount), "pph21_detail": tax["pph21_detail"],
            **(dual("pph21_bruto", bruto_sen) if bruto_sen is not None else {"pph21_bruto": None}),
            "pph21_components": tax["pph21_components"],
            "is_final_period": tax["is_final_period"], "tax_id_ok": tax["tax_id_ok"],
            **dual("deductions", deductions), **dual("variable_pay", sc_share + inc_share),
            **dual("advance_repayment", repay_amount), "advance_lines": advance_lines, **dual("take_home", take_home),
            "ptkp_status": tax["ptkp_status"],
        })
        if e.get("status") == "leave":
            warnings.append(f"{e.get('full_name')}: berstatus Cuti, hari cutinya tetap digaji")
        totals["gross"] += gross_total
        totals["bpjs_emp"] += bpjs_sen["employee_sen"]
        totals["bpjs_er"] += bpjs_sen["employer_sen"]
        totals["pph21"] += pph21_amount
        totals["ded"] += deductions
        totals["var"] += sc_share + inc_share
        totals["adv"] += repay_amount
        totals["th"] += take_home
        totals["ot"] += ot_pay
    if totals["gross"] <= 0:   # E-55: payroll tanpa nominal → "posted" tanpa jurnal
        raise ValidationError("Total bruto payroll 0 — periksa gaji pokok/tunjangan di Salary Master")

    doc_no = await next_doc_no("PAYR")
    doc = {
        "id": str(uuid.uuid4()), "doc_no": doc_no, "period": period, "outlet_id": outlet_id,
        "payroll_date": payload.get("payroll_date") or f"{period}-25",
        "employees": employees, "warnings": warnings,
        "source_refs": {"service_charge_ids": sc_ids, "incentive_run_ids": inc_ids},
        **dual("total_gross", totals["gross"]), **dual("total_deductions", totals["ded"]),
        **dual("total_allowances", totals["var"]), **dual("total_bpjs_employee", totals["bpjs_emp"]),
        **dual("total_bpjs_employer", totals["bpjs_er"]), **dual("total_pph21", totals["pph21"]),
        **dual("total_advance_repayment", totals["adv"]), **dual("total_take_home", totals["th"]),
        **dual("total_overtime", totals["ot"]), **money_mark("payroll_cycles"),
        "pph21_enabled": pph21_method == pph_rules.METHOD_TER, "pph21_method": pph21_method,
        "pph21_engine_version": pph_rules.ENGINE_VERSION if pph21_method == pph_rules.METHOD_TER else None,
        "status": "draft",
        "approved_at": None, "approved_by": None, "posted_at": None, "posted_by": None, "journal_entry_id": None,
        "notes": payload.get("notes"), "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"],
    }
    try:
        await db.payroll_cycles.insert_one(doc)
    except DuplicateKeyError:  # index payroll_period_outlet_live_unique: generate bersamaan untuk outlet yang sama
        raise ConflictError(f"Payroll {period} untuk outlet ini sedang/sudah dibuat pengguna lain — muat ulang daftar")

    async def _discard(reason: str) -> None:
        await self_service.release_overtime_for_payroll(doc["id"])
        # P1-7 (G1): siklus milik permintaan ini, masih `draft` → `cancelled` (transisi bersyarat, bukan tulis buta)
        await claim_transition("payroll_cycles", doc["id"], "draft", "cancelled",
                               set_fields={"deleted_at": _now(), "cancel_reason": reason})

    try:
        await _lock_employees(db, doc)
    except ConflictError:
        # Kalah balapan dengan generate lain (mis. ALL ∥ per-outlet): siklus ini dibuang, bukan dibiarkan menggaji 2×
        await _discard("Bentrok dengan payroll yang dibuat bersamaan")
        raise
    ot_ids = [i for ln in employees for i in ln.get("overtime_ids", [])]
    if ot_ids and await self_service.claim_overtime_for_payroll(ot_ids, cycle_id=doc["id"], period=period) != len(ot_ids):
        # S-08: lembur yang sama dikunci payroll lain di antara baca & kunci → jangan dibayar 2×
        await _release_employees(db, doc["id"])
        await _discard("Lembur sudah masuk payroll lain yang dibuat bersamaan")
        raise ConflictError("Sebagian lembur sudah masuk payroll lain yang dibuat bersamaan — muat ulang lalu generate ulang")
    await audit_log(user_id=user["id"], entity_type="payroll_cycle", entity_id=doc["id"], action="create")
    return await _view(db, doc, user)


async def approve_payroll(p_id: str, *, user: dict, confirm_unposted_variable: bool = False) -> dict:
    db = get_db()
    d = await db.payroll_cycles.find_one({"id": p_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Payroll cycle tidak ditemukan")
    if d["status"] != "draft":
        raise ValidationError(moved_on("Payroll ini", d["status"], "tidak bisa disetujui lagi"))
    await own_pay.assert_can_approve(d, user)
    from services._hr.staff_pay_approval import sales_basis_lock
    net_pay.assert_no_negative_pay(d)
    async with sales_basis_lock(d["period"]):       # service charge/insentif yang diposting atau dibatalkan bersamaan
        await _assert_sources_unchanged(db, d)
        await _assert_employees_exclusive(db, d)
        sadar = await pending_variable.require_confirmed(db, d, user=user, confirmed=confirm_unposted_variable)
        res = await db.payroll_cycles.update_one(
            {"id": p_id, "status": "draft"},
            {"$set": {"status": "approved", "approved_at": _now(), "approved_by": user["id"], "updated_at": _now(),
                      "approve_unposted_confirm": sadar}})
    if not res.modified_count:
        raise ConflictError("Payroll sudah diproses oleh user lain")
    await audit_log(user_id=user["id"], entity_type="payroll_cycle", entity_id=p_id, action="approve",
                    reason=pending_variable.audit_reason(sadar))
    return await get_payroll(p_id, user=user)


async def _preflight_advances(db, d: dict) -> None:
    """Advance lines deducted in this payroll must still be unpaid (no manual cash repayment in between). Baris yang
    sudah lunas OLEH payroll ini sendiri (posting sebelumnya gagal di tengah, mode fallback) boleh — posting ulang
    melanjutkan (A3-15), bukan meminta batal & generate ulang."""
    for emp in d.get("employees", []):
        for line in emp.get("advance_lines", []):
            adv = await db.employee_advances.find_one({"id": line["advance_id"], "deleted_at": None})
            sched = next((s for s in (adv or {}).get("schedule", []) if s.get("period") == line["period"]), None)
            if not adv or not sched or (sched.get("paid") and sched.get("payroll_id") != d["id"]):   # sisa cicilan = bulan lain
                raise ValidationError(
                    f"Cicilan kasbon {line.get('doc_no') or line['advance_id']} ({emp.get('name')}) periode {line['period']} "
                    "sudah dibayar di luar payroll. Batalkan payroll ini lalu generate ulang.")


async def _settle_line(db, line: dict, *, p_id: str, period: str, leaving: bool = False) -> None:
    """Satu cicilan dipotong payroll `period`. Yang dipotong sebagian: barisnya menjadi nominal yang dipotong dan sisanya
    pindah ke bulan sesudah payroll ini (digabung bila sudah ada cicilannya), jadi Σ jadwal tetap = pokok kasbon."""
    adv = await db.employee_advances.find_one({"id": line["advance_id"]}) or {}
    rows = adv.get("schedule") or []
    row = next((s for s in rows if s.get("period") == line["period"] and not s.get("paid")), None)
    if row is None:         # posting ulang yang terhenti: sudah dicatat
        return
    due, now = read_cents(row, "amount"), _now()
    cut = read_cents(line, "amount") if "amount" in line else due
    paid = {**row, "paid": True, "paid_at": now, "paid_via": "payroll", "payroll_id": p_id}
    if cut < due:
        to = shift_period(max(period, line["period"]), 1)
        while any(s.get("period") == to and s.get("paid") for s in rows):
            to = shift_period(to, 1)
        moved = next((s for s in rows if s.get("period") == to), None)
        rest_ = rp(from_cents(due - cut))
        paid.update(dual("amount", cut), note=f"Dipotong sebagian di gaji terakhir. Sisa {rest_} ditagih HR ke karyawan" if leaving
                    else f"Dipotong sebagian. Sisa {rest_} pindah ke {period_label(to)}")
        rest = {**(moved or {"period": to, "due_date": f"{to}-{str(row.get('due_date') or '')[8:10] or '01'}", "paid": False,
                             "paid_at": None}), **dual("amount", due - cut + (read_cents(moved, "amount") if moved else 0))}
        if rest["due_date"][8:10] > "28":
            rest["due_date"] = _period_end(to)
        rows = sorted([s for s in rows if s is not moved] + [rest], key=lambda s: s["period"])
    rows = [paid if s is row else s for s in rows]
    res = await db.employee_advances.update_one(
        {"id": adv["id"], "updated_at": adv.get("updated_at"),
         "schedule": {"$elemMatch": {"period": line["period"], "paid": {"$ne": True}}}},
        {"$set": {"schedule": rows, "updated_at": now}})
    if not res.modified_count:
        raise ConflictError("Kasbon karyawan di payroll ini baru saja diubah orang lain. Coba posting lagi.")


async def _settle_advances(db, d: dict, p_id: str) -> None:
    period = d.get("period")
    for emp in d.get("employees", []):
        lines = emp.get("advance_lines")
        if lines is None and read_cents(emp, "advance_repayment") > 0:  # legacy cycle
            lines = [{"advance_id": a["id"], "period": period} async for a in db.employee_advances.find(
                {"employee_id": emp["employee_id"], "status": "repaying", "deleted_at": None})]
        for line in lines or []:
            await _settle_line(db, line, p_id=p_id, period=period, leaving=bool(emp.get("last_pay")))
            adv = await db.employee_advances.find_one({"id": line["advance_id"]})
            if adv and adv.get("status") == "repaying" and all(s.get("paid") for s in adv.get("schedule", [])):
                await db.employee_advances.update_one(
                    {"id": adv["id"], "status": "repaying"},
                    {"$set": {"status": "settled", "settled_at": _now(), "updated_at": _now()}})


async def post_payroll(p_id: str, *, user: dict, confirm_unposted_variable: bool = False) -> dict:
    """approved → posting (klaim atomik) → [JE payroll → cicilan kasbon lunas → lembur dibayar → posted] dalam SATU
    transaksi. L-19 / A3-15 / E-55 / R2-16: posting ulang tidak pernah membuat JE kedua (JE idempoten per sumber,
    dipakai ulang bila posting sebelumnya gagal di tengah); payroll tanpa nominal tidak bisa "posted" tanpa jurnal."""
    db = get_db()
    d = await db.payroll_cycles.find_one({"id": p_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Payroll cycle tidak ditemukan")
    if d["status"] in ("posting", "posted"):
        raise ConflictError(moved_on("Payroll ini", d["status"], "tidak bisa diposting lagi"))
    if d["status"] != "approved":
        raise ValidationError(moved_on("Payroll ini", d["status"], "tidak bisa diposting"))
    if read_cents(d, "total_gross") <= 0:
        raise ValidationError("Total bruto payroll 0 — tidak ada yang dijurnal. Batalkan payroll ini.")
    net_pay.assert_no_negative_pay(d)       # Utang Gaji di jurnal = Σ take home yang ditransfer
    await _assert_sources_unchanged(db, d)
    await _assert_employees_exclusive(db, d)
    await _preflight_advances(db, d)
    sadar = await pending_variable.require_confirmed(db, d, user=user, confirmed=confirm_unposted_variable)
    # atomic claim (core/claims.py): concurrent post requests cannot both proceed; `claimed_at`/`claim_from` → penyapu
    await claim_transition("payroll_cycles", p_id, "approved", "posting",
                           set_fields={"claimed_at": _now(), "claim_from": "approved"},
                           message="Payroll sedang/sudah di-post oleh user lain")
    # L-20 (audit data 2026-12-12): jurnal payroll → cicilan kasbon lunas → status posted → audit = SATU transaksi
    # (core/tx.py). Replica set: galat/proses mati di tengah → tidak ada yang tersimpan; klaim `posting` (di luar
    # transaksi) dikembalikan ke `approved`. Fallback standalone: perilaku lama — status hanya dikembalikan bila jurnal/
    # cicilan gagal (galat sesudahnya meninggalkan `posting` agar payroll berjurnal tidak bisa dibatalkan/diulang).
    money_written = False

    async def _write() -> None:
        nonlocal money_written
        from services import self_service
        je = await journal_service.post_for_payroll(d, user_id=user["id"])
        if not je or not je.get("id"):
            raise ValidationError("Jurnal payroll tidak terbentuk (nominal 0) — payroll tidak diposting")
        await _settle_advances(db, d, p_id)
        money_written = not tx_active()
        await self_service.mark_overtime_paid(p_id)
        await db.payroll_cycles.update_one({"id": p_id, "status": "posting"}, {
            "$set": {"status": "posted", "posted_at": _now(), "posted_by": user["id"], "journal_entry_id": je["id"],
                     "updated_at": _now(), "post_unposted_confirm": sadar},
            "$unset": {"claimed_at": "", "claim_from": ""}})
        await audit_log(user_id=user["id"], entity_type="payroll_cycle", entity_id=p_id, action="post",
                        reason=pending_variable.audit_reason(sadar))

    try:
        await run_in_transaction(_write)
    except Exception:
        if not money_written:
            await release_claim("payroll_cycles", p_id, "posting", "approved", unset=["claimed_at", "claim_from"])
        raise
    return await get_payroll(p_id)


async def cancel_payroll(p_id: str, reason: str, *, user: dict) -> dict:
    """Draft/approved payroll can be cancelled (e.g. to regenerate after SC/salary changes).

    A3-15 / R2-16: payroll yang SUDAH berjurnal (posting sebelumnya gagal di tengah tanpa replica set) tidak boleh
    dibatalkan — generate ulang = id baru = JE gaji kedua. Lanjutkan posting (memakai JE yang sama)."""
    from services import self_service
    from services._finance.journals import live_journals_for_source
    db = get_db()
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValidationError("Alasan pembatalan wajib diisi (min. 5 karakter)", field="reason")
    jes = await live_journals_for_source("payroll", p_id)
    if jes:
        raise ConflictError(f"Payroll ini sudah berjurnal ({jes[0].get('doc_no')}) dari posting yang terhenti — "
                            "lanjutkan Posting (jurnal yang sama dipakai), jangan dibatalkan", code="PAYROLL_HAS_JOURNAL")
    res = await db.payroll_cycles.find_one_and_update(
        {"id": p_id, "deleted_at": None, "status": {"$in": ["draft", "approved"]}},
        {"$set": {"status": "cancelled", "cancelled_at": _now(), "cancelled_by": user["id"],
                  "cancel_reason": reason, "updated_at": _now()}})
    if not res:
        d = await db.payroll_cycles.find_one({"id": p_id, "deleted_at": None})
        if not d:
            raise NotFoundError("Payroll cycle tidak ditemukan")
        if d["status"] == "cancelled":  # P3 / G12: batal ganda/bersamaan → 409 (dulu 400), efek tetap satu
            raise ConflictError("Payroll sudah dibatalkan (mungkin oleh pengguna lain) — muat ulang halaman")
        raise ValidationError(moved_on("Payroll ini", d["status"], "tidak bisa dibatalkan"))
    await _release_employees(db, p_id)  # karyawannya bisa masuk payroll lain periode ini (generate ulang)
    await self_service.release_overtime_for_payroll(p_id)  # S-08: lembur kembali bebas untuk payroll berikutnya
    await audit_log(user_id=user["id"], entity_type="payroll_cycle", entity_id=p_id, action="cancel", reason=reason)
    return await get_payroll(p_id)


async def locked_payroll_paying(db, period: str, employee_ids: list) -> Optional[dict]:
    """Payroll `period` yang sudah disetujui/diposting dan memuat salah satu karyawan ini (None = belum ada)."""
    return await db.payroll_cycles.find_one({"period": period, "status": {"$in": ["approved", "posting", "posted"]},
                                             "deleted_at": None, "employees.employee_id": {"$in": list(employee_ids)}})


async def open_payroll_covering(db, period: str, outlet_id: Optional[str], statuses: list) -> Optional[dict]:
    """Payroll cycle for `period` that covers `outlet_id` (per-outlet or group-wide)."""
    q: dict = {"period": period, "status": {"$in": statuses}, "deleted_at": None}
    if outlet_id:
        q["outlet_id"] = {"$in": [outlet_id, None]}
    return await db.payroll_cycles.find_one(q)
