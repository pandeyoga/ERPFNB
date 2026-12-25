"""/api/finance/credit-notes — Nota & Refund (audit 30 Nov F3c): credit note pelanggan (CN), retur & debit note
supplier (DN, termasuk refund dari supplier), refund penjualan toko (RFD). Lihat services/credit_note_service.py."""
from typing import Optional

from fastapi import APIRouter, Body, Depends, Query

from core.exceptions import ok_envelope
from core.security import load_scoped, require_any_perm, scoped_outlet_ids
from models.money_in import CreditNoteIn, MoneyOutApproveIn, ReasonIn  # P1-10/P3 G9: body bermodel (validasi di batas)
from services import credit_note_service as cn

router = APIRouter(prefix="/api/finance/credit-notes", tags=["credit-notes"])

_READ = require_any_perm("finance.refund.read", "finance.refund.create", "finance.voucher.approve",
                         "finance.voucher.approve_high")
_CREATE = require_any_perm("finance.refund.create")
_DECIDE = require_any_perm("finance.voucher.approve", "finance.voucher.approve_high")
_VOID = require_any_perm("finance.refund.create", "finance.voucher.approve", "finance.voucher.approve_high")


async def _note_in_scope(nid: str, user: dict) -> None:
    """S-09: nota toko di luar lingkup → 404 (nota tanpa toko = tingkat Group)."""
    await load_scoped("credit_notes", nid, user, label="Nota")


@router.get("/meta")
async def meta(user: dict = Depends(_READ)):
    """Jenis nota, cara penyelesaian, ambang persetujuan, dan rekening pembayar refund."""
    from services import cash_bank_service as cb
    accounts = [{"id": a["id"], "name": a.get("name"), "code": a.get("code"), "type": a.get("type"),
                 "outlet_id": a.get("outlet_id")}
                for a in await cb.list_accounts() if a.get("gl_account_id")]
    return ok_envelope({"kinds": {k: v["label"] for k, v in cn.KINDS.items()}, "settlements": cn.SETTLEMENTS,
                        "approval_threshold": await cb.approval_threshold(), "refund_accounts": accounts})


@router.get("/sources")
async def sources(kind: str = Query(..., description="ar_credit_note | ap_debit_note | sales_refund"),
                  search: Optional[str] = Query(None), outlet_id: Optional[str] = Query(None),
                  user: dict = Depends(_READ)):
    """Dokumen sumber yang masih bisa dibuatkan nota (AR invoice / tagihan supplier + baris GR / penjualan harian)."""
    return ok_envelope(await cn.sources(kind, search=search, outlet_id=outlet_id))


@router.get("")
async def list_notes(kind: Optional[str] = Query(None, description="CSV jenis"), status: Optional[str] = Query(None),
                     period: Optional[str] = Query(None, description="YYYY-MM"), ref_id: Optional[str] = Query(None),
                     user: dict = Depends(_READ)):
    """Daftar nota & refund."""
    return ok_envelope(await cn.list_notes(kind=kind, status=status, period=period, ref_id=ref_id,
                                           outlet_ids=scoped_outlet_ids(user)))


@router.get("/{nid}")
async def get_note(nid: str, user: dict = Depends(_READ)):
    """Detail nota."""
    await _note_in_scope(nid, user)
    return ok_envelope(await cn.get_note(nid))


@router.post("")
async def create_note(body: CreditNoteIn, user: dict = Depends(_CREATE)):
    """Buat nota: kind + reason + (invoice_id | ap_id + lines | outlet_id/daily_sales_id) + amount + settlement."""
    return ok_envelope(await cn.create_note(body.to_payload(), user=user))


@router.post("/{nid}/submit")
async def submit(nid: str, user: dict = Depends(_CREATE)):
    """Ajukan draft ke persetujuan."""
    await _note_in_scope(nid, user)
    return ok_envelope(await cn.submit_note(nid, user=user))


@router.post("/{nid}/approve")
async def approve(nid: str, body: Optional[MoneyOutApproveIn] = Body(None), user: dict = Depends(_DECIDE)):
    """Setujui & posting (jurnal, potong saldo invoice/hutang, stok retur keluar)."""
    await _note_in_scope(nid, user)
    return ok_envelope(await cn.approve_note(nid, user=user, note=body.note if body else None,
                                             low_funds_reason=body.low_funds_reason if body else None))


@router.post("/{nid}/reject")
async def reject(nid: str, body: Optional[ReasonIn] = Body(None), user: dict = Depends(_DECIDE)):
    """Tolak nota (alasan wajib)."""
    await _note_in_scope(nid, user)
    return ok_envelope(await cn.reject_note(nid, user=user, reason=body.reason if body else None))


@router.post("/{nid}/void")
async def void(nid: str, body: Optional[ReasonIn] = Body(None), user: dict = Depends(_VOID)):
    """Batalkan; nota terposting dibalik jurnalnya dan saldo/stok dikembalikan."""
    await _note_in_scope(nid, user)
    return ok_envelope(await cn.void_note(nid, user=user, reason=body.reason if body else None))
