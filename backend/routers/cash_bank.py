"""/api/finance/cash-bank — Kas & Bank: rekening (akun GL + saldo buku), voucher BKM/BKK/BBM/BBK, pemindahan dana,
reimburse siap bayar. Lihat services/cash_bank_service.py (audit 30 Nov F3a)."""
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request

from core import idempotency
from core.exceptions import ok_envelope
from core.security import enforce_outlet_scope, load_scoped, require_any_perm, scoped_outlet_ids
from models.cash_in import BankAccountIn  # P3 / G9: body bermodel
from models.money_in import CashVoucherIn, FundTransferIn, MoneyOutApproveIn, ReasonIn  # P1-10: body bermodel (validasi di batas)
from services import cash_bank_service as cb

router = APIRouter(prefix="/api/finance/cash-bank", tags=["cash-bank"])

_READ = require_any_perm("finance.cash_bank.read", "finance.cash_bank.manage", "finance.voucher.create",
                         "finance.voucher.approve", "finance.voucher.approve_high")
_MANAGE = require_any_perm("finance.cash_bank.manage")
_CREATE = require_any_perm("finance.voucher.create")
_DECIDE = require_any_perm("finance.voucher.approve", "finance.voucher.approve_high")
_VOID = require_any_perm("finance.voucher.create", "finance.voucher.approve", "finance.voucher.approve_high")


async def _voucher_in_scope(vid: str, user: dict) -> None:
    """S-09: voucher toko di luar lingkup → 404 (voucher tanpa toko = tingkat Group)."""
    await load_scoped("cash_vouchers", vid, user, label="Voucher")


@router.get("/settings")
async def settings(user: dict = Depends(_READ)):
    """Ambang persetujuan voucher (di atasnya perlu Finance Manager)."""
    return ok_envelope({"approval_threshold": await cb.approval_threshold(), "account_types": cb.ACCOUNT_TYPES,
                        "kinds": cb.KIND_LABEL})


@router.get("/accounts")
async def accounts(include_inactive: bool = Query(False), compare_bank: bool = Query(False), user: dict = Depends(_READ)):
    """Rekening kas/bank/e-wallet + akun GL + saldo buku."""
    return ok_envelope(await cb.list_accounts(include_inactive=include_inactive, outlet_ids=scoped_outlet_ids(user),
                                                compare_bank=compare_bank))


@router.post("/accounts")
async def create_account(body: BankAccountIn, user: dict = Depends(_MANAGE)):
    """Tambah rekening (wajib akun GL aset)."""
    payload = body.to_payload()
    enforce_outlet_scope(user, payload.get("outlet_id"))  # P1-16: rekening pusat/toko lain = Group saja
    return ok_envelope(await cb.save_account(payload, user=user))


@router.patch("/accounts/{account_id}")
async def update_account(account_id: str, body: BankAccountIn, user: dict = Depends(_MANAGE)):
    """Ubah rekening (termasuk menautkan akun GL / menonaktifkan)."""
    await load_scoped("bank_accounts", account_id, user, label="Rekening")  # P1-16: rekening di luar lingkup = 404
    return ok_envelope(await cb.save_account(body.to_payload(), user=user, account_id=account_id))


@router.get("/vouchers")
async def vouchers(status: Optional[str] = Query(None), kind: Optional[str] = Query(None, description="BKM,BKK,BBM,BBK"),
                   account_id: Optional[str] = Query(None), period: Optional[str] = Query(None, description="YYYY-MM"),
                   user: dict = Depends(_READ)):
    """Daftar voucher kas/bank."""
    return ok_envelope(await cb.list_vouchers(status=status, kind=kind, account_id=account_id, period=period,
                                              outlet_ids=scoped_outlet_ids(user)))


@router.get("/vouchers/{vid}")
async def voucher(vid: str, user: dict = Depends(_READ)):
    """Detail voucher."""
    await _voucher_in_scope(vid, user)
    return ok_envelope(await cb.get_voucher(vid))


@router.post("/vouchers")
async def create_voucher(request: Request, body: CashVoucherIn, user: dict = Depends(_CREATE)):
    """Buat voucher (langsung diajukan; `post_now` memposting bila berhak menyetujui nominalnya DAN memegang izin
    pengecualian SoD `finance.sod.override` — pembuat ≠ penyetuju, P2-5 / L-42).

    Header `Idempotency-Key` (atau body `idempotency_key`) → POST ulang dengan kunci sama = voucher yang sama."""
    if body.outlet_id:      # M-018: biaya hanya boleh dibebankan ke toko dalam lingkup pembuat
        enforce_outlet_scope(user, body.outlet_id)
    return ok_envelope(await cb.create_voucher(idempotency.with_request_key(body.to_payload(), request), user=user))


@router.post("/vouchers/{vid}/submit")
async def submit_voucher(vid: str, user: dict = Depends(_CREATE)):
    """Ajukan voucher draft."""
    await _voucher_in_scope(vid, user)
    return ok_envelope(await cb.submit_voucher(vid, user=user))


@router.post("/vouchers/{vid}/approve")
async def approve_voucher(vid: str, body: Optional[MoneyOutApproveIn] = None, user: dict = Depends(_DECIDE)):
    """Setujui & posting voucher (jurnal otomatis)."""
    await _voucher_in_scope(vid, user)
    return ok_envelope(await cb.approve_voucher(vid, user=user, note=(body.text if body else None),
                                                low_funds_reason=(body.low_funds_reason if body else None)))


@router.post("/vouchers/{vid}/reject")
async def reject_voucher(vid: str, body: Optional[ReasonIn] = None, user: dict = Depends(_DECIDE)):
    """Tolak voucher (alasan wajib)."""
    await _voucher_in_scope(vid, user)
    return ok_envelope(await cb.reject_voucher(vid, user=user, reason=(body.reason if body else None)))


@router.post("/vouchers/{vid}/void")
async def void_voucher(vid: str, body: Optional[ReasonIn] = None, user: dict = Depends(_VOID)):
    """Batalkan voucher (yang terposting dibalik dengan jurnal pembalik)."""
    await _voucher_in_scope(vid, user)
    return ok_envelope(await cb.void_voucher(vid, user=user, reason=(body.reason if body else None)))


@router.get("/transfers")
async def transfers(status: Optional[str] = Query(None), period: Optional[str] = Query(None),
                    user: dict = Depends(_READ)):
    """Daftar pemindahan dana antar rekening."""
    return ok_envelope(await cb.list_transfers(status=status, period=period, outlet_ids=scoped_outlet_ids(user)))


@router.post("/transfers")
async def create_transfer(body: FundTransferIn, user: dict = Depends(_CREATE)):
    """Pemindahan dana (kas→bank, bank→bank, top-up kas kecil) + biaya transfer."""
    payload = body.to_payload()
    if payload.get("outlet_id"):
        enforce_outlet_scope(user, payload["outlet_id"])
    return ok_envelope(await cb.create_transfer(payload, user=user))


@router.post("/transfers/{tid}/approve")
async def approve_transfer(tid: str, body: Optional[MoneyOutApproveIn] = None, user: dict = Depends(_DECIDE)):
    """Setujui & posting pemindahan dana."""
    await cb.transfer_in_scope(tid, scoped_outlet_ids(user))  # P1-16
    return ok_envelope(await cb.approve_transfer(tid, user=user, note=(body.text if body else None),
                                                 low_funds_reason=(body.low_funds_reason if body else None)))


@router.post("/transfers/{tid}/reject")
async def reject_transfer(tid: str, body: Optional[ReasonIn] = None, user: dict = Depends(_DECIDE)):
    """Tolak pemindahan dana (alasan wajib)."""
    await cb.transfer_in_scope(tid, scoped_outlet_ids(user))  # P1-16
    return ok_envelope(await cb.reject_transfer(tid, user=user, reason=(body.reason if body else None)))


@router.post("/transfers/{tid}/void")
async def void_transfer(tid: str, body: Optional[ReasonIn] = None, user: dict = Depends(_VOID)):
    """Batalkan pemindahan dana."""
    await cb.transfer_in_scope(tid, scoped_outlet_ids(user))  # P1-16
    return ok_envelope(await cb.void_transfer(tid, user=user, reason=(body.reason if body else None)))


@router.get("/reimbursements-payable")
async def reimbursements_payable(user: dict = Depends(_READ)):
    """Reimburse karyawan yang disetujui & belum dibayar."""
    return ok_envelope(await cb.payable_reimbursements(outlet_ids=scoped_outlet_ids(user)))
