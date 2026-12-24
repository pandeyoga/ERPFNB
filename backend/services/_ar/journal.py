"""AR journal entry posting helpers."""
from __future__ import annotations

import logging
from typing import Optional

from core.db import get_db
from core.money import read_cents

logger = logging.getLogger("aurora.ar")


async def resolve_ar_accounts() -> tuple[str, str, str]:
    """SSOT-14: AR accounts via gl_mapping (ar_receivable/ar_revenue), legacy COA codes as fallback."""
    from services import gl_mapping
    m = await gl_mapping.get_mapping()
    db = get_db()

    async def by_code(*codes):
        for c in codes:
            # FIN-11: only postable accounts — "4000 Pendapatan" is a header and used to be picked
            d = await db.chart_of_accounts.find_one(
                {"code": c, "deleted_at": None, "is_postable": {"$ne": False}})
            if d:
                return d["id"]
        return None

    async def postable(coa_id):
        if not coa_id:
            return None
        d = await db.chart_of_accounts.find_one({"id": coa_id, "deleted_at": None, "is_postable": {"$ne": False}},
                                                {"_id": 1})
        return coa_id if d else None

    ar = await postable(m.get("ar_receivable")) or await by_code("1201")
    rev = (await postable(m.get("ar_revenue")) or await by_code("4101", "4003", "4001")
           or m.get("revenue_other"))
    ppn = m.get("output_vat")
    if not ar or not rev:
        from core.exceptions import ValidationError
        raise ValidationError("GL mapping AR belum lengkap (ar_receivable / ar_revenue)")
    return ar, rev, ppn


async def invoice_outlet(invoice: dict) -> Optional[str]:
    """Toko untuk jurnal invoice ini dan jurnal lanjutannya (pembayaran, write-off, credit note).

    M-475: sudah berjurnal → toko yang dipakai jurnal invoice itu (`je_outlet_id`; invoice lama tanpa field ini
    dijurnal tanpa toko = Pusat) supaya piutang per toko impas; draft → toko invoice bila ada di Master Data."""
    if invoice.get("je_id"):
        return invoice.get("je_outlet_id")
    from services.master_refs import known_id
    return await known_id("outlets", invoice.get("outlet_id"))


async def _post_ar_je(invoice: dict, *, user_id: str) -> Optional[dict]:
    """Post AR opening JE: Dr AR Receivable, Cr Revenue + Cr PPN Keluaran. Failure raises (A6).
    P3/F2 (ADR-0012): baris jurnal dalam integer sen dari `*_sen` invoice — piutang di buku pembantu = GL persis."""
    ar_id, rev_id, ppn_id = await resolve_ar_accounts()
    total, sub, tax = (read_cents(invoice, f) for f in ("total_amount", "subtotal", "tax_amount"))
    lines = [
        {"coa_id": ar_id, "dr_sen": total, "cr_sen": 0, "memo": f"AR {invoice['invoice_no']}"},
        {"coa_id": rev_id, "dr_sen": 0, "cr_sen": sub, "memo": invoice.get("customer_name")},
    ]
    if tax > 0:
        lines.append({"coa_id": ppn_id, "dr_sen": 0, "cr_sen": tax, "memo": "PPN Keluaran"})
    from services import journal_service
    outlet = await invoice_outlet(invoice)
    je = await journal_service._post_journal(
        entry_date=invoice["invoice_date"],
        description=f"AR Invoice {invoice['invoice_no']}",
        source_type="ar_invoice",
        source_id=invoice["id"],
        lines=lines,
        user_id=user_id,
        dim_outlet=outlet,
    )
    await get_db().ar_invoices.update_one({"id": invoice["id"]}, {"$set": {"je_id": je["id"], "je_outlet_id": outlet}})
    return je
