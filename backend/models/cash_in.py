"""Model body route non-uang Kas & Bank, posisi kas, rekonsiliasi bank & tutup harian milik F3 (P3 / G9).

Dulu `payload: dict` mentah: field asing ikut ke `$set` rekening (mis. `deleted_at`, `current_balance` lewat PATCH),
nominal teks lolos ke `float()`, objek operator Mongo masuk ke field id. Validasi bisnis (kode unik, akun GL aset, arah
aturan, slip setoran, izin reopen) tetap di service — kode galat sama; model hanya menolak bentuk yang salah (422).

PATCH rekening/aturan: hanya field yang dikirim; `null` yang dikirim eksplisit MENGOSONGKAN (form mengirim
`outlet_id: null` = rekening pusat, `min_amount: null` = tanpa batas) — karena itu `to_payload` tidak membuang null.
Pemanggil yang dicek: frontend `CashBankAccounts`, `UpdateBalanceModal`, `BankRecon`, `BankReconRules`, `DailyClose`;
petunjuk agen `body_hints.py` (rekening K&B, aturan rekon); tes `test_p1_scope_data_layer`, `test_scope_authz`,
`test_p1_boundary_validation`, `test_bank_recon`, `test_recurring_recon_rules`.
"""
from typing import Annotated, Literal, Optional

from pydantic import Field, StringConstraints

from models.money_in import BodyIn, Code, Id, IsoDate, Money, OptDate, ReqId, Short, Text, _choice

_Name = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]


class _PatchIn(BodyIn):
    def to_payload(self) -> dict:
        return self.model_dump(exclude_unset=True)


class BankAccountIn(_PatchIn):
    """POST/PATCH /api/finance/cash-bank/accounts — rekening Kas & Bank (`cash_bank_service.save_account`)."""
    code: Optional[Code] = None
    name: Optional[Short] = None
    type: _choice("bank", "cash", "petty_cash", "ewallet") = None      # cash_bank_service.ACCOUNT_TYPES
    bank: Optional[Short] = None
    account_number: Optional[Code] = None
    account_holder: Optional[Short] = None
    currency: Optional[Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=3)]] = None
    gl_account_id: Optional[Id] = None
    outlet_id: Optional[Id] = None
    active: Optional[bool] = Field(None, strict=True)
    notes: Optional[Text] = None


class CashAccountUpdateIn(_PatchIn):
    """PATCH /api/finance/cash/accounts/{id} — rekening posisi kas (`cash_position_service.update_account`). Saldo tidak
    diubah lewat PATCH (pakai POST …/balance: snapshot + audit)."""
    code: Optional[Code] = None
    name: Optional[Short] = None
    type: _choice("bank", "petty_cash", "ewallet", "other") = None     # cash_position_service.VALID_TYPES
    outlet_id: Optional[Id] = None
    brand_id: Optional[Id] = None
    bank_name: Optional[Short] = None
    bank_account_no: Optional[Code] = None
    currency: Optional[Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=3)]] = None
    notes: Optional[Text] = None
    linked_coa_id: Optional[Id] = None
    is_active: Optional[bool] = Field(None, strict=True)


class CashAccountIn(CashAccountUpdateIn):
    """POST /api/finance/cash/accounts (UpdateBalanceModal) — dengan saldo awal."""
    current_balance: Optional[Money] = None
    opening_balance: Optional[Money] = None

    def to_payload(self) -> dict:      # buat baru: null = pakai default service (saldo 0, IDR)
        return BodyIn.to_payload(self)


class ReconMatchIn(BodyIn):
    """POST …/bank-recon/sessions/{id}/rows/{row}/match. `difference_reason` = pengguna menerima selisih nominal; tanpa itu
    pasangan yang nominalnya beda dari mutasi ditolak (`RECON_AMOUNT_DIFFERS`)."""
    target_type: Literal["payment_request", "payment_run", "journal_entry"]
    target_id: ReqId
    difference_reason: Optional[Text] = None


class ReconExceptionIn(BodyIn):
    """POST …/bank-recon/sessions/{id}/rows/{row}/exception."""
    note: Optional[Text] = None


class ReconCommitIn(BodyIn):
    """POST …/bank-recon/sessions/{id}/commit — `reason` wajib bila masih ada mutasi belum cocok tanpa alasan (M-486)."""
    reason: Optional[Text] = None


class ReconRuleIn(_PatchIn):
    """POST/PATCH /api/finance/bank-recon/rules (`_bank_recon.rules.save_rule`). `keywords` = teks "a|b" atau daftar."""
    name: Optional[Short] = None
    keywords: Optional[Text | list[Short]] = None
    direction: _choice("out", "in", "any") = None                      # rules.DIRECTIONS
    coa_id: Optional[Id] = None
    bank_account_id: Optional[Id] = None
    min_amount: Optional[Money] = None
    max_amount: Optional[Money] = None
    memo: Optional[Text] = None
    priority: Optional[Annotated[int, Field(strict=True, ge=0, le=10_000)]] = None
    active: Optional[bool] = Field(None, strict=True)


class DailyCloseSubmitIn(BodyIn):
    """POST /api/outlet/daily-close/submit (DailyClose). `close_date` = nama lama `date`."""
    outlet_id: ReqId
    date: OptDate = None
    close_date: OptDate = None
    deposit_slip_attachment_id: Optional[Id] = None
    notes: Optional[Text] = None


class CashCountLineIn(BodyIn):
    """Satu laci/shift. `opening_float` = uang modal yang ikut terhitung (dikurangkan server)."""
    counted_cash: Money
    opening_float: Optional[Money] = None
    label: Optional[Short] = None
    shift_id: Optional[Id] = None
    terminal_id: Optional[Id] = None


class CashCountIn(BodyIn):
    """POST /api/outlet/daily-close/cash-count (M-228) — hitungan uang tunai di laci."""
    outlet_id: ReqId
    date: IsoDate
    cash_counts: list[CashCountLineIn] = Field(min_length=1, max_length=50)
    reason: Optional[Text] = None
