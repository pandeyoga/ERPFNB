"""Payslip data generation."""
from __future__ import annotations

from core.db import get_db, serialize
from core.exceptions import NotFoundError
from core.money import cents_to_float, read_cents


def _lines(rows: list[tuple[str, int]], total: int) -> list[dict]:
    """Baris slip (label, sen) tanpa yang nol. Selisih ke `total` (siklus lama yang rinciannya tidak dicatat) tampil
    sebagai baris sendiri, supaya jumlahnya selalu cocok dengan yang dibayar."""
    rows = [*rows, ("Komponen lain", total - sum(sen for _, sen in rows))]
    return [{"label": label, "amount": cents_to_float(sen)} for label, sen in rows if sen]


def slip_lines(emp: dict) -> dict:
    """M-368: baris Pendapatan & Potongan satu karyawan — hanya penyajian, angkanya dari siklus payroll (tidak dihitung
    ulang). Satu sumber untuk slip PDF dan rincian di layar."""
    gross, tax = read_cents(emp, "gross"), read_cents(emp, "pph21")
    cut = read_cents(emp, "deductions") + read_cents(emp, "advance_repayment")
    allowances = emp.get("allowances") if isinstance(emp.get("allowances"), list) else []
    hours = f"{float(emp.get('overtime_hours') or 0):g}".replace(".", ",")
    bpjs = emp.get("bpjs_detail") or {}
    partial = emp.get("active_note")          # M-367: masuk/keluar di tengah bulan
    days = f"{emp.get('active_days')} dari {emp.get('month_days')} hari"
    return {
        "earnings": _lines([
            (f"Gaji Pokok ({days})" if partial else "Gaji Pokok", read_cents(emp, "basic")),
            *((a.get("name") or "Tunjangan", read_cents(a, "amount")) for a in allowances),
            (f"Lembur {hours} jam", read_cents(emp, "overtime_pay")),
            ("Service Charge", read_cents(emp, "service_share")), ("Insentif", read_cents(emp, "incentive_share")),
        ], gross),
        "deductions": _lines([
            ("BPJS Ketenagakerjaan (JHT+JP)", read_cents(bpjs, "jht_employee") + read_cents(bpjs, "jp_employee")),
            ("BPJS Kesehatan", read_cents(bpjs, "jkes_employee")),
            ("Pengembalian PPh 21" if tax < 0 else "PPh 21", tax),
            ("Cicilan Kasbon", read_cents(emp, "advance_repayment")),
        ], cut),
        "total_earnings": cents_to_float(gross), "total_deductions": cents_to_float(cut),
        "note": " ".join(n for n in (
            f"{partial[0].upper()}{partial[1:]}: gaji pokok dan tunjangan dihitung {days}." if partial else None,
            emp.get("advance_note")) if n) or None,
    }


async def _npwp(employee_id: str) -> str:
    """NPWP dari Salary Master, lalu data karyawan (baris siklus payroll tidak menyimpannya)."""
    db = get_db()
    for coll, key in ((db.salary_masters, "employee_id"), (db.employees, "id")):
        d = await coll.find_one({key: employee_id, "deleted_at": None}, {"_id": 0, "npwp": 1})
        if (d or {}).get("npwp"):
            return d["npwp"]
    return ""


async def get_payroll_payslip_data(cycle_id: str, employee_id: str) -> dict:
    """Return payslip data for one employee in a payroll cycle."""
    db = get_db()
    cycle = await db.payroll_cycles.find_one({"id": cycle_id, "deleted_at": None})
    if not cycle:
        raise NotFoundError("Payroll cycle tidak ditemukan")
    emp_data = next((e for e in cycle.get("employees", []) if e.get("employee_id") == employee_id), None)
    if not emp_data:
        raise NotFoundError("Karyawan tidak ada dalam payroll cycle ini")
    from services.system_settings_service import get_value as _get_val
    company_name = await _get_val("COMPANY_PKP_NAME") or "PT. FnB Group"
    company_npwp = await _get_val("COMPANY_NPWP") or ""
    return {
        "cycle_id": cycle_id, "doc_no": cycle.get("doc_no"), "period": cycle.get("period"),
        "payroll_date": cycle.get("payroll_date"), "company_name": company_name,
        "company_npwp": company_npwp,
        # P3/F5: tanpa `*_sen` (API tetap rupiah); pembanding gaji (`own_pay`) hanya untuk layar persetujuan
        "employee": {k: v for k, v in serialize(emp_data).items() if k not in ("monthly_pay", "pay_changed_by", "pay_changed_at")},
        "pph21_enabled": cycle.get("pph21_enabled", False),
        "pph21_method": cycle.get("pph21_method"),   # "ter" (PP 58/2023) | "none" | None = siklus lama
        "slip": {**slip_lines(emp_data), "npwp": await _npwp(employee_id), "status": cycle.get("status")},
    }
