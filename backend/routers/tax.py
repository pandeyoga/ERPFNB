"""Tax router — Sprint 1 Compliance Indonesia 2026.

Endpoints:
  GET  /api/tax/config              — current tax config (all types)
  PUT  /api/tax/config              — update one or more config keys
  GET  /api/tax/types               — PPh type metadata + jenis objek PPh 23/4(2) berlaku pada `date` (satu sumber)
  POST /api/tax/calculate           — preview calculation (no side effects)
  GET  /api/tax/withholding         — list withholding transactions
  GET  /api/tax/withholding/summary — monthly rollup per type
  GET  /api/tax/pph21/brackets      — bracket table for display
  GET  /api/tax/profile             — Profil Pajak entitas (PKP/non-PKP, versi berlaku-tanggal) — P1-1
  POST /api/tax/profile             — tambah/ganti satu versi Profil Pajak
  GET  /api/tax/profile/terms       — ketentuan PPN pada tanggal (tarif, metode DPP, kode transaksi)
"""
import re
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope
from core.security import current_user, require_perm, require_any_perm
from models.tax import PPH_TYPES
from models.tax_in import TaxCalculateIn, TaxConfigIn, TaxProfileIn
from services import tax_service
from services.system_settings_service import set_value

router = APIRouter(prefix="/api/tax", tags=["tax"])


@router.get("/config")
async def get_tax_config(user: dict = Depends(current_user)):
    """Return full tax configuration."""
    config = await tax_service.get_tax_config()
    return ok_envelope(config)


@router.put("/config")
async def update_tax_config(
    body: TaxConfigIn,
    user: dict = Depends(require_perm("system.settings.manage")),
):
    """Update tax configuration keys (daftar-putih `TaxConfigIn`; kunci lain → 422, dulu diabaikan diam-diam).

    Supported keys:
      TAX_PPN_ENABLED, TAX_PPN_RATE,
      TAX_PPH21_ENABLED, TAX_PPH21_METHOD,
      TAX_PPH23_ENABLED, TAX_PPH23_RATE,
      TAX_PPH42_ENABLED, TAX_PPH42_RATE
    """
    updated = []
    for k, v in body.to_payload().items():     # null dilewati (dulu tersimpan sebagai teks "None")
        await set_value(k, str(v), user=user)
        updated.append(k)
    config = await tax_service.get_tax_config()
    return ok_envelope({"updated": updated, "config": config})


@router.get("/types")
async def get_tax_types(date: Optional[str] = Query(None, description="YYYY-MM-DD tanggal pembayaran (bawaan: hari ini)"),
                        include_inactive: bool = Query(False, description="true = semua kode, termasuk kode lama"),
                        user: dict = Depends(current_user)):
    """Jenis PPh + jenis objek PPh 23 / PPh 4(2) (tarif, KOP, dasar hukum, tanggal berlaku) dari SATU sumber
    `tax_rules_id.WITHHOLDING_OBJECTS` — dipakai Tax Center & form Pembayaran (VERIFIKASI_PAJAK #19)."""
    from core.clock import today_str
    from services import tax_profile_service
    d = tax_profile_service.iso_date(date or today_str(), "date")
    return ok_envelope({
        "pph_types": PPH_TYPES,
        "date": d,
        "pph23_service_types": tax_service.service_types("pph23", d, include_inactive=include_inactive),
        "pph42_service_types": tax_service.service_types("pph42", d, include_inactive=include_inactive),
    })


@router.post("/calculate")
async def calculate_preview(body: TaxCalculateIn, user: dict = Depends(current_user)):
    """Preview tax calculation — no side effects.

    Payload (`TaxCalculateIn`):
      { tax_type: 'ppn'|'pph21'|'pph23'|'pph42',
        gross_amount: float,
        service_type: str (for pph23/pph42),
        monthly_gross: float (for pph21),
        ptkp_status: str (for pph21, default 'TK/0'),
        date: 'YYYY-MM-DD' (ppn: ketentuan tarif/DPP; pph23/pph42: jenis objek yang berlaku) }
    """
    tax_type = body.tax_type
    # money-ok: kalkulator pajak, golden F5
    gross = float(body.gross_amount or 0)

    if tax_type == "ppn":
        result = await tax_service.calc_ppn(gross, body.date)
    elif tax_type == "pph21":
        # P1-2 (L-03 / A3-02 "dua mesin"): pratinjau memakai mesin TER yang sama dengan payroll
        from core.exceptions import ValidationError
        from services._pph21 import engine as pph21_engine
        # money-ok: kalkulator pajak, golden F5
        monthly = float(body.monthly_gross or gross)
        try:
            result = pph21_engine.preview(monthly, body.ptkp_status or "TK/0")
        except ValueError as e:
            raise ValidationError(str(e), field="ptkp_status")
    elif tax_type == "pph23":
        result = await tax_service.calc_pph23(gross, body.service_type or "jasa", body.date)
    else:   # pph42 (tax_type lain ditolak model → 422)
        result = await tax_service.calc_pph42(gross, body.service_type or "sewa_bangunan", body.date)

    return ok_envelope(result)


_PROFILE_READ = ("finance.tax.manage", "tax.efaktur.read", "tax.ebupot.read", "system.settings.manage")


@router.get("/profile")
async def get_tax_profile(user: dict = Depends(require_any_perm(*_PROFILE_READ))):
    """Profil Pajak entitas: semua versi + versi yang berlaku hari ini (P1-1; audit L-13 / L-14)."""
    from services import tax_profile_service
    return ok_envelope(await tax_profile_service.get_profiles())


@router.post("/profile")
async def save_tax_profile(body: TaxProfileIn,
                           user: dict = Depends(require_any_perm("finance.tax.manage", "system.settings.manage"))):
    """Tambah/ganti versi Profil Pajak. Payload: { effective_from: "YYYY-MM-DD", is_pkp: bool, npwp?, nitku?,
    pkp_name?, pkp_address?, ppn_rate?, dpp_method?, efaktur_format?, kop_map?, note? }."""
    from services import tax_profile_service
    return ok_envelope(await tax_profile_service.save_version(body.to_payload(), user=user))


@router.get("/profile/terms")
async def get_ppn_terms(date: Optional[str] = Query(None, description="YYYY-MM-DD (bawaan: hari ini)"),
                        user: dict = Depends(current_user)):
    """Ketentuan PPN pada tanggal: status PKP, tarif, metode DPP, kode transaksi (untuk estimasi di form invoice)."""
    from core.clock import today_str
    from services import tax_profile_service
    d = tax_profile_service.iso_date(date or today_str(), "date")
    profile = await tax_profile_service.resolve(d)
    t = tax_profile_service.terms(d, profile)
    return ok_envelope({"date": d, "configured": bool(profile), "is_pkp": (profile or {}).get("is_pkp"),
                        "rate": float(t["rate"]), "rate_pct": t["rate_pct"], "dpp_method": t["dpp_method"],
                        "factor": [t["factor"].numerator, t["factor"].denominator],
                        "kode_transaksi": t["kode_transaksi"]})


@router.get("/withholding")
async def list_withholding(
    period: Optional[str] = Query(None),
    wh_type: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_any_perm("finance.tax.manage", "finance.report.profit_loss", "system.settings.manage")),
):
    items, meta = await tax_service.list_withholding(
        period=period, wh_type=wh_type, page=page, per_page=per_page,
    )
    return ok_envelope(items, meta=meta)


@router.get("/withholding/summary")
async def withholding_summary(
    year: Optional[str] = Query(None),
    user: dict = Depends(require_any_perm("finance.tax.manage", "finance.report.profit_loss", "system.settings.manage")),
):
    result = await tax_service.withholding_summary(year=year)
    return ok_envelope(result)


@router.get("/pph21/brackets")
async def pph21_brackets(user: dict = Depends(current_user)):
    """Tabel lapisan tarif Pasal 17 & PTKP untuk tampilan — diturunkan dari data `services/_pph21/rules.py`."""
    from services.hr_constants import PTKP_BY_STATUS
    brackets_fmt = [
        {
            "lower": lower,
            "upper": upper if upper != float("inf") else None,
            "rate": rate,
            "rate_pct": round(rate * 100, 0),
            "label": f"Rp {lower/1_000_000:.0f}jt – {'∞' if upper == float('inf') else f'Rp {upper/1_000_000:.0f}jt'}",
        }
        for lower, upper, rate in tax_service.pph21_brackets()
    ]
    return ok_envelope({
        "brackets": brackets_fmt,
        "ptkp_table": PTKP_BY_STATUS,
        "law_ref": "UU HPP No. 7/2021 - berlaku mulai 1 Jan 2022",
    })



# P0-9 → P1-2 (L-03 / E-03): ekspor dibuka HANYA untuk siklus payroll yang dihitung mesin TER (`pph21_method: "ter"`)
# dan sudah posted; siklus lama tetap 409 SPT_PPH21_FROZEN dengan pesan yang sama (`SPT_PPH21_FROZEN_MESSAGE`).
# Logika & akses payroll_cycles di modul pemiliknya (`services/_hr_payroll/ebupot21.py`).


@router.get("/pph21/spt-export")
async def export_pph21_spt(
    period: str = Query(..., description="YYYY-MM"),
    format: Optional[str] = None,
    user: dict = Depends(require_any_perm("finance.tax.manage", "finance.report.profit_loss", "system.settings.manage")),
):
    """Ekspor e-Bupot 21 Coretax dari payroll posted ber-PPh 21 TER: `format` = `bpmp_xml` (bawaan, masa selain masa
    terakhir) | `bpa1_xml` (masa pajak terakhir: Desember/bulan keluar) | `csv` (rekap pemeriksaan).
    Struktur XML terverifikasi terhadap template resmi DJP; pemetaan komponen BPA1 & status WNA/HB masih PERLU
    VERIFIKASI KONSULTAN PAJAK (docs/tax/VERIFIKASI_PAJAK_2026-12.md)."""
    from fastapi.responses import Response
    from core.exceptions import ValidationError
    from services._hr_payroll import ebupot21
    if not isinstance(period, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period):
        raise ValidationError("Format period harus YYYY-MM", field="period")
    out = await ebupot21.export(period, format if isinstance(format, str) else None)
    return Response(content=out["content"], media_type=out["media_type"],
                    headers={"Content-Disposition": f"attachment; filename={out['filename']}",
                             "X-Row-Count": str(out["row_count"])})


@router.get("/pph21/summary")
async def pph21_summary(
    period: str = Query(..., description="YYYY-MM"),
    user: dict = Depends(require_any_perm("finance.tax.manage", "finance.report.profit_loss", "system.settings.manage")),
):
    """Ringkasan PPh 21 periode dari payroll + status ekspor (`exportable`, `blocked_reason`, `missing_tin`)."""
    from core.exceptions import ValidationError
    from services._hr_payroll import ebupot21
    if not isinstance(period, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", period):
        raise ValidationError("Format period harus YYYY-MM", field="period")
    return ok_envelope(await ebupot21.summary(period))
