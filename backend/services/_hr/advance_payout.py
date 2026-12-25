"""Pencairan kasbon oleh keuangan (M-357, keputusan pemilik 2026-12-25).

HR menyetujui → kasbon `approved` = menunggu dicairkan, belum ada jurnal. Orang keuangan memilih rekening & tanggal lalu
menandai dibayar: baru saat itu jurnal pencairan tercatat dan jadwal potongan berjalan (dihitung dari tanggal bayar).
Pencair bukan pembuat pengajuan, bukan penyetujunya, dan bukan penerimanya.
"""
from __future__ import annotations

import logging
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition, claimed
from core.clock import date_label, local_date_str, today_str
from core.db import get_db, serialize
from core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from core.money import cents_to_float, read_cents
from core.scope import and_outlet_scope
from services import journal_service
from services._hr.staff_pay_notices import tell_holders
from services.hr_constants import _now
from utils.rupiah import rp

logger = logging.getLogger("aurora.hr")

DISBURSE_PERM = "finance.advance.disburse"
PAGE = "/finance/staff-pay?tab=advances"
PAID_STATUSES = ("disbursing", "repaying", "settled")
# Yang perlu dilihat orang keuangan; alasan kasbon (urusan pribadi karyawan) tidak ikut
_FIELDS = ("id", "doc_no", "employee_id", "outlet_id", "advance_date", "principal", "terms_months", "status", "approved_at",
           "approved_by", "payment_date", "payment_ref", "bank_account_id", "bank_account_name", "paid_by", "created_by",
           "low_funds_notes")


def _approvers(adv: dict) -> set:
    chain = {c.get("approver_id") for c in adv.get("approval_chain") or [] if c.get("action") == "approved"}
    return {x for x in chain | {adv.get("approved_by")} if x}


async def _blocked_reason(adv: dict, user: dict) -> Optional[str]:
    """Mengapa `user` tidak boleh mencairkan kasbon ini walau berizin (None = boleh)."""
    if user["id"] in _approvers(adv):
        return "Anda yang menyetujui kasbon ini, jadi uangnya harus dikeluarkan orang keuangan lain."
    if adv.get("created_by") == user["id"]:
        return "Anda yang membuat pengajuan kasbon ini, jadi uangnya harus dikeluarkan orang keuangan lain."
    from services._hr.request_notices import account_of
    if await account_of(adv) == user["id"]:
        return "Ini kasbon Anda sendiri, jadi uangnya harus dikeluarkan orang keuangan lain."
    return None


async def list_to_pay(*, user: dict, paid: bool = False, outlet_ids: Optional[list[str]] = None) -> list[dict]:
    """Kasbon yang menunggu dicairkan (atau, `paid`, yang terakhir dicairkan) beserta boleh tidaknya `user` mencairkan."""
    db = get_db()
    q = and_outlet_scope({"deleted_at": None, "status": {"$in": list(PAID_STATUSES)} if paid else "approved"}, outlet_ids)
    rows = await db.employee_advances.find(q).sort([("paid_at", -1)] if paid else [("approved_at", 1)]).to_list(50 if paid else 500)
    emps = {e["id"]: e.get("full_name") async for e in db.employees.find(
        {"id": {"$in": [r.get("employee_id") for r in rows]}}, {"_id": 0, "id": 1, "full_name": 1})}
    outlets = {o["id"]: o.get("name") async for o in db.outlets.find(
        {"id": {"$in": [r.get("outlet_id") for r in rows]}}, {"_id": 0, "id": 1, "name": 1})}
    people = {u["id"]: u.get("full_name") async for u in db.users.find(
        {"id": {"$in": [r.get(k) for r in rows for k in ("approved_by", "paid_by") if r.get(k)]}},
        {"_id": 0, "id": 1, "full_name": 1})}
    out = []
    for r in rows:
        s = serialize(r)
        blocked = None if paid else await _blocked_reason(r, user)
        out.append({**{k: s.get(k) for k in _FIELDS}, "employee_name": emps.get(r.get("employee_id")),
                    "outlet_name": outlets.get(r.get("outlet_id")),
                    "approved_by_name": people.get(r.get("approved_by")), "paid_by_name": people.get(r.get("paid_by")),
                    "can_pay": not paid and blocked is None, "pay_blocked": blocked})
    return out


async def tell_finance(adv: dict, *, actor: dict) -> None:
    """Kabari pemegang izin pencairan bahwa ada kasbon yang menunggu uangnya."""
    amount = rp(cents_to_float(read_cents(adv, "principal")))
    await tell_holders(DISBURSE_PERM, title=f"Kasbon menunggu dicairkan: {adv.get('doc_no') or ''}".rstrip(": "),
                       body=f"{adv.get('employee_name') or 'Karyawan'}, {amount}. Sudah disetujui HR.", link=PAGE,
                       source_type="employee_advance", source_id=adv["id"], outlet_id=adv.get("outlet_id"),
                       skip={actor["id"], adv.get("created_by"), *_approvers(adv)})


async def _load_approved(adv_id: str) -> dict:
    d = await get_db().employee_advances.find_one({"id": adv_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Employee advance tidak ditemukan")
    if d["status"] in ("draft", "submitted", "awaiting_approval"):
        raise ConflictError("Kasbon ini masih menunggu persetujuan HR, jadi belum bisa dicairkan.", code="INVALID_STATE")
    if d["status"] != "approved":
        raise ConflictError("Kasbon ini sudah dicairkan atau dibatalkan. Muat ulang halaman.", code="INVALID_STATE")
    return d


async def disburse_advance(adv_id: str, payload: dict, *, user: dict) -> dict:
    """Tandai kasbon dibayar dari rekening & tanggal pilihan keuangan: `approved → disbursing` → jurnal → `repaying`.
    Jurnal gagal → status kembali `approved`; dua orang bersamaan → satu yang menang."""
    from services import cash_bank_service
    from services._hr.advances import _build_schedule, get_advance
    from services._period import assert_period_unlocked, derive_period_from_date
    d = await _load_approved(adv_id)
    blocked = await _blocked_reason(d, user)
    if blocked:
        raise ForbiddenError(blocked, code="APPROVAL_SOD_VIOLATION")
    payment_date = payload.get("payment_date") or today_str()
    if payment_date > today_str():
        raise ValidationError("Tanggal bayar tidak boleh sesudah hari ini", field="payment_date")
    approved_on = local_date_str(d.get("approved_at"))          # tanggal WIB; data lama bisa tanpa stempel persetujuan
    if approved_on and payment_date < approved_on:
        raise ValidationError(f"Kasbon ini baru disetujui {date_label(approved_on)}, jadi tanggal bayarnya tidak boleh sebelum "
                              "hari itu.", field="payment_date")
    await assert_period_unlocked(derive_period_from_date(payment_date), action="mencairkan kasbon")
    account = await cash_bank_service._account(payload.get("bank_account_id"), field="bank_account_id")
    monthly, schedule = _build_schedule(read_cents(d, "principal"), int(d.get("terms_months") or 1), payment_date)
    now = _now()
    done: dict = {"schedule": schedule, "disbursed_at": now, "paid_at": now, "paid_by": user["id"], "payment_date": payment_date,
                  "payment_ref": payload.get("payment_ref"), "bank_account_id": account["id"],
                  "bank_account_name": account.get("name")}
    async with cash_bank_service.funds_guard(account["id"], cents_to_float(read_cents(d, "principal")), user=user,
                                             entity=("employee_advance", adv_id),
                                             reason=payload.get("low_funds_reason")) as low:          # M-019
        async with claimed("employee_advances", adv_id, "approved", "disbursing", "repaying", done_fields=done,
                           message="Kasbon sedang/sudah dicairkan pengguna lain. Muat ulang halaman.") as doc:
            je = await journal_service.post_for_employee_advance(
                doc, user_id=user["id"], credit_coa_id=account["gl_account_id"], entry_date=payment_date)
            done.update({"journal_entry_id": je["id"] if je else None, **cash_bank_service.low_funds_fields(doc, low)})
    await audit_log(user_id=user["id"], entity_type="employee_advance", entity_id=adv_id, action="disburse",
                    after={"bank_account_id": account["id"], "payment_date": payment_date})
    adv = await get_advance(adv_id)
    first = (adv.get("schedule") or [{}])[0].get("due_date")
    amount = rp(cents_to_float(read_cents(d, "principal")))
    await _tell_requester(adv, title="Kasbon dibayar", key="paid", actor=user,
                          body=f"{amount} dibayar {date_label(payment_date)}. Potongan pertama {date_label(first)}.")
    return adv


async def cancel_approved_advance(adv_id: str, *, user: dict, reason: Optional[str]) -> dict:
    """Batalkan kasbon yang sudah disetujui tetapi belum dicairkan (mis. karyawan batal atau keluar)."""
    from services._hr.advances import get_advance
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValidationError("Alasan pembatalan wajib diisi (minimal 5 huruf)", field="reason")
    await _load_approved(adv_id)
    await claim_transition("employee_advances", adv_id, "approved", "cancelled", code="INVALID_STATE",
                           set_fields={"cancelled_at": _now(), "cancelled_by": user["id"], "cancel_reason": reason},
                           message="Kasbon ini sudah dicairkan atau dibatalkan. Muat ulang halaman.")
    await audit_log(user_id=user["id"], entity_type="employee_advance", entity_id=adv_id, action="cancel", reason=reason)
    adv = await get_advance(adv_id)
    await _tell_requester(adv, title="Kasbon tidak jadi dicairkan", key="cancelled", actor=user, body=f"Alasan: {reason}")
    return adv


async def _tell_requester(adv: dict, *, title: str, key: str, actor: dict, body: str) -> None:
    """Kabari pemilik kasbon (tautan Pengajuan Saya) dan pembuat pengajuannya (tautan layar HR)."""
    from core import outbox
    from services._hr.request_notices import account_of, own_request_link
    title = f"{title}: {adv.get('doc_no') or ''}".rstrip(": ")
    try:
        keys = []
        for uid in {await account_of(adv), adv.get("created_by")} - {None, actor["id"]}:
            link = await own_request_link("employee_advance", adv, uid) or "/hr/compensation?tab=advances"
            keys.append(await outbox.enqueue(
                "notification.push", {"user_id": uid, "type": "done" if key == "paid" else "warn", "title": title, "body": body,
                                      "link": link, "source_type": "employee_advance", "source_id": adv["id"]},
                key=f"advance-{key}:{adv['id']}:{uid}", source_type="employee_advance", source_id=adv["id"]))
        await outbox.flush(keys)
    except Exception:  # noqa: BLE001 — statusnya sudah tersimpan; kabar tidak boleh menggagalkannya
        logger.exception("kabar pencairan kasbon %s gagal", adv.get("id"))
