"""AR Bad Debt Write-off service.

JE (akun dari Pemetaan Akun, bukan kode literal):
  Dr  bad_debt_expense   Beban Piutang Tak Tertagih
  Cr  ar_receivable      Piutang Usaha

P0-5 (audit data 2026-12-12; L-02 / E-06 / R4-15 / R4-16): dulu galat JE ditelan (dan akun 6500 tidak ada di COA standar)
sehingga invoice menjadi `written_off` dengan outstanding 0 tanpa jurnal — piutang di GL tetap ada selamanya. Sekarang:
- hanya invoice sent/partial/overdue; tanggal write-off dicek terhadap kunci periode;
- akun di-resolve SEBELUM ada perubahan (kosong → 409 GL_MAPPING_MISSING);
- klaim atomik + `$inc outstanding` bersyarat (pola `receipt`): write-off/pembayaran bersamaan → tepat satu yang menang;
- JE wajib; gagal → saldo & status dikembalikan, galat diteruskan (UI tidak menampilkan "berhasil").

SoD (P2-5 / L-42): pembuat invoice tidak boleh me-write-off piutang invoicenya sendiri (menghapus tagihan buatan sendiri
tanpa pemeriksa) — kecuali izin eksplisit `finance.sod.override`, tercatat di audit log.
"""
from __future__ import annotations

import logging
from core.clock import today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime, timezone

from pymongo import ReturnDocument

from core.db import get_db, serialize
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import cents_to_float, dual, inc_pipeline, read_cents, sen_ready
from core.status_labels import status_label
from services._ar.journal import invoice_outlet

logger = logging.getLogger("aurora.ar.write_off")

SOURCE_TYPE = "ar_write_off"
WRITABLE_STATUSES = ("sent", "partial", "overdue")
_VIA = "writing_off"


async def write_off_invoice(
    invoice_id: str,
    *,
    reason: str,
    write_off_date: str | None = None,
    user_id: str,
    user: dict | None = None,
) -> dict:
    """Write off an overdue/unpaid AR invoice.

    Creates a JE: Dr Bad Debt Expense / Cr AR Receivable (wajib). Sets invoice status → 'written_off'.
    """
    from services import gl_mapping, journal_service
    from services._ar.journal import resolve_ar_accounts
    from services._journal._common import normalize_entry_date
    from services._period import assert_period_unlocked

    if not isinstance(reason, str) or not reason.strip():
        raise ValidationError("Alasan write-off wajib diisi", field="reason")
    reason = reason.strip()
    db = get_db()

    invoice = await db.ar_invoices.find_one({"id": invoice_id, "deleted_at": None})
    if not invoice:
        raise NotFoundError("Invoice tidak ditemukan")
    current_status = invoice.get("status") or ""
    if current_status not in WRITABLE_STATUSES:
        raise ConflictError(f"Invoice ini sekarang berstatus {status_label(current_status)}. Yang bisa di-write off hanya invoice "
                            "yang sudah terkirim dan belum lunas")
    out_sen = read_cents(invoice, "outstanding")       # F2 (ADR-0012): saldo dalam sen, tanpa toleransi 0,01
    outstanding = cents_to_float(out_sen)
    if out_sen <= 0:
        raise ValidationError("Invoice sudah lunas, tidak perlu di-write off")

    wo_date = normalize_entry_date(write_off_date or _biz_today())
    await assert_period_unlocked(wo_date[:7], action="write-off piutang")
    from services.approval_service import enforce_sod, load_actor, log_sod_override
    actor = await load_actor(user_id, user)
    sod_override = await enforce_sod("ar_write_off", serialize(invoice), actor, action="write_off", log=False)

    ar_coa_id, _rev, _ppn = await resolve_ar_accounts()
    bd_coa_id = await gl_mapping.resolve("bad_debt_expense")
    bd = await db.chart_of_accounts.find_one({"id": bd_coa_id, "deleted_at": None})
    if not bd or bd.get("is_postable") is False or bd.get("active") is False:
        raise ValidationError("Akun Beban Piutang Tak Tertagih (bad_debt_expense) di Pemetaan Akun tidak aktif / "
                              "bukan akun posting — perbaiki di Keuangan › Buku Besar › Pemetaan Akun",
                              field="bad_debt_expense")

    # Klaim atomik: status asal + saldo yang dibaca harus masih sama; outstanding dikurangi di filter yang sama.
    now = datetime.now(timezone.utc).isoformat()
    claimed = await db.ar_invoices.find_one_and_update(
        {"id": invoice_id, "deleted_at": None, "status": current_status, "outstanding_sen": out_sen},
        [*inc_pipeline("outstanding", -out_sen),
         {"$set": {"status": _VIA, "claim_from": current_status, "claimed_at": now, "updated_at": now}}],
        return_document=ReturnDocument.AFTER,
    )
    if not claimed:
        raise ConflictError("Saldo/status invoice berubah (pembayaran atau write-off lain sedang/sudah diproses) — "
                            "muat ulang data")

    try:
        je = await journal_service._post_journal(
            entry_date=wo_date,
            description=f"Write-off AR {invoice.get('invoice_no', invoice_id)} — {reason[:80]}",
            source_type=SOURCE_TYPE,
            source_id=invoice_id,
            lines=[
                {"coa_id": bd_coa_id, "dr_sen": out_sen, "cr_sen": 0,
                 "memo": f"Bad debt write-off {invoice.get('invoice_no', '')}"},
                {"coa_id": ar_coa_id, "dr_sen": 0, "cr_sen": out_sen,
                 "memo": f"Clear AR {invoice.get('invoice_no', '')} (write-off)"},
            ],
            user_id=user_id,
            dim_outlet=await invoice_outlet(invoice),
        )
        if not je or not je.get("id"):
            raise ValidationError("Jurnal write-off tidak terbentuk — write-off dibatalkan")
    except BaseException:
        await db.ar_invoices.update_one(
            {"id": invoice_id, "status": _VIA, **sen_ready("outstanding")},
            [*inc_pipeline("outstanding", out_sen),
             {"$set": {"status": current_status, "updated_at": datetime.now(timezone.utc).isoformat()}},
             {"$project": {"claim_from": 0, "claimed_at": 0}}],
        )
        raise

    await db.ar_invoices.update_one(
        {"id": invoice_id, "status": _VIA},
        {
            "$set": {
                "status": "written_off",
                **dual("outstanding", 0),
                **dual("written_off_amount", out_sen),
                "write_off_date": wo_date,
                "write_off_reason": reason,
                "write_off_je_id": je["id"],
                "write_off_by": user_id,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            "$unset": {"claim_from": "", "claimed_at": ""},
        },
    )
    if sod_override:
        await log_sod_override("ar_write_off", serialize(invoice), actor, action="write_off")

    return serialize({
        "invoice_id": invoice_id,
        "invoice_no": invoice.get("invoice_no", ""),
        "written_off_amount": outstanding,
        "write_off_date": wo_date,
        "je_id": je["id"],
        "status": "written_off",
    })
