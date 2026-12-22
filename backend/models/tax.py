"""Tax models — Sprint 1 Indonesian Compliance.

Covers:
- WithholdingTransaction: records every PPh withholding event
- TaxConfig snapshot (transient, not stored — comes from system settings)
"""
from datetime import datetime, timezone
from typing import Optional

from core.money import HALF_UP, dual, to_cents
import uuid


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# PPh type constants
PPH_TYPES = {
    "pph21": {"name": "PPh Pasal 21", "desc": "Pemotongan pajak penghasilan karyawan"},
    "pph23": {"name": "PPh Pasal 23", "desc": "Pemotongan pajak atas jasa/royalti vendor"},
    "pph42": {"name": "PPh Pasal 4(2)", "desc": "Pajak final atas sewa tanah/bangunan & konstruksi"},
}

# Jenis PPh potong (PPh 23 / PPh 4(2)) beserta tarif, KOP & tanggal berlaku: SATU sumber di
# `services/tax_rules_id.WITHHOLDING_OBJECTS` (lewat `tax_service.service_types`). Tarif Pasal 17 & PTKP PPh 21: data
# `services/_pph21/rules.py` (ADR-0006; tabel tampilan `tax_service.pph21_brackets`, `hr_constants.PTKP_BY_STATUS`).
# Dulu daftar di sini memakai tarif konstruksi PP 51/2008 & label "Dividen ke WP Badan" (VERIFIKASI_PAJAK #19).


def make_withholding_doc(
    *,
    source_type: str,   # payment_request | payroll
    source_id: str,
    wh_type: str,       # pph21 | pph23 | pph42
    wh_subtype: Optional[str],   # e.g. 'jasa', 'sewa_bangunan'
    gross_amount: float,
    wh_rate: float,
    wh_amount: float,
    period: str,        # YYYY-MM
    payee_type: str,    # vendor | employee | other
    payee_id: Optional[str],
    payee_name: Optional[str],
    gl_withholding_id: Optional[str],   # COA id for Utang PPh account
    journal_entry_id: Optional[str],
    created_by: Optional[str],
    wh_date: Optional[str] = None,      # tanggal pemotongan (= tanggal bayar) — tanggal bukti potong e-Bupot (L-14)
    source_no: Optional[str] = None,    # nomor dokumen sumber (dokumen dasar pemotongan di e-Bupot)
) -> dict:
    now = _now()
    # P3/F5 (ADR-0012): nominal dalam integer sen (HALF_UP) + cermin rupiah; neto = bruto − PPh dalam sen
    gross_sen, wh_sen = to_cents(gross_amount, rounding=HALF_UP), to_cents(wh_amount, rounding=HALF_UP)
    return {
        "id": str(uuid.uuid4()),
        "source_type": source_type,
        "source_id": source_id,
        "source_no": source_no,
        "wh_date": (wh_date or "")[:10] or None,
        "wh_type": wh_type,
        "wh_subtype": wh_subtype,
        **dual("gross_amount", gross_sen),
        "wh_rate": wh_rate,
        **dual("wh_amount", wh_sen),
        **dual("net_amount", gross_sen - wh_sen),
        "period": period,
        "payee_type": payee_type,
        "payee_id": payee_id,
        "payee_name": payee_name,
        "gl_withholding_id": gl_withholding_id,
        "journal_entry_id": journal_entry_id,
        "status": "posted",
        "created_at": now, "updated_at": now, "deleted_at": None,
        "created_by": created_by,
    }
