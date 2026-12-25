"""Batas persetujuan aksi lewat WhatsApp (D3): > Rp10 jt hanya lewat aplikasi — **fail-closed**.

Dulu nominal ditebak dari beberapa nama field di body; yang tidak dikenali dianggap Rp 0 dan lolos (jurnal ber-`dr`/`cr`,
teks angka, dan aksi atas id seperti "setujui PO" yang body-nya kosong). Sekarang setiap route yang boleh disetujui lewat
WA terdaftar eksplisit di salah satu tabel; selain itu → aplikasi:

- `NO_MONEY`    : aksi tanpa nominal uang (boleh lewat WA);
- `BODY_AMOUNT` : nominal seluruhnya ada di body usulan (fungsi per bentuk body);
- `DOC_AMOUNT`  : aksi atas id dokumen → nominal dokumen aslinya (`approval_service.document_amount`).

Nominal yang tidak bisa dipastikan (field kosong/bukan angka, dokumen tidak terbaca) = lewat aplikasi. Route baru otomatis
masuk "lewat aplikasi" sampai didaftarkan. `tests/test_wa_review_fixes.py` memeriksa tabel ini terhadap katalog aksi.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Optional

from core.money import HALF_UP, MoneyError, cents_to_float, to_cents

APPROVE_LIMIT = 10_000_000          # rupiah
PPN_MAX = Decimal("0.12")           # batas atas PPN untuk invoice AR (tarif final dihitung server dari Profil Pajak)

_INTERNAL_ORDER = "order internal toko/dapur — belum mengikat uang (pembelian disetujui terpisah)"
_WORK = "status/isi kerja tanpa nilai uang"
_INFO = "notifikasi, laporan, atau preferensi"

NO_MONEY: dict[tuple[str, str], str] = {
    ("POST", "/api/outlet/kdo"): _INTERNAL_ORDER,
    ("POST", "/api/outlet/bdo"): _INTERNAL_ORDER,
    ("POST", "/api/outlet/fdo"): _INTERNAL_ORDER,
    ("POST", "/api/hr/leaves"): _WORK,
    ("PATCH", "/api/hr/leaves/{leave_id}"): _WORK,
    ("DELETE", "/api/hr/leaves/{leave_id}"): _WORK,
    ("POST", "/api/hr/leaves/{leave_id}/submit"): _WORK,
    ("POST", "/api/hr/leaves/{leave_id}/approve"): _WORK,
    ("POST", "/api/hr/leaves/{leave_id}/reject"): _WORK,
    ("POST", "/api/hr/leaves/{leave_id}/cancel"): _WORK,
    ("POST", "/api/me/overtime"): _WORK,
    ("POST", "/api/me/overtime/{oid}/cancel"): _WORK,
    ("POST", "/api/hr/overtime/{oid}/approve"): _WORK,
    ("POST", "/api/hr/overtime/{oid}/reject"): _WORK,
    ("POST", "/api/hr/job-listings"): _WORK,
    ("PATCH", "/api/hr/job-listings/{job_id}"): _WORK,
    ("PATCH", "/api/hr/applications/{application_id}"): _WORK,
    ("PATCH", "/api/hr/job-applications/{app_id}"): _WORK,
    ("POST", "/api/inventory/opname/start"): _WORK,
    ("POST", "/api/anomalies/scan"): _WORK,
    ("POST", "/api/anomalies/{anomaly_id}/triage"): _WORK,
    ("POST", "/api/ai/audit/run"): _WORK,
    ("POST", "/api/finance/invariants/run"): _WORK,
    ("POST", "/api/finance/periods/{period}/close"): _WORK,
    ("POST", "/api/finance/periods/{period}/lock"): _WORK,
    ("POST", "/api/finance/periods/{period}/unlock"): _WORK,
    ("POST", "/api/reservations/{reservation_id}/notify"): _WORK,
    ("POST", "/api/reservations/{reservation_id}/reschedule"): _WORK,
    ("POST", "/api/ar/invoices/{invoice_id}/pdf"): _INFO,
    ("POST", "/api/ar/invoices/{invoice_id}/remind"): _INFO,
    ("POST", "/api/ai/automations"): _INFO,
    ("PATCH", "/api/ai/automations/{automation_id}"): _INFO,
    ("DELETE", "/api/ai/automations/{automation_id}"): _INFO,
    ("POST", "/api/ai/automations/{automation_id}/run"): _INFO,
    ("POST", "/api/report-schedules"): _INFO,
    ("PUT", "/api/report-schedules/{schedule_id}"): _INFO,
    ("DELETE", "/api/report-schedules/{schedule_id}"): _INFO,
    ("POST", "/api/report-schedules/{schedule_id}/preview"): _INFO,
    ("POST", "/api/report-schedules/{schedule_id}/run-now"): _INFO,
    ("POST", "/api/reports/builder/run"): _INFO,
    ("POST", "/api/reports/builder/run.xlsx"): _INFO,
    ("POST", "/api/reports/saved"): _INFO,
    ("PATCH", "/api/reports/saved/{saved_id}"): _INFO,
    ("DELETE", "/api/reports/saved/{saved_id}"): _INFO,
    ("POST", "/api/owner/digest/send-now"): _INFO,
    ("POST", "/api/owner/digest/subscriptions"): _INFO,
    ("DELETE", "/api/owner/digest/subscriptions/{sub_id}"): _INFO,
    ("POST", "/api/notifications/mark-all-read"): _INFO,
    ("POST", "/api/notifications/{notif_id}/read"): _INFO,
    ("PUT", "/api/preferences/me"): _INFO,
    ("POST", "/api/preferences/dashboard-preset"): _INFO,
}


# ───────────────────────────── nominal di body ─────────────────────────────

class Unsure(Exception):
    """Nominal tidak bisa dipastikan dari data yang ada."""


_PLAIN_NUMBER = re.compile(r"^\d{1,15}(\.\d{1,2})?$")


def _num(v: Any) -> Decimal:
    """Angka JSON atau teks angka polos ("25000000"); teks lain ("25.000.000", "25jt"), bool, kosong, negatif → Unsure."""
    if isinstance(v, str) and _PLAIN_NUMBER.match(v.strip()):
        v = v.strip()
    elif isinstance(v, bool) or not isinstance(v, (int, float)):
        raise Unsure
    try:
        d = Decimal(str(v))
    except ArithmeticError as e:
        raise Unsure from e
    if not d.is_finite() or d < 0:
        raise Unsure
    return d


def _opt(row: dict, key: str) -> Decimal:
    return _num(row[key]) if row.get(key) not in (None, "") else Decimal(0)


def _first(row: dict, keys: tuple[str, ...]) -> Decimal:
    key = next((k for k in keys if row.get(k) not in (None, "")), None)
    if key is None:
        raise Unsure
    return _num(row[key])


def _rows(body: dict, key: str) -> list[dict]:
    rows = body.get(key)
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise Unsure
    return rows


def _frac(rate: Decimal) -> Decimal:
    return rate / 100 if rate > 1 else rate           # "11" (persen) = 0.11 — aturan yang sama dengan create_po


def _field(key: str) -> Callable[[dict], Decimal]:
    return lambda b: _first(b, (key,))


def _fund_transfer(b: dict) -> Decimal:
    return _first(b, ("amount",)) + _opt(b, "fee")


def _journal(b: dict) -> Decimal:
    rows = _rows(b, "lines")
    return max(sum((_opt(r, k) for r in rows for k in keys), Decimal(0)) for keys in (("dr", "debit"), ("cr", "credit")))


def _po(b: dict) -> Decimal:
    if any(_first(r, ("unit_cost",)) == 0 for r in _rows(b, "lines")):      # M-126, sama dengan PR
        raise Unsure
    total = sum(((_first(r, ("qty",)) * _first(r, ("unit_cost",)) - _opt(r, "discount")) * (1 + _frac(_opt(r, "tax_rate")))
                 for r in _rows(b, "lines")), Decimal(0))
    if total <= 0:          # diskon 100%: sama dengan PO Rp 0
        raise Unsure
    return total


def _pr(b: dict) -> Decimal:
    rows = [(_first(r, ("qty",)), _first(r, ("unit_cost", "est_cost", "estimated_price"))) for r in _rows(b, "lines")]
    if any(price == 0 for _, price in rows):        # M-126: harga belum diketahui, bukan gratis
        raise Unsure
    return sum((qty * price for qty, price in rows), Decimal(0))


def _gr(b: dict) -> Decimal:
    lines = sum((_first(r, ("qty_received",)) * max(_first(r, ("unit_cost", "invoice_unit_cost")), _opt(r, "invoice_unit_cost"))
                 for r in _rows(b, "lines")), Decimal(0))
    return max(lines * (1 + _frac(_opt(b, "tax_rate"))), _opt(b, "invoice_total"))


def _ar_invoice(b: dict) -> Decimal:
    return sum(((_first(r, ("qty",)) * _first(r, ("unit_price",)) - _opt(r, "discount"))
                * (1 if r.get("include_ppn") is False else 1 + PPN_MAX) for r in _rows(b, "lines")), Decimal(0))


BODY_AMOUNT: dict[tuple[str, str], Callable[[dict], Decimal]] = {
    ("POST", "/api/procurement/prs"): _pr,
    ("POST", "/api/procurement/pos"): _po,
    ("POST", "/api/procurement/grs"): _gr,
    ("POST", "/api/ar/invoices"): _ar_invoice,
    ("POST", "/api/ar/invoices/{invoice_id}/receipt"): _field("amount"),
    ("POST", "/api/finance/payments"): _field("amount"),
    ("POST", "/api/finance/journals/manual"): _journal,
    ("POST", "/api/finance/cash-bank/vouchers"):
        lambda b: sum((_first(r, ("amount",)) for r in _rows(b, "lines")), Decimal(0)),
    ("POST", "/api/finance/cash-bank/transfers"): _fund_transfer,
    ("POST", "/api/hr/advances"): _field("principal"),
    ("POST", "/api/me/advances"): _field("principal"),
    ("POST", "/api/me/reimbursements"): _field("amount"),
    ("POST", "/api/outlet/petty-cash"): _field("amount"),
    ("POST", "/api/outlet/urgent-purchases"):
        lambda b: sum((_first(r, ("total",)) for r in _rows(b, "items")), Decimal(0)),
    ("POST", "/api/hr/vouchers/issue"): lambda b: _first(b, ("qty",)) * _first(b, ("value",)),
}


# ───────────────────────────── nominal dokumen (aksi atas id) ─────────────────────────────

def _doc_routes(entity_type: str, base: str, param: str, *verbs: str) -> dict[tuple[str, str], tuple[str, str]]:
    return {("POST", f"{base}/{{{param}}}/{v}"): (entity_type, param) for v in verbs}


# (metode, template path) → (jenis dokumen persetujuan, nama parameter id)
DOC_AMOUNT: dict[tuple[str, str], tuple[str, str]] = {
    **_doc_routes("purchase_request", "/api/procurement/prs", "id_", "submit", "approve", "reject"),
    **_doc_routes("purchase_order", "/api/procurement/pos", "id_", "submit", "approve", "reject", "send", "cancel", "close",
                  "email"),
    **_doc_routes("stock_adjustment", "/api/inventory/adjustments", "id_", "approve", "reject"),
    **_doc_routes("payment_request", "/api/finance/payments", "pay_id", "submit", "approve", "reject", "mark-paid", "cancel"),
    **_doc_routes("employee_advance", "/api/hr/advances", "adv_id", "submit", "approve", "reject"),
    **_doc_routes("employee_advance", "/api/me/advances", "adv_id", "cancel"),
    **_doc_routes("reimbursement", "/api/hr/reimbursements", "rid", "approve", "reject"),
    **_doc_routes("cash_voucher", "/api/finance/cash-bank/vouchers", "vid", "submit", "approve", "reject", "void"),
    **_doc_routes("fund_transfer", "/api/finance/cash-bank/transfers", "tid", "approve", "reject", "void"),
    **_doc_routes("credit_note", "/api/finance/credit-notes", "nid", "submit", "approve", "reject", "void"),
}
QUICK_ACTION = ("POST", "/api/approvals/quick-action")      # jenis & id dokumen ada di body


# ───────────────────────────── keputusan ─────────────────────────────

@dataclass(frozen=True)
class Verdict:
    """`amount` rupiah bila pasti; `money=False` = aksi tanpa nominal; keduanya kosong = tidak bisa dipastikan."""
    money: bool
    amount: Optional[float] = None

    @property
    def app_only(self) -> bool:
        return self.money and (self.amount is None or self.amount > APPROVE_LIMIT)


UNKNOWN = Verdict(money=True)
FREE = Verdict(money=False)


def _rupiah(d: Decimal) -> Optional[float]:
    try:
        sen = to_cents(d, rounding=HALF_UP)
        return cents_to_float(sen) if sen > 0 else None        # nol = nominal belum diisi, bukan "gratis"
    except MoneyError:
        return None


async def assess(action: dict, user: dict) -> Verdict:
    """Nominal satu usulan aksi (dokumen `ai_actions`) untuk memutuskan boleh/tidaknya disetujui lewat WA."""
    from services import approval_service
    key = (str(action.get("method") or "").upper(), str(action.get("path_template") or ""))
    body = action.get("body")
    if key in NO_MONEY:
        return FREE
    if key in BODY_AMOUNT:
        try:
            return Verdict(True, _rupiah(BODY_AMOUNT[key](body if isinstance(body, dict) else {})))
        except Unsure:
            return UNKNOWN
    if key == QUICK_ACTION:
        b = body if isinstance(body, dict) else {}
        entity_type, entity_id = b.get("entity_type"), b.get("entity_id")
        if entity_type in approval_service.NO_NOMINAL_TYPES:
            return FREE
    elif key in DOC_AMOUNT:
        entity_type, param = DOC_AMOUNT[key]
        entity_id = (action.get("path_params") or {}).get(param)
    else:
        return UNKNOWN
    if not isinstance(entity_type, str) or not isinstance(entity_id, str):
        return UNKNOWN
    return Verdict(True, await approval_service.document_amount(entity_type, entity_id, user))
