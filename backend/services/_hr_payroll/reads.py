"""Bacaan siklus payroll (`payroll_cycles`) untuk modul lain — tutup buku, biaya tenaga kerja, slip gaji, laporan,
pengingat, kasbon. "Satu angka, satu fungsi" (audit skema AK1–AK3; `tests/collection_access_baseline.json`); penulis
tetap `services/_hr_payroll/cycle.py`. Nominal dibaca dari sen (ADR-0012; `core/money_guard` menghidrasi cermin)."""
from __future__ import annotations

from typing import Any, Optional

from core.db import get_db
from utils.query_parts import put, put_not

# Status yang dianggap payroll sudah dibukukan (accrual gaji tidak diusulkan lagi).
POSTED_STATUSES = ("posted", "paid", "closed")


def _q(*, period: Any = None, status: Any = None, status_not: Any = None, employee: Optional[str] = None,
       advance_installment: Optional[tuple[str, str]] = None) -> dict:
    """`employee` = karyawan ada di siklus; `advance_installment` = (advance_id, period) cicilan kasbon dijadwalkan."""
    q: dict = {"deleted_at": None}
    put(q, "period", period)
    put(q, "status", status)
    put_not(q, "status", status_not)
    put(q, "employees.employee_id", employee)
    if advance_installment:
        adv_id, per = advance_installment
        q["employees.advance_lines"] = {"$elemMatch": {"advance_id": adv_id, "period": per}}
    return q


async def find_cycles(*, projection: Optional[dict] = None, sort: Optional[list] = None, limit: int = 0,
                      **crit) -> list[dict]:
    cur = get_db().payroll_cycles.find(_q(**crit), projection)
    if sort:
        cur = cur.sort(sort)
    if limit:
        cur = cur.limit(limit)
    return await cur.to_list(limit or None)


async def get_cycle(*, projection: Optional[dict] = None, **crit) -> Optional[dict]:
    return await get_db().payroll_cycles.find_one(_q(**crit), projection)


async def count_cycles(**crit) -> int:
    return await get_db().payroll_cycles.count_documents(_q(**crit))
