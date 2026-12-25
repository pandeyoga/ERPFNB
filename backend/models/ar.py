"""AR Ledger models — Sprint 2.

Covers:
- ARCustomer: customer master (B2B channel, GoFood, GrabFood, etc.)
- ARInvoice: invoice to customer
- ARInvoiceLine: invoice line items
- ARReceipt: payment received against invoice
"""
from typing import Optional
import uuid

from core.money import dual
from services._money.spec import mark
from core.clock import now_iso as _now


AR_CHANNELS = [
    {"code": "b2b",        "name": "B2B / Catering"},
    {"code": "gofood",     "name": "GoFood"},
    {"code": "grabfood",   "name": "GrabFood"},
    {"code": "shopee",     "name": "ShopeeFood"},
    {"code": "gojek",      "name": "GoJek / GoPay"},
    {"code": "bank_payout","name": "Bank Payout Aggregator"},
    {"code": "other",      "name": "Lainnya"},
]

# Saldo turunan yang hanya berubah lewat `money.inc_pipeline` (perlu `<f>_sen` ada) — tanpa cermin sampai berubah.
ZERO_SEN = {"credited_amount_sen": 0, "credited_offset_sen": 0, "refunded_amount_sen": 0, "written_off_amount_sen": 0}

INVOICE_STATUSES = ["draft", "sent", "partial", "paid", "overdue", "cancelled"]


def make_ar_invoice(
    *,
    invoice_no: str,
    customer_id: Optional[str],
    customer_name: str,
    customer_npwp: Optional[str],
    customer_address: Optional[str],
    channel: str,
    invoice_date: str,          # YYYY-MM-DD
    due_date: str,              # YYYY-MM-DD
    lines: list,                # [{description, qty, unit_price, discount(+_sen), dpp(+_sen), ppn(+_sen)}]
    subtotal_sen: int,
    tax_amount_sen: int,
    total_amount_sen: int,
    outlet_id: Optional[str],
    period: str,                # YYYY-MM
    notes: Optional[str],
    created_by: Optional[str],
) -> dict:
    now = _now()
    return {
        "id": str(uuid.uuid4()),
        "invoice_no": invoice_no,
        "customer_id": customer_id,
        "customer_name": customer_name,
        "customer_npwp": customer_npwp,
        "customer_address": customer_address,
        "channel": channel,
        "invoice_date": invoice_date,
        "due_date": due_date,
        "lines": lines,
        # P3/F2 (ADR-0012): integer sen + cermin rupiah; saldo nol yang di-`$inc` (nota kredit/write-off) hanya `_sen`
        # — sama dengan hasil migrasi `zero_default`, cermin muncul saat pertama berubah (respons tetap sama).
        **dual("subtotal", subtotal_sen),
        **dual("tax_amount", tax_amount_sen),
        **dual("total_amount", total_amount_sen),
        **dual("paid_amount", 0),
        **dual("outstanding", total_amount_sen),
        **ZERO_SEN,
        **mark("ar_invoices"),
        "outlet_id": outlet_id,
        "period": period,
        "status": "draft",
        "draft_version": 1,         # naik tiap draf diubah; yang mengirim menyebut versi yang dilihatnya (M-473)
        "pdf_url": None,
        "pdf_generated_at": None,
        "sent_at": None,
        "reminders_sent": 0,
        "last_reminder_at": None,
        "notes": notes,
        "je_id": None,
        "receipts": [],
        "created_at": now, "updated_at": now, "deleted_at": None,
        "created_by": created_by,
    }


def make_ar_receipt(
    *,
    invoice_id: str,
    receipt_date: str,          # YYYY-MM-DD
    amount_sen: int,
    payment_method: str,
    reference: Optional[str],
    bank_account_id: Optional[str],
    je_id: Optional[str],
    notes: Optional[str],
    created_by: Optional[str],
) -> dict:
    now = _now()
    return {
        "id": str(uuid.uuid4()),
        "invoice_id": invoice_id,
        "receipt_date": receipt_date,
        **dual("amount", amount_sen),
        **mark("ar_receipts"),
        "payment_method": payment_method,
        "reference": reference,
        "bank_account_id": bank_account_id,
        "je_id": je_id,
        "notes": notes,
        "created_at": now,
        "created_by": created_by,
    }


def make_ar_customer(
    *,
    name: str,
    channel: str,
    npwp: Optional[str],
    address: Optional[str],
    contact_person: Optional[str],
    phone: Optional[str],
    email: Optional[str],
    credit_terms_days: int,
    notes: Optional[str],
    created_by: Optional[str],
) -> dict:
    now = _now()
    return {
        "id": str(uuid.uuid4()),
        "name": name,
        "channel": channel,
        "npwp": npwp,
        "address": address,
        "contact_person": contact_person,
        "phone": phone,
        "email": email,
        "credit_terms_days": credit_terms_days or 30,
        "total_outstanding": 0.0,
        "notes": notes,
        "is_active": True,
        "created_at": now, "updated_at": now, "deleted_at": None,
        "created_by": created_by,
    }
