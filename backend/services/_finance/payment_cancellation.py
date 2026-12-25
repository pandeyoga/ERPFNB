"""Pembatalan Payment yang SUDAH DIBAYAR (M-467, keputusan pemilik 2026-12-25): transfer gagal, salah vendor.

Orang keuangan mengajukan + alasan (`cancellation_status` = submitted, status Payment tetap `paid`), lalu orang LAIN yang
berhak menyetujui Payment mengesahkan atau menolak. Tampil di Pusat Persetujuan sebagai jenis `payment_cancellation`.

Saat disahkan, SATU transaksi: jurnal bank dibalik (tanggal hari ini, aturan `reverse_journal`), hutang/GR terbuka lagi
sebesar yang dibayar, PPh dipotong & bukti potongnya batal, Payment → `cancelled` (tidak kembali siap bayar; bayar ulang =
Payment baru). Payment yang dibayar bersama yang lain dalam satu payment run berbagi satu jurnal: hanya bagiannya yang
dibalik, lewat jurnal bersumber `payment_cancellation`. Sudah dicocokkan ke rekening koran → ditolak, lepaskan dulu.
"""
from __future__ import annotations

from typing import Optional

from core import outbox
from core.audit import log as audit_log
from core.claims import claim_transition, release_claim
from core.clock import now_iso as _now, today_str
from core.db import get_db, serialize
from core.enums import PayCancelStatus, PayStatus, is_legacy_weekly
from core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from core.money import cents_to_float, read_cents
from core.security import load_scoped, outlet_in_scope, users_with_any_perm
from core.tx import run_in_transaction
from utils.rupiah import rp

ENTITY = "payment_cancellation"
_GONE = "Pengajuan pembatalan ini sudah diputus atau ditarik. Muat ulang halaman untuk melihat hasilnya"


async def _load(pay_id: str, user: dict) -> dict:
    doc = await load_scoped("payment_requests", pay_id, user, label="Payment")
    if is_legacy_weekly(doc):
        raise NotFoundError("Payment tidak ditemukan")
    return doc


def _reason(text: Optional[str], what: str) -> str:
    text = (text or "").strip()
    if not text:
        raise ValidationError(f"Alasan {what} wajib diisi", field="reason")
    return text


async def _payment_je(doc: dict) -> dict:
    je = await get_db().journal_entries.find_one({"id": doc.get("journal_entry_id"), "deleted_at": None})
    if not je or je.get("source_type") not in ("payment_request", "payment_run"):
        raise ConflictError(f"Jurnal pembayaran {doc['doc_no']} tidak ditemukan, jadi tidak bisa dibatalkan otomatis. Hubungi "
                            "admin sistem")
    return je


async def _assert_cancellable(doc: dict, je: dict) -> None:
    """Syarat yang bisa diperiksa sebelum ada yang ditulis; diperiksa saat mengajukan dan lagi saat mengesahkan."""
    from services._bank_recon.session import open_session_with_payment
    from services import credit_note_service
    from services._finance import ap_settlement
    if doc.get("reconciled_at") or je.get("reconciled_at"):
        raise ConflictError(f"{doc['doc_no']} sudah dicocokkan dengan rekening koran di sesi yang sudah selesai. Di Rekonsiliasi "
                            "Bank, buka sesinya, pilih Batalkan Rekonsiliasi, lepaskan pasangannya, lalu ulangi",
                            code="PAYMENT_RECONCILED")
    if session := await open_session_with_payment(doc):
        raise ConflictError(f"{doc['doc_no']} sudah dipasangkan dengan mutasi bank di sesi rekonsiliasi {session}. Lepaskan dulu "
                            "pasangannya di Rekonsiliasi Bank, lalu ulangi", code="PAYMENT_RECONCILED")
    ap = await ap_settlement.payment_ap(get_db(), gr_id=doc.get("gr_id"), ap_ledger_id=doc.get("ap_ledger_id"))
    if ap:
        await credit_note_service.assert_refunds_covered(ap, less_sen=read_cents(doc, "amount"))


async def _tell(user_ids: set, doc: dict, *, title: str, body: str, key: str, type_: str = "info") -> list[str]:
    """Catat notifikasi di outbox (ikut transaksi bila ada) → kunci untuk `outbox.flush` sesudah commit."""
    keys = []
    for uid in sorted(u for u in user_ids if u):
        keys.append(f"payment_request:{doc['id']}:{key}:{uid}")
        await outbox.enqueue("notification.push", {
            "user_id": uid, "type": type_, "title": title, "body": body, "link": f"/finance/payments/{doc['id']}",
            "source_type": "payment_request", "source_id": doc["id"],
        }, key=keys[-1], source_type="payment_request", source_id=doc["id"])
    return keys


async def _result(pay_id: str, user: dict) -> dict:
    from services import payment_service
    return await payment_service.get_payment(pay_id, user=user)


# ---------------- ajukan / tarik ----------------

async def request_cancellation(pay_id: str, *, user: dict, reason: Optional[str]) -> dict:
    text = _reason(reason, "pembatalan")
    doc = await _load(pay_id, user)
    if doc["status"] != PayStatus.PAID:
        raise ConflictError("Hanya Payment yang sudah dibayar yang diajukan pembatalannya. Muat ulang halaman")
    await _assert_cancellable(doc, await _payment_je(doc))
    now = _now()
    doc = await claim_transition(
        "payment_requests", pay_id, [None, PayCancelStatus.REJECTED, PayCancelStatus.WITHDRAWN], PayCancelStatus.SUBMITTED,
        field="cancellation_status", extra_filter={"status": PayStatus.PAID},
        set_fields={"cancellation_reason": text, "cancellation_requested_by": user["id"], "cancellation_requested_at": now},
        unset=["cancellation_decided_by", "cancellation_decided_at", "cancellation_note"],
        message="Pembatalan Payment ini sudah diajukan. Muat ulang halaman")
    await audit_log(user_id=user["id"], entity_type="payment_request", entity_id=pay_id, action="cancellation_request",
                    reason=text)
    from services._approval.queue import default_required_perms
    approvers = await users_with_any_perm(default_required_perms(ENTITY),
                                          projection={"_id": 0, "id": 1, "outlet_ids": 1, "role_ids": 1})
    await outbox.flush(await _tell(
        {u["id"] for u in approvers if u["id"] != user["id"] and outlet_in_scope(u, doc.get("outlet_id"))}, doc,
        title=f"Pembatalan {doc['doc_no']} menunggu Anda sahkan", body=f"{rp(_amount(doc))} · {text}", key=f"cancel_ask:{now}",
        type_="warn"))
    return await _result(pay_id, user)


async def withdraw_cancellation(pay_id: str, *, user: dict) -> dict:
    doc = await _load(pay_id, user)
    if doc.get("cancellation_requested_by") != user["id"]:
        raise ForbiddenError("Hanya yang mengajukan yang bisa menarik pengajuan pembatalan ini")
    await _close(doc, PayCancelStatus.WITHDRAWN, user=user)
    await audit_log(user_id=user["id"], entity_type="payment_request", entity_id=pay_id, action="cancellation_withdraw")
    return await _result(pay_id, user)


async def _close(doc: dict, to: str, *, user: dict, note: Optional[str] = None) -> dict:
    return await claim_transition(
        "payment_requests", doc["id"], PayCancelStatus.SUBMITTED, to, field="cancellation_status",
        extra_filter={"status": PayStatus.PAID, "cancellation_requested_at": doc.get("cancellation_requested_at")},
        set_fields={"cancellation_decided_by": user["id"], "cancellation_decided_at": _now(), "cancellation_note": note},
        message=_GONE)


# ---------------- putuskan (orang kedua) ----------------

async def _pending_for(pay_id: str, user: dict, *, allow: str) -> tuple[dict, dict]:
    from services._approval.authority import decide
    doc = await _load(pay_id, user)
    verdict = await decide(ENTITY, serialize(doc), user, warn=False)
    if verdict["code"] == "NOT_PENDING":
        raise ConflictError(_GONE)
    if not verdict[allow]:
        raise ForbiddenError(verdict["reason"], code=verdict["code"])
    return doc, verdict


async def reject_cancellation(pay_id: str, *, user: dict, reason: Optional[str]) -> dict:
    text = _reason(reason, "penolakan")
    doc, _ = await _pending_for(pay_id, user, allow="can_reject")
    if doc.get("cancellation_requested_by") == user["id"]:
        raise ForbiddenError("Ini pengajuan Anda sendiri. Bila tidak jadi, buka Payment-nya lalu pilih Tarik pengajuan",
                             code="OWN_REQUEST")
    await _close(doc, PayCancelStatus.REJECTED, user=user, note=text)
    await audit_log(user_id=user["id"], entity_type="payment_request", entity_id=pay_id, action="cancellation_reject",
                    reason=text)
    await outbox.flush(await _tell({doc["cancellation_requested_by"]} - {user["id"]}, doc,
                                   title=f"Pembatalan {doc['doc_no']} ditolak", body=text,
                                   key=f"cancel_no:{doc['cancellation_requested_at']}", type_="danger"))
    return await _result(pay_id, user)


async def approve_cancellation(pay_id: str, *, user: dict, note: Optional[str] = None) -> dict:
    doc, verdict = await _pending_for(pay_id, user, allow="can_approve")
    je = await _payment_je(doc)
    await _assert_cancellable(doc, je)
    # Klaim `paid → cancelling` di luar transaksi: dua pengesah bersamaan → satu menang, yang lain 409 tanpa efek
    doc = await claim_transition(
        "payment_requests", pay_id, PayStatus.PAID, PayStatus.CANCELLING, message=_GONE,
        extra_filter={"cancellation_status": PayCancelStatus.SUBMITTED, "reconciled_at": None,
                      "cancellation_requested_at": doc["cancellation_requested_at"]},
        set_fields={"claimed_at": _now(), "claim_from": PayStatus.PAID})
    try:
        keys = await run_in_transaction(_write_cancellation, doc, je, user, note)
    except BaseException:
        if not await money_returned(doc):      # fallback tanpa transaksi yang gagal di tengah → biarkan untuk penyapu klaim
            await release_claim("payment_requests", pay_id, PayStatus.CANCELLING, PayStatus.PAID,
                                unset=["claimed_at", "claim_from"])
        raise
    if verdict["sod_override"]:
        from services._approval.permissions import log_sod_override
        await log_sod_override(ENTITY, {**doc, "created_by": doc["cancellation_requested_by"]}, user, action="approve")
    await outbox.flush(keys)
    return await _result(pay_id, user)


def _amount(doc: dict) -> float:
    return cents_to_float(read_cents(doc, "amount"))


async def money_returned(doc: dict) -> bool:
    """Bukti jurnal pembayaran `doc` sudah dibalik (dipakai di sini & penyapu klaim `cancelling`)."""
    from services._finance.journals import live_journals_for_source
    je = await get_db().journal_entries.find_one({"id": doc.get("journal_entry_id")}, {"_id": 0, "reversed": 1})
    return bool((je or {}).get("reversed") or await live_journals_for_source(ENTITY, doc["id"]))


async def _reverse_money(doc: dict, je: dict, user: dict) -> dict:
    """Jurnal milik Payment ini sendiri dibalik utuh; jurnal gabungan payment run hanya dibalik sebesar Payment ini."""
    from services import journal_service
    from services._finance.journals import reverse_journal
    reason = f"Pembatalan {doc['doc_no']}: {doc['cancellation_reason']}"
    if je["source_type"] == "payment_request" or sum(1 for ln in je["lines"] if read_cents(ln, "dr")) == 1:
        return await reverse_journal(je["id"], user=user, reason=reason, allow_sources=("payment_request", "payment_run"))
    bank = next(ln for ln in je["lines"] if read_cents(ln, "cr"))
    sen = read_cents(doc, "amount")
    # baris biaya milik Payment ini (memo "‹nomor PAY›: …", `payment_runs._post_run_jes`): akun & toko baliknya sama persis
    cost = next((ln for ln in je["lines"] if str(ln.get("memo") or "").startswith(f"{doc['doc_no']}:")), None)
    if not cost or read_cents(cost, "dr") != sen:
        raise ConflictError(f"Baris {doc['doc_no']} tidak ditemukan di jurnal {je.get('doc_no')}, jadi tidak bisa dibatalkan "
                            "otomatis. Hubungi admin sistem")
    dims = ("coa_id", "dim_outlet", "dim_vendor", "dim_employee")
    memo = f"{doc['doc_no']} dibatalkan"
    return await journal_service._post_journal(  # type: ignore[attr-defined]
        entry_date=today_str(), description=f"{reason} (bagian dari {je.get('doc_no')})", source_type=ENTITY,
        source_id=doc["id"], user_id=user["id"], dim_outlet=je.get("outlet_id"), lines=[
            {**{k: bank.get(k) for k in dims}, "dr_sen": sen, "cr_sen": 0, "memo": memo},
            {**{k: cost.get(k) for k in dims}, "dr_sen": 0, "cr_sen": sen, "memo": memo}])


async def _write_cancellation(doc: dict, je: dict, user: dict, note: Optional[str]) -> list[str]:
    """Semua tulisan pengesahan, di dalam `run_in_transaction`. Jurnal lebih dulu: periode terkunci/sudah dibalik ditolak
    sebelum ada yang lain berubah."""
    from services import tax_service
    from services._finance import ap_settlement
    pay_id = doc["id"]
    rev = await _reverse_money(doc, je, user)
    await ap_settlement.unsettle_payment(get_db(), gr_id=doc.get("gr_id"), ap_ledger_id=doc.get("ap_ledger_id"),
                                         amount=_amount(doc), payment_id=pay_id)
    slips = await tax_service.cancel_withholding("payment_request", pay_id, user=user, reason=doc["cancellation_reason"])
    used = [s["bupot_ref"] for s in slips if s.get("bupot_ref")]
    tax_note = (f"Bukti potong {', '.join(used)} sudah pernah diekspor. Batalkan juga di Coretax" if used else None)
    now = _now()
    await claim_transition(
        "payment_requests", pay_id, PayStatus.CANCELLING, PayStatus.CANCELLED, extra_filter={"reconciled_at": None},
        set_fields={"cancellation_status": PayCancelStatus.APPROVED, "cancellation_decided_by": user["id"],
                    "cancellation_decided_at": now, "cancellation_note": (note or "").strip() or None,
                    "cancellation_je_id": rev["id"], "cancellation_je_no": rev.get("doc_no"),
                    "cancellation_tax_note": tax_note,
                    "cancelled_reason": doc["cancellation_reason"], "cancelled_at": now, "cancelled_by": user["id"]},
        unset=["claimed_at", "claim_from"], message=_GONE)
    await audit_log(user_id=user["id"], entity_type="payment_request", entity_id=pay_id, action="cancellation_approve",
                    reason=doc["cancellation_reason"], before={"status": PayStatus.PAID, "journal_entry_id": je["id"]},
                    after={"status": PayStatus.CANCELLED, "reversal_je_id": rev["id"], "withholding": [s["id"] for s in slips]})
    back = cents_to_float(read_cents(doc, "amount") - read_cents(doc, "wh_amount"))        # PPh yang dipotong tidak pernah keluar
    return await _tell({doc.get("cancellation_requested_by"), doc.get("created_by")} - {user["id"]}, doc,
                       title=f"Pembatalan {doc['doc_no']} disahkan",
                       body=". ".join(x for x in (f"{rp(back)} kembali ke pembukuan bank", tax_note) if x),
                       key=f"cancel_ok:{rev['id']}", type_="done")
