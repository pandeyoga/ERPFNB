"""Gaji karyawan yang masuk atau keluar di tengah bulan (M-367, keputusan pemilik 2026-12-25): per hari kalender.

Gaji pokok & tunjangan tetap × hari aktif / jumlah hari bulan itu; tanggal masuk dan hari terakhir ikut dihitung.
Yang TIDAK diprorata: upah lembur per jam (dari gaji sebulan penuh), service charge/insentif, dan potongan kasbon.
Iuran BPJS tetap dari upah sebulan (gaji pokok + tunjangan tetap, seperti bulan biasa: iurannya bulanan, bukan harian);
PPh 21 dari penghasilan yang sungguh dibayar.
"""
from __future__ import annotations

import calendar
from datetime import date
from fractions import Fraction
from typing import NamedTuple, Optional

from core.clock import date_label
from core.money import SEN_PER_RUPIAH, round_sen


class ActiveDays(NamedTuple):
    active: int
    total: int
    joined: Optional[str]     # tanggal masuk bila jatuh di bulan ini (bukan tanggal 1)
    left: Optional[str]       # hari terakhir bila jatuh di bulan ini (bukan akhir bulan) atau sebelumnya

    @property
    def partial(self) -> bool:
        return self.active < self.total

    def text(self) -> str:
        """"22 dari 31 hari"."""
        return f"{self.active} dari {self.total} hari"

    def why(self) -> str:
        parts = [f"masuk {date_label(self.joined)}"] if self.joined else []
        return " dan ".join(parts + ([f"keluar {date_label(self.left)}"] if self.left else []))


def _day(value) -> Optional[date]:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def last_day(emp: dict) -> Optional[date]:
    """Hari terakhir bekerja di Master Karyawan (`end_date`, data lama `termination_date`)."""
    return _day(emp.get("end_date")) or _day(emp.get("termination_date"))


def employed_in(period: str) -> dict:
    """Filter karyawan yang (menurut statusnya) bekerja di `period`: aktif atau cuti (CTL-10: cuti tetap digaji), dan yang
    keluar pada/sesudah bulan itu; yang baru masuk sesudahnya tidak ikut. Harinya dihitung `active_days`."""
    y, m = int(period[:4]), int(period[5:7])
    end = f"{period}-{calendar.monthrange(y, m)[1]:02d}"
    return {"$and": [
        {"$or": [{"join_date": {"$in": [None, ""]}}, {"join_date": {"$exists": False}}, {"join_date": {"$lte": end}}]},
        {"$or": [{"status": {"$in": ["active", "leave"]}},
                 {"status": "terminated", "$or": [{k: {"$gte": f"{period}-01"}} for k in ("end_date", "termination_date")]}]}]}


def active_days(emp: dict, period: str) -> ActiveDays:
    """Hari karyawan ini bekerja di `period` (YYYY-MM) menurut tanggal masuk & keluarnya."""
    y, m = int(period[:4]), int(period[5:7])
    total = calendar.monthrange(y, m)[1]
    first, end = date(y, m, 1), date(y, m, total)
    joined, left = _day(emp.get("join_date")), last_day(emp)
    start, stop = max(joined or first, first), min(left or end, end)
    return ActiveDays(max((stop - start).days + 1, 0), total,
                      joined.isoformat() if joined and joined > first else None,
                      left.isoformat() if left and left < end else None)


def prorate_salary(amount_sen: int, days: ActiveDays) -> int:
    """Nominal tetap sebulan → bagian untuk hari aktifnya, dibulatkan ke rupiah penuh (sebulan penuh tidak diubah)."""
    if not days.partial:
        return amount_sen
    return round_sen(Fraction(amount_sen * days.active, days.total * SEN_PER_RUPIAH)) * SEN_PER_RUPIAH
