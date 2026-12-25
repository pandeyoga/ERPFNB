"""Payment Runs service — batch payment execution.

Workflow:
  draft → confirmed → posted  (or cancelled at draft/confirmed)

On post:
  - Validates all selected PAYs are still in 'approved' status
  - Non-WHT PAYs → single batch JE (Dr expense lines, Cr bank total)
  - WHT PAYs → individual JEs per payment via post_for_withholding_payment
    (bank outflow = gross - WHT; PPh recorded to ebupot_wh collection)
  - All JE IDs stored in je_ids; first batch JE also stored in je_id
"""
from __future__ import annotations

import logging
import uuid
from typing import Optional

from pymongo.errors import PyMongoError

from core.audit import log as audit_log
from core.claims import claim_transition
from core.db import get_db, serialize
from core.enums import PayStatus, is_legacy_weekly
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import cents_to_float, dual, read_cents, sum_cents
from core.status_labels import moved_on, status_label
from core.tx import run_in_transaction, tx_active
from core import outbox
from services import journal_service
from services._money.spec import mark
from services.master_refs import bank_gl_account
from services.payment_service import payment_outlet
from utils.number_series import next_doc_no
from core.clock import now_iso as _now, period_now, today_str

_LEGACY_MSG = "Payment Request mingguan lama (hanya-baca) — bukan Payment; buat Payment baru di Keuangan › Payments"

logger = logging.getLogger("aurora.payment_run")


# ====================== QUERY ======================

async def list_payment_runs(
    *,
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = 1,
    per_page: int = 20,
) -> tuple[list[dict], dict]:
    db = get_db()
    q: dict = {"deleted_at": None}
    if status:
        q["status"] = status
    if date_from:
        q.setdefault("payment_date", {})["$gte"] = date_from
    if date_to:
        q.setdefault("payment_date", {})["$lte"] = date_to
    skip = (page - 1) * per_page
    items = (
        await db.payment_runs
        .find(q)
        .sort([("created_at", -1)])
        .skip(skip)
        .limit(per_page)
        .to_list(per_page)
    )
    total = await db.payment_runs.count_documents(q)
    enriched = [await _enrich_summary(serialize(d)) for d in items]
    return enriched, {"page": page, "per_page": per_page, "total": total}


_STATE = {"draft": "masih draf dan belum dikonfirmasi", "confirmed": "sudah dikonfirmasi", "posting": "sedang dieksekusi",
          "posted": "sudah dieksekusi", "cancelled": "sudah dibatalkan"}


def _wrong_state(doc: dict, action: str) -> ConflictError:
    return ConflictError(f"{doc.get('doc_no') or 'Payment run'} {_STATE.get(doc['status'], doc['status'])}, jadi tidak bisa "
                         f"{action}. Muat ulang halaman")


async def get_payment_run(run_id: str, *, user: Optional[dict] = None) -> dict:
    db = get_db()
    doc = await db.payment_runs.find_one({"id": run_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Payment run tidak ditemukan")
    out = await _enrich_detail(serialize(doc))
    if user and doc["status"] in ("draft", "confirmed"):      # M-019: saldo kurang terlihat sebelum dieksekusi
        from services.cash_bank_service import funds_status
        pays = await db.payment_requests.find({"id": {"$in": doc.get("pay_ids") or []}, "deleted_at": None}).to_list(None)
        out["funds"] = await funds_status(doc.get("bank_account_id"), cents_to_float(_run_totals(pays)[1]), user=user,
                                          promises=False)
    return out


async def kpi() -> dict:
    db = get_db()
    period = period_now()   # bulan & tanggal WIB: 00:00–07:00 WIB dulu masih dihitung hari kemarin (UTC)
    base_q = {"deleted_at": None}

    draft_count = await db.payment_runs.count_documents({**base_q, "status": "draft"})
    confirmed_count = await db.payment_runs.count_documents({**base_q, "status": "confirmed"})

    # Posted this month
    start = f"{period}-01"
    cap = today_str()
    posted_docs = await db.payment_runs.find({
        **base_q, "status": "posted",
        "payment_date": {"$gte": start, "$lte": cap},
    }, {"total_amount": 1, "total_amount_sen": 1}).to_list(None)
    posted_amount = cents_to_float(sum_cents(read_cents(d, "total_amount") for d in posted_docs))
    posted_count = len(posted_docs)

    return {
        "draft": draft_count,
        "confirmed": confirmed_count,
        "posted_this_month": {"count": posted_count, "amount": posted_amount},
        "period": period,
    }


# ====================== MUTATIONS ======================

async def create_payment_run(payload: dict, *, user: dict) -> dict:
    """Create a draft payment run.

    Payload: {
        payment_date: "YYYY-MM-DD",
        bank_account_id: str,
        pay_ids: [str],   # list of approved payment_request IDs
        notes?: str,
    }
    """
    db = get_db()
    payment_date = (payload.get("payment_date") or "").strip()
    if not payment_date:
        raise ValidationError("payment_date wajib diisi")
    bank_account_id = (payload.get("bank_account_id") or "").strip()
    if not bank_account_id:
        raise ValidationError("bank_account_id wajib diisi")
    pay_ids = _unique_ids(payload.get("pay_ids") or [])
    if not pay_ids:
        raise ValidationError("pay_ids tidak boleh kosong")

    # Validate bank account
    ba = await db.bank_accounts.find_one({"id": bank_account_id, "deleted_at": None})
    if not ba:
        raise ValidationError("bank_account_id tidak valid")
    bank_gl_account(ba)   # M-390

    # Validate period lock
    from services._period import derive_period_from_date, assert_period_unlocked
    target_period = derive_period_from_date(payment_date)
    if target_period:
        await assert_period_unlocked(target_period, action="create Payment Run")

    # Validate all pay_ids exist and are approved
    pays = await db.payment_requests.find(
        {"id": {"$in": pay_ids}, "deleted_at": None}
    ).to_list(len(pay_ids) + 1)
    pay_map = {p["id"]: p for p in pays}

    errors = []
    for pid in pay_ids:
        p = pay_map.get(pid)
        if not p:
            errors.append(f"{pid}: tidak ditemukan")
        elif is_legacy_weekly(p):  # L-40 (A1-24): PR mingguan lama dulu lolos lalu gagal di jurnal
            errors.append(f"{p.get('doc_no', pid)}: {_LEGACY_MSG}")
        elif p["status"] != PayStatus.APPROVED:
            errors.append(f"{p.get('doc_no', pid)}: berstatus {status_label(p['status'])}, harus Disetujui dulu")
    if errors:
        raise ValidationError("Validasi payment gagal: " + "; ".join(errors))

    total_sen, net_sen = _run_totals(pays)
    total_amount = cents_to_float(total_sen)
    doc_no = await next_doc_no("PRN")

    doc = {
        "id": str(uuid.uuid4()),
        "doc_no": doc_no,
        "status": "draft",
        "payment_date": payment_date,
        "bank_account_id": bank_account_id,
        "pay_ids": list(pay_ids),
        **dual("total_amount", total_sen),
        **dual("net_amount", net_sen),
        "total_wht_sen": 0,   # F2: zero_default (cermin `total_wht` muncul saat posting)
        **mark("payment_runs"),
        "notes": (payload.get("notes") or "").strip() or None,
        "je_id": None,
        "je_ids": [],
        "created_by": user["id"],
        "created_at": _now(),
        "updated_at": _now(),
        "confirmed_at": None,
        "confirmed_by": None,
        "posted_at": None,
        "posted_by": None,
        "cancelled_at": None,
        "cancelled_by": None,
        "cancel_reason": None,
        "deleted_at": None,
    }
    await db.payment_runs.insert_one(doc)

    await audit_log(
        user_id=user["id"], entity_type="payment_run",
        entity_id=doc["id"], action="create",
        after={"doc_no": doc_no, "total_amount": total_amount, "pay_count": len(pay_ids)},
    )
    return await _enrich_detail(serialize(doc))


async def update_payment_run(run_id: str, payload: dict, *, user: dict) -> dict:
    """Update draft payment run (payment_date, bank_account_id, pay_ids, notes)."""
    db = get_db()
    doc = await db.payment_runs.find_one({"id": run_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Payment run tidak ditemukan")
    if doc["status"] != "draft":
        raise ConflictError(moved_on("Payment run ini", doc["status"], "tidak bisa diubah"))

    upd: dict = {"updated_at": _now()}
    if "payment_date" in payload:
        upd["payment_date"] = payload["payment_date"]
    if "notes" in payload:
        upd["notes"] = (payload.get("notes") or "").strip() or None
    if "pay_ids" in payload:
        pay_ids = _unique_ids(payload["pay_ids"] or [])
        if not pay_ids:
            raise ValidationError("pay_ids tidak boleh kosong")
        pays = await db.payment_requests.find(
            {"id": {"$in": pay_ids}, "deleted_at": None}
        ).to_list(len(pay_ids) + 1)
        pay_map = {p["id"]: p for p in pays}
        errors = []
        for pid in pay_ids:
            p = pay_map.get(pid)
            if not p:
                errors.append(f"{pid}: tidak ditemukan")
            elif is_legacy_weekly(p):
                errors.append(f"{p.get('doc_no', pid)}: {_LEGACY_MSG}")
            elif p["status"] != PayStatus.APPROVED:
                errors.append(f"{p.get('doc_no', pid)}: berstatus {status_label(p['status'])}, harus Disetujui dulu")
        if errors:
            raise ValidationError("Validasi: " + "; ".join(errors))
        upd["pay_ids"] = list(pay_ids)
        # L-30 / A1-02: net dihitung ulang bersama total (dulu tetap nilai lama → pratinjau run ≠ jurnal)
        total_sen, net_sen = _run_totals(pays)
        upd.update({**dual("total_amount", total_sen), **dual("net_amount", net_sen)})

    if "bank_account_id" in payload:
        ba = await db.bank_accounts.find_one({"id": payload["bank_account_id"], "deleted_at": None})
        if not ba:
            raise ValidationError("bank_account_id tidak valid")
        bank_gl_account(ba)
        upd["bank_account_id"] = payload["bank_account_id"]

    # P1-7: ubah hanya selama masih draft (ubah ∥ konfirmasi/eksekusi tidak mengganti isi run yang sedang dieksekusi)
    res = await db.payment_runs.update_one({"id": run_id, "status": "draft", "deleted_at": None}, {"$set": upd})
    if not res.matched_count:
        raise ConflictError("Payment run sudah dikonfirmasi/berubah — muat ulang halaman")
    fresh = await db.payment_runs.find_one({"id": run_id})
    return await _enrich_detail(serialize(fresh))


def _unique_ids(ids) -> list[str]:
    """L-30 / A1-02 (E-09): `pay_ids` dari klien dinormalisasi — id ganda dulu masuk dua kali ke baris debit jurnal batch
    (bank terkredit 2× untuk satu Payment) sementara klaim `paying` hanya menghitung id unik."""
    if not isinstance(ids, (list, tuple)):
        raise ValidationError("pay_ids harus berupa daftar id", field="pay_ids")
    return list(dict.fromkeys(str(i) for i in ids if i))


async def confirm_payment_run(run_id: str, *, user: dict) -> dict:
    """Transition draft → confirmed (final review before execution)."""
    db = get_db()
    doc = await db.payment_runs.find_one({"id": run_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Payment run tidak ditemukan")
    if doc["status"] != "draft":
        raise _wrong_state(doc, "dikonfirmasi")

    now = _now()
    # P1-7 (G1): konfirmasi ganda / konfirmasi ∥ batal → satu menang, sisanya 409
    await claim_transition("payment_runs", run_id, "draft", "confirmed", set_fields={
        "confirmed_at": now,
        "confirmed_by": user["id"],
        "updated_at": now,
    }, message="Payment run sudah berubah (dikonfirmasi/dibatalkan pengguna lain) — muat ulang halaman")
    await audit_log(user_id=user["id"], entity_type="payment_run", entity_id=run_id,
                    action="confirm", after={"status": "confirmed"})
    fresh = await db.payment_runs.find_one({"id": run_id})
    return await _enrich_detail(serialize(fresh))


async def post_payment_run(run_id: str, payload: dict, *, user: dict) -> dict:
    """Execute the payment run: post batch JE + mark all PAYs as paid.

    Payload (optional): { notes?: str, low_funds_reason?: str (wajib bila saldo rekening kurang, M-019) }
    """
    db = get_db()
    doc = await db.payment_runs.find_one({"id": run_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Payment run tidak ditemukan")
    if doc["status"] != "confirmed":
        raise _wrong_state(doc, "dieksekusi")
    # P2-5 / L-42 (A1-15): pembuat run tidak mengeksekusi run-nya sendiri (izin eksplisit finance.sod.override → audit)
    from services.approval_service import enforce_sod, log_sod_override
    sod_override = await enforce_sod("payment_run", doc, user, action="execute", log=False)

    payment_date = doc["payment_date"]
    bank_account_id = doc["bank_account_id"]
    pay_ids: list[str] = _unique_ids(doc.get("pay_ids") or [])   # L-30: run lama dengan id ganda

    # Period lock check
    from services._period import derive_period_from_date, assert_period_unlocked
    target_period = derive_period_from_date(payment_date)
    if target_period:
        await assert_period_unlocked(target_period, action="post Payment Run")

    # Fetch bank account
    ba = await db.bank_accounts.find_one({"id": bank_account_id, "deleted_at": None})
    if not ba:
        raise ValidationError("Bank account tidak ditemukan")
    cr_coa_id = bank_gl_account(ba)   # M-390: tidak jatuh ke bank utama

    # Re-validate all payments are still approved
    pays = await db.payment_requests.find(
        {"id": {"$in": pay_ids}, "deleted_at": None}
    ).to_list(len(pay_ids) + 1)
    pay_map = {p["id"]: p for p in pays}

    issues = []
    for pid in pay_ids:
        p = pay_map.get(pid)
        if not p:
            issues.append(f"{pid}: tidak ditemukan")
        elif is_legacy_weekly(p):
            issues.append(f"{p.get('doc_no', pid)}: {_LEGACY_MSG}")
        elif p["status"] != PayStatus.APPROVED:
            issues.append(f"{p.get('doc_no', pid)}: sekarang berstatus {status_label(p['status'])}")
    if issues:
        raise ConflictError("Eksekusi gagal — beberapa payment bermasalah: " + "; ".join(issues))
    for p in pays:
        p["outlet_id"] = await payment_outlet(p)   # M-018: biaya tetap ke tokonya di jurnal gabungan
    # P0-6 (E-08): PAY ber-PPh tanpa akun Utang PPh (data lama) → akun dari Pemetaan Akun SEBELUM klaim;
    # kosong → 409 dan run tetap 'confirmed'. Dulu PAY itu masuk JE batch BRUTO sementara net run sudah dipotong PPh.
    from services import tax_service
    for p in pays:
        if _has_wht(p) and not p.get("wh_coa_id"):
            if not p.get("wh_type"):
                raise ValidationError(f"{p.get('doc_no')}: PPh dipotong tanpa jenis PPh (wh_type)")
            p["wh_coa_id"] = await tax_service.resolve_wh_coa_id(p["wh_type"])
            await db.payment_requests.update_one({"id": p["id"], "status": "approved"},
                                                 {"$set": {"wh_coa_id": p["wh_coa_id"], "updated_at": _now()}})

    from services import cash_bank_service as cb
    async with cb.funds_guard(bank_account_id, cents_to_float(_run_totals(pays)[1]), user=user,
                              entity=("payment_run", run_id), reason=(payload or {}).get("low_funds_reason"),
                              action="eksekusi", promises=False) as low:          # M-019
        # FIN-03: claim the run and every payment atomically before any JE — a double click on "post"
        # or two runs sharing one PAY used to post the bank JE twice.
        claim = await db.payment_runs.update_one({"id": run_id, "status": "confirmed", "deleted_at": None},
                                                 {"$set": {"status": "posting", "updated_at": _now(),
                                                           "low_funds_notes": [low] if low else []}})
        if not claim.modified_count:
            raise ConflictError("Payment run sedang/sudah dieksekusi oleh proses lain")
        pay_claim = await db.payment_requests.update_many(
            {"id": {"$in": pay_ids}, "status": "approved", "deleted_at": None},
            {"$set": {"status": "paying", "payment_run_id": run_id, "updated_at": _now()}})
        if pay_claim.modified_count != len(set(pay_ids)):
            await _release_run_claims(db, run_id)
            raise ConflictError("Sebagian payment sedang dibayar oleh proses/run lain — eksekusi dibatalkan")
        # L-20 (audit data 2026-12-12): AP semua PAY → PPh potong → JE batch + JE PPh → PAY paid → run posted → audit =
        # SATU transaksi (core/tx.py). Replica set: galat/proses mati di tengah → tidak ada yang tersimpan. Klaim run &
        # PAY (`posting`/`paying`) di luar transaksi, dilepas bila transaksi gagal. Fallback standalone: kompensasi lama.
        try:
            await run_in_transaction(_execute_claimed_run, db, run_id, doc, ba, cr_coa_id, pays, pay_map, pay_ids,
                                     payment_date, user=user)
        except Exception:
            await _release_run_claims(db, run_id)
            raise

    # Setelah commit: notifikasi ke pembuat run (outbox, dicatat di transaksi — L-33)
    await outbox.flush([_posted_notice_key(run_id)])
    if sod_override:
        await log_sod_override("payment_run", doc, user, action="execute")
    fresh = await db.payment_runs.find_one({"id": run_id})
    return await _enrich_detail(serialize(fresh))


def _posted_notice_key(run_id: str) -> str:
    return f"payment_run:{run_id}:posted"


async def _release_run_claims(db, run_id: str) -> None:
    await db.payment_requests.update_many({"payment_run_id": run_id, "status": "paying"},
                                          {"$set": {"status": "approved"}, "$unset": {"payment_run_id": ""}})
    await db.payment_runs.update_one({"id": run_id, "status": "posting"}, {"$set": {"status": "confirmed"}})


async def _execute_claimed_run(db, run_id: str, doc: dict, ba: dict, cr_coa_id: str, pays: list,
                               pay_map: dict, pay_ids: list, payment_date: str, *, user: dict) -> None:
    """Semua tulisan eksekusi run; dijalankan di dalam `run_in_transaction` (bisa diulang utuh saat WriteConflict)."""
    # FIN-04: settle AP for GR-linked payments before any bank JE; revert all on failure
    from services._finance.ap_settlement import (apply_ap_payment, apply_gr_payment, revert_ap_payment,
                                                 revert_gr_payment)
    applied: list[dict] = []
    try:
        for pid in pay_ids:
            p = pay_map[pid]
            if p.get("gr_id"):
                await apply_gr_payment(db, gr_id=p["gr_id"], amount=cents_to_float(read_cents(p, "amount")),
                                       payment_ref=doc["doc_no"], payment_id=pid, payment_date=payment_date)
                applied.append(p)
            elif p.get("ap_ledger_id"):  # L-11: hutang saldo awal / tanpa GR
                await apply_ap_payment(db, ap_ledger_id=p["ap_ledger_id"], amount=cents_to_float(read_cents(p, "amount")),
                                       payment_ref=doc["doc_no"], payment_id=pid, payment_date=payment_date)
                applied.append(p)
        await _post_run_jes(db, run_id, doc, ba, cr_coa_id, pays, pay_map, pay_ids, payment_date, user=user)
    except Exception:
        if tx_active():
            raise  # transaksi dibatalkan utuh oleh run_in_transaction — kompensasi tidak perlu
        for p in applied:
            if p.get("gr_id"):
                await revert_gr_payment(db, gr_id=p["gr_id"], amount=cents_to_float(read_cents(p, "amount")),
                                        payment_id=p["id"])
            else:
                await revert_ap_payment(db, ap_ledger_id=p["ap_ledger_id"], amount=cents_to_float(read_cents(p, "amount")),
                                        payment_id=p["id"])
        raise


def _run_totals(pays: list[dict]) -> tuple[int, int]:
    """(total, neto) run dalam sen = Σ nominal Payment − Σ PPh dipotong (F2, ADR-0012)."""
    total = sum_cents(read_cents(p, "amount") for p in pays)
    return total, total - sum_cents(read_cents(p, "wh_amount") for p in pays if _has_wht(p))


def _has_wht(p: dict) -> bool:
    """P0-6: SATU predikat "PAY ber-PPh" untuk net run, pemisahan JE, dan pencatatan withholding."""
    return read_cents(p, "wh_amount") > 0          # P3/F7a: dalam sen


async def _post_run_jes(db, run_id: str, doc: dict, ba: dict, cr_coa_id: str, pays: list,
                        pay_map: dict, pay_ids: list, payment_date: str, *, user: dict) -> None:
    issues: list[str] = []
    bank_account_id = doc["bank_account_id"]

    # Build JE lines for non-WHT pays (WHT pays have individual JEs below)
    je_lines = []
    coa_cache: dict[str, dict] = {}
    for pid in pay_ids:
        p = pay_map[pid]
        dr_coa_id = p.get("gl_debit_id")
        if not dr_coa_id:
            issues.append(f"{p.get('doc_no', pid)}: gl_debit_id tidak ada")
            continue
        if dr_coa_id not in coa_cache:
            coa = await db.chart_of_accounts.find_one({"id": dr_coa_id})
            coa_cache[dr_coa_id] = coa or {}
        coa = coa_cache[dr_coa_id]
        amount = read_cents(p, "amount")
        desc_short = (p.get("description") or p.get("doc_no") or "")[:60]
        je_lines.append({
            "_pay_id": p["id"],  # internal tag for split logic
            "coa_id": dr_coa_id,
            "coa_code": coa.get("code"),
            "coa_name": coa.get("name"),
            "dr_sen": amount, "cr_sen": 0,
            "memo": f"{p['doc_no']}: {desc_short}",
            "dim_vendor": p["payee_id"] if p.get("payee_type") == "vendor" else None,
            "dim_employee": p["payee_id"] if p.get("payee_type") == "employee" else None,
            "dim_outlet": p.get("outlet_id"),
        })

    if issues:
        raise ValidationError("JE build gagal: " + "; ".join(issues))

    # Fetch bank COA
    if cr_coa_id not in coa_cache:
        coa_cr = await db.chart_of_accounts.find_one({"id": cr_coa_id})
        coa_cache[cr_coa_id] = coa_cr or {}
    coa_cr = coa_cache[cr_coa_id]

    # ── Split: non-WHT batch JE + WHT individual JEs ──────────────────────────
    all_je_ids: list[str] = []
    batch_je_id: Optional[str] = None

    wht_pays = [p for p in pays if _has_wht(p)]
    wht_pay_ids = {p["id"] for p in wht_pays}
    non_wht_lines = [ln for ln in je_lines if ln.get("_pay_id") not in wht_pay_ids]
    # Strip internal tag
    for ln in non_wht_lines:
        ln.pop("_pay_id", None)

    from models.tax import make_withholding_doc
    from services import tax_service
    reserved: dict[str, str] = {}          # pay_id → id catatan withholding sementara
    je_by_pay: dict[str, str] = {}
    try:
        # ── 0. Catat withholding (sementara) SEBELUM jurnal apa pun — gagal = galat, belum ada jurnal (P0-6)
        for pay in wht_pays:
            if not pay.get("wh_coa_id"):
                raise ValidationError(f"{pay.get('doc_no')}: akun Utang PPh belum ada")
            vendor_name = None
            if pay.get("payee_id"):
                v = await db.vendors.find_one({"id": pay["payee_id"]})
                vendor_name = (v or {}).get("name")
            rec = await tax_service.record_withholding(make_withholding_doc(
                source_type="payment_request", source_id=pay["id"],
                wh_type=pay.get("wh_type"), wh_subtype=pay.get("wh_subtype"),
                gross_amount=cents_to_float(read_cents(pay, "amount")),       # P3/F7a: rupiah tepat dari sen
                wh_rate=float(pay.get("wh_rate", 0) or 0),
                wh_amount=cents_to_float(read_cents(pay, "wh_amount")),
                period=payment_date[:7],
                payee_type=pay.get("payee_type", "vendor"), payee_id=pay.get("payee_id"),
                payee_name=vendor_name or pay.get("payee_text"),
                gl_withholding_id=pay.get("wh_coa_id"),
                journal_entry_id=None,
                created_by=user["id"],
                wh_date=payment_date, source_no=pay.get("doc_no"),
            ))
            reserved[pay["id"]] = rec["id"]

        # ── 1. Batch JE for non-WHT payments ──────────────────────────────────
        if non_wht_lines:
            batch_sen = sum_cents(ln["dr_sen"] for ln in non_wht_lines)
            batch_total = cents_to_float(batch_sen)
            stores = {ln["dim_outlet"] for ln in non_wht_lines}
            non_wht_lines.append({
                "coa_id": cr_coa_id,
                "coa_code": coa_cr.get("code"),
                "coa_name": coa_cr.get("name"),
                "dr_sen": 0, "cr_sen": batch_sen,
                "memo": f"Payment Run {doc['doc_no']} (batch) via {ba.get('bank','')} {ba.get('account_number','')}".strip(),
            })
            batch_je = await journal_service._post_journal(  # type: ignore[attr-defined]
                entry_date=payment_date,
                description=f"Payment Run {doc['doc_no']}: {len(non_wht_lines)-1} payments (batch) — Rp {batch_total:,.0f}".replace(",", "."),
                source_type="payment_run",
                source_id=run_id,
                lines=non_wht_lines,
                user_id=user["id"],
                dim_outlet=stores.pop() if len(stores) == 1 else None,   # campuran: baris bank gabungan tanpa toko
            )
            batch_je_id = batch_je["id"]
            all_je_ids.append(batch_je_id)

        # ── 2. Individual JEs for WHT payments (Cr bank NETO + Cr Utang PPh) ──
        # P0-14: any WHT JE failure aborts the whole run (JEs already posted are voided; run stays retryable)
        for pay in wht_pays:
            enriched = {**serialize(pay), "payment_date": payment_date, "wh_coa_id": pay.get("wh_coa_id")}
            je_wht = await journal_service.post_for_withholding_payment(  # type: ignore[attr-defined]
                enriched, cr_coa_id=cr_coa_id, user_id=user["id"],
            )
            if not je_wht or not je_wht.get("id"):
                raise ValidationError(f"JE PPh untuk {pay.get('doc_no')} tidak terbentuk")
            all_je_ids.append(je_wht["id"])
            je_by_pay[pay["id"]] = je_wht["id"]

        # ── 3. Resmikan catatan withholding (terlihat di daftar/e-Bupot)
        for pid, wh_id in reserved.items():
            await tax_service.finalize_withholding(wh_id, journal_entry_id=je_by_pay[pid])
    except Exception as e:  # noqa: BLE001
        logger.exception("payment run %s aborted while posting JEs/withholding", run_id)
        if tx_active():
            # Transaksi dibatalkan utuh (JE, PPh, AP) — kompensasi tidak perlu. Galat transient (WriteConflict)
            # diteruskan apa adanya agar run_in_transaction mengulang; galat lain dirapikan seperti biasa.
            if getattr(e, "status_code", 500) < 500 or (
                    isinstance(e, PyMongoError) and e.has_error_label("TransientTransactionError")):
                raise
            raise ValidationError(f"Eksekusi payment run gagal: {e}. Tidak ada payment yang ditandai paid.") from e
        if all_je_ids:
            await db.journal_entries.update_many(
                {"id": {"$in": all_je_ids}, "status": "posted"},
                {"$set": {"status": "void", "deleted_at": _now(), "void_reason": f"payment run {doc['doc_no']} aborted"}})
        for wh_id in reserved.values():
            await tax_service.discard_withholding(wh_id)
        if getattr(e, "status_code", 500) < 500:
            raise
        raise ValidationError(f"Eksekusi payment run gagal: {e}. Tidak ada payment yang ditandai paid.")

    # Totals
    total_sen, net_sen = _run_totals(pays)
    total_amount, total_wht = cents_to_float(total_sen), cents_to_float(total_sen - net_sen)
    primary_je_id = batch_je_id or (all_je_ids[0] if all_je_ids else None)

    # Mark each PAY as paid
    now = _now()
    for pid in pay_ids:
        p = pay_map[pid]
        # Use WHT-specific JE if this pay has WHT, otherwise batch JE
        pay_je_id = je_by_pay.get(p["id"]) if p["id"] in wht_pay_ids else batch_je_id
        # P1-7 (G1): hanya PAY yang diklaim run INI (`paying` + payment_run_id) yang ditandai lunas (CAS; gagal →
        # transaksi dibatalkan utuh)
        res = await db.payment_requests.update_one(
            {"id": pid, "status": "paying", "payment_run_id": run_id, "deleted_at": None}, {"$set": {
                "status": "paid",
                "paid_at": now,
                "paid_by": user["id"],
                "payment_date": payment_date,
                "payment_ref": doc["doc_no"],
                "bank_account_id": bank_account_id,
                "outlet_id": p.get("outlet_id"),
                "journal_entry_id": pay_je_id or primary_je_id,
                "updated_at": now,
            }})
        if not res.modified_count:
            raise ConflictError(f"{p.get('doc_no') or pid} tidak lagi diklaim payment run ini — eksekusi dibatalkan")
        # (AP on the linked GR was settled before the JE in _execute_claimed_run)
    # (notifikasi dikirim post_payment_run SETELAH transaksi commit)

    # Update run doc — P1-7 (G1): `posting` (klaim run ini) → `posted` (CAS)
    res = await db.payment_runs.update_one({"id": run_id, "status": "posting"}, {"$set": {
        "status": "posted",
        "posted_at": now,
        "posted_by": user["id"],
        "je_id": primary_je_id,
        "je_ids": all_je_ids,
        **dual("total_amount", total_sen),
        **dual("net_amount", net_sen),
        **dual("total_wht", total_sen - net_sen),
        "updated_at": now,
    }})
    if not res.modified_count:
        raise ConflictError("Payment run ini baru saja diproses di tempat lain, jadi tidak dieksekusi. Muat ulang halaman")

    await audit_log(user_id=user["id"], entity_type="payment_run", entity_id=run_id,
                    action="post", after={"je_ids": all_je_ids, "pay_count": len(pay_ids),
                                          "total_amount": total_amount, "total_wht": total_wht})
    # L-33 / P1-13: notifikasi ke pembuat run dicatat ATOMIK bersama status posted (outbox); dikirim post_payment_run
    # setelah commit, atau job outbox_dispatch bila proses mati/galat
    await outbox.enqueue("notification.push", {
        "user_id": doc.get("created_by") or user["id"], "type": "done",
        "title": f"Payment Run dieksekusi: {doc['doc_no']}",
        "body": f"{len(pay_ids)} payments · Rp {total_amount:,.0f}".replace(",", "."),
        "link": f"/finance/payment-runs/{run_id}", "source_type": "payment_run", "source_id": run_id,
    }, key=_posted_notice_key(run_id), source_type="payment_run", source_id=run_id)


async def cancel_payment_run(run_id: str, payload: dict, *, user: dict) -> dict:
    """Cancel a draft or confirmed payment run."""
    db = get_db()
    doc = await db.payment_runs.find_one({"id": run_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Payment run tidak ditemukan")
    if doc["status"] not in ("draft", "confirmed"):
        raise _wrong_state(doc, "dibatalkan")

    reason = (payload.get("reason") or "").strip() or None
    now = _now()
    # P1-7 (G1): batal ∥ eksekusi → satu menang (dulu batal bisa menimpa run yang sedang `posting`)
    await claim_transition("payment_runs", run_id, ["draft", "confirmed"], "cancelled", set_fields={
        "cancelled_at": now,
        "cancelled_by": user["id"],
        "cancel_reason": reason,
        "updated_at": now,
    }, message="Payment run sedang/sudah dieksekusi atau dibatalkan — muat ulang halaman")
    await audit_log(user_id=user["id"], entity_type="payment_run", entity_id=run_id,
                    action="cancel", after={"reason": reason})
    fresh = await db.payment_runs.find_one({"id": run_id})
    return await _enrich_detail(serialize(fresh))


# ====================== ENRICH ======================

async def _enrich_summary(doc: dict) -> dict:
    db = get_db()
    if doc.get("bank_account_id"):
        ba = await db.bank_accounts.find_one({"id": doc["bank_account_id"]})
        doc["bank_account_name"] = (f"{ba.get('bank', '')} {ba.get('account_number', '')} — {ba.get('name', '')}".strip(" —")
                                    if ba else "(rekening tidak ditemukan)")
    doc["pay_count"] = len(doc.get("pay_ids") or [])
    doc["has_wht"] = doc.get("total_wht", 0) > 0
    # Resolve created_by name
    if doc.get("created_by"):
        u = await db.users.find_one({"id": doc["created_by"]})
        doc["created_by_name"] = (u or {}).get("full_name") or (u or {}).get("email") or "(user tidak ditemukan)"
    return doc


async def _enrich_detail(doc: dict) -> dict:
    doc = await _enrich_summary(doc)
    db = get_db()
    pay_ids: list[str] = doc.get("pay_ids") or []
    if pay_ids:
        pays_raw = await db.payment_requests.find(
            {"id": {"$in": pay_ids}, "deleted_at": None}
        ).to_list(len(pay_ids) + 1)
        # Enrich payee names
        enriched_pays = []
        for p in pays_raw:
            ps = serialize(p)
            if ps.get("payee_type") == "vendor" and ps.get("payee_id"):
                v = await db.vendors.find_one({"id": ps["payee_id"]})
                ps["payee_name"] = (v or {}).get("name") or ps.get("payee_text") or ""
            elif ps.get("payee_type") == "employee" and ps.get("payee_id"):
                e = await db.employees.find_one({"id": ps["payee_id"]})
                ps["payee_name"] = (e or {}).get("full_name") or ps.get("payee_text") or ""
            else:
                ps["payee_name"] = ps.get("payee_text") or "-"
            enriched_pays.append(ps)
        # Sort by pay_ids order
        order = {pid: i for i, pid in enumerate(pay_ids)}
        enriched_pays.sort(key=lambda x: order.get(x["id"], 999))
        doc["payments"] = enriched_pays
    else:
        doc["payments"] = []
    # Resolve posted_by, confirmed_by
    for field in ("confirmed_by", "posted_by", "cancelled_by"):
        uid = doc.get(field)
        if uid:
            u = await db.users.find_one({"id": uid})
            doc[f"{field}_name"] = (u or {}).get("full_name") or (u or {}).get("email") or uid
    return doc


# ── rekonsiliasi bank: run yang ditransfer bank sekaligus ──

async def bank_transfers(*, bank_account_id: Optional[str], date_from: str, date_to: str) -> list[dict]:
    """Run terposting berisi ≥ 2 PAY: di rekening koran bisa muncul sebagai SATU transfer senilai total bersihnya."""
    q = {"deleted_at": None, "status": "posted", "payment_date": {"$gte": date_from, "$lte": date_to},
         "pay_ids.1": {"$exists": True}, **({"bank_account_id": bank_account_id} if bank_account_id else {})}
    return [d async for d in get_db().payment_runs.find(q, {"_id": 0}).sort("payment_date", 1)]


async def posted_run(run_id: str) -> Optional[dict]:
    return await get_db().payment_runs.find_one({"id": run_id, "status": "posted", "deleted_at": None}, {"_id": 0})


async def pays_of_runs(run_ids: list[str]) -> dict[str, list[str]]:
    """{id run: [id PAY]}."""
    return {d["id"]: _unique_ids(d.get("pay_ids") or []) async for d in get_db().payment_runs.find(
        {"id": {"$in": run_ids}}, {"_id": 0, "id": 1, "pay_ids": 1})} if run_ids else {}


async def run_claimed_pays(run_id: str) -> list[dict]:
    """PAY yang diklaim run `run_id` (status & field PPh) — dibaca penyapu klaim (services/claim_sweeper.py) untuk
    memeriksa efek uang run yang macet `posting` sebelum klaimnya dilepas (audit data 2026-12-12 L-33 / R2-08).
    P4 / G19 (ADR-0015): proyeksi menyertakan `wh_amount_sen` → `wh_amount` dihidrasi dari sen (`serialize` membuang
    `_sen`, bentuk keluaran tetap)."""
    return [serialize(p) async for p in get_db().payment_requests.find(
        {"payment_run_id": run_id, "deleted_at": None},
        {"_id": 0, "id": 1, "doc_no": 1, "status": 1, "wh_amount": 1, "wh_amount_sen": 1, "gr_id": 1})]
