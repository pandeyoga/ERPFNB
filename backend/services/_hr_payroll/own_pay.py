"""Gaji milik sendiri (uji lapangan paket P, 2026-12-25): orang HR tidak mengubah gajinya sendiri, dan penyetuju payroll
melihat gaji siapa yang berubah.

Dulu manajer HR bisa menaikkan gajinya di Salary Master lalu menyetujui payroll yang memuatnya; layar persetujuan tidak
menyebutkannya. Pola "milik sendiri" sama dengan kasbon (`_approval/authority._own_advance`): berlaku untuk semua peran.
"""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from core.exceptions import ForbiddenError
from core.money import cents_to_float, from_cents, read_cents
from utils.rupiah import rp

# Isian data karyawan yang menentukan besar gaji, pajak, iuran, atau ke mana gajinya ditransfer. Tanggal masuk/keluar dan
# status ikut karena gaji tengah bulan dihitung dari situ (M-367).
_EMPLOYEE_FIELDS = ("bank_account", "bank_name", "bank_account_no", "bank_account_name", "npwp", "nik", "ptkp_status",
                    "bpjs_enrolled", "bpjs_number", "allowances", "join_date", "end_date", "termination_date", "status")
_PAID = ("approved", "posting", "posted", "paid")
# Izin route yang mengubahnya (routers/hr.py, routers/master.py): pesan penolakan menyebut pemegangnya
SALARY_PERMS = ("hr.payroll.manage", "hr.advance.approve")
_EMPLOYEE_PERMS = ("hr.write", "admin.master_data.manage")


async def own_employee_id(user: dict) -> Optional[str]:
    """Data karyawan milik pengguna ini (aturan tautan `self_service.employee_of`: akun, atau email bila belum tertaut)."""
    from services.self_service import employee_of
    return (await employee_of(user) or {}).get("id")


async def _is_own(emp: dict, user: dict) -> bool:
    return emp.get("user_id") == user["id"] or emp.get("id") == await own_employee_id(user)


async def own_denied(what: str, emp: dict, user: dict, perms: tuple = SALARY_PERMS) -> ForbiddenError:
    """Penolakan beserta orang yang bisa diminta: yang berizin `perms` dan tokonya mencakup karyawan ini."""
    from services._hr.staff_pay_notices import ask_holders     # impor lokal: hindari siklus
    return ForbiddenError(f"{what} {await ask_holders(perms, outlet_id=emp.get('outlet_id'), skip=user['id'])}",
                          code="OWN_PAY_CHANGE")


async def assert_not_own(emp: dict, user: dict, what: str = "Ini gaji Anda sendiri, jadi harus diubah orang lain.",
                         perms: tuple = SALARY_PERMS) -> None:
    if await _is_own(emp, user):
        raise await own_denied(what, emp, user, perms)


def _value(field: str, v):
    return (str(v)[:10] if field.endswith("_date") and v else v) or None


async def guard_employee(before: Optional[dict], patch: dict, user: dict) -> None:
    """Data Master Karyawan (layar, API, impor, agen AI): isian gaji/pajak/rekening milik sendiri diubah orang lain. Tautan
    akunnya juga, supaya penjagaan ini tidak dilepas dengan memindahkan akun ke karyawan lain."""
    before = before or {}
    changed = {k for k, v in patch.items() if _value(k, v) != _value(k, before.get(k))}
    if before and changed & {*_EMPLOYEE_FIELDS, "user_id", "email"} and await _is_own(before, user):
        if changed & set(_EMPLOYEE_FIELDS):
            raise await own_denied("Ini data gaji, pajak, atau rekening Anda sendiri, jadi harus diubah orang lain.", before,
                                   user, _EMPLOYEE_PERMS)
        relink = "user_id" in changed and patch["user_id"] != user["id"]
        if relink or ("email" in changed and not before.get("user_id")):
            raise await own_denied("Ini tautan akun Anda sendiri, jadi harus diubah orang lain.", before, user, _EMPLOYEE_PERMS)
    if "user_id" in changed and patch["user_id"] == user["id"]:
        mine = await own_employee_id(user)
        if mine and mine != before.get("id"):
            raise await own_denied("Akun Anda sudah tertaut ke data karyawan lain, jadi harus dipindahkan orang lain.",
                                   {**patch, **before}, user, _EMPLOYEE_PERMS)


def monthly_sen(line: dict) -> int:
    """Upah sebulan penuh (gaji pokok + tunjangan tetap) di baris payroll; payroll lama belum menyimpannya."""
    if line.get("monthly_pay_sen") is not None:
        return read_cents(line, "monthly_pay")
    return read_cents(line, "basic") + read_cents(line, "allowances_total")


async def _previous_lines(cycle: dict) -> dict[str, tuple[str, dict]]:
    """{employee_id: (period, baris)} dari payroll terakhir tiap karyawan sebelum periode siklus ini."""
    ids = [e["employee_id"] for e in cycle.get("employees") or []]
    out: dict[str, tuple[str, dict]] = {}
    q = {"deleted_at": None, "status": {"$in": list(_PAID)}, "period": {"$lt": cycle.get("period") or ""},
         "employees.employee_id": {"$in": ids}}
    async for c in get_db().payroll_cycles.find(q, {"_id": 0, "period": 1, "employees": 1}).sort("period", -1).limit(60):
        for e in c.get("employees") or []:
            if e["employee_id"] in ids:
                out.setdefault(e["employee_id"], (c["period"], e))
        if len(out) == len(ids):
            break
    return out


async def pay_changes(cycle: dict) -> list[dict]:
    """Karyawan yang upah sebulannya berbeda dari payroll terakhirnya: dari, ke, siapa & kapan mengubahnya."""
    before = await _previous_lines(cycle)
    rows = [(e, *before[e["employee_id"]]) for e in cycle.get("employees") or [] if e["employee_id"] in before]
    rows = [(e, period, old) for e, period, old in rows if monthly_sen(e) != monthly_sen(old)]
    if not rows:
        return []
    names = {u["id"]: u.get("full_name") async for u in get_db().users.find(
        {"id": {"$in": [e.get("pay_changed_by") for e, _, _ in rows]}}, {"_id": 0, "id": 1, "full_name": 1})}
    return [{"employee_id": e["employee_id"], "name": e.get("name"), "since_period": period,
             "from": cents_to_float(monthly_sen(old)), "to": cents_to_float(monthly_sen(e)),
             "changed_by": e.get("pay_changed_by"), "changed_by_name": names.get(e.get("pay_changed_by")),
             "changed_at": e.get("pay_changed_at")} for e, period, old in rows]


async def approve_blocked(cycle: dict, user: dict, changes: list[dict]) -> Optional[str]:
    """Mengapa pengguna ini tidak boleh menyetujui payroll ini (None = boleh). Payroll yang memuat gaji penyetujunya
    sendiri tetap boleh selama gajinya tidak berubah, supaya payroll tidak macet di usaha dengan satu manajer HR."""
    if cycle.get("created_by") == user["id"]:
        return "Anda yang membuat payroll ini, jadi harus disetujui orang lain."
    mine = await own_employee_id(user)
    line = next((e for e in cycle.get("employees") or [] if e["employee_id"] == mine), None) if mine else None
    if not line:
        return None
    change = next((c for c in changes if c["employee_id"] == mine), None)
    if change:
        return (f"Gaji Anda sendiri berubah di payroll ini, dari {rp(change['from'])} menjadi {rp(change['to'])}, jadi "
                "harus disetujui orang lain.")
    # Payroll pertamanya: tidak ada pembanding, jadi yang dilihat siapa yang mengisi gajinya (mis. sebelum akunnya ditautkan)
    if line.get("pay_changed_by") == user["id"] and mine not in await _previous_lines({**cycle, "employees": [line]}):
        return f"Gaji Anda sendiri di payroll ini ({rp(from_cents(monthly_sen(line)))}) Anda isi sendiri, jadi harus disetujui orang lain."
    return None


async def assert_can_approve(cycle: dict, user: dict) -> None:
    reason = await approve_blocked(cycle, user, await pay_changes(cycle))
    if reason:
        raise ForbiddenError(reason, code="SELF_APPROVAL")
