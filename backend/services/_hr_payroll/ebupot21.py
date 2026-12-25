"""Ekspor PPh 21 pegawai tetap dari payroll → e-Bupot 21 Coretax (P1-2; audit data 2026-12-12: L-03 / E-03 / A3-02).

Ekspor hanya dibuka untuk siklus yang DIHITUNG mesin TER (`pph21_method == "ter"`, `services/_pph21/`) dan sudah
**posted**. Siklus lama (metode disetahunkan, sebelum P1-2) atau dengan PPh 21 dimatikan tetap diblokir 409
`SPT_PPH21_FROZEN` dengan pesan yang sama seperti P0-9. Format (template + converter resmi DJP, `rules.SOURCES`):

- `bpmp_xml`  — BPMP (bukti potong bulanan pegawai tetap, root `MmPayrollBulk`) untuk masa SELAIN masa terakhir;
- `bpa1_xml`  — BPA1 (bukti potong A1, root `A1Bulk`) untuk karyawan yang masa pajak terakhirnya periode ini
  (Desember / bulan berhenti bekerja); `Article21IncomeTax` diisi 0 sesuai petunjuk converter DJP;
- `csv`       — rekap per karyawan (kolom terdokumentasi di `CSV_COLUMNS`) untuk pemeriksaan, bukan unggahan Coretax.

Identitas pegawai (NIK/NPWP) dibaca dari Master Karyawan / Salary Master saat ekspor (tidak disalin ke snapshot
payroll); baris tanpa NIK/NPWP valid → 409 dengan daftar nama, bukan nol-nol seperti dulu. Pemotong: NPWP & NITKU
dari Profil Pajak (`tax_profile_service.withholder_identity`).

Terverifikasi (template BPMP/BPA1 + converter resmi DJP, `docs/tax/VERIFIKASI_PAJAK_2026-12.md`): urutan & nama elemen,
KOP 21-100-01 pegawai tetap, `CounterpartOpt` Resident/Foreign (pegawai dengan NIK = Resident), `TaxCertificate` N/A,
`Article21IncomeTax` diisi 0, `StatusOfWithholding` FullYear/PartialYear/Annualized. PERLU VERIFIKASI KONSULTAN PAJAK:
pemetaan komponen ke kolom BPA1 (lembur + service charge → `OtherBenefit` "Tunjangan Lainnya/Lembur"; insentif →
`TantiemBonusThr`), pegawai WNA (Foreign/paspor) belum didukung, status HB belum didukung.
"""
from __future__ import annotations

import calendar
import csv
import io
from typing import Optional
from xml.sax.saxutils import escape

from core.db import get_db
from core.exceptions import AuroraException, ConflictError, ValidationError
from core.export_safe import safe_rows
from core.status_labels import status_label
from services._pph21 import rules
from core.money import cents_to_float, read_cents
from services._hr_payroll.pph21 import line_bruto, line_components
from services.tax_rules_id import normalize_npwp, round_rupiah, valid_nik

SPT_PPH21_FROZEN_MESSAGE = ("Perhitungan PPh 21 belum memakai metode TER (PP 58/2023) — ekspor dibekukan sampai fitur "
                            "TER selesai dan dicek konsultan pajak")
ACTIVE = ["draft", "approved", "posting", "posted"]
FORMATS = {"bpmp_xml": "BPMP XML Coretax (masa Jan–Nov / selain masa terakhir)",
           "bpa1_xml": "BPA1 XML Coretax (masa pajak terakhir: Desember / bulan keluar)",
           "csv": "CSV rekap pemeriksaan (bukan unggahan Coretax)"}
CSV_COLUMNS = ("Doc No", "Periode", "Kode Karyawan", "Nama", "NIK/NPWP", "Status PTKP", "Kategori TER", "Masa Terakhir",
               "Bruto PPh21", "Tarif TER %", "PPh 21", "Gaji+Tunjangan", "Lembur", "Service Charge", "Insentif",
               "Premi BPJS Pemberi Kerja", "Iuran JHT+JP Karyawan")


def _int(x) -> int:
    return int(round_rupiah(x or 0))


def _rate_text(v) -> str:
    s = f"{float(v or 0):.2f}".rstrip("0").rstrip(".")
    return s or "0"


async def _cycles(period: str) -> list[dict]:
    db = get_db()
    return await db.payroll_cycles.find({"period": period, "deleted_at": None, "status": {"$in": ACTIVE}},
                                        {"_id": 0}).sort("doc_no", 1).to_list(None)


def _gate(cycles: list[dict]) -> Optional[AuroraException]:
    """Galat yang menghalangi ekspor (None = boleh)."""
    legacy = [c for c in cycles if c.get("pph21_method") is None]
    if legacy:
        docs = ", ".join(c.get("doc_no") or c["id"] for c in legacy[:5])
        return AuroraException(f"{SPT_PPH21_FROZEN_MESSAGE}. Payroll lama periode ini: {docs} — batalkan & generate "
                               "ulang sebelum diposting, atau laporkan manual.", code="SPT_PPH21_FROZEN",
                               status_code=409, field="period")
    off = [c for c in cycles if c.get("pph21_method") != rules.METHOD_TER]
    if off:
        docs = ", ".join(c.get("doc_no") or c["id"] for c in off[:5])
        return AuroraException(f"PPh 21 tidak dihitung pada payroll {docs} (pengaturan PPh 21 dimatikan) — ekspor "
                               "diblokir", code="SPT_PPH21_FROZEN", status_code=409, field="period")
    unposted = [c for c in cycles if c.get("status") != "posted"]
    if unposted:
        docs = ", ".join(f"{c.get('doc_no') or c['id']} ({status_label(c.get('status'))})" for c in unposted[:5])
        return ConflictError(f"Payroll {docs} belum diposting — ekspor PPh 21 hanya dari payroll posted",
                             code="SPT_PPH21_UNPOSTED", field="period")
    return None


async def _identities(lines: list[dict]) -> dict:
    """{employee_id: {"tin", "position"}} dari Master Karyawan (NIK diutamakan — NIK = NPWP OP penduduk) / Salary
    Master (NPWP)."""
    db = get_db()
    ids = sorted({ln["employee_id"] for ln in lines if ln.get("employee_id")})
    emps = {e["id"]: e async for e in db.employees.find({"id": {"$in": ids}},
                                                         {"_id": 0, "id": 1, "nik": 1, "npwp": 1, "position": 1,
                                                          "job_title": 1})}
    sms = {s["employee_id"]: s async for s in db.salary_masters.find({"employee_id": {"$in": ids}, "deleted_at": None},
                                                                      {"_id": 0, "employee_id": 1, "npwp": 1})}
    out = {}
    for eid in ids:
        e, sm = emps.get(eid, {}), sms.get(eid, {})
        out[eid] = {"tin": valid_nik(e.get("nik")) or normalize_npwp(sm.get("npwp") or e.get("npwp")),
                    "position": e.get("position") or e.get("job_title")}
    return out


def _rows(cycles: list[dict]) -> list[dict]:
    rows = []
    for c in cycles:
        for ln in c.get("employees", []):
            rows.append({"cycle": c, "line": ln})
    return rows


async def summary(period: str) -> dict:
    """Ringkasan PPh 21 periode + status ekspor (tanpa galat: halaman menampilkan alasan blokir)."""
    cycles = await _cycles(period)
    gate = _gate(cycles)
    rows = _rows(cycles)
    ids = await _identities([r["line"] for r in rows]) if rows else {}
    breakdown, total, withheld, final_n = [], 0, 0, 0      # total dalam sen (P3/F5, ADR-0012)
    missing_tin = []
    for r in rows:
        ln, c = r["line"], r["cycle"]
        pph_sen = read_cents(ln, "pph21")
        pph = cents_to_float(pph_sen)
        total += pph_sen
        withheld += 1 if pph_sen > 0 else 0
        final_n += 1 if ln.get("is_final_period") else 0
        if not (ids.get(ln.get("employee_id")) or {}).get("tin"):
            missing_tin.append(ln.get("name") or ln.get("employee_id"))
        breakdown.append({"name": ln.get("name"), "ptkp_status": ln.get("ptkp_status", "TK/0"),
                          "gross_monthly": ln.get("gross", 0), "pph21_bruto": line_bruto(ln), "pph21_monthly": pph,
                          "ter_category": (ln.get("pph21_detail") or {}).get("kategori"),
                          "ter_rate_pct": (ln.get("pph21_detail") or {}).get("tarif_persen"),
                          "is_final_period": bool(ln.get("is_final_period")), "doc_no": c.get("doc_no"),
                          "cycle_status": c.get("status"), "pph21_method": c.get("pph21_method")})
    return {"period": period, "total_pph21": cents_to_float(total), "total_employees": len(rows),
            "employees_with_pph21": withheld, "employees_final_period": final_n, "breakdown": breakdown,
            "cycles": [{"doc_no": c.get("doc_no"), "status": c.get("status"), "pph21_method": c.get("pph21_method"),
                        "pph21_engine_version": c.get("pph21_engine_version")} for c in cycles],
            "exportable": gate is None and bool(rows) and not missing_tin,
            "blocked_code": getattr(gate, "code", None), "blocked_reason": getattr(gate, "message", None),
            "missing_tin": missing_tin[:50], "formats": FORMATS}


def _xml(tag: str, value, nil: bool = False) -> str:
    if nil or value is None:
        return f"<{tag} xsi:nil=\"true\"/>"
    return f"<{tag}>{escape(str(value))}</{tag}>"


def _bpmp(rows: list[dict], period: str, wh: dict, ids: dict) -> str:
    y, m = period[:4], str(int(period[5:7]))
    items = []
    for r in rows:
        ln, c = r["line"], r["cycle"]
        det = ln.get("pph21_detail") or {}
        idt = ids[ln["employee_id"]]
        items.append("\t\t<MmPayroll>\n" + "".join(f"\t\t\t{x}\n" for x in (
            _xml("TaxPeriodMonth", m), _xml("TaxPeriodYear", y),
            _xml("CounterpartOpt", rules.CORETAX_COUNTERPART_OPT["resident"]),
            _xml("CounterpartPassport", None), _xml("CounterpartTin", idt["tin"]),
            _xml("StatusTaxExemption", ln.get("ptkp_status")), _xml("Position", idt["position"] or "Pegawai"),
            _xml("TaxCertificate", "N/A"), _xml("TaxObjectCode", rules.KOP_PEGAWAI_TETAP),
            _xml("Gross", _int(line_bruto(ln))), _xml("Rate", _rate_text(det.get("tarif_persen"))),
            _xml("IDPlaceOfBusinessActivity", wh["nitku"]),
            _xml("WithholdingDate", str(c.get("payroll_date") or f"{period}-25")[:10]))) + "\t\t</MmPayroll>\n")
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\n"
            "<MmPayrollBulk xmlns:xsi=\"http://www.w3.org/2001/XMLSchema-instance\">\n"
            f"\t{_xml('TIN', wh['npwp'])}\n\t<ListOfMmPayroll>\n" + "".join(items) +
            "\t</ListOfMmPayroll>\n</MmPayrollBulk>\n")


def _bpa1(rows: list[dict], period: str, wh: dict, ids: dict) -> str:
    y, end = period[:4], int(period[5:7])
    items = []
    for r in rows:
        ln, c = r["line"], r["cycle"]
        det = ln.get("pph21_detail") or {}
        comp = det.get("komponen_setahun") or line_components(ln)
        months = sorted(det.get("bulan") or [period])
        start = int(str(months[0])[5:7])
        idt = ids[ln["employee_id"]]
        status = "FullYear" if (start, end) == (1, 12) else "PartialYear"
        items.append("\t\t<A1>\n" + "".join(f"\t\t\t{x}\n" for x in (
            _xml("WorkForSecondEmployer", "No"), _xml("TaxPeriodMonthStart", start), _xml("TaxPeriodMonthEnd", end),
            _xml("TaxPeriodYear", y), _xml("CounterpartOpt", rules.CORETAX_COUNTERPART_OPT["resident"]),
            _xml("CounterpartPassport", None),
            _xml("CounterpartTin", idt["tin"]), _xml("TaxExemptOpt", ln.get("ptkp_status")),
            _xml("StatusOfWithholding", status), _xml("CounterpartPosition", idt["position"] or "Pegawai"),
            _xml("TaxObjectCode", rules.KOP_PEGAWAI_TETAP), _xml("NumberOfMonths", 0),
            _xml("SalaryPensionJhtTht", _int(comp.get("gaji"))), _xml("GrossUpOpt", "No"),
            _xml("IncomeTaxBenefit", 0),
            _xml("OtherBenefit", _int((comp.get("lembur") or 0) + (comp.get("service_charge") or 0))),
            _xml("Honorarium", 0), _xml("InsurancePaidByEmployer", _int(comp.get("premi_bpjs_pemberi_kerja"))),
            _xml("Natura", 0), _xml("TantiemBonusThr", _int(comp.get("insentif"))),
            _xml("PensionContributionJhtThtFee", _int(comp.get("iuran_pensiun_pegawai"))), _xml("Zakat", 0),
            _xml("PrevWhTaxSlip", det.get("bukti_potong_lama")), _xml("TaxCertificate", "N/A"), _xml("Article21IncomeTax", 0),
            _xml("IDPlaceOfBusinessActivity", wh["nitku"]),
            _xml("WithholdingDate", str(c.get("payroll_date") or f"{period}-25")[:10]))) + "\t\t</A1>\n")
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>\n"
            "<A1Bulk xmlns:xsi=\"http://www.w3.org/2001/XMLSchema-instance\">\n"
            f"\t{_xml('TIN', wh['npwp'])}\n\t<ListOfA1>\n" + "".join(items) + "\t</ListOfA1>\n</A1Bulk>\n")


def _csv(rows: list[dict], ids: dict) -> str:
    out = []
    for r in rows:
        ln, c = r["line"], r["cycle"]
        det, comp = ln.get("pph21_detail") or {}, line_components(ln)
        out.append({
            "Doc No": c.get("doc_no", ""), "Periode": c.get("period"), "Kode Karyawan": ln.get("code") or "",
            "Nama": ln.get("name") or "", "NIK/NPWP": (ids.get(ln.get("employee_id")) or {}).get("tin") or "",
            "Status PTKP": ln.get("ptkp_status"), "Kategori TER": det.get("kategori") or "",
            "Masa Terakhir": "Ya" if ln.get("is_final_period") else "Tidak", "Bruto PPh21": line_bruto(ln),
            "Tarif TER %": det.get("tarif_persen") if not ln.get("is_final_period") else "",
            "PPh 21": cents_to_float(read_cents(ln, "pph21")), "Gaji+Tunjangan": comp.get("gaji"),
            "Lembur": comp.get("lembur"), "Service Charge": comp.get("service_charge"),
            "Insentif": comp.get("insentif"), "Premi BPJS Pemberi Kerja": comp.get("premi_bpjs_pemberi_kerja"),
            "Iuran JHT+JP Karyawan": comp.get("iuran_pensiun_pegawai")})
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(CSV_COLUMNS))
    w.writeheader()
    w.writerows(safe_rows(out))
    return buf.getvalue()


async def export(period: str, fmt: Optional[str] = None) -> dict:
    """Berkas ekspor PPh 21 periode → {"content", "filename", "media_type", "row_count"}. Galat 409 bila siklus
    lama/PPh dimatikan/belum posted, NIK/NPWP pegawai atau NPWP pemotong kosong."""
    from services import tax_profile_service
    fmt = (fmt or "bpmp_xml").strip().lower()
    if fmt not in FORMATS:
        raise ValidationError(f"Format tidak dikenal: {fmt} (pilihan: {', '.join(FORMATS)})", field="format")
    cycles = await _cycles(period)
    gate = _gate(cycles)
    if gate:
        raise gate
    rows = _rows(cycles)
    if fmt == "bpmp_xml":
        rows = [r for r in rows if not r["line"].get("is_final_period")]
    elif fmt == "bpa1_xml":
        rows = [r for r in rows if r["line"].get("is_final_period")]
    if not rows:
        hint = {"bpmp_xml": " (masa pajak terakhir → pakai BPA1)", "bpa1_xml": " (tidak ada masa pajak terakhir)"}
        raise ValidationError(f"Tidak ada baris PPh 21 untuk {FORMATS[fmt]} periode {period}{hint.get(fmt, '')}",
                              field="period")
    ids = await _identities([r["line"] for r in rows])
    if fmt == "csv":
        return {"content": _csv(rows, ids), "filename": f"PPh21_{period}.csv", "media_type": "text/csv",
                "row_count": len(rows)}
    bad = [r["line"].get("name") or r["line"]["employee_id"] for r in rows if not ids[r["line"]["employee_id"]]["tin"]]
    if bad:
        more = f" (+{len(bad) - 10} lainnya)" if len(bad) > 10 else ""
        raise ConflictError(f"NIK/NPWP karyawan belum valid: {', '.join(bad[:10])}{more} — lengkapi NIK 16 digit di "
                            "Master Karyawan", code="EBUPOT21_TIN_MISSING", field="period")
    y, m = int(period[:4]), int(period[5:7])
    wh = await tax_profile_service.withholder_identity(f"{period}-{calendar.monthrange(y, m)[1]:02d}")
    if fmt == "bpmp_xml":
        return {"content": _bpmp(rows, period, wh, ids), "filename": f"BPMP_PPh21_{period}.xml",
                "media_type": "application/xml", "row_count": len(rows)}
    return {"content": _bpa1(rows, period, wh, ids), "filename": f"BPA1_PPh21_{period}.xml",
            "media_type": "application/xml", "row_count": len(rows)}
