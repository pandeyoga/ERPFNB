"""Nasib draf invoice sebelum dikirim (M-473 S3): dibatalkan penyusunnya, dikembalikan manajer dengan alasan, diajukan lagi.

Draf yang dikembalikan tetap `draft` (masih bisa diubah) dengan `returned_at` terisi: keluar dari antrean "Kirim AR Invoice"
dan ditolak saat dikirim, sampai diajukan lagi. Belum ada jurnal di tahap ini, jadi pembatalannya cukup status `cancelled`.
"""
from __future__ import annotations

from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition
from core.clock import now_iso
from core.db import get_db, serialize
from core.enums import ArStatus
from core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from core.money import dual

DRAFT_LINK = "/finance/ar?tab=ar-invoices&invoice={}"
_RETURNED = ("returned_at", "returned_by", "return_reason")
_CHANGED = "Draf ini baru saja diubah, dikirim, atau dibatalkan orang lain. Muat ulang halaman"


async def _draft(invoice_id: str) -> dict:
    doc = await get_db().ar_invoices.find_one({"id": invoice_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Invoice")
    if doc.get("status") != ArStatus.DRAFT:
        raise ConflictError(f"Invoice {doc.get('invoice_no')} bukan draf lagi. Muat ulang halaman")
    return doc


def _reason(text: Optional[str], what: str) -> str:
    if not (text or "").strip():
        raise ValidationError(f"Alasan {what} wajib diisi", field="reason")
    return (text or "").strip()


async def _tell_composers(doc: dict, *, actor: dict, title: str, body: str) -> None:
    from services._approval.notifications import _push_approval_notif
    from services._approval.permissions import involved_in
    for uid in sorted(involved_in(doc) - {actor["id"]}):
        await _push_approval_notif(user_id=uid, type_="danger", title=title, body=body, entity_type="ar_invoice",
                                   entity_id=doc["id"], link=DRAFT_LINK.format(doc["id"]))


async def cancel_draft(invoice_id: str, *, user: dict, reason: Optional[str]) -> dict:
    """Batalkan draf: penyusunnya, atau pemegang izin kirim (mis. pembuatnya sudah keluar). Nomor invoice tetap terpakai."""
    from core.security import get_user_permissions
    from services._approval.permissions import involved_in
    text = _reason(reason, "pembatalan")
    doc = await _draft(invoice_id)
    if user["id"] not in involved_in(doc) and not {"finance.ar.send", "*"} & await get_user_permissions(user):
        raise ForbiddenError("Hanya pembuat draf ini atau manajer keuangan yang bisa membatalkannya")
    doc = await claim_transition(
        "ar_invoices", invoice_id, ArStatus.DRAFT, ArStatus.CANCELLED, extra_filter={"je_id": None}, message=_CHANGED,
        set_fields={"cancelled_at": now_iso(), "cancelled_by": user["id"], "cancelled_reason": text, **dual("outstanding", 0)})
    await audit_log(user_id=user["id"], entity_type="ar_invoice", entity_id=invoice_id, action="cancel", reason=text,
                    before={"status": ArStatus.DRAFT}, after={"status": ArStatus.CANCELLED, "total_amount": doc.get("total_amount")})
    await _tell_composers(doc, actor=user, title=f"Draf invoice {doc['invoice_no']} dibatalkan", body=text)
    return serialize(doc)


async def return_draft(invoice_id: str, *, user: dict, reason: Optional[str]) -> dict:
    """Manajer tidak mau mengirim: kembalikan ke pembuatnya dengan alasan. Pembuatnya sendiri cukup mengubah/membatalkan."""
    text = _reason(reason, "pengembalian")
    doc = await _draft(invoice_id)
    if doc.get("created_by") == user["id"]:
        raise ForbiddenError("Ini draf Anda sendiri. Ubah atau batalkan draf itu di Finance › Piutang (AR)")
    if doc.get("returned_at"):
        raise ConflictError(f"Draf {doc['invoice_no']} sudah dikembalikan ke pembuatnya. Muat ulang halaman")
    doc = await claim_transition(
        "ar_invoices", invoice_id, ArStatus.DRAFT, ArStatus.DRAFT, extra_filter={"returned_at": None}, message=_CHANGED,
        set_fields={"returned_at": now_iso(), "returned_by": user["id"], "return_reason": text})
    await audit_log(user_id=user["id"], entity_type="ar_invoice", entity_id=invoice_id, action="return", reason=text)
    await _tell_composers(doc, actor=user, title=f"Draf invoice {doc['invoice_no']} dikembalikan, perlu diperbaiki", body=text)
    return serialize(doc)


async def resubmit_draft(invoice_id: str, *, user: dict) -> dict:
    """Ajukan lagi draf yang dikembalikan: masuk antrean kirim lagi dan pengirimnya diberi tahu."""
    from services._ar.invoice import _notify_senders
    doc = await _draft(invoice_id)
    if not doc.get("returned_at"):
        raise ConflictError(f"Draf {doc['invoice_no']} sudah menunggu dikirim, jadi tidak perlu diajukan lagi")
    doc = await claim_transition("ar_invoices", invoice_id, ArStatus.DRAFT, ArStatus.DRAFT, unset=_RETURNED, message=_CHANGED,
                                 extra_filter={"returned_at": doc["returned_at"]})
    await audit_log(user_id=user["id"], entity_type="ar_invoice", entity_id=invoice_id, action="resubmit")
    await _notify_senders(serialize(doc))
    return serialize(doc)
