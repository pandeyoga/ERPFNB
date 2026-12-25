"""Gaji bersih (take home) tidak pernah minus (uji lapangan 2026-12-25, M-367): yang ditransfer ke karyawan = Utang Gaji.

- Cicilan kasbon dikecilkan sampai sebesar sisa gaji; sisanya tetap terutang (`cycle._settle_line` memindahkannya).
- BPJS/PPh 21 yang melebihi gajinya (mis. iuran sebulan lawan gaji sehari) tidak dikecilkan diam-diam: payroll-nya tidak bisa
  disetujui atau diposting sampai HR membetulkan sebabnya. Kalimatnya menyebut nama, angka, dan caranya.
"""
from __future__ import annotations

from core.clock import period_label, shift_period
from core.exceptions import ValidationError
from core.money import cents_to_float, dual, read_cents
from utils.rupiah import rp


def bpjs_note(sm: dict, period: str) -> str | None:
    """Mengapa karyawan terdaftar BPJS tidak dipotong iuran bulan ini menurut Salary Master (None = dipotong seperti biasa)."""
    if not sm.get("bpjs_enrolled", True):
        return None
    start, end = sm.get("bpjs_start_period"), sm.get("bpjs_end_period")
    if start and period < start:
        return f"iuran BPJS mulai {period_label(start)}, jadi bulan ini tidak dipotong dan tidak disetor"
    if end and period > end:
        return f"iuran BPJS terakhir {period_label(end)}, jadi bulan ini tidak dipotong dan tidak disetor"
    return None


def cut_advances(pending: list[dict], net_sen: int) -> tuple[list[dict], int, int]:
    """Cicilan jatuh tempo (tertua dulu) dipotong sampai sisa gaji habis → (baris potongan, dipotong, yang belum terpotong)."""
    lines, left = [], max(net_sen, 0)
    for x in pending:
        cut = min(x["amount_sen"], left)
        if cut or (not x["amount_sen"] and net_sen >= 0):
            lines.append({"advance_id": x["advance_id"], "doc_no": x["doc_no"], "period": x["period"], **dual("amount", cut)})
        left -= cut
    done = sum(ln["amount_sen"] for ln in lines)
    return lines, done, sum(x["amount_sen"] for x in pending) - done


COLLECT = ". Tagih langsung ke karyawan, lalu HR mencatat pelunasannya di SDM › Kasbon, bagian Jadwal Cicilan"


def advance_note(due: int, cut: int, *, leaving: bool) -> str:
    """Kalimat slip untuk cicilan yang tidak terpotong penuh, atau sisa kasbon yang dipotong di gaji terakhir (`leaving`)."""
    due_, cut_, rest = (rp(cents_to_float(c)) for c in (due, cut, due - cut))
    if leaving and cut == due:
        return f"Gaji terakhir, jadi seluruh sisa kasbon {due_} dipotong."
    if leaving:
        return (f"Gaji terakhir, sisa kasbon {due_} dipotong {cut_} karena gajinya tidak cukup. Sisanya {rest} perlu dilunasi "
                "langsung ke HR.")
    return (f"Cicilan kasbon jatuh tempo {due_}, dipotong {cut_} karena gajinya tidak cukup. Sisanya {rest} tetap terutang dan "
            "dipotong bulan berikutnya.")


def negative_pay(cycle: dict) -> list[dict]:
    """Karyawan yang gaji bersihnya minus di payroll ini → [{employee_id, name, message}]."""
    out = []
    for e in cycle.get("employees") or []:
        net = read_cents(e, "take_home")
        if net < 0:
            name = e.get("name") or e.get("code") or e["employee_id"]
            out.append({"employee_id": e["employee_id"], "name": name, "message": f"{name}: {_why(e, net, cycle['period'])}"})
    return out


def _why(e: dict, net: int, period: str) -> str:
    bpjs, tax, money = read_cents(e, "bpjs_employee"), read_cents(e, "pph21"), lambda sen: rp(cents_to_float(sen))
    cuts = " dan ".join(f"{label} {money(sen)}" for label, sen in (("BPJS", bpjs), ("PPh 21", tax)) if sen > 0)
    text = f"potongannya ({cuts}) lebih besar daripada gajinya {money(read_cents(e, 'gross'))}, jadi gaji bersihnya minus {money(-net)}. "
    if bpjs > 0 and net + bpjs >= 0:
        if str(e.get("active_note") or "").startswith("masuk"):
            fix = f"Bila iurannya belum mulai bulan ini, isi Iuran BPJS mulai dengan {period_label(shift_period(period, 1))} di Salary Master"
        else:
            fix = f"Bila bulan ini sudah tidak ada iuran, isi Iuran BPJS terakhir dengan {period_label(shift_period(period, -1))} di Salary Master"
    elif tax > 0 and e.get("tax_id_ok") is False:
        fix = "PPh 21-nya 20% lebih tinggi karena NIK/NPWP belum valid. Lengkapi NIK-nya di Master Karyawan"
    else:
        fix = "Periksa gaji dan status PTKP di Salary Master, serta Tanggal Masuk dan Tanggal Keluar di Master Karyawan"
    return f"{text}{fix}, lalu batalkan payroll ini dan buat ulang."


def assert_no_negative_pay(cycle: dict) -> None:
    rows = negative_pay(cycle)
    if rows:
        more = f" Dan {len(rows) - 5} karyawan lain." if len(rows) > 5 else ""
        raise ValidationError("Ada gaji bersih yang minus. " + " ".join(r["message"] for r in rows[:5]) + more,
                              code="PAYROLL_NEGATIVE_PAY")
