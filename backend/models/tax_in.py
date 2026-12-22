"""Body route Pusat Pajak, Profil Pajak, e-Faktur & e-Bupot — P3/F5 (G9; audit data 2026-12-12 L-39 / S-21).

Dulu `payload: dict` mentah: kunci pengaturan pajak tak dikenal diam-diam diabaikan, nominal teks/NaN masuk `float()`,
objek apa pun masuk ke Profil Pajak. Sekarang daftar-putih bertipe (`BodyIn`: field asing → 422). Validasi bisnis
(NPWP/NITKU, status PKP, format NSFP, masa pajak PKP) tetap di service — galat & kode sama dengan sebelumnya.

Pemanggil yang dicek: frontend `admin/TaxConfig.jsx` & `finance/TaxCenterPkg/index.jsx` (PUT /tax/config, nilai
teks `String(...)`), `TaxCenterPkg/PPh21Calculator.jsx` & `WithholdingComponents.jsx` (POST /tax/calculate),
`TaxCenterPkg/TaxProfileCard.jsx` (POST /tax/profile), `finance/EFakturExport.jsx` (ekspor & NSFP),
`finance/EBupotExport.jsx` (ekspor, `wh_type` null = semua); petunjuk agen `services/ai/agent/body_hints.py`
("POST /api/tax/profile", "POST /api/efaktur/tax-invoices/{tax_invoice_id}/nsfp"); tes `test_p1_output_tax`.
Tidak ada pemanggil wa_bot.
"""
import math
from typing import Annotated, Literal, Optional, Union

from pydantic import BeforeValidator, Field, StrictBool, StringConstraints

from models.money_in import BodyIn, Money, OptDate, Rate, Short, Text, _choice, _code

TaxPeriod = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]


def _setting_text(v):
    """Nilai pengaturan disimpan sebagai teks (`str(v)`, perilaku lama): bool/angka terhingga dari agen → teks."""
    if isinstance(v, (bool, int)) or (isinstance(v, float) and math.isfinite(v)):
        return str(v)
    return v


SettingValue = Optional[Annotated[str, BeforeValidator(_setting_text),
                                  StringConstraints(strict=True, strip_whitespace=True, max_length=40)]]
KopKey = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=3, max_length=60)]
KopValue = Optional[Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=30)]]


class TaxConfigIn(BodyIn):
    """PUT /api/tax/config — kunci pengaturan pajak yang boleh diubah (kunci lain dulu diabaikan diam-diam → 422)."""
    TAX_PPN_ENABLED: SettingValue = None
    TAX_PPN_RATE: SettingValue = None
    TAX_PPH21_ENABLED: SettingValue = None
    TAX_PPH21_METHOD: SettingValue = None
    TAX_PPH23_ENABLED: SettingValue = None
    TAX_PPH23_RATE: SettingValue = None
    TAX_PPH42_ENABLED: SettingValue = None
    TAX_PPH42_RATE: SettingValue = None


class TaxCalculateIn(BodyIn):
    """POST /api/tax/calculate — pratinjau tanpa efek samping (tax_type tak dikenal dulu 200 + `error` → 422)."""
    tax_type: Literal["ppn", "pph21", "pph23", "pph42"] = "ppn"
    gross_amount: Money = 0.0
    monthly_gross: Optional[Money] = None      # pph21; kosong = gross_amount
    service_type: Optional[Short] = None       # pph23/pph42 (kosakata dicek service)
    ptkp_status: Optional[Short] = None        # pph21 (dicek mesin TER)
    date: OptDate = None                       # ppn: ketentuan tarif/DPP; pph23/pph42: jenis objek berlaku (bawaan hari ini)


class TaxProfileIn(BodyIn):
    """POST /api/tax/profile — satu versi Profil Pajak (wajib `effective_from` & `is_pkp`, dicek service)."""
    effective_from: OptDate = None             # kosong → 400 "Field wajib" dari service (perilaku lama)
    is_pkp: Optional[Union[StrictBool, Annotated[str, StringConstraints(strict=True, max_length=10)]]] = None
    npwp: Optional[Short] = None
    nitku: Optional[Short] = None
    pkp_name: Optional[Short] = None
    pkp_address: Optional[Text] = None
    ppn_rate: Optional[Rate] = None            # pecahan 0–1; kosong = tabel bawaan per tanggal
    dpp_method: Optional[Short] = None
    efaktur_format: Optional[Short] = None
    kop_map: Optional[dict[KopKey, KopValue]] = Field(None, max_length=50)
    note: Optional[Text] = None


class EfakturExportIn(BodyIn):
    """POST /api/efaktur/export."""
    period: TaxPeriod
    job_type: _choice("keluaran", "masukan", "all") = None     # kosong = keluaran


class NsfpIn(BodyIn):
    """POST /api/efaktur/tax-invoices/{id}/nsfp — NSFP dari Coretax (format digit dicek service)."""
    nsfp: Annotated[str, BeforeValidator(_code),          # angka bulat (agen) diterima sebagai teks
                    StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=40)]
    approved_date: OptDate = None


class EbupotExportIn(BodyIn):
    """POST /api/ebupot/export — `wh_type` null/kosong = PPh 23 + PPh 4(2)."""
    period: TaxPeriod
    wh_type: _choice("pph23", "pph42", "all") = None
