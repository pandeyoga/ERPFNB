"""Model body route uang — validasi di batas sistem (P1-10; audit data 2026-12-12 L-37, L-38, L-39, S-21, S-22).

Dulu route uang menerima `payload: dict` mentah:
- L-39 / R4-24 (E-63, E-44, E-46): qty 0/negatif/1e12 diterima (AR invoice ber-qty negatif = credit note terselubung);
- L-38 / R6-06 (E-61): nominal teks/NaN/Infinity lolos ke `float()` lalu tersimpan; `$sum` mengabaikan teks;
- L-37 / R4-22 (E-59, E-60): tanggal "2026-13-45" / "1-1-2026" tersimpan lalu periode (`date[:7]`) salah;
- S-21 / R6-03 (E-47): field tak dikenal ikut tersimpan / diteruskan ke `$set` (mass assignment);
- S-22 sisa: nilai objek (operator `{"$ne": ...}`) di field teks/id ikut ke filter Mongo.

Aturan semua model di sini (satu tempat, dipakai ulang per route):
- Field tak dikenal → 422 (`extra="forbid"`): hanya field daftar-putih yang diteruskan ke service. Sub-objek buatan
  server (mis. `reference` usulan jurnal AI) memakai `extra="ignore"` (dibuang, tidak disimpan).
- Nominal: angka hingga (bukan teks/boolean/NaN/Infinity), 0 ≤ x ≤ `MONEY_MAX`, dibulatkan ke 2 desimal (sen) — aturan
  pembulatan yang sama dengan service (`round(x, 2)`); nominal wajib-positif yang menjadi 0 setelah dibulatkan ditolak.
- Qty: > 0 dan ≤ `QTY_MAX` (dokumen koreksi memakai jalurnya sendiri: credit/debit note, penyesuaian stok, retur GR).
  Pengecualian eksplisit: qty diterima/ditolak GR & qty diterima transfer boleh 0 (seluruh barang ditolak / susut).
- Tanggal: teks `YYYY-MM-DD` yang ada di kalender (tanggal bisnis WIB). Kosong = default service = hari ini WIB
  (`core.clock`). Timestamp hanya untuk field yang memang tenggat waktu (`dp_deadline`).
- Enum: kosakata yang sudah ada di model/service (status DP, metode bayar, jenis nota, arah voucher, ...).
- Teks/id dibatasi panjangnya; objek/array di field teks/id → 422 (`strict`).
- `to_payload()` = dict untuk service: hanya field yang dikirim klien (`exclude_unset`) dan bukan null — default service
  (`payload.get(k, default)`) tetap berlaku, null tidak menimpa apa pun.

Galat 422 memakai amplop standar (`server.py` → `core.exceptions.pydantic_errors`): `field` + pesan Bahasa Indonesia.
Frontend terkait (payload dicek agar tetap lolos): ARInvoiceDialogs, CreditNotes, GRForm, PaymentForm/PaymentDetail,
PaymentRunList, ManualJournalForm/ReceiptJournalDialog/CloseAssistantCard, CashVouchers, FundTransfers, PettyCashList,
UrgentPurchaseList, AdvancesList, MyRequests, VoucherList, StockTransfers/TransferList/TransferDetail/UsageAnalysisPage,
DepositPanel, UpdateBalanceModal.
"""
import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal, Optional

from pydantic import (AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, field_validator,
                      model_validator)
from pydantic_core import PydanticCustomError

from models.free_form import FreeDict
from models.reservation import DEPOSIT_STATUSES, DP_PAYMENT_METHODS

MONEY_MAX = 10_000_000_000_000.0   # Rp 10 triliun per dokumen/baris — di atas ini pasti salah ketik (sen tetap presisi)
QTY_MAX = 1_000_000_000.0          # 1 miliar satuan dasar (gram/ml/pcs) per baris — L-39: 1e12 dulu diterima
YEAR_MIN, YEAR_MAX = 2000, 2100

_DATE_RX = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SEN = Decimal("0.01")


# ───────────────────────────── tipe dasar ─────────────────────────────

def _sen(v: float) -> float:
    """Bulatkan ke sen HALF_UP dari representasi desimal — sama dengan buku besar (`_journal._common._to_sen`):
    1000.005 → 1000.01 (bukan 1000.0 seperti `round()` biner)."""
    return float(Decimal(repr(v)).quantize(_SEN, rounding=ROUND_HALF_UP)) + 0.0   # + 0.0: -0.0 → 0.0


def _sen_positive(v: float) -> float:
    v = _sen(v)
    if v <= 0:
        raise PydanticCustomError("greater_than", "Nominal minimal Rp 0,01", {"gt": 0})
    return v


_NUM = dict(strict=True, allow_inf_nan=False)

Money = Annotated[float, Field(ge=0, le=MONEY_MAX, **_NUM), AfterValidator(_sen)]
PosMoney = Annotated[float, Field(gt=0, le=MONEY_MAX, **_NUM), AfterValidator(_sen_positive)]
Qty = Annotated[float, Field(gt=0, le=QTY_MAX, **_NUM)]
NonNegQty = Annotated[float, Field(ge=0, le=QTY_MAX, **_NUM)]
Rate = Annotated[float, Field(ge=0, le=1, **_NUM, description="Pecahan 0–1 (0.11 = 11%)")]
Percent = Annotated[float, Field(ge=0, le=100, **_NUM, description="Persen 0–100 (2 = 2%)")]
Days = Annotated[int, Field(strict=True, ge=0, le=3650)]
Index = Annotated[int, Field(strict=True, ge=0, le=100_000)]

Id = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=100)]
ReqId = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=100)]
Short = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=200)]
Text = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=2000)]
ReqText = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=2000)]
Url = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=1000)]
IdemKey = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=200)]


def _code(v):
    """Nomor/kode dokumen (invoice, referensi, struk): teks; angka bulat diterima sebagai teks (OCR/klien lama)."""
    if isinstance(v, int) and not isinstance(v, bool):
        return str(v)
    return v


Code = Annotated[str, BeforeValidator(_code), StringConstraints(strict=True, strip_whitespace=True, max_length=100)]


def _parse_date(v, *, required: bool):
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            raise PydanticCustomError("missing", "Tanggal wajib diisi (YYYY-MM-DD)")
        return None
    if not isinstance(v, str):
        raise PydanticCustomError("date_type", "Tanggal harus teks berformat YYYY-MM-DD")
    s = v.strip()
    if not _DATE_RX.match(s):
        raise PydanticCustomError("date_format", "Tanggal harus berformat YYYY-MM-DD (mis. 2026-12-31), bukan {value}",
                                  {"value": s[:40]})
    try:
        d = date.fromisoformat(s)
    except ValueError:
        raise PydanticCustomError("date_invalid", "Tanggal {value} tidak ada di kalender", {"value": s})
    if not YEAR_MIN <= d.year <= YEAR_MAX:
        raise PydanticCustomError("date_range", "Tahun {year} di luar rentang wajar ({lo}–{hi})",
                                  {"year": d.year, "lo": YEAR_MIN, "hi": YEAR_MAX})
    return s


def _parse_deadline(v):
    """Tenggat (DP): tanggal `YYYY-MM-DD` atau timestamp ISO 8601 lengkap."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, str) and len(v.strip()) > 10:
        s = v.strip()
        try:
            dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s)
        except ValueError:
            raise PydanticCustomError("date_format", "Tenggat harus tanggal YYYY-MM-DD atau timestamp ISO 8601")
        if not YEAR_MIN <= dt.year <= YEAR_MAX:
            raise PydanticCustomError("date_range", "Tahun {year} di luar rentang wajar ({lo}–{hi})",
                                      {"year": dt.year, "lo": YEAR_MIN, "hi": YEAR_MAX})
        return s
    return _parse_date(v, required=False)


IsoDate = Annotated[str, BeforeValidator(lambda v: _parse_date(v, required=True)),
                    Field(description="Tanggal bisnis WIB, YYYY-MM-DD")]
OptDate = Annotated[Optional[str], BeforeValidator(lambda v: _parse_date(v, required=False)),
                    Field(description="Tanggal bisnis WIB, YYYY-MM-DD (kosong = hari ini WIB)")]
Deadline = Annotated[Optional[str], BeforeValidator(_parse_deadline),
                     Field(description="YYYY-MM-DD atau timestamp ISO 8601")]


def _blank_none(v):
    return None if isinstance(v, str) and not v.strip() else v


def _choice(*values: str):
    """Enum opsional dari kosakata yang ada; teks kosong = tidak diisi."""
    return Annotated[Optional[Literal[values]], BeforeValidator(_blank_none)]


# Metode bayar receipt AR: pilihan form Catat Pembayaran (ARInvoiceDialogs) + bawaan service (`transfer`) + tipe metode
# bayar yang dikenal jurnal penerimaan (`_journal._common.resolve_receipt_target`: qris/card/ewallet).
AR_RECEIPT_METHODS = ("bank_transfer", "transfer", "cash", "giro", "virtual_account", "qris", "card", "ewallet", "other")

ArReceiptMethod = _choice(*AR_RECEIPT_METHODS)
DpMethod = _choice(*DP_PAYMENT_METHODS)                      # models.reservation.DP_PAYMENT_METHODS
GoodsOrService = _choice("barang", "jasa")                   # tax_rules_id.CORETAX_OPT
Settlement = _choice("offset", "refund")                     # credit_note_service.SETTLEMENTS
SalesTaxType = _choice("pb1", "ppn")
WhType = _choice("pph23", "pph42")                           # payment_service._withholding_fields
Direction = _choice("in", "out")
VoucherPurpose = _choice("marketing", "customer_comp", "staff", "replacement")   # _hr/voucher.issue_vouchers


class BodyIn(BaseModel):
    """Dasar body route uang: field tak dikenal ditolak; teks dipangkas."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    def to_payload(self) -> dict:
        """Dict untuk service: hanya field yang dikirim & bukan null (default service tetap berlaku)."""
        return self.model_dump(exclude_unset=True, exclude_none=True)


class _Loose(BaseModel):
    """Sub-objek buatan server (usulan AI) — field lain dibuang, tidak disimpan."""
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class _IdemIn(BodyIn):
    """Kunci idempotensi lewat body (selain header `Idempotency-Key`), lihat `core/idempotency.py`."""
    idempotency_key: Optional[IdemKey] = None
    client_request_id: Optional[IdemKey] = None


# ───────────────────────────── AR (piutang) ─────────────────────────────

class ArInvoiceLineIn(BodyIn):
    description: Optional[Text] = None
    qty: Qty
    unit_price: Money
    discount: Optional[Money] = None
    include_ppn: Optional[bool] = Field(None, strict=True)
    ppn_rate: Optional[Rate] = None          # dikirim form lama; tarif final dari Profil Pajak (P1-1)
    goods_or_service: GoodsOrService = None

    @model_validator(mode="after")
    def _discount_le_gross(self):
        if self.discount and self.discount > round(self.qty * self.unit_price, 2) + 0.005:
            raise PydanticCustomError("discount_gt_gross", "Diskon melebihi qty × harga baris")
        return self


class _ArBuyerIn(BodyIn):
    customer_name: Optional[Short] = None
    customer_npwp: Optional[Short] = None
    customer_address: Optional[Text] = None
    customer_nik: Optional[Short] = None
    customer_passport: Optional[Short] = None
    customer_nitku: Optional[Short] = None
    customer_email: Optional[Short] = None
    # Teks bebas (bukan enum): disalin dari master pelanggan yang channel-nya bebas (impor/API) — models.ar.AR_CHANNELS
    # hanya saran UI. Hanya untuk filter/label, tidak memengaruhi jurnal.
    channel: Optional[Short] = None
    invoice_date: OptDate = None
    due_date: OptDate = None
    outlet_id: Optional[Id] = None
    notes: Optional[Text] = None


class ArInvoiceCreateIn(_ArBuyerIn):
    """POST /api/ar/invoices."""
    invoice_no: Optional[Code] = None
    customer_id: Optional[Id] = None
    credit_terms_days: Optional[Days] = None
    auto_post: Optional[bool] = Field(None, strict=True)
    lines: list[ArInvoiceLineIn] = Field(min_length=1, max_length=500)


class ArInvoiceUpdateIn(_ArBuyerIn):
    """PUT /api/ar/invoices/{id} (draft). Nomor invoice tidak bisa diubah."""
    lines: Optional[list[ArInvoiceLineIn]] = Field(None, min_length=1, max_length=500)


class ArInvoiceSendIn(BodyIn):
    """POST /api/ar/invoices/{id}/send — draf yang dilihat pengirimnya; isinya sudah lain → 409 (M-473)."""
    version: Optional[int] = Field(None, ge=0, description="`draft_version` invoice yang dilihat pengirim (tidak ada = 0)")
    total_amount: Optional[Money] = Field(None, description="`total_amount` invoice yang dilihat pengirim")


class ArReceiptIn(_IdemIn):
    """POST /api/ar/invoices/{id}/receipt. Akun debit = metode bayar (`payment_method_id` master, atau tipe
    `payment_method`) lewat `_journal._common.resolve_receipt_target` (P3/F2 temuan a)."""
    receipt_date: OptDate = None
    amount: PosMoney
    payment_method: ArReceiptMethod = None
    payment_method_id: Optional[Id] = None
    reference: Optional[Code] = None
    bank_account_id: Optional[Id] = None
    notes: Optional[Text] = None


class ArWriteOffIn(BodyIn):
    """POST /api/ar/invoices/{id}/write-off."""
    reason: ReqText
    write_off_date: OptDate = None


class _ArCustomerFieldsIn(BodyIn):
    # Teks bebas seperti `_ArBuyerIn.channel` (models.ar.AR_CHANNELS hanya saran UI).
    channel: Optional[Short] = None
    npwp: Optional[Short] = None
    nik: Optional[Short] = None
    passport: Optional[Short] = None
    nitku: Optional[Short] = None
    address: Optional[Text] = None
    contact_person: Optional[Short] = None
    phone: Optional[Short] = None
    email: Optional[Short] = None
    credit_terms_days: Optional[Days] = None
    notes: Optional[Text] = None


class ArCustomerCreateIn(_ArCustomerFieldsIn):
    """POST /api/ar/customers (ARInvoiceDialogs CustomerCreateDialog)."""
    name: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]


class ArCustomerUpdateIn(_ArCustomerFieldsIn):
    """PUT /api/ar/customers/{id} (CustomerEditDialog) — field yang dikirim saja yang diubah."""
    name: Optional[Short] = None


class ArReminderIn(BodyIn):
    """POST /api/ar/invoices/{id}/remind (ReminderDialog) — kanal `services/_ar/reminder.py`."""
    channel: _choice("email", "telegram", "both") = None


# ───────────────────────────── Nota kredit/debit & refund ─────────────────────────────

class DebitNoteLineIn(BodyIn):
    line_index: Index
    qty: Qty


class CreditNoteIn(BodyIn):
    """POST /api/finance/credit-notes — credit note AR, retur/debit note AP, refund penjualan (KINDS di service)."""
    kind: Literal["ar_credit_note", "ap_debit_note", "sales_refund"]
    reason: ReqText
    date: OptDate = None
    settlement: Settlement = None
    amount: Optional[Money] = None
    refund_account_id: Optional[Id] = None
    invoice_id: Optional[Id] = None
    ap_id: Optional[Id] = None
    gr_id: Optional[Id] = None
    lines: Optional[list[DebitNoteLineIn]] = Field(None, max_length=500)
    outlet_id: Optional[Id] = None
    daily_sales_id: Optional[Id] = None
    sales_date: OptDate = None
    tax_amount: Optional[Money] = None
    tax_type: SalesTaxType = None
    counterparty: Optional[Short] = None
    payment_channel: Optional[Short] = None
    attachment_ids: Optional[list[ReqId]] = Field(None, max_length=10)
    post_now: Optional[bool] = Field(None, strict=True)
    low_funds_reason: Optional[Text] = None          # M-019, bila langsung diposting dan saldo rekening kurang
    submit: Optional[bool] = Field(None, strict=True)


# ───────────────────────────── AP: GR (tagihan vendor) & Payment ─────────────────────────────

class GoodsReceiptLineIn(BodyIn):
    po_line_index: Optional[Index] = None
    item_id: Optional[Id] = None
    item_name: Optional[Short] = None
    qty_ordered: Optional[NonNegQty] = None
    qty_received: Optional[NonNegQty] = None
    unit: Optional[Short] = None
    unit_cost: Optional[Money] = None
    invoice_unit_cost: Optional[Money] = None
    condition_note: Optional[Text] = None
    qty_rejected: Optional[NonNegQty] = None
    reject_reason: Optional[Short] = None         # kosakata GR_REJECT_REASONS dicek service
    photo_id: Optional[Id] = None
    # L-48 / ADR-0013: wajib untuk item `track_batch` / `track_expiry` (dicek service per master item)
    batch_no: Optional[Code] = None
    expiry_date: OptDate = Field(None, description="Tanggal kedaluwarsa YYYY-MM-DD (kosong = tidak ada)")


class GoodsReceiptIn(BodyIn):
    """POST /api/procurement/grs — penerimaan barang + invoice vendor (hutang)."""
    po_id: Optional[Id] = None
    vendor_id: ReqId
    outlet_id: ReqId
    receive_date: OptDate = None
    invoice_no: Optional[Code] = None
    invoice_date: OptDate = None
    invoice_url: Optional[Url] = None
    invoice_total: Optional[Money] = None
    tax_rate: Optional[Percent] = None           # 11 atau 0.11 — `procurement_service.tax_fraction`; dari PO: tarif PO
    payment_terms_days: Optional[Days] = None
    notes: Optional[Text] = None
    lines: list[GoodsReceiptLineIn] = Field(min_length=1, max_length=500)

    @field_validator("lines")
    @classmethod
    def _some_qty(cls, lines, info):
        """M-161: baris PO tanpa qty = barang belum datang (dilewati service); tanpa PO setiap baris harus berisi."""
        empty = [i for i, ln in enumerate(lines, 1) if not ((ln.qty_received or 0) > 0 or (ln.qty_rejected or 0) > 0)]
        if len(empty) == len(lines):
            raise PydanticCustomError("qty_zero", "Isi qty diterima atau qty ditolak minimal untuk satu barang")
        if empty and not info.data.get("po_id"):
            raise PydanticCustomError("qty_zero", "Baris {row}: qty diterima (atau qty ditolak) harus lebih dari 0",
                                      {"row": empty[0]})
        return lines


class _PaymentFieldsIn(BodyIn):
    payee_id: Optional[Id] = None
    payee_text: Optional[Short] = None
    description: Optional[Text] = None
    gl_debit_id: Optional[Id] = None
    bank_account_id: Optional[Id] = None
    payment_method_id: Optional[Id] = None
    request_date: OptDate = None
    invoice_no: Optional[Code] = None
    invoice_date: OptDate = None
    gr_id: Optional[Id] = None
    ap_ledger_id: Optional[Id] = None
    notes: Optional[Text] = None
    attachments: Optional[list[ReqId]] = Field(None, max_length=20)
    outlet_id: Optional[Id] = None                                    # M-018: toko penanggung biaya; "" = Pusat


class PaymentCreateIn(_PaymentFieldsIn):
    """POST /api/finance/payments."""
    payee_type: Literal["vendor", "employee", "other"]     # payment_service.ALLOWED_PAYEE_TYPES
    amount: PosMoney
    tax_detail_id: Optional[Id] = None
    wh_type: WhType = None
    wh_subtype: Optional[Short] = Field(None, validate_default=True)   # kode dari GET /api/tax/types?date=…
    wh_rate: Optional[Percent] = None
    wh_amount: Optional[Money] = None
    wh_coa_id: Optional[Id] = None

    @field_validator("wh_subtype")
    @classmethod
    def _subtype_with_type(cls, v, info):
        """PPh dipotong wajib berjenis objek (KOP e-Bupot & tarif bergantung padanya) — sah/berlakunya kode dan tarif
        diperiksa service (`tax_service.withholding_issue`)."""
        if info.data.get("wh_type") and not v:
            raise PydanticCustomError("wh_subtype_required", "Pilih jenis objek PPh (wh_subtype), atau kosongkan "
                                                             "Jenis PPh bila tidak dipotong")
        return v


class PaymentUpdateIn(_PaymentFieldsIn):
    """PATCH /api/finance/payments/{id} (draft) — kirim hanya field yang diubah."""
    amount: Optional[PosMoney] = None


class PaymentMarkPaidIn(BodyIn):
    """POST /api/finance/payments/{id}/mark-paid."""
    payment_date: OptDate = None
    payment_ref: Optional[Code] = None
    bank_account_id: Optional[Id] = None
    low_funds_reason: Optional[Text] = None


class PaymentRunCreateIn(BodyIn):
    """POST /api/finance/payment-runs."""
    payment_date: IsoDate
    bank_account_id: ReqId
    pay_ids: list[ReqId] = Field(min_length=1, max_length=500)
    notes: Optional[Text] = None


class PaymentRunUpdateIn(BodyIn):
    """PATCH /api/finance/payment-runs/{id} (draft)."""
    payment_date: OptDate = None
    bank_account_id: Optional[ReqId] = None
    pay_ids: Optional[list[ReqId]] = Field(None, min_length=1, max_length=500)
    notes: Optional[Text] = None


class PaymentRunPostIn(BodyIn):
    """POST /api/finance/payment-runs/{id}/post (PaymentRunDetail mengirim `{}`)."""
    notes: Optional[Text] = None
    low_funds_reason: Optional[Text] = None


class NoteIn(BodyIn):
    """Body aksi setujui berketerangan: Payment (PaymentDetail `{note}`), nota kredit/debit (`{}` / `{note}`)."""
    note: Optional[Text] = None


ScheduleDay = Annotated[int, Field(strict=True, ge=1, le=28)]
TemplatePayeeType = _choice("vendor", "employee", "other")          # payment_service.ALLOWED_PAYEE_TYPES
TemplateWhType = _choice("pph21", "pph23", "pph42")                # payment_run_templates._validate_and_build_items


class PaymentRunTemplateItemIn(BodyIn):
    """Item template (PaymentRunTemplateDetail mengirim ulang item tersimpan: field turunan server — kode/nama COA,
    satuan tarif — diterima lalu diabaikan; service membangun ulang dari master)."""
    id: Optional[Id] = None
    payee_type: TemplatePayeeType = None
    payee_id: Annotated[Optional[Id], BeforeValidator(_blank_none)] = None
    payee_name: Optional[Short] = None
    amount: PosMoney
    description: Optional[Text] = None
    gl_debit_id: Optional[Id] = None
    wh_type: TemplateWhType = None
    wh_subtype: Optional[Short] = None
    wh_rate: Optional[Percent] = None                                 # PERSEN 0–100 (P0-6)
    wh_coa_id: Annotated[Optional[Id], BeforeValidator(_blank_none)] = None
    outlet_id: Annotated[Optional[Id], BeforeValidator(_blank_none)] = None   # M-018: toko; kosong = Pusat
    outlet_name: Optional[Short] = None                               # turunan server — diabaikan
    gl_debit_code: Optional[Short] = None                             # turunan server — diabaikan
    gl_debit_name: Optional[Short] = None                             # turunan server — diabaikan
    wh_rate_unit: Optional[Literal["percent"]] = None                 # turunan server — diabaikan


class _PaymentRunTemplateFieldsIn(BodyIn):
    description: Optional[Text] = None
    bank_account_id: Optional[Id] = None
    schedule_day: Optional[ScheduleDay] = None
    auto_approve: Optional[bool] = Field(None, strict=True)          # diabaikan: P0-17 selalu lewat persetujuan
    items: Optional[list[PaymentRunTemplateItemIn]] = Field(None, max_length=500)


class PaymentRunTemplateCreateIn(_PaymentRunTemplateFieldsIn):
    """POST /api/finance/payment-run-templates (PaymentRunTemplateList)."""
    name: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]


class PaymentRunTemplateUpdateIn(_PaymentRunTemplateFieldsIn):
    """PATCH /api/finance/payment-run-templates/{id} — kirim hanya field yang diubah (`{items}` dari halaman detail)."""
    name: Optional[Short] = None


class PaymentRunTemplateApplyIn(BodyIn):
    """POST /api/finance/payment-run-templates/{id}/apply — `again: true` = sadar membuat Payment kedua di bulan yang sama."""
    payment_date: IsoDate
    again: Optional[bool] = Field(None, strict=True)
    notes: Optional[Text] = None


# ───────────────────────────── Jurnal manual ─────────────────────────────

class JournalLineIn(BodyIn):
    coa_id: ReqId
    dr: Money = 0.0
    cr: Money = 0.0
    memo: Optional[Text] = None
    dim_outlet: Optional[Id] = None
    dim_brand: Optional[Id] = None
    dim_vendor: Optional[Id] = None
    dim_employee: Optional[Id] = None

    @model_validator(mode="after")
    def _dr_xor_cr(self):
        if (self.dr > 0) == (self.cr > 0):
            raise PydanticCustomError("dr_xor_cr", "Setiap baris harus berisi debit ATAU kredit bernilai positif")
        return self


class JournalReferenceIn(_Loose):
    vendor: Optional[Short] = None
    receipt_no: Optional[Code] = None
    total: Optional[Money] = None
    date: OptDate = None
    image_hash: Optional[Short] = None
    npwp: Optional[Short] = None
    source: Optional[Short] = None


class JournalLearnIn(_Loose):
    pattern: Optional[Short] = None
    coa_id: Optional[Id] = None


class ManualJournalIn(BodyIn):
    """POST /api/finance/journals/manual (juga body `journal` usulan AI struk/tutup buku apa adanya)."""
    entry_date: OptDate = None
    description: Optional[Text] = None
    outlet_id: Optional[Id] = None
    vendor_id: Optional[Id] = None
    lines: list[JournalLineIn] = Field(min_length=2, max_length=200)
    attachment_ids: Optional[list[ReqId]] = Field(None, max_length=20)
    reference: Optional[JournalReferenceIn] = None
    learn: Optional[JournalLearnIn] = None
    auto_reverse: Optional[bool] = Field(None, strict=True)
    allow_duplicate_evidence: Optional[bool] = Field(None, strict=True)
    # P3 / L-42 (A1-15): true = ajukan (diposting pengguna lain); tanpa izin finance.sod.override posting langsung → 403
    submit: Optional[bool] = Field(None, strict=True)


class ReasonIn(BodyIn):
    """Body aksi berasalan: pembalikan JE, tutup/kunci/buka periode, tolak pengajuan jurnal. Wajib-tidaknya alasan
    dicek service (buka kunci periode & tolak pengajuan wajib)."""
    reason: Optional[Text] = None


class RecurringJournalIn(BodyIn):
    """POST/PATCH /api/finance/recurring-journals — template jurnal berulang (aturan baris = JE manual, dicek service).
    PATCH: kirim hanya field yang diubah; `null` mengosongkan (end_date/max_runs/outlet_id) — karena itu `to_payload`
    tetap meneruskan null yang dikirim eksplisit."""
    name: Optional[Short] = None
    description: Optional[Text] = None
    lines: Optional[list[JournalLineIn]] = Field(None, min_length=2, max_length=200)
    frequency: _choice("monthly", "quarterly", "yearly") = None     # recurring_journal_service.FREQUENCIES
    day: Optional[Annotated[int, Field(strict=True, ge=0, le=28)]] = None
    start_date: OptDate = None
    end_date: OptDate = None
    max_runs: Optional[Annotated[int, Field(strict=True, ge=0, le=1200)]] = None
    outlet_id: Optional[Id] = None
    auto_reverse: Optional[bool] = Field(None, strict=True)

    def to_payload(self) -> dict:
        return self.model_dump(exclude_unset=True)


class RecurringDecisionIn(BodyIn):
    """POST /api/finance/recurring-journals/{tid}/approve | /reject. `rev` = content_rev templat yang dilihat penyetuju
    (isi yang berubah sesudahnya → 409); `reason` wajib untuk reject (dicek service)."""
    rev: Optional[Annotated[int, Field(strict=True, ge=0)]] = None
    reason: Optional[Text] = None


# ───────────────────────────── Aset tetap ─────────────────────────────

_ASSET_CATEGORIES = ("LAND", "BLDG", "VEH", "MACH", "FURN", "IT", "INTANG", "OTHER")   # models.fixed_asset.ASSET_CATEGORIES
_PERIOD_RX = r"^\d{4}-(0[1-9]|1[0-2])$"


# dibayar kas/bank · belum dibayar (hutang) · saldo awal · jurnalnya sudah ada di dokumen lain
_ACQUISITION_METHODS = ("paid", "payable", "opening", "recorded")


class AssetCreateIn(BodyIn):
    """POST /api/assets (FixedAssetList). `acquisition_credit_id` = akun lawan jurnal perolehan (bank/hutang/saldo awal);
    diisi → aset dan JE perolehan (Dr akun aset / Cr akun lawan) dibuat dalam satu transaksi."""
    name: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]
    category: _choice(*_ASSET_CATEGORIES) = None
    asset_code: Optional[Code] = None
    purchase_date: IsoDate
    purchase_cost: PosMoney
    salvage_value: Optional[Money] = None
    useful_life_years: Optional[Annotated[int, Field(strict=True, ge=0, le=100)]] = None
    dep_method: _choice("straight_line", "declining_balance", "sum_of_years_digits") = None   # DEP_METHODS
    outlet_id: Optional[Id] = None
    location: Optional[Short] = None
    vendor_id: Optional[Id] = None
    invoice_no: Optional[Code] = None
    purchase_payment_id: Optional[Id] = None
    coa_asset_id: Optional[Id] = None
    coa_accum_dep_id: Optional[Id] = None
    coa_dep_exp_id: Optional[Id] = None
    acquisition_method: _choice(*_ACQUISITION_METHODS) = None
    acquisition_credit_id: Optional[Id] = None
    notes: Optional[Text] = None

    @model_validator(mode="after")
    def _salvage_lt_cost(self):
        if self.salvage_value and self.salvage_value >= self.purchase_cost:
            raise PydanticCustomError("salvage_ge_cost", "Nilai residu harus lebih kecil dari harga perolehan")
        return self


class AssetAcquisitionIn(BodyIn):
    """POST /api/assets/{id}/acquisition — catat perolehan aset yang tersimpan tanpa jurnal. `acquisition_credit_id` wajib
    kecuali `recorded`; `entry_date` kosong = tanggal perolehan aset."""
    acquisition_method: Literal["paid", "payable", "opening", "recorded"]
    acquisition_credit_id: Optional[Id] = None
    entry_date: Optional[IsoDate] = None


class AssetUpdateIn(BodyIn):
    """PUT /api/assets/{id} — metadata saja (nilai/akun berubah lewat penyusutan/revaluasi/pelepasan)."""
    name: Optional[Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1,
                                                    max_length=200)]] = None
    location: Optional[Short] = None
    outlet_id: Optional[Id] = None
    notes: Optional[Text] = None
    vendor_id: Optional[Id] = None
    invoice_no: Optional[Code] = None


class DepreciationPostIn(BodyIn):
    """POST /api/assets/depreciation/post & /api/assets/{id}/depreciation/post."""
    period: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, pattern=_PERIOD_RX)]


class AssetDisposeIn(BodyIn):
    """POST /api/assets/{id}/dispose — `disposal_amount` = nama lama `disposal_proceeds`."""
    disposal_date: OptDate = None
    disposal_proceeds: Optional[Money] = None
    disposal_amount: Optional[Money] = None
    bank_account_id: Optional[Id] = None
    notes: Optional[Text] = None


class AssetRevalueIn(BodyIn):
    """POST /api/assets/{id}/revalue — `new_cost` = nama lama `new_fair_value`; > 0 dicek service."""
    revaluation_date: OptDate = None
    new_fair_value: Optional[Money] = None
    new_cost: Optional[Money] = None
    notes: Optional[Text] = None


# ───────────────────────────── Pemetaan akun (GL mapping) ─────────────────────────────

MappingKey = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=80)]


class GlMappingSaveIn(BodyIn):
    """PUT /api/finance/gl-mapping. `mapping` = setelan kunci → akun: satu-satunya field bebas-kunci, dibatasi (kunci
    teks ≤ 80, nilai id akun atau null = kosongkan, ≤ 300 entri); kunci dikenal & jenis akun dicek
    `gl_mapping_admin.save_mapping`."""
    mapping: dict[MappingKey, Optional[Id]] = Field(min_length=1, max_length=300)


class PettyCashCategoryIn(BodyIn):
    id: Optional[Id] = None          # kosong = kategori baru
    name: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=60)]
    gl_account_id: ReqId
    active: Optional[bool] = Field(None, strict=True)


class PettyCashCategoriesIn(BodyIn):
    """PUT /api/finance/gl-mapping/petty-cash-categories (M-240)."""
    categories: list[PettyCashCategoryIn] = Field(min_length=1, max_length=60)


class GlMappingAutofillIn(BodyIn):
    """POST /api/finance/gl-mapping/autofill — `apply: false` = pratinjau."""
    apply: Optional[bool] = Field(None, strict=True)


# ───────────────────────────── Kas & bank, kas kecil, pembelian mendesak ─────────────────────────────

class VoucherLineIn(BodyIn):
    coa_id: ReqId
    amount: PosMoney
    memo: Optional[Short] = None
    outlet_id: Optional[Id] = None


class VoucherSourceIn(BodyIn):
    type: Literal["reimbursement"]
    id: ReqId


class CashVoucherIn(_IdemIn):
    """POST /api/finance/cash-bank/vouchers — BKM/BKK/BBM/BBK."""
    direction: Literal["in", "out"]
    account_id: ReqId
    date: OptDate = None
    counterparty: Optional[Short] = None
    description: Optional[Text] = None
    lines: list[VoucherLineIn] = Field(min_length=1, max_length=100)
    attachment_ids: Optional[list[ReqId]] = Field(None, max_length=10)
    source: Optional[VoucherSourceIn] = None
    outlet_id: Optional[Id] = None
    post_now: Optional[bool] = Field(None, strict=True)
    low_funds_reason: Optional[Text] = None          # M-019, bila langsung diposting dan saldo rekening kurang
    submit: Optional[bool] = Field(None, strict=True)

    def to_payload(self) -> dict:
        """`outlet_id: null` yang dikirim = "Pusat" (M-018); tidak dikirim = bawaan service (toko rekening)."""
        out = super().to_payload()
        return {**out, "outlet_id": self.outlet_id or None} if "outlet_id" in self.model_fields_set else out


class FundTransferIn(BodyIn):
    """POST /api/finance/cash-bank/transfers — pemindahan dana antar rekening."""
    from_account_id: ReqId
    to_account_id: ReqId
    amount: PosMoney
    fee: Optional[Money] = None
    date: OptDate = None
    description: Optional[Text] = None
    reference: Optional[Code] = None
    outlet_id: Optional[Id] = None      # toko yang menyetor (M-006); kosong = tidak ditentukan
    post_now: Optional[bool] = Field(None, strict=True)
    low_funds_reason: Optional[Text] = None          # M-019, bila langsung diposting dan saldo rekening kurang


class CashBalanceIn(BodyIn):
    """POST /api/finance/cash/accounts/{id}/balance — catat saldo (posisi kas)."""
    balance: Money
    source: Optional[Short] = None
    notes: Optional[Text] = None
    attachment_id: Optional[Id] = None
    recorded_at: Deadline = None


class PettyCashIn(_IdemIn):
    """POST /api/outlet/petty-cash — pembelian / isi ulang / penyesuaian kas kecil."""
    outlet_id: ReqId
    txn_date: IsoDate
    type: Literal["purchase", "replenish", "adjustment"]
    amount: PosMoney
    direction: Direction = None
    description: Optional[Text] = None
    item_text: Optional[Short] = None
    item_id: Optional[Id] = None
    vendor_text: Optional[Short] = None
    vendor_id: Optional[Id] = None
    category_id: Optional[Id] = None       # wajib untuk purchase: kategori dari GET /outlet/petty-cash/form-info (M-240)
    gl_account_id: Optional[Id] = None     # hanya supaya klien lama mendapat pesan jelas; akun selalu dari kategori
    receipt_url: Optional[Url] = None
    notes: Optional[Text] = None


class UrgentItemIn(BodyIn):
    item_id: Optional[Id] = None
    name: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]
    qty: Qty
    unit: Optional[Short] = None
    cost: Optional[Money] = None
    unit_price: Optional[Money] = None
    total: PosMoney
    gl_account_id: Optional[Id] = None


class UrgentPurchaseIn(_IdemIn):
    """POST /api/outlet/urgent-purchases."""
    outlet_id: ReqId
    purchase_date: IsoDate
    vendor_id: Optional[Id] = None
    vendor_text: Optional[Short] = None
    items: list[UrgentItemIn] = Field(min_length=1, max_length=200)
    payment_method_id: Optional[Id] = None
    paid_by: Optional[Short] = None
    receipt_url: Optional[Url] = None
    notes: Optional[Text] = None
    forecast_guard_reason: Optional[Text] = None
    suggested_gl_id: Optional[Id] = None
    suggested_gl_code: Optional[Short] = None
    suggested_cost_center_outlet_id: Optional[Id] = None


class UrgentItemAccountIn(BodyIn):
    index: Annotated[int, Field(strict=True, ge=0, lt=200)]      # urutan barang di dokumen (mulai 0)
    gl_account_id: ReqId


class UrgentPurchaseApproveIn(BodyIn):
    """POST …/urgent-purchases/{id}/approve — opsional: akun GL yang dipilih penyetuju per barang (M-247)."""
    item_accounts: Optional[list[UrgentItemAccountIn]] = Field(default=None, max_length=200)


class NoteIn(BodyIn):
    """POST …/cash-bank/vouchers|transfers/{id}/approve — catatan persetujuan opsional (P3 / G9). `reason` diterima
    sebagai nama lain `note` (klien/tes memakai satu body untuk approve/reject/void)."""
    note: Optional[Text] = None
    reason: Optional[Text] = None

    @property
    def text(self) -> Optional[str]:
        return self.note or self.reason


class MoneyOutApproveIn(NoteIn):
    """Setujui dokumen yang mengeluarkan uang: Payment, voucher, pemindahan dana, nota refund. `low_funds_reason` = alasan
    tetap dilanjutkan walau saldo buku rekening kurang (M-019; tanpa alasan → 409 INSUFFICIENT_FUNDS)."""
    low_funds_reason: Optional[Text] = None


class ReconBulkAcceptIn(BodyIn):
    """POST /api/finance/bank-recon/sessions/{id}/bulk-auto-accept — ambang skor 0–1 (kosong = 0,75)."""
    min_score: Optional[Annotated[float, Field(ge=0, le=1, **_NUM)]] = None


class ApplyRulesIn(BodyIn):
    """POST /api/finance/bank-recon/sessions/{id}/apply-rules — `dry_run: true` = pratinjau tanpa jurnal."""
    dry_run: Optional[bool] = Field(None, strict=True)


# ───────────────────────────── Penjualan harian (B-11) ─────────────────────────────

_FORM_NUM_RX = re.compile(r"^\+?\d+(\.\d+)?$")


def _form_number(v):
    """Angka dari form Daily Sales: `<input type=number>` mengirim TEKS (`e.target.value`). B-11 (audit 2026-12-12): dulu
    teks itu tersimpan apa adanya (`revenue_buckets[].amount = "250000"`) dan `$sum` MongoDB mengabaikannya (dasar
    insentif kurang). Kini teks angka kanonik dinormalkan ke angka, teks kosong = 0; teks lain ("Rp 250.000", "1e5")
    → 422."""
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return 0
        if not _FORM_NUM_RX.match(s):
            raise PydanticCustomError("number_text", "Harus angka (mis. 250000 atau 250000.50), bukan {value}",
                                      {"value": s[:40]})
        d = Decimal(s)
        return int(d) if d == d.to_integral_value() else float(d)
    return v


def _form_int(v):
    v = _form_number(v)
    return int(v) if isinstance(v, float) and v.is_integer() else v


FormMoney = Annotated[float, BeforeValidator(_form_number), Field(ge=0, le=MONEY_MAX, **_NUM), AfterValidator(_sen)]
_Key = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=50)]


class SalesChannelIn(BodyIn):
    channel: _Key
    label: Optional[Short] = None
    gross: Optional[FormMoney] = None
    discount: Optional[FormMoney] = None
    net: Optional[FormMoney] = None
    amount: Optional[FormMoney] = None            # bentuk lama (seed ledger) — dimuat ulang form apa adanya


class SalesBucketIn(BodyIn):
    bucket: Optional[_Key] = None
    bucket_id: Optional[Id] = None
    label: Optional[Short] = None
    amount: Optional[FormMoney] = None


class SalesPaymentIn(BodyIn):
    payment_method_id: Optional[Id] = None        # wajib & harus dikenal bila nominal > 0 (dicek service)
    payment_method_name: Optional[Short] = None
    amount: Optional[FormMoney] = None


class DailySalesDraftIn(BodyIn):
    """POST /api/outlet/daily-sales/draft (DailySalesFormPkg, Impor Cerdas lewat service, petunjuk agen). B-11: dulu
    `dict` mentah. `brand_id` (dari master toko, POS-26), `voucher_discount_amount` (dihitung server, FIN-03) &
    `grand_total` diterima agar klien lama tetap lolos tetapi diabaikan service. `voucher_meta` = cuplikan hasil cek voucher (bebas bentuk,
    dibatasi `FreeDict`, hanya ditampilkan ulang)."""
    outlet_id: ReqId
    sales_date: IsoDate
    brand_id: Optional[Id] = None
    channels: Optional[list[SalesChannelIn]] = Field(None, max_length=50)
    revenue_buckets: Optional[list[SalesBucketIn]] = Field(None, max_length=50)
    payment_breakdown: Optional[list[SalesPaymentIn]] = Field(None, max_length=50)
    service_charge: Optional[FormMoney] = None
    tax_amount: Optional[FormMoney] = None
    transaction_count: Optional[Annotated[int, BeforeValidator(_form_int), Field(strict=True, ge=0, le=10_000_000)]] = None
    notes: Optional[Text] = None
    customer_phone: Optional[Short] = None
    voucher_code: Optional[Short] = None
    voucher_discount_amount: Optional[FormMoney] = None
    voucher_meta: Optional[FreeDict] = None
    grand_total: Optional[FormMoney] = None       # diabaikan: dihitung server (`_calc_grand_total`)
    # Dua perangkat pada hari yang sama: tanda pengenal formulir + versi (`updated_at`) laporan yang sedang diubah
    draft_ref: Optional[Id] = None
    base_version: Optional[Short] = None


class DailySalesSubmitIn(BodyIn):
    """POST /api/outlet/daily-sales/{id}/submit. `grand_total` = nominal yang tampil di layar pengaju (M-460; berbeda
    dengan yang tersimpan → 409). `no_sales` = pernyataan sadar toko tutup / tidak ada penjualan (M-461)."""
    grand_total: Optional[FormMoney] = None
    no_sales: Optional[bool] = Field(None, strict=True)
    no_sales_reason: Optional[Text] = None


# ───────────────────────────── SDM: kasbon & voucher ─────────────────────────────

class AdvanceCreateIn(BodyIn):
    """POST /api/hr/advances — kasbon karyawan (draft)."""
    employee_id: ReqId
    outlet_id: Optional[Id] = None
    principal: PosMoney
    terms_months: Optional[Annotated[int, Field(strict=True, ge=1, le=24)]] = None
    advance_date: OptDate = None
    payment_method_id: Optional[Id] = None      # tidak dipakai lagi: rekeningnya dipilih keuangan saat mencairkan (M-357)
    reason: Optional[Text] = None
    notes: Optional[Text] = None


class AdvanceDisburseIn(BodyIn):
    """POST /api/hr/advances/{id}/disburse — keuangan menandai kasbon dibayar. `low_funds_reason` = alasan tetap membayar
    walau saldo buku rekening kurang (M-019)."""
    bank_account_id: ReqId
    payment_date: OptDate = None
    payment_ref: Optional[Short] = None
    low_funds_reason: Optional[Text] = None


class VoucherIssueIn(BodyIn):
    """POST /api/hr/vouchers/issue — batch voucher (nilai = kewajiban/beban)."""
    qty: Annotated[int, Field(strict=True, ge=1, le=1000)]
    value: PosMoney
    purpose: VoucherPurpose = None
    prefix: Optional[Annotated[str, StringConstraints(strict=True, strip_whitespace=True,
                                                      pattern=r"^[A-Za-z0-9]{0,10}$")]] = None
    issue_date: OptDate = None
    expire_date: OptDate = None
    outlet_id: Optional[Id] = None
    issued_to: Optional[Short] = None
    post_journal: Optional[bool] = Field(None, strict=True)
    notes: Optional[Text] = None


class VoucherRedeemIn(BodyIn):
    """POST /api/hr/vouchers/{code}/redeem — `amount` 0/kosong = senilai voucher."""
    amount: Optional[Money] = None
    outlet_id: Optional[Id] = None
    ref: Optional[Code] = None


# ───────────────────────────── Persediaan: transfer antar toko ─────────────────────────────

class StockTransferLineIn(BodyIn):
    item_id: ReqId
    item_name: Optional[Short] = None
    qty: Qty
    unit: Optional[Short] = None


class StockTransferIn(BodyIn):
    """POST /api/inventory/transfers (draft)."""
    from_outlet_id: ReqId
    to_outlet_id: ReqId
    transfer_date: OptDate = None
    notes: Optional[Text] = None
    lines: list[StockTransferLineIn] = Field(min_length=1, max_length=500)


class StockTransferReceiveLineIn(BodyIn):
    line_index: Optional[Index] = None
    item_id: Optional[Id] = None
    qty_received: NonNegQty                       # 0 = seluruh baris susut/hilang di jalan (dicatat & dijurnal)


class StockTransferReceiveIn(BodyIn):
    """POST /api/inventory/transfers/{id}/receive — kosong = diterima penuh; kurang → `shortage_reason` wajib (M-197)."""
    lines: Optional[list[StockTransferReceiveLineIn]] = Field(None, max_length=500)
    notes: Optional[Text] = None
    shortage_reason: Optional[Text] = None


class ShortageFixLineIn(BodyIn):
    line_index: Index
    qty: NonNegQty


class ShortageFixIn(BodyIn):
    """POST /api/inventory/transfers/{id}/shortage/fix — barang kurang yang ketemu di toko tujuan / masih di toko asal."""
    side: Literal["destination", "origin"]
    lines: list[ShortageFixLineIn] = Field(default_factory=list, max_length=500)
    reason: Optional[Text] = None


# ───────────────────────────── Reservasi: DP ─────────────────────────────

class DepositUpdateIn(BodyIn):
    """PATCH /api/reservations/{id}/deposit — transisi DP berjurnal (P1-5)."""
    deposit_status: Literal[tuple(DEPOSIT_STATUSES)]
    deposit_amount: Optional[Money] = None
    dp_payment_method: DpMethod = None
    dp_reference: Optional[Code] = None
    dp_deadline: Deadline = None
    payment_method_id: Optional[Id] = None
    bank_account_id: Optional[Id] = None
    reason: Optional[Text] = None
    sales_date: OptDate = None
    refund_amount: Optional[Money] = Field(
        None, description="P4 — hanya untuk deposit_status 'refunded': nominal DP dikembalikan (rupiah). Kosong = DP "
                          "penuh. Kurang dari DP hanya untuk reservasi batal/no-show; sisanya dibukukan sebagai "
                          "pendapatan lain (biaya pembatalan) di jurnal yang sama.")
    low_funds_reason: Optional[Text] = None          # M-019, bila DP dikembalikan dan saldo rekening kurang
