"""Salary Master CRUD and import. Salary Master is the single source of employee pay (CTL-10)."""
from __future__ import annotations

import csv
import uuid

from core.audit import log as audit_log
from core.clock import period_now, shift_period
from core.scope import outlet_condition, and_outlet_scope
from core.db import get_db, serialize
from core.exceptions import NotFoundError, ValidationError
from core.money import MoneyError, cents_to_float, dual, from_cents, legacy_to_cents, read_cents
from services._hr_payroll import own_pay
from services._hr_payroll.proration import last_day
from services._money.spec import mark as money_mark
from services._pph21 import engine as pph_engine
from services.hr_constants import _now, PTKP_BY_STATUS, bpjs_cents, bpjs_detail

STANDARD_COMPONENTS = [
    {"code": "TUNJ_JABATAN",   "name": "Tunjangan Jabatan",    "amount": 0.0},
    {"code": "TUNJ_MAKAN",     "name": "Tunjangan Makan",      "amount": 0.0},
    {"code": "TUNJ_TRANSPORT", "name": "Tunjangan Transport",  "amount": 0.0},
    {"code": "TUNJ_KESEHATAN", "name": "Tunjangan Kesehatan",  "amount": 0.0},
]
# Bulan pertama & terakhir iuran BPJS (YYYY-MM, kosong = ikut terus): diisi HR, tidak pernah ditebak dari tanggal masuk/keluar
BPJS_MONTHS = ("bpjs_start_period", "bpjs_end_period")
PTKP_OPTIONS = list(PTKP_BY_STATUS.keys())
LEGACY_EMPLOYEE_SALARY_FIELDS = ("basic_salary", "gross_salary", "salary")
PAYROLL_EMPLOYEE_STATUSES = ["active", "leave"]


def _ter_preview(fixed_pay_sen: int, bpjs: dict, ptkp_status: str) -> float:
    """Perkiraan PPh 21 bulan biasa (TER PP 58/2023) dari gaji tetap + premi BPJS pemberi kerja (L-03). Desember /
    bulan keluar dihitung ulang setahun di payroll — angka ini hanya pratinjau."""
    try:
        bruto = pph_engine.bruto_with_bpjs(from_cents(fixed_pay_sen), bpjs_detail(bpjs))
        return cents_to_float(legacy_to_cents(pph_engine.monthly_ter(bruto, ptkp_status)["pph21"]))
    except ValueError:
        return 0.0


def standard_components() -> list[dict]:
    return [dict(c) for c in STANDARD_COMPONENTS]


def _fixed_cents(sm: dict | None) -> tuple[int, int]:
    """(gaji pokok, Σ tunjangan) Salary Master dalam sen (P3/F5)."""
    sm = sm or {}
    return read_cents(sm, "basic_salary"), sum(read_cents(c, "amount") for c in sm.get("components", []))


def _summary(sm: dict | None) -> dict:
    basic, allowances_total = _fixed_cents(sm)
    return {
        "has_master": sm is not None, "basic_salary": cents_to_float(basic),
        "allowances_total": cents_to_float(allowances_total), "total_fixed_pay": cents_to_float(basic + allowances_total),
        "bpjs_enrolled": (sm or {}).get("bpjs_enrolled", True), "ptkp_status": (sm or {}).get("ptkp_status", "TK/0"),
        "updated_at": (sm or {}).get("updated_at"),
    }


async def salary_summary_map(employee_ids: list[str]) -> dict[str, dict]:
    """Read-only salary snapshot per employee (used by the employee master form)."""
    if not employee_ids:
        return {}
    db = get_db()
    sms = await db.salary_masters.find({"employee_id": {"$in": employee_ids}, "deleted_at": None}).to_list(None)
    by_emp = {s["employee_id"]: s for s in sms}
    return {eid: _summary(by_emp.get(eid)) for eid in employee_ids}


async def get_salary_master(employee_id: str) -> dict:
    db = get_db()
    emp = await db.employees.find_one({"id": employee_id, "deleted_at": None})
    if not emp:
        raise NotFoundError("Karyawan tidak ditemukan")
    sm = await db.salary_masters.find_one({"employee_id": employee_id, "deleted_at": None})
    base = {"employee_name": emp.get("full_name"), "outlet_id": emp.get("outlet_id"), "employee_status": emp.get("status"),
            "join_date": emp.get("join_date")}
    if not sm:
        return {"employee_id": employee_id, **base, "basic_salary": 0.0, "components": standard_components(),
                "bpjs_enrolled": True, "ptkp_status": "TK/0", "npwp": emp.get("npwp", ""), "notes": "",
                "is_default": True, "has_master": False}
    return serialize({**sm, **base, "is_default": False, "has_master": True})


def _prior_income(payload: dict, prev: dict, emp: dict) -> dict:
    """Penghasilan sebelum bekerja di sini pada tahun ia masuk (M-369), dari bukti potong tempat kerja lama."""
    raw = {k: payload.get(k, prev.get(k)) for k in ("prior_income", "prior_income_net", "prior_income_tax", "prior_income_slip_no")}
    choice = raw["prior_income"] or None
    if choice != "slip":
        return {"prior_income": choice, "prior_income_year": str(emp.get("join_date") or "")[:4] if choice else None,
                **dual("prior_income_net", 0), **dual("prior_income_tax", 0), "prior_income_slip_no": None}
    net, tax = (legacy_to_cents(raw[k]) or 0 for k in ("prior_income_net", "prior_income_tax"))
    slip = (raw["prior_income_slip_no"] or "").strip()
    if net <= 0 or not slip:
        raise ValidationError("Isi penghasilan neto dan nomor bukti potong dari tempat kerja lama. Bila bukti potongnya tidak "
                              "diserahkan, pilih itu.", field="prior_income_net" if net <= 0 else "prior_income_slip_no")
    if tax > net:
        raise ValidationError("PPh 21 dari tempat kerja lama tidak mungkin lebih besar daripada penghasilan netonya",
                              field="prior_income_tax")
    return {"prior_income": choice, "prior_income_year": str(emp.get("join_date") or "")[:4], **dual("prior_income_net", net),
            **dual("prior_income_tax", tax), "prior_income_slip_no": slip}


def _clean_payload(payload: dict, prev: dict) -> dict:
    """P3/F5 (ADR-0012): gaji pokok & tunjangan ditulis ganda sen + cermin rupiah (`dual`); nilai lama dibaca `_sen`."""
    try:
        basic = (legacy_to_cents(payload["basic_salary"]) or 0) if "basic_salary" in payload \
            else read_cents(prev, "basic_salary")
        comps = [{"code": (c.get("code") or "MISC").strip(), "name": c.get("name", ""),
                  **dual("amount", read_cents(c, "amount"))}
                 for c in payload.get("components", prev.get("components", []))]
    except (TypeError, ValueError, MoneyError):
        raise ValidationError("Nominal gaji/tunjangan harus berupa angka")
    if basic < 0 or any(c["amount_sen"] < 0 for c in comps):
        raise ValidationError("Gaji pokok dan tunjangan tidak boleh negatif")
    if len({c["code"] for c in comps}) != len(comps):
        raise ValidationError("Kode komponen tunjangan tidak boleh duplikat")
    ptkp = str(payload.get("ptkp_status", prev.get("ptkp_status", "TK/0")) or "TK/0").upper()
    if ptkp not in PTKP_BY_STATUS:
        raise ValidationError(f"Status PTKP tidak valid: {ptkp}", field="ptkp_status")
    months = {k: (payload[k] if k in payload else prev.get(k)) or None for k in BPJS_MONTHS}
    start, end = months["bpjs_start_period"], months["bpjs_end_period"]
    if start and end and start > end:
        raise ValidationError("Iuran BPJS terakhir harus sesudah atau sama dengan bulan mulainya", field="bpjs_end_period")
    return {**dual("basic_salary", basic), "components": comps, **months,
            "bpjs_enrolled": bool(payload.get("bpjs_enrolled", prev.get("bpjs_enrolled", True))),
            "ptkp_status": ptkp, "notes": payload.get("notes", prev.get("notes", "")) or ""}


async def _store(emp: dict, prev: dict, doc: dict, user: dict) -> dict:
    """Simpan gaji satu karyawan (layar & impor) beserta jejak auditnya: nilai lama, nilai baru, pengubah. `pay_changed_by`
    hanya berganti bila nominalnya berubah; itu yang disebut layar persetujuan payroll (`own_pay.pay_changes`)."""
    db = get_db()
    now = _now()
    doc = {**doc, "updated_at": now, "updated_by": user["id"], **money_mark("salary_masters")}
    if not prev or sum(_fixed_cents(prev)) != sum(_fixed_cents(doc)):
        doc.update(pay_changed_by=user["id"], pay_changed_at=now)
    await db.salary_masters.update_one(
        {"employee_id": emp["id"], "deleted_at": None},
        {"$set": doc, "$setOnInsert": {"id": str(uuid.uuid4()), "employee_id": emp["id"], "created_at": now,
                                       "created_by": user["id"]}},
        upsert=True)
    updated = await db.salary_masters.find_one({"employee_id": emp["id"], "deleted_at": None})
    seen = ("basic_salary", "components", "ptkp_status", "bpjs_enrolled", *BPJS_MONTHS, "prior_income", "prior_income_net",
            "prior_income_tax")
    await audit_log(user_id=user["id"], entity_type="salary_master", entity_id=updated["id"],
                    action="update" if prev else "create",
                    before=serialize({"employee_id": emp["id"], **{k: prev.get(k) for k in seen}}) if prev else None,
                    after=serialize({"employee_id": emp["id"], **{k: updated.get(k) for k in seen}}))
    return updated


async def set_salary_master(employee_id: str, payload: dict, *, user: dict) -> dict:
    db = get_db()
    emp = await db.employees.find_one({"id": employee_id, "deleted_at": None})
    if not emp:
        raise NotFoundError("Karyawan tidak ditemukan")
    await own_pay.assert_not_own(emp, user)
    prev = await db.salary_masters.find_one({"employee_id": employee_id, "deleted_at": None}) or {}
    doc = {**_clean_payload(payload, prev), **_prior_income(payload, prev, emp),
           "npwp": (payload.get("npwp") or prev.get("npwp") or emp.get("npwp") or "").strip()}
    return serialize(await _store(emp, prev, doc, user))


async def list_salary_masters(outlet_id: str | None = None, per_page: int = 100,
                              outlet_ids: list[str] | None = None, user: dict | None = None) -> list:
    db = get_db()
    # Yang sudah keluar tetap tampil selama payroll bulan keluarnya belum diposting: gajinya masih harus dibayar
    since = f"{shift_period(period_now(), -12)}-01"
    emp_filter: dict = and_outlet_scope({"deleted_at": None, "$or": [
        {"status": {"$in": PAYROLL_EMPLOYEE_STATUSES}},
        {"status": "terminated", "$or": [{k: {"$gte": since}} for k in ("end_date", "termination_date")]}]},
                                        outlet_ids)  # lingkup pembaca (S-09)
    if outlet_condition(outlet_id) is not None:  # konteks brand/toko (core/scope.py)
        emp_filter["outlet_id"] = outlet_condition(outlet_id)
    emps = await db.employees.find(emp_filter).sort("full_name", 1).to_list(per_page)
    gone = {e["id"]: str(last_day(e)) for e in emps if e.get("status") == "terminated" and last_day(e)}
    if gone:
        async for c in db.payroll_cycles.find({"deleted_at": None, "status": {"$in": ["posting", "posted", "paid"]},
                                               "period": {"$in": sorted({d[:7] for d in gone.values()})},
                                               "employees.employee_id": {"$in": list(gone)}},
                                              {"_id": 0, "period": 1, "employees.employee_id": 1}):
            for ln in c["employees"]:
                if gone.get(ln["employee_id"], "")[:7] == c["period"]:
                    del gone[ln["employee_id"]]
    emps = [e for e in emps if e.get("status") != "terminated" or e["id"] in gone]
    sms = await db.salary_masters.find({"employee_id": {"$in": [e["id"] for e in emps]}, "deleted_at": None}).to_list(None) if emps else []
    sm_map = {s["employee_id"]: s for s in sms}
    mine = await own_pay.own_employee_id(user) if user else None
    result = []
    for emp in emps:
        sm = sm_map.get(emp["id"])
        s = _summary(sm)
        fixed = sum(_fixed_cents(sm))
        bpjs = bpjs_cents(fixed, s["bpjs_enrolled"])
        pph21_monthly = _ter_preview(fixed, bpjs, s["ptkp_status"])
        result.append({
            "employee_id": emp["id"], "employee_name": emp.get("full_name"),
            "employee_code": emp.get("code"), "outlet_id": emp.get("outlet_id"),
            "position": emp.get("position"), "employee_status": emp.get("status"), "left_on": gone.get(emp["id"]),
            **s, "bpjs_employee": cents_to_float(bpjs["employee_sen"]), "bpjs_employer": cents_to_float(bpjs["employer_sen"]),
            "pph21_monthly": pph21_monthly,
            "npwp": (sm or {}).get("npwp") or emp.get("npwp", ""), "is_mine": emp["id"] == mine,
        })
    return result


async def import_salary_excel(file_bytes: bytes, *, user: dict) -> dict:
    """Import salary master from Excel (.xlsx) or CSV."""
    import io as _io
    import re as _re
    db = get_db()
    errors = []
    rows_in = []
    try:
        import openpyxl
        wb = openpyxl.load_workbook(_io.BytesIO(file_bytes))
        ws = wb.active
        headers = [str(cell.value or "").strip().lower().replace(" ", "_") for cell in next(ws.iter_rows(min_row=1, max_row=1))]
        for i, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            if all(v is None for v in row):
                continue
            rows_in.append({"_row": i, **dict(zip(headers, row))})
    except Exception:
        try:
            reader = csv.DictReader(_io.StringIO(file_bytes.decode("utf-8-sig")))
            for i, row in enumerate(reader, start=2):
                rows_in.append({"_row": i, **{k.strip().lower().replace(" ", "_"): v for k, v in row.items()}})
        except Exception as e:
            return {"imported": 0, "updated": 0, "errors": [f"Cannot parse file: {e}"], "preview": []}

    imported = updated = 0
    preview = []
    mine = await own_pay.own_employee_id(user)
    for row in rows_in:
        rn = row.get("_row", "?")
        emp = None
        # INV-02: match on the canonical employee `code` (or id/nik/npwp); name fallback must be EXACT and unique
        for key in ("employee_code", "employee_id", "kode_karyawan", "nik"):
            val = str(row.get(key) or "").strip()
            if val:
                emp = await db.employees.find_one({"$or": [{"code": val}, {"id": val}, {"nik": val}, {"npwp": val}], "deleted_at": None})
                if emp:
                    break
        if not emp:
            name_val = str(row.get("full_name") or row.get("nama") or "").strip()
            if name_val:
                matches = await db.employees.find(
                    {"full_name": {"$regex": f"^{_re.escape(name_val)}$", "$options": "i"}, "deleted_at": None}).to_list(2)
                if len(matches) > 1:
                    errors.append(f"Row {rn}: Nama '{name_val}' ambigu — gunakan kolom employee_code")
                    continue
                emp = matches[0] if matches else None
        if not emp:
            errors.append(f"Row {rn}: Employee not found")
            continue

        def _cents(key, default: int) -> int:
            """Sel nominal → sen (HALF_UP); kosong/tak terbaca → `default` (P3/F5)."""
            v = row.get(key)
            try:
                return legacy_to_cents(str(v).replace(",", "").strip()) if v not in (None, "") else default
            except Exception:
                return default
        # INV-02: an empty cell keeps the existing value instead of overwriting with 0
        prev = await db.salary_masters.find_one({"employee_id": emp["id"], "deleted_at": None}) or {}
        basic = _cents("basic_salary", _cents("gaji_pokok", read_cents(prev, "basic_salary")))
        prev_amt = {c.get("code"): read_cents(c, "amount") for c in prev.get("components", [])}
        components = [{"code": code, "name": name, **dual("amount", _cents(col, prev_amt.get(code, 0)))}
                      for code, name, col in [
            ("TUNJ_JABATAN", "Tunjangan Jabatan", "tunjangan_jabatan"),
            ("TUNJ_MAKAN", "Tunjangan Makan", "tunjangan_makan"),
            ("TUNJ_TRANSPORT", "Tunjangan Transport", "tunjangan_transport"),
            ("TUNJ_KESEHATAN", "Tunjangan Kesehatan", "tunjangan_kesehatan"),
        ]]
        if basic < 0 or any(c["amount_sen"] < 0 for c in components):
            errors.append(f"Row {rn}: nominal negatif tidak diizinkan")
            continue
        bpjs_val = str(row.get("bpjs_enrolled", "true") or "true").lower().strip()
        bpjs_enrolled = bpjs_val not in ("false", "0", "no", "tidak")
        ptkp_status = str(row.get("ptkp_status") or prev.get("ptkp_status") or "TK/0").strip().upper()
        if ptkp_status not in PTKP_BY_STATUS:
            errors.append(f"Row {rn}: PTKP '{ptkp_status}' tidak valid")
            continue
        npwp = str(row.get("npwp") or prev.get("npwp") or emp.get("npwp", "") or "").strip()
        doc = {**dual("basic_salary", basic), "components": components, "bpjs_enrolled": bpjs_enrolled,
               "ptkp_status": ptkp_status, "npwp": npwp, "notes": prev.get("notes") or ""}
        if emp["id"] == mine:       # baris sendiri yang tidak berubah dilewati, supaya berkas semua karyawan tetap bisa diimpor
            same = ("basic_salary_sen", "bpjs_enrolled", "ptkp_status", *(("npwp",) if row.get("npwp") else ()))
            if any(doc[k] != prev.get(k) for k in same) or any(c["amount_sen"] != prev_amt.get(c["code"], 0) for c in components):
                no = await own_pay.own_denied("Ini gaji Anda sendiri, jadi harus diubah orang lain.", emp, user)
                errors.append(f"Baris {rn}: {no}")
            continue
        await _store(emp, prev, doc, user)
        if prev:
            updated += 1
        else:
            imported += 1
        preview.append({"employee_name": emp.get("full_name"), "employee_id": emp["id"], "basic_salary": cents_to_float(basic),
                        "allowances_total": cents_to_float(sum(c["amount_sen"] for c in components)),
                        "ptkp_status": ptkp_status, "bpjs_enrolled": bpjs_enrolled})
    if imported or updated:
        await audit_log(user_id=user["id"], entity_type="salary_master", entity_id=None, action="import",
                        after={"imported": imported, "updated": updated, "errors": len(errors)})
    return {"imported": imported, "updated": updated, "errors": errors, "preview": preview}
