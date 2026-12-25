"""PPh 21 TER di payroll (P1-2; audit data 2026-12-12: L-03 / A3-02) — penghubung siklus payroll ↔ mesin murni
`services/_pph21/engine.py`.

- Masa Januari–November (selain bulan berhenti bekerja): TER bulanan × bruto sebulan.
- Masa pajak terakhir (Desember, bulan `end_date`/`termination_date` karyawan, atau daftar `final_period_employee_ids`
  saat generate): PPh setahun Pasal 17 dari akumulasi baris payroll tahun berjalan (siklus aktif lain) dikurangi PPh
  yang sudah dipotong. Semua bulan sebelumnya di tahun itu (sejak Januari atau bulan masuk) wajib ada payroll-nya dan
  sudah diposting; bila tidak, payroll-nya ditolak (`assert_year_complete`, M-369). Yang masuk di tengah tahun: penghasilan
  dari tempat kerja lama harus sudah dijawab HR (`assert_prior_income_known`).
- Bruto = gaji + tunjangan + lembur + SC/insentif + premi JKK/JKM/BPJS Kesehatan pemberi kerja.
- Status PTKP & kategori TER = keadaan awal tahun (baris payroll pertama tahun itu; bila belum ada → Salary Master).
- Baris lama (sebelum TER) ikut dijumlahkan; bruto-nya direkonstruksi dari snapshot (`gross` + premi BPJS pemberi kerja).

PERLU VERIFIKASI KONSULTAN PAJAK.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from core.clock import date_label, period_label, shift_period
from core.exceptions import ValidationError
from core.money import HALF_UP, cents_to_float, from_cents, legacy_to_cents, read_cents, to_cents
from services._pph21 import engine, rules
from utils.rupiah import rp


def _rp(d) -> float:
    """Nominal Decimal dari mesin PPh 21 (sen/rupiah penuh) → rupiah lewat integer sen (ADR-0012)."""
    return cents_to_float(to_cents(d, rounding=HALF_UP))

ACTIVE_CYCLE_STATUSES = ["draft", "approved", "posting", "posted"]


def line_components(line: dict) -> dict:
    """Komponen penghasilan satu baris slip (untuk BPA1 & akumulasi setahun) — baris TER (snapshot rupiah
    `pph21_components`) atau baris lama (dari nominal sen baris, P3/F5)."""
    comp = line.get("pph21_components")
    if comp:
        return comp
    d = line.get("bpjs_detail") or {}
    return {
        "gaji": cents_to_float(read_cents(line, "basic") + read_cents(line, "allowances_total")),
        "lembur": cents_to_float(read_cents(line, "overtime_pay")),
        "service_charge": cents_to_float(read_cents(line, "service_share")),
        "insentif": cents_to_float(read_cents(line, "incentive_share")),
        "premi_bpjs_pemberi_kerja": _rp(engine.bruto_with_bpjs(0, d)),
        "iuran_pensiun_pegawai": _rp(engine.iuran_pensiun_pegawai(d)),
    }


def line_bruto_cents(line: dict) -> int:
    """Bruto PPh 21 satu baris slip dalam sen: `pph21_bruto` (baris TER) atau gross + premi BPJS pemberi kerja."""
    b = read_cents(line, "pph21_bruto", default=None)
    if b is not None:
        return b
    return legacy_to_cents(engine.bruto_with_bpjs(from_cents(read_cents(line, "gross")), line.get("bpjs_detail"))) or 0


def line_bruto(line: dict) -> float:
    return cents_to_float(line_bruto_cents(line))


async def year_history(db, employee_ids: list[str], period: str, *, exclude_cycle: Optional[str] = None) -> dict:
    """Akumulasi baris payroll karyawan pada tahun `period` SEBELUM `period` (siklus aktif). Masa terakhir yang lebih
    awal (karyawan keluar lalu masuk lagi) mereset akumulasi. Return {employee_id: {...}}."""
    year = period[:4]
    out: dict = {}
    if not employee_ids:
        return out
    wanted = set(employee_ids)
    q = {"deleted_at": None, "status": {"$in": ACTIVE_CYCLE_STATUSES}, "period": {"$gte": f"{year}-01", "$lt": period},
         "employees.employee_id": {"$in": list(wanted)}}
    if exclude_cycle:
        q["id"] = {"$ne": exclude_cycle}
    cycles = await db.payroll_cycles.find(q, {"_id": 0}).sort("period", 1).to_list(None)
    for c in cycles:
        for ln in c.get("employees", []):
            eid = ln.get("employee_id")
            if eid not in wanted:
                continue
            h = out.setdefault(eid, _empty())
            comp = line_components(ln)
            h["periods"].append(c["period"])
            h["bruto"] += from_cents(line_bruto_cents(ln))       # Decimal rupiah tepat dari sen (P3/F5)
            h["pph21"] += from_cents(read_cents(ln, "pph21"))
            h["iuran_pensiun"] += from_cents(legacy_to_cents(comp.get("iuran_pensiun_pegawai")) or 0)
            for k, v in comp.items():
                h["components"][k] = h["components"].get(k, Decimal(0)) + from_cents(legacy_to_cents(v) or 0)
            if h["status_awal"] is None and ln.get("ptkp_status"):
                h["status_awal"] = ln["ptkp_status"]
            if c.get("status") != "posted":
                h["unposted"].append(c.get("doc_no") or c["id"])
            if ln.get("is_final_period"):       # masa terakhir sebelumnya (keluar lalu masuk lagi) → mulai baru
                out[eid] = {**_empty(), "closed": c["period"]}
    return out


def _empty() -> dict:
    return {"periods": [], "bruto": Decimal(0), "pph21": Decimal(0), "iuran_pensiun": Decimal(0), "components": {},
            "status_awal": None, "unposted": [], "closed": None}


def is_final_period(period: str, emp: dict, forced: set) -> bool:
    if period.endswith("-12") or emp.get("id") in forced:
        return True
    for k in ("end_date", "termination_date"):
        v = str(emp.get(k) or "")
        if v[:7] == period:
            return True
    return False


def missing_months(period: str, emp: dict, h: dict) -> list[str]:
    """Bulan di tahun `period` yang seharusnya digaji (sejak Januari, bulan masuk, atau sesudah masa terakhir sebelumnya)
    tetapi tidak ada payroll-nya di aplikasi."""
    first = max(f"{period[:4]}-01", str(emp.get("join_date") or "")[:7], shift_period(h["closed"], 1) if h["closed"] else "")
    out = []
    while first < period:
        if first not in h["periods"]:
            out.append(first)
        first = shift_period(first, 1)
    return out


def _span(months: list[str]) -> str:
    """Bulan berurutan ditulis "Jan 2026 s.d. Nov 2026", selain itu satu per satu."""
    if len(months) > 2 and shift_period(months[0], len(months) - 1) == months[-1]:
        return f"{period_label(months[0])} s.d. {period_label(months[-1])}"
    return ", ".join(period_label(m) for m in months)


def assert_year_complete(period: str, emps: list[dict], history: dict, forced: set) -> None:
    """M-369: PPh 21 masa pajak terakhir dihitung dari setahun penuh. Ada bulan yang tidak ada atau belum diposting →
    ditolak dengan nama & bulannya (dulu dianggap tidak berpenghasilan, sehingga pajaknya bisa Rp 0)."""
    gaps: dict[str, list[str]] = {}        # sebab → nama; Desember biasanya satu sebab untuk semua orang
    for e in emps:
        if not is_final_period(period, e, forced):
            continue
        h = history.get(e["id"]) or _empty()
        months = missing_months(period, e, h)
        why = [f"belum ada payroll {_span(months)}"] if months else []
        if h["unposted"]:
            why.append(f"payroll {', '.join(sorted(set(h['unposted'])))} belum diposting")
        if why:
            gaps.setdefault(" dan ".join(why), []).append(e.get("full_name") or e.get("code") or e["id"])
    if gaps:
        who = [f"{', '.join(n[:3])}{f', dan {len(n) - 3} lainnya' if len(n) > 3 else ''} ({why})" for why, n in gaps.items()]
        more = "; dan karyawan lain" if len(who) > 3 else ""
        raise ValidationError(
            f"Payroll {period_label(period)} belum bisa dibuat: PPh 21 dihitung dari gaji setahun, sedangkan datanya belum lengkap "
            f"untuk {'; '.join(who[:3])}{more}. Buat dan posting payroll bulan itu dulu. Bila digaji di luar aplikasi, hitung gaji "
            "dan pajak bulan ini dengan cara lama juga.",
            code="PPH21_YEAR_INCOMPLETE", field="period")


PRIOR_INCOME = ("none", "slip", "no_slip")     # tidak ada | ada + bukti potong | ada, bukti potong tidak diserahkan


def prior_income(period: str, emp: dict, sm: dict) -> Optional[str]:
    """Pilihan HR di Salary Master tentang penghasilan sebelum bekerja di sini pada tahun `period`; "" = belum diketahui,
    None = tidak perlu ditanyakan (sudah bekerja di sini sejak Januari)."""
    if not f"{period[:4]}-01" < str(emp.get("join_date") or "")[:7] <= period:
        return None
    return (sm.get("prior_income") or "") if sm.get("prior_income_year") == period[:4] else ""


def assert_prior_income_known(period: str, emps: list[dict], sms: dict, forced: set) -> None:
    """M-369: yang masuk di tengah tahun mungkin sudah berpenghasilan di tempat lain, dan itu mengubah PPh 21 masa pajak
    terakhir. HR menjawabnya sekali di Salary Master; payroll tidak menebak."""
    ask = [f"{e.get('full_name') or e.get('code') or e['id']} (masuk {date_label(str(e['join_date'])[:10])})" for e in emps
           if is_final_period(period, e, forced) and prior_income(period, e, sms.get(e["id"]) or {}) == ""]
    if ask:
        more = f", dan {len(ask) - 5} karyawan lain" if len(ask) > 5 else ""
        raise ValidationError(
            f"Payroll {period_label(period)} belum bisa dibuat: PPh 21 setahun dihitung bulan ini, sedangkan penghasilan sebelum "
            f"bekerja di sini belum diketahui untuk {'; '.join(ask[:5])}{more}. Buka Salary Master-nya, lalu isi Penghasilan "
            f"sebelumnya di {period[:4]}: tidak ada, atau angka dari bukti potong tempat kerja lama.",
            code="PRIOR_INCOME_UNKNOWN", field="period")


def compute_line(*, period: str, emp: dict, sm: dict, cash: dict, bpjs: dict, history: Optional[dict],
                 final: bool, tax_id: bool) -> dict:
    """PPh 21 satu karyawan. `cash` = {gaji, lembur, service_charge, insentif} (rupiah). Return field baris slip."""
    d = bpjs.get("detail") or {}
    comp = {**{k: _rp(v) for k, v in cash.items()},
            "premi_bpjs_pemberi_kerja": _rp(engine.bruto_with_bpjs(0, d)),
            "iuran_pensiun_pegawai": _rp(engine.iuran_pensiun_pegawai(d))}
    bruto = engine.bruto_with_bpjs(sum(cash.values()), d)
    h = history or _empty()
    status_src = h["status_awal"] or sm.get("ptkp_status") or "TK/0"
    try:
        status, notes = engine.withholding_status(status_src)
    except ValueError:
        raise ValidationError(f"{emp.get('full_name')}: status PTKP tidak dikenal ({status_src})", field="ptkp_status")
    if h["status_awal"] and sm.get("ptkp_status") and str(sm["ptkp_status"]).upper() != str(h["status_awal"]).upper():
        notes.append(f"Status PTKP Salary Master {sm['ptkp_status']} berbeda dari awal tahun {h['status_awal']} — "
                     "dipakai status awal tahun (PMK 168/2023 Pasal 9 ayat (4))")
    if not final:
        r = engine.monthly_ter(bruto, status, tax_id=tax_id)
        pph = r["pph21"]
    else:
        prior = prior_income(period, emp, sm)
        r = engine.final_period(
            **({"neto_tempat_lama": from_cents(read_cents(sm, "prior_income_net")),
                "pph21_tempat_lama": from_cents(read_cents(sm, "prior_income_tax"))} if prior == "slip" else {}),
            bruto_setahun=engine.sum_dec([h["bruto"], bruto]), bulan_bekerja=len(set(h["periods"])) + 1,
            status=status, pph21_dipotong_sebelumnya=h["pph21"],
            iuran_pensiun=engine.sum_dec([h["iuran_pensiun"], comp["iuran_pensiun_pegawai"]]), tax_id=tax_id)
        pph = r["pph21_masa_terakhir"]
        r["komponen_setahun"] = {k: float(h["components"].get(k, Decimal(0)) + from_cents(legacy_to_cents(comp[k]) or 0))
                                 for k in comp}
        r["bulan"] = sorted(set(h["periods"]) | {period})
        if prior == "slip":
            r["bukti_potong_lama"] = sm.get("prior_income_slip_no")
            notes.append(f"Penghasilan neto {rp(r['neto_tempat_lama'])} dan PPh 21 {rp(r['pph21_tempat_lama'])} dari tempat "
                         "kerja lama ikut dihitung")
        elif prior == "no_slip":
            notes.append("Bukti potong tempat kerja lama tidak diserahkan, jadi PPh 21 hanya dari penghasilan di sini. "
                         "Karyawan menghitung keduanya di SPT Tahunan")
    r["catatan"] = notes + [n for n in r.get("catatan", []) if n not in notes]
    return {"pph21": _rp(pph), "pph21_bruto": _rp(bruto), "pph21_components": comp, "ptkp_status": status,
            "is_final_period": final, "tax_id_ok": tax_id,
            "pph21_detail": engine.to_jsonable({**r, "engine_version": rules.ENGINE_VERSION})}
