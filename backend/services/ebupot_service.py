"""e-Bupot Unifikasi — lembar kerja bukti potong PPh 23 & PPh 4 ayat (2) per masa (P1-1; audit data 2026-12-12 L-14).

Temuan yang ditutup: dulu hanya PPh 23 (PPh 4(2) yang dicatat ERP tidak pernah keluar), kode objek pajak dikarang
("23-100-xx" — format KOP resmi NN-NNN-NN, mis. 24-100-02), NPWP palsu "000000000000000" & identitas pemotong "PT. FnB
Group" bila kosong, nomor bukti potong urut ad-hoc per ekspor (berubah tiap ekspor), tanggal dari created_at, dan cabang
`ap_ledgers` yang hanya diisi data seed. PPh 21/26 → e-Bupot 21 di modul payroll (bukan di sini).

Sumber data: `withholding_transactions` resmi (dibaca lewat `tax_service`, pemilik koleksi) yang diproduksi pembayaran
ber-PPh (`payment_service` / payment run). Identitas pemotong = Profil Pajak / Master Group (409 TAX_IDENTITY_MISSING bila
NPWP kosong). Kode objek pajak: `kop_map` Profil Pajak > `tax_rules_id.KOP_DEFAULTS` (terverifikasi: sheet REF converter
BPPU resmi DJP; tarif berbeda dari referensi → peringatan) > kosong (baris DITAHAN, tidak ditebak). Baris dengan masalah
wajib (NPWP/NIK terpotong, nama, KOP) tidak masuk berkas dan dilaporkan di `skipped`. Berkas = CSV kerja; struktur XML
impor BPPU resmi (BpuBulk) sudah diketahui (docs/tax/VERIFIKASI_PAJAK_2026-12.md) tetapi pemetaan jenis dokumen referensi
(Document) & fasilitas (TaxCertificate) dari data ERP masih PERLU VERIFIKASI KONSULTAN PAJAK — generator XML ditunda.
"""
from __future__ import annotations

import csv
import io
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from core.db import get_db, serialize
from core.clock import local_date_str
from core.exceptions import ValidationError
from core.money import cents_to_float, dual, legacy_to_cents, read_cents
from services._money.spec import mark as money_mark
from services import tax_profile_service as tps
from services import tax_rules_id as rules
from services import tax_service
from utils.rupiah import persen

logger = logging.getLogger("aurora.ebupot")

WH_TYPES = tuple(rules.BUPOT_TYPES)   # ("pph23", "pph42")


def _types(wh_type: Optional[str]) -> tuple:
    if not wh_type or wh_type == "all":
        return WH_TYPES
    if wh_type not in rules.BUPOT_TYPES:
        raise ValidationError(f"wh_type: {', '.join(WH_TYPES)} atau all (PPh 21 lewat e-Bupot 21 payroll)",
                              field="wh_type")
    return (wh_type,)


async def get_company_tax_info(period: str) -> dict:
    """Identitas pemotong pada akhir masa (409 bila NPWP belum ada — tidak memakai NPWP palsu)."""
    _first, last = tps.period_bounds(period)
    return await tps.withholder_identity(last)


async def build_ebupot_dataset(period: str, wh_type: Optional[str] = None) -> tuple[list[dict], dict]:
    """Baris bukti potong per withholding resmi. Return (rows, pemotong)."""
    types = _types(wh_type)
    pemotong = await get_company_tax_info(period)
    db = get_db()
    rows = []
    for tx in await tax_service.list_withholding_for_bupot(period, types):
        vendor = None
        if tx.get("payee_id") and tx.get("payee_type", "vendor") == "vendor":
            vendor = await db.vendors.find_one({"id": tx["payee_id"]})
        raw_id = (vendor or {}).get("npwp") or tx.get("payee_npwp")
        tin = rules.normalize_npwp(raw_id)          # NPWP 16 digit; OP: NIK berlaku sebagai NPWP (PMK 112/2022)
        name = (vendor or {}).get("name") or tx.get("payee_name") or ""
        subtype = tx.get("wh_subtype") or ""
        kop_key = f"{tx['wh_type']}:{subtype}"
        issues, warnings = [], []
        date = str(tx.get("wh_date") or "")[:10]
        if not date:
            created = local_date_str(tx.get("created_at")) or ""  # L-37: tanggal WIB, bukan UTC[:10]
            date = created if created.startswith(period) else f"{period}-01"
            warnings.append("Tanggal pemotongan tidak tercatat — memakai tanggal catatan")
        # KOP dari objek yang BERLAKU pada tanggal pemotongan (VERIFIKASI_PAJAK #19: konstruksi PP 51/2008 vs PP 9/2022)
        kop = rules.kop_for(tx["wh_type"], subtype, pemotong.get("kop_map"), on_date=date)
        if not tin:
            issues.append("NPWP/NIK terpotong kosong atau tidak 15/16 digit")
        if not name:
            issues.append("Nama terpotong kosong")
        known = rules.withholding_object(tx["wh_type"], subtype)
        if not kop and known and not rules.withholding_object(tx["wh_type"], subtype, date):
            issues.append(f"Jenis {kop_key} ({known['dasar']}) tidak berlaku pada tanggal pemotongan {date} — periksa "
                          "tarif & isi KOP di Profil Pajak (kop_map) bersama konsultan pajak")
        elif not kop:
            issues.append(f"Kode objek pajak untuk {kop_key} belum ada — isi di Profil Pajak (kop_map) bersama "
                          "konsultan pajak" + (f". {known['catatan']}" if known and known.get("catatan") else ""))
        elif kop_key not in (pemotong.get("kop_map") or {}) and not rules.KOP_DEFAULTS.get(kop_key, {}).get("terverifikasi"):
            warnings.append(f"KOP {kop} dari sumber sekunder — konfirmasi lewat Profil Pajak (kop_map)")
        gross = read_cents(tx, "gross_amount")        # P3/F5: sen (ADR-0012); baris tetap rupiah
        if gross <= 0:
            issues.append("DPP (bruto) nol")
        rate_pct = float(tx.get("wh_rate") or 0)
        rate_pct = rate_pct * 100 if 0 < rate_pct < 1 else rate_pct   # SSOT-18: tarif lama tersimpan pecahan
        ref = rules.KOP_DEFAULTS.get(kop_key) if kop_key not in (pemotong.get("kop_map") or {}) else None
        if ref and abs(rate_pct - float(ref["tarif_pct"])) > 1e-9:
            # Converter BPPU resmi DJP: "Tarif diisi dengan tarif yang sesuai dengan referensi kode objek pajak"
            warnings.append(f"Tarif {persen(rate_pct, 4)} ≠ tarif referensi KOP {kop} ({persen(ref['tarif_pct'], 2)}) — periksa")
        rows.append({
            "source_id": tx["id"], "wh_type": tx["wh_type"], "wh_type_label": rules.BUPOT_TYPES[tx["wh_type"]],
            "wh_subtype": subtype, "masa_pajak": int(period[5:7]), "tahun_pajak": period[:4],
            "npwp_pemotong": pemotong["npwp"], "nitku_pemotong": pemotong.get("nitku") or "",
            "npwp_terpotong": tin or "", "nitku_terpotong": f"{tin}{rules.NITKU_PUSAT_SUFFIX}" if tin else "",
            "nama_terpotong": name, "kode_objek": kop or "", "dpp": cents_to_float(gross), "tarif": rate_pct,
            "pph_dipotong": cents_to_float(read_cents(tx, "wh_amount")),
            "dokumen_dasar": tx.get("source_no") or tx.get("source_id") or "", "tanggal": date,
            "bukti_potong_no": tx.get("bupot_ref"), "validation_issues": issues, "warnings": warnings,
        })
    return rows, pemotong


def generate_ebupot_csv(rows: list[dict]) -> str:
    """Lembar kerja CSV (bukan format impor BPPU Coretax resmi — belum terverifikasi). Nilai dibulatkan rupiah."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Jenis PPh", "NPWP Pemotong", "NITKU Pemotong", "Masa Pajak", "Tahun Pajak", "NPWP/NIK Terpotong",
                "NITKU Terpotong", "Nama Terpotong", "Kode Objek Pajak", "DPP", "Tarif (%)", "PPh Dipotong",
                "Dokumen Dasar", "Tanggal Pemotongan", "Nomor Rujukan Bukti Potong"])
    for r in rows:
        w.writerow([r["wh_type_label"], r["npwp_pemotong"], r["nitku_pemotong"], r["masa_pajak"], r["tahun_pajak"],
                    r["npwp_terpotong"], r["nitku_terpotong"], r["nama_terpotong"], r["kode_objek"],
                    str(rules.round_rupiah(r["dpp"])), f"{r['tarif']:g}", str(rules.round_rupiah(r["pph_dipotong"])),
                    r["dokumen_dasar"], r["tanggal"], r["bukti_potong_no"] or ""])
    return buf.getvalue()


def _totals_cents(ok: list[dict]) -> tuple[int, int]:
    """(Σ DPP, Σ PPh dipotong) baris lengkap dalam sen (P3/F5)."""
    return (sum(legacy_to_cents(r["dpp"]) or 0 for r in ok), sum(legacy_to_cents(r["pph_dipotong"]) or 0 for r in ok))


def _summary(rows: list[dict]) -> dict:
    ok = [r for r in rows if not r["validation_issues"]]
    by_type = {t: {"count": sum(1 for r in ok if r["wh_type"] == t),
                   "pph": cents_to_float(_totals_cents([r for r in ok if r["wh_type"] == t])[1])} for t in WH_TYPES}
    dpp, pph = _totals_cents(ok)
    return {"row_count": len(ok), "skipped_count": len(rows) - len(ok),
            "total_dpp": cents_to_float(dpp), "total_pph": cents_to_float(pph),
            "by_type": by_type, "warning_count": sum(1 for r in rows if r["validation_issues"] or r["warnings"])}


async def preview_ebupot(period: str, wh_type: Optional[str] = None) -> dict:
    """Pratinjau tanpa efek samping (nomor rujukan bukti potong belum dibuat)."""
    rows, pemotong = await build_ebupot_dataset(period, wh_type)
    return {"rows": rows, "pemotong": {"npwp": pemotong["npwp"], "nitku": pemotong.get("nitku"),
                                       "name": pemotong.get("name")}, **_summary(rows)}


async def export_ebupot(period: str, user_id: str, wh_type: Optional[str] = None) -> dict:
    """Berkas e-Bupot masa pajak: hanya baris lengkap; nomor rujukan bukti potong persisten (sekali per withholding)."""
    rows, pemotong = await build_ebupot_dataset(period, wh_type)
    ok = [r for r in rows if not r["validation_issues"]]
    skipped = [{"source_id": r["source_id"], "wh_type": r["wh_type"], "nama_terpotong": r["nama_terpotong"],
                "issues": r["validation_issues"]} for r in rows if r["validation_issues"]]
    if not ok:
        raise ValidationError(f"Tidak ada bukti potong lengkap untuk masa {period}"
                              + (f" ({len(skipped)} baris ditahan — lengkapi datanya)" if skipped else ""),
                              code="EBUPOT_EMPTY", field="period")
    for r in ok:
        r["bukti_potong_no"] = await tax_service.assign_bupot_ref(r["source_id"])
    content = generate_ebupot_csv(ok)
    summary = _summary(rows)
    total_dpp, total_pph = _totals_cents(ok)
    job = {
        "id": str(uuid.uuid4()), "period": period, "wh_types": list(_types(wh_type)),
        "row_count": summary["row_count"], "skipped": skipped, **dual("total_dpp", total_dpp),
        **dual("total_pph", total_pph), "by_type": summary["by_type"], "npwp_pemotong": pemotong["npwp"],
        "withholding_ids": [r["source_id"] for r in ok], "bukti_potong_refs": [r["bukti_potong_no"] for r in ok],
        "format": "csv_kerja", "csv": content, "created_by": user_id,
        "created_at": datetime.now(timezone.utc).isoformat(), **money_mark("ebupot_export_jobs"),
    }
    await get_db().ebupot_export_jobs.insert_one(job)
    return serialize(job)


async def list_ebupot_jobs(period: Optional[str] = None) -> list[dict]:
    q: dict = {}
    if period:
        q["period"] = period
    items = await get_db().ebupot_export_jobs.find(q, {"csv": 0}).sort("created_at", -1).limit(20).to_list(20)
    from services._inventory.notices import user_names
    names = await user_names(i.get("created_by") for i in items)
    return [{**serialize(i), "created_by_name": names.get(i.get("created_by"))} for i in items]
