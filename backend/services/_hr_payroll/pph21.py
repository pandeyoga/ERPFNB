"""PPh 21 TER di payroll (P1-2; audit data 2026-12-12: L-03 / A3-02) — penghubung siklus payroll ↔ mesin murni
`services/_pph21/engine.py`.

- Masa Januari–November (selain bulan berhenti bekerja): TER bulanan × bruto sebulan.
- Masa pajak terakhir (Desember, bulan `end_date`/`termination_date` karyawan, atau daftar `final_period_employee_ids`
  saat generate): PPh setahun Pasal 17 dari akumulasi baris payroll tahun berjalan (siklus aktif lain) dikurangi PPh
  yang sudah dipotong. Siklus bulan sebelumnya wajib sudah diposting agar angka setahun final.
- Bruto = gaji + tunjangan + lembur + SC/insentif + premi JKK/JKM/BPJS Kesehatan pemberi kerja.
- Status PTKP & kategori TER = keadaan awal tahun (baris payroll pertama tahun itu; bila belum ada → Salary Master).
- Baris lama (sebelum TER) ikut dijumlahkan; bruto-nya direkonstruksi dari snapshot (`gross` + premi BPJS pemberi kerja).

PERLU VERIFIKASI KONSULTAN PAJAK.
"""
from __future__ import annotations

from typing import Optional

from core.exceptions import ValidationError
from services._pph21 import engine, rules

ACTIVE_CYCLE_STATUSES = ["draft", "approved", "posting", "posted"]


def line_components(line: dict) -> dict:
    """Komponen penghasilan satu baris slip (untuk BPA1 & akumulasi setahun) — baris TER atau baris lama."""
    comp = line.get("pph21_components")
    if comp:
        return comp
    d = line.get("bpjs_detail") or {}
    return {
        "gaji": float(line.get("basic", 0) or 0) + float(line.get("allowances_total", 0) or 0),
        "lembur": float(line.get("overtime_pay", 0) or 0),
        "service_charge": float(line.get("service_share", 0) or 0),
        "insentif": float(line.get("incentive_share", 0) or 0),
        "premi_bpjs_pemberi_kerja": float(engine.bruto_with_bpjs(0, d)),
        "iuran_pensiun_pegawai": float(engine.iuran_pensiun_pegawai(d)),
    }


def line_bruto(line: dict) -> float:
    if line.get("pph21_bruto") is not None:
        return float(line["pph21_bruto"])
    return float(engine.bruto_with_bpjs(line.get("gross", 0) or 0, line.get("bpjs_detail")))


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
            h["bruto"] += line_bruto(ln)
            h["pph21"] += float(ln.get("pph21", 0) or 0)
            h["iuran_pensiun"] += float(comp.get("iuran_pensiun_pegawai", 0) or 0)
            for k, v in comp.items():
                h["components"][k] = h["components"].get(k, 0.0) + float(v or 0)
            if h["status_awal"] is None and ln.get("ptkp_status"):
                h["status_awal"] = ln["ptkp_status"]
            if c.get("status") != "posted":
                h["unposted"].append(c.get("doc_no") or c["id"])
            if ln.get("is_final_period"):       # masa terakhir sebelumnya (keluar lalu masuk lagi) → mulai baru
                out[eid] = _empty()
    return out


def _empty() -> dict:
    return {"periods": [], "bruto": 0.0, "pph21": 0.0, "iuran_pensiun": 0.0, "components": {}, "status_awal": None,
            "unposted": []}


def is_final_period(period: str, emp: dict, forced: set) -> bool:
    if period.endswith("-12") or emp.get("id") in forced:
        return True
    for k in ("end_date", "termination_date"):
        v = str(emp.get(k) or "")
        if v[:7] == period:
            return True
    return False


def compute_line(*, period: str, emp: dict, sm: dict, cash: dict, bpjs: dict, history: Optional[dict],
                 final: bool, tax_id: bool) -> dict:
    """PPh 21 satu karyawan. `cash` = {gaji, lembur, service_charge, insentif} (rupiah). Return field baris slip."""
    d = bpjs.get("detail") or {}
    comp = {**{k: float(v) for k, v in cash.items()},
            "premi_bpjs_pemberi_kerja": float(engine.bruto_with_bpjs(0, d)),
            "iuran_pensiun_pegawai": float(engine.iuran_pensiun_pegawai(d))}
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
        if h["unposted"]:
            raise ValidationError(
                f"{emp.get('full_name')}: masa {period} adalah masa pajak terakhir (PPh 21 setahun) tetapi payroll "
                f"{', '.join(h['unposted'][:3])} tahun ini belum diposting — posting dulu agar angka setahun final")
        r = engine.final_period(
            bruto_setahun=engine.sum_dec([h["bruto"], bruto]), bulan_bekerja=len(set(h["periods"])) + 1,
            status=status, pph21_dipotong_sebelumnya=h["pph21"],
            iuran_pensiun=engine.sum_dec([h["iuran_pensiun"], comp["iuran_pensiun_pegawai"]]), tax_id=tax_id)
        pph = r["pph21_masa_terakhir"]
        r["komponen_setahun"] = {k: round(h["components"].get(k, 0.0) + comp.get(k, 0.0), 2) for k in comp}
        r["bulan"] = sorted(set(h["periods"]) | {period})
    r["catatan"] = notes + [n for n in r.get("catatan", []) if n not in notes]
    return {"pph21": float(pph), "pph21_bruto": float(bruto), "pph21_components": comp, "ptkp_status": status,
            "is_final_period": final, "tax_id_ok": tax_id,
            "pph21_detail": engine.to_jsonable({**r, "engine_version": rules.ENGINE_VERSION})}
