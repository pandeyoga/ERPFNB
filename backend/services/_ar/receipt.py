"""AR receipt (payment) recording.

Audit data 2026-12-12:
- P0-15 / L-09 (R4-18): `record_receipt(..., idempotency_key=...)` — retry/klik ganda dengan kunci yang sama
  (header `Idempotency-Key` atau body `idempotency_key`/`client_request_id`) = satu receipt, satu jurnal.
- L-32 / E-29 (R4-02): dua receipt parsial bersamaan dulu sama-sama lolos klaim `$inc`, lalu masing-masing menimpa
  `paid_amount`/`outstanding` dengan snapshot klaimnya sendiri → salah satu pembayaran "hilang" dari invoice
  (lost update) walau jurnalnya ada. Sekarang nominal HANYA diubah lewat `$inc` atomik; status `paid`/`partial`
  diturunkan dari `outstanding` terkini dengan update bersyarat.
- L-20: potong saldo invoice → jurnal → receipt → status invoice = SATU transaksi (core/tx.py). Replica set: galat atau
  proses mati di tengah → saldo invoice utuh, tanpa receipt/JE. Catatan idempotensi (`core/idempotency.run_once`)
  tetap DI LUAR transaksi: dibuat sebelum, dihapus bila transaksi gagal, ditandai selesai sesudah commit.
- P3/F2 temuan (a) (L-41 untuk AR): akun debit dulu SELALU rekening bank (metode bayar diabaikan) — receipt tunai/QRIS
  masuk bank, kas & piutang kartu selisih. Kini per metode bayar lewat `_journal._common.resolve_receipt_target`
  (satu aturan dengan Daily Sales & DP reservasi): tunai → Kas di Tangan, QRIS/kartu/e-wallet → Piutang kartu,
  transfer/giro/VA → rekening bank, `other` tanpa rekening/akun GL → 409 PAYMENT_METHOD_UNMAPPED.
- P3/F2 R6-06 (ADR-0012): "bayar ≤ sisa" dulu bertoleransi 0,01 (224.000,01 atas sisa 224.000 diterima → terbayar >
  total, sisa minus). Kini nominal & saldo dalam integer sen (`*_sen`), tanpa toleransi; saldo hanya berubah lewat
  `money.inc_pipeline` (cermin rupiah diturunkan dari sen), nominal > 2 desimal → 400.
"""
from __future__ import annotations

import logging
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime, timezone

from core.db import get_db, serialize
from core.money import MoneyError, cents_to_float, inc_pipeline, read_cents, sen_ready, to_cents
from core.status_labels import moved_on
from core.tx import run_in_transaction, tx_active
from utils.rupiah import rp
from models.ar import make_ar_receipt

logger = logging.getLogger("aurora.ar")


async def record_receipt(
    invoice_id: str,
    receipt_date: str | None = None,
    amount: float = 0,
    payment_method: str = "transfer",
    reference: str | None = None,
    bank_account_id: str | None = None,
    notes: str | None = None,
    *,
    user_id: str,
    idempotency_key: str | None = None,
    payment_method_id: str | None = None,
) -> dict:
    from core import idempotency
    params = {"invoice_id": invoice_id, "receipt_date": receipt_date, "amount": amount,
              "payment_method": payment_method, "reference": reference, "bank_account_id": bank_account_id,
              "notes": notes}
    if payment_method_id:   # kunci sidik idempotensi lama tetap sama bila tidak dipakai
        params["payment_method_id"] = payment_method_id
    return await idempotency.run_once(
        "ar_receipt.create", idempotency.key_from({"idempotency_key": idempotency_key}), user_id=user_id,
        payload=params, run=lambda: _record_receipt(**params, user_id=user_id), load=_load_receipt)


async def receipt_accounts() -> list[dict]:
    """Rekening yang bisa menerima pembayaran AR: aktif & bertaut akun GL (GET /api/ar/receipt-accounts, tanpa saldo)."""
    from services import cash_bank_service as cb
    return [{k: a.get(k) for k in ("id", "code", "name", "type", "type_label", "bank", "outlet_id")}
            for a in await cb.list_accounts() if a.get("gl_account_id")]


async def default_receipt_account(payment_method: str | None, payment_method_id: str | None,
                                  bank_account_id: str | None) -> str | None:
    """M-474: pembayaran transfer/giro/VA tanpa rekening dulu diam-diam masuk rekening bank utama. Satu rekening bank →
    dipakai; lebih dari satu → wajib dipilih; belum ada rekening terdaftar → akun bank bawaan Pemetaan Akun."""
    from core.enums import PaymentMethodType as PMT, normalize_payment_type
    from core.exceptions import ValidationError
    if bank_account_id or payment_method_id or normalize_payment_type(payment_method or PMT.TRANSFER) != PMT.TRANSFER:
        return bank_account_id
    banks = [a for a in await receipt_accounts() if a["type"] == "bank"]
    if len(banks) > 1:
        raise ValidationError("Pilih rekening bank yang menerima uang ini", field="bank_account_id",
                              code="RECEIPT_ACCOUNT_REQUIRED")
    return banks[0]["id"] if banks else None


async def receipt_debit_account(*, payment_method: str | None, payment_method_id: str | None,
                                bank_account_id: str | None, outlet_id: str | None) -> str:
    """Akun DEBIT receipt AR (temuan a): metode bayar master (`payment_method_id`) atau tipe `payment_method` (alias
    bank_transfer/giro/virtual_account → transfer) → `resolve_receipt_target`. Rekening bank yang dipilih menjadi
    tujuan tunai/transfer; untuk `other` rekening itu = akun eksplisit (bukan Kas diam-diam). Rekening tidak dikenal /
    tanpa akun COA → 400 (dulu diam-diam jatuh ke bank utama)."""
    from core.exceptions import ValidationError
    from services._journal._common import resolve_receipt_target, payment_method_kind
    from core.enums import PaymentMethodType as PMT
    db = get_db()
    ba = None
    if bank_account_id:
        ba = await db.bank_accounts.find_one({"id": bank_account_id, "deleted_at": None})
        if not ba or not ba.get("gl_account_id"):
            raise ValidationError("Rekening bank tidak ditemukan / belum terhubung ke akun COA", field="bank_account_id")
    if payment_method_id:
        pm = await db.payment_methods.find_one({"id": payment_method_id, "deleted_at": None})
        if not pm:
            raise ValidationError("Metode bayar tidak ditemukan", field="payment_method_id")
    else:
        pm = {"type": payment_method or PMT.TRANSFER, "name": payment_method or PMT.TRANSFER}
        if ba and payment_method_kind(pm) in PMT.NEEDS_ACCOUNT:
            pm["gl_account_id"] = ba["gl_account_id"]
    if ba:
        pm = {**pm, "bank_account_id": ba["id"]}
    return await resolve_receipt_target(pm, outlet_id, ba)


async def _load_receipt(receipt_id: str) -> dict:
    return serialize(await get_db().ar_receipts.find_one({"id": receipt_id}, {"_id": 0}) or {"id": receipt_id})


async def _record_receipt(
    invoice_id: str,
    receipt_date: str | None,
    amount: float,
    payment_method: str,
    reference: str | None,
    bank_account_id: str | None,
    notes: str | None,
    *,
    user_id: str,
    payment_method_id: str | None = None,
) -> dict:
    db = get_db()
    invoice = await db.ar_invoices.find_one({"id": invoice_id, "deleted_at": None})
    if not invoice:
        from core.exceptions import NotFoundError
        raise NotFoundError("Invoice")

    from core.exceptions import ValidationError
    try:
        amount_sen = to_cents(amount)
    except (MoneyError, TypeError):
        raise ValidationError("Amount harus angka dengan maksimal 2 desimal", field="amount")
    if amount_sen <= 0:
        raise ValidationError("Amount harus lebih dari 0")
    amount = cents_to_float(amount_sen)

    out_sen = read_cents(invoice, "outstanding")
    if amount_sen > out_sen:   # R6-06: tanpa toleransi 0,01
        dec = 2 if amount_sen % 100 or out_sen % 100 else 0
        raise ValidationError(f"Nominal ({rp(amount, dec)}) melebihi sisa tagihan ({rp(cents_to_float(out_sen), dec)})",
                              field="amount")

    receipt_date = receipt_date or _biz_today()

    if invoice.get("status") not in ("sent", "partial", "overdue"):
        from core.exceptions import ValidationError
        raise ValidationError(moved_on("Invoice ini", invoice.get("status"), "tidak bisa menerima pembayaran"),
                              code="INVOICE_STATUS")

    from services import journal_service
    from services._ar.journal import invoice_outlet, resolve_ar_accounts
    outlet = await invoice_outlet(invoice)
    ar_coa_id, _rev, _ppn = await resolve_ar_accounts()
    bank_coa_id = await receipt_debit_account(payment_method=payment_method, payment_method_id=payment_method_id,
                                              bank_account_id=bank_account_id, outlet_id=invoice.get("outlet_id"))

    from pymongo import ReturnDocument
    now = datetime.now(timezone.utc).isoformat()
    receipt = make_ar_receipt(
        invoice_id=invoice_id,
        receipt_date=receipt_date,
        amount_sen=amount_sen,
        payment_method=payment_method,
        reference=reference,
        bank_account_id=bank_account_id,
        je_id=None,
        notes=notes,
        created_by=user_id,
    )
    if payment_method_id:
        receipt["payment_method_id"] = payment_method_id

    async def _write() -> None:
        # FIN-01: claim the amount on the invoice atomically BEFORE posting. Concurrent receipts
        # (double click, retry, bank feed) can no longer each read the same `outstanding` and post N JEs.
        # (Saldo = uang: `$inc` bersyarat ini ikut transaksi — receipt bersamaan bentrok WriteConflict lalu diulang
        # dengan saldo terkini; proses mati sebelum commit tidak meninggalkan saldo terpotong tanpa receipt/JE.)
        claimed = await db.ar_invoices.find_one_and_update(
            {"id": invoice_id, "deleted_at": None, "status": {"$in": ["sent", "partial", "overdue"]},
             "outstanding_sen": {"$gte": amount_sen}, **sen_ready("paid_amount")},
            [*inc_pipeline("paid_amount", amount_sen), *inc_pipeline("outstanding", -amount_sen),
             {"$set": {"updated_at": now}}],
            return_document=ReturnDocument.AFTER,
        )
        if not claimed:
            from core.exceptions import ConflictError
            raise ConflictError("Saldo invoice berubah (pembayaran lain sedang/sudah diproses) — muat ulang data")
        try:
            # P0-05: idempotency key = receipt id (event), not invoice id. JE failure aborts.
            je = await journal_service._post_journal(
                entry_date=receipt_date,
                description=f"Receipt {invoice['invoice_no']} from {invoice.get('customer_name', '')}",
                source_type="ar_receipt",
                source_id=receipt["id"],
                lines=[
                    {"coa_id": bank_coa_id, "dr_sen": amount_sen, "cr_sen": 0,
                     "memo": f"Receipt {invoice['invoice_no']}"},
                    {"coa_id": ar_coa_id, "dr_sen": 0, "cr_sen": amount_sen, "memo": f"Clear AR {invoice['invoice_no']}"},
                ],
                user_id=user_id,
                dim_outlet=outlet,
            )
        except Exception:
            if tx_active():
                raise  # transaksi dibatalkan utuh oleh run_in_transaction — kompensasi tidak perlu
            await db.ar_invoices.update_one({"id": invoice_id, **sen_ready("paid_amount"), **sen_ready("outstanding")},
                                            [*inc_pipeline("paid_amount", -amount_sen),
                                             *inc_pipeline("outstanding", amount_sen)])
            raise
        receipt["je_id"] = je["id"]
        receipt.pop("_id", None)  # percobaan ulang transaksi: _id dari insert yang dibatalkan tidak dipakai lagi
        await db.ar_receipts.insert_one(receipt)  # money-ok: models/ar.make_ar_receipt (dual + mark)

        # L-32: JANGAN $set paid_amount/outstanding dari snapshot `claimed` — receipt lain yang berjalan bersamaan
        # sudah meng-$inc nilai itu dan akan tertimpa. Status diturunkan dari nilai TERKINI dengan update bersyarat.
        await db.ar_invoices.update_one({"id": invoice_id},
                                        {"$set": {"updated_at": now}, "$push": {"receipts": receipt["id"]}})
        await db.ar_invoices.update_one(
            {"id": invoice_id, "outstanding_sen": {"$lte": 0}, "status": {"$in": ["sent", "partial", "overdue"]}},
            {"$set": {"status": "paid", "updated_at": now}})
        await db.ar_invoices.update_one(
            {"id": invoice_id, "outstanding_sen": {"$gt": 0}, "status": {"$in": ["sent", "overdue"]}},
            {"$set": {"status": "partial", "updated_at": now}})

    await run_in_transaction(_write)
    return serialize(receipt)
