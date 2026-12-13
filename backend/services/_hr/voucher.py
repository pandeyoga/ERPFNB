"""HR sub-module: Vouchers (issue + redeem).

Auto-extracted from former monolithic hr_service.py for maintainability.
"""
import re
import uuid
from datetime import datetime
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition, claimed
from core.db import get_db, serialize
from core.exceptions import (
    ConflictError, NotFoundError, ValidationError,
)
from core.money import HALF_UP, MoneyError, cents_to_float, dual, read_cents, to_cents
from services import journal_service
from services._money.spec import mark
from services.hr_constants import _now, _today
from utils.number_series import next_doc_no


async def list_vouchers(
    *, status: Optional[str] = None, batch_id: Optional[str] = None,
    search: Optional[str] = None,
    page: int = 1, per_page: int = 50, outlet_ids: Optional[list[str]] = None,
):
    db = get_db()
    q: dict = {"deleted_at": None}
    if outlet_ids is not None:  # P1-16: lingkup toko pemanggil (None = Group)
        q["outlet_id"] = {"$in": list(outlet_ids)}
    if status:
        q["status"] = status
    if batch_id:
        q["batch_id"] = batch_id
    if search:
        q["$or"] = [
            {"code": {"$regex": re.escape(search), "$options": "i"}},
            {"purpose": {"$regex": re.escape(search), "$options": "i"}},
            {"notes": {"$regex": re.escape(search), "$options": "i"}},
        ]
    skip = (page - 1) * per_page
    items = await db.vouchers.find(q).sort([("issue_date", -1), ("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.vouchers.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


async def issue_vouchers(payload: dict, *, user: dict) -> dict:
    """Issue voucher batch:
    payload: {value, qty, expire_date?, purpose, prefix?, outlet_id?, post_journal: bool}
    """
    db = get_db()
    qty = int(payload.get("qty", 1) or 1)
    if qty < 1 or qty > 1000:
        raise ValidationError("qty 1..1000")
    try:                                    # P3/F6 (ADR-0012): nilai voucher dalam integer sen
        value_sen = to_cents(payload.get("value", 0) or 0, rounding=HALF_UP)
    except (MoneyError, TypeError):
        raise ValidationError("value harus berupa angka") from None
    if value_sen <= 0:
        raise ValidationError("value harus > 0")
    value = cents_to_float(value_sen)
    purpose = (payload.get("purpose") or "marketing").strip().lower()
    if purpose not in ("marketing", "customer_comp", "staff", "replacement"):
        raise ValidationError("purpose tidak valid")
    prefix = (payload.get("prefix") or "VOC").upper()
    issue_date = payload.get("issue_date") or _today()
    expire_date = payload.get("expire_date")
    outlet_id = payload.get("outlet_id")
    post_je = bool(payload.get("post_journal", True))

    batch_id = str(uuid.uuid4())
    docs: list[dict] = []
    journals_created = 0
    for i in range(qty):
        seq_no = await next_doc_no("VOC")
        v = {
            "id": str(uuid.uuid4()),
            "code": f"{prefix}-{seq_no}",
            "batch_id": batch_id,
            **dual("value", value_sen),
            "issue_date": issue_date,
            "expire_date": expire_date,
            "issued_by": user["id"],
            "issued_to": payload.get("issued_to"),
            "purpose": purpose,
            "outlet_id": outlet_id,
            "status": "issued",
            "redeemed_at": None, **dual("redeemed_amount", 0),
            "redeemed_outlet_id": None, "redeemed_ref": None,
            "journal_entry_issue_id": None, "journal_entry_redeem_id": None,
            "notes": payload.get("notes"),
            "created_at": _now(), "updated_at": _now(), "deleted_at": None,
            "created_by": user["id"],
            **mark("vouchers"),
        }
        await db.vouchers.insert_one(v)
        if post_je:
            je = await journal_service.post_for_voucher_issue(v, user_id=user["id"])
            if je:
                await db.vouchers.update_one({"id": v["id"]},
                    {"$set": {"journal_entry_issue_id": je["id"]}})
                v["journal_entry_issue_id"] = je["id"]
                journals_created += 1
        docs.append(v)
    await audit_log(user_id=user["id"], entity_type="voucher_batch",
                    entity_id=batch_id, action="issue",
                    after={"qty": qty, "value": value, "purpose": purpose})
    return {
        "batch_id": batch_id,
        "qty": qty, "value": value, "purpose": purpose,
        "vouchers": [serialize(v) for v in docs],
        "journals_created": journals_created,
    }


async def redeem_voucher(code: str, payload: dict, *, user: dict) -> dict:
    """Redeem voucher sekali pakai.

    Audit data 2026-12-12 L-28 / E-14 / B-02 / R4-06: dulu status dicek di memori lalu `update_one({"id"})` tanpa
    filter status → 10 redeem bersamaan = 10× diskon, 1 jurnal. Sekarang klaim atomik `issued → redeeming → redeemed`
    (`core/claims.claimed`): hanya satu redeem yang menang (sisanya 409); jurnal gagal → voucher kembali `issued`."""
    db = get_db()
    v = await db.vouchers.find_one({"code": code, "deleted_at": None})
    if not v:
        raise NotFoundError(f"Voucher {code} tidak ditemukan")
    if v["status"] in ("redeeming", "redeemed"):
        raise ConflictError(f"Voucher {code} sudah dipakai")
    if v["status"] != "issued":
        raise ValidationError(f"Voucher status: {v['status']}, tidak bisa redeem")
    if _is_expired(v, _today()):
        try:
            await claim_transition("vouchers", v["id"], "issued", "expired")
        except ConflictError:
            pass
        raise ValidationError("Voucher sudah expired")
    # P3/F6 (ADR-0012): terpakai ≤ nilai dibandingkan dalam sen persis (dulu float); 0/kosong = senilai voucher
    value_sen = read_cents(v, "value")
    try:
        redeemed_sen = to_cents(payload.get("amount"), rounding=HALF_UP) if payload.get("amount") else value_sen
    except (MoneyError, TypeError):
        raise ValidationError("Amount redeem harus berupa angka") from None
    if redeemed_sen <= 0:
        raise ValidationError("Amount redeem harus > 0")
    if redeemed_sen > value_sen:
        raise ValidationError("Amount redeem melebihi value voucher")
    fields = {"redeemed_at": _now(), **dual("redeemed_amount", redeemed_sen),
              "redeemed_outlet_id": payload.get("outlet_id"), "redeemed_ref": payload.get("ref"),
              "redeemed_by": user["id"]}
    done: dict = dict(fields)  # ditulis bersama status akhir — gagal jurnal tidak meninggalkan data redeem
    # syarat atomik dalam sen di klaim: nilai voucher tersimpan ≥ nominal redeem (tanpa toleransi float)
    async with claimed("vouchers", v["id"], "issued", "redeeming", "redeemed", done_fields=done,
                       extra_filter={"value_sen": {"$gte": redeemed_sen}},
                       message=f"Voucher {code} sudah/sedang dipakai") as cur:
        je = await journal_service.post_for_voucher_redeem({**cur, **fields}, user_id=user["id"])
        if je:
            done["journal_entry_redeem_id"] = je["id"]
    await audit_log(user_id=user["id"], entity_type="voucher",
                    entity_id=v["id"], action="redeem",
                    after={"amount": cents_to_float(redeemed_sen)})
    return serialize(await db.vouchers.find_one({"id": v["id"]}))


async def issued_voucher_summary(*, outlet_ids: Optional[list[str]] = None) -> dict:
    """Voucher beredar (`issued`): jumlah + Σ nilai (kewajiban voucher) — satu angka untuk dasbor HR
    (`_hr_payroll/dashboard.py`; dulu query & `$sum value` float di sana). P3/F6: Σ `value_sen` → rupiah.
    `outlet_ids` = lingkup toko pemanggil (None = Group)."""
    db = get_db()
    q: dict = {"deleted_at": None, "status": "issued"}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    count = await db.vouchers.count_documents(q)
    rows = await db.vouchers.aggregate([{"$match": q}, {"$group": {"_id": None, "total": {"$sum": "$value_sen"}}}]
                                       ).to_list(1)
    return {"count": count, "liability": cents_to_float(rows[0]["total"]) if rows else 0.0}


def _is_expired(v: dict, today: str) -> bool:
    """Voucher lewat masa berlaku: `expire_date` (YYYY-MM-DD) < tanggal bisnis WIB hari ini (berlaku s.d. akhir hari itu)."""
    try:
        return datetime.strptime(str(v.get("expire_date") or "")[:10], "%Y-%m-%d").strftime("%Y-%m-%d") < today
    except ValueError:
        return False


async def expire_due_vouchers(*, today: Optional[str] = None) -> dict:
    """Tandai voucher `issued` yang lewat `expire_date` menjadi `expired` — dijalankan job harian `voucher_expiry_check`
    (L-55 / R2-18, audit data 2026-12-12: dulu hanya ditandai saat redeem dicoba, sehingga daftar & laporan voucher
    "beredar" memuat voucher mati). Atomik per dokumen (filter `status: issued`): voucher yang sedang/sudah di-redeem
    tidak tersentuh, dan redeem bersamaan tetap satu pemenang (`claimed` di `redeem_voucher`).

    Tanpa jurnal: semua tujuan voucher HR (marketing/customer_comp/staff/replacement) adalah voucher GRATIS — tidak ada
    pendapatan diterima di muka, jadi tidak ada breakage (PSAK 72 hanya untuk voucher yang dijual). Akrual beban saat
    terbit (Dr Beban / Cr Kewajiban Voucher, `post_for_voucher_issue`) untuk voucher yang kedaluwarsa masih tersisa di
    akun kewajiban — perlakuannya (balik akrual?) perlu konfirmasi akuntan, belum diotomatiskan."""
    from core.clock import today_str
    today = (today or today_str())[:10]
    db = get_db()
    ids = [d["id"] async for d in db.vouchers.find(
        {"status": "issued", "deleted_at": None, "expire_date": {"$type": "string", "$gt": "", "$lt": today}},
        {"_id": 0, "id": 1, "expire_date": 1}) if _is_expired(d, today)]
    if not ids:
        return {"expired": 0}
    res = await db.vouchers.update_many(
        {"id": {"$in": ids}, "status": "issued", "deleted_at": None},
        {"$set": {"status": "expired", "expired_at": _now(), "expired_by": "system", "updated_at": _now()}})
    return {"expired": res.modified_count}


async def count_expiring_vouchers(*, today: str, days: int = 7) -> int:
    """Jumlah voucher `issued` yang kedaluwarsa dalam `days` hari ke depan (notifikasi job `voucher_expiry_check`)."""
    from datetime import timedelta
    until = (datetime.strptime(today[:10], "%Y-%m-%d") + timedelta(days=days)).strftime("%Y-%m-%d")
    return await get_db().vouchers.count_documents(
        {"status": "issued", "deleted_at": None, "expire_date": {"$type": "string", "$gte": today[:10], "$lte": until}})
