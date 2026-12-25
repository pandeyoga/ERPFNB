"""HR sub-module: Vouchers (issue + redeem).

Auto-extracted from former monolithic hr_service.py for maintainability.
"""
import re
import uuid
from datetime import datetime
from typing import Awaitable, Callable, Optional

from core.audit import log as audit_log
from core.claims import claim_transition, claimed
from core.clock import date_label
from core.db import get_db, serialize
from core.exceptions import (
    ConflictError, NotFoundError, ValidationError,
)
from core.money import HALF_UP, MoneyError, cents_to_float, dual, read_cents, to_cents
from core.status_labels import status_label
from core.tx import run_in_transaction
from services import journal_service, outlet_reads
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
    v = await find_by_code(code)
    if not v:
        raise NotFoundError(f"Voucher {code} tidak ditemukan")
    await _assert_usable(v, on=_today())
    in_sales = await outlet_reads.voucher_in_sales_message(v["code"])
    if in_sales:
        raise ConflictError(in_sales)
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
    await _redeem(v, redeemed_sen, outlet_id=payload.get("outlet_id"), ref=payload.get("ref"), user=user)
    return serialize(await get_db().vouchers.find_one({"id": v["id"]}))


async def find_by_code(code: str) -> Optional[dict]:
    """Voucher terbitan perusahaan untuk kode ini (huruf besar/kecil bebas); None bila tidak ada."""
    return await get_db().vouchers.find_one({"code": (code or "").strip().upper(), "deleted_at": None})


async def why_unusable(v: dict, *, on: str) -> Optional[tuple[str, str]]:
    """(status, kalimat sebab) bila voucher tidak bisa dipakai pada tanggal `on`; None bila bisa (M-277). Toko penerbit
    (`outlet_id`) tidak membatasi: voucher perusahaan berlaku di semua toko."""
    code = v["code"]
    if v["status"] == "redeeming":
        return "used", f"Voucher {code} sedang dipakai di kasir lain."
    if v["status"] == "redeemed":
        return "used", await outlet_reads.voucher_used_message(code, v.get("redeemed_outlet_id"), v.get("redeemed_at"))
    if _is_expired(v, on):
        return "expired", f"Voucher {code} sudah kedaluwarsa. Masa berlakunya sampai {date_label(v['expire_date'])}."
    # `expired` tetapi masih berlaku pada `on`: penjualan hari terakhir yang baru divalidasi sesudah job harian menandainya
    if v["status"] not in ("issued", "expired"):
        return "invalid", f"Voucher {code} tidak bisa dipakai: statusnya {status_label(v['status'])}."
    return None


async def _assert_usable(v: dict, *, on: str) -> None:
    problem = await why_unusable(v, on=on)
    if not problem:
        return
    if problem[0] == "expired":
        await expire_due_vouchers(code=v["code"])
    raise (ConflictError if problem[0] == "used" else ValidationError)(problem[1])


async def _redeem(v: dict, redeemed_sen: int, *, outlet_id: Optional[str], ref: Optional[str], user: dict,
                  sales_date: Optional[str] = None, post_sales: Optional[Callable[[], Awaitable[dict]]] = None):
    """Klaim atomik + jurnal pemakaian. `post_sales` = jurnal laporan penjualan yang memakai voucher ini: keduanya terbit
    bersama atau tidak sama sekali, dan bertanggal sama. Mengembalikan jurnal penjualannya."""
    fields = {"redeemed_at": _now(), **dual("redeemed_amount", redeemed_sen), "redeemed_outlet_id": outlet_id,
              "redeemed_ref": ref, "redeemed_by": user["id"]}
    done: dict = dict(fields)  # ditulis bersama status akhir — gagal jurnal tidak meninggalkan data redeem
    # syarat atomik dalam sen di klaim: nilai voucher tersimpan ≥ nominal redeem (tanpa toleransi float)
    async with claimed("vouchers", v["id"], v["status"], "redeeming", "redeemed", done_fields=done,
                       extra_filter={"value_sen": {"$gte": redeemed_sen}},
                       message=f"Voucher {v['code']} sudah/sedang dipakai") as cur:
        async def _write():
            sales_je = await post_sales() if post_sales else None
            # tanpa jurnal terbit tidak ada kewajiban yang bisa dilepas (dulu akun kewajiban voucher menjadi minus)
            je = await journal_service.post_for_voucher_redeem(
                {**cur, **fields, "redeemed_at": sales_date or fields["redeemed_at"]}, user_id=user["id"]
            ) if cur.get("journal_entry_issue_id") else None
            return sales_je, je
        sales_je, je = await (run_in_transaction(_write) if post_sales else _write())
        if je:
            done["journal_entry_redeem_id"] = je["id"]
    await audit_log(user_id=user["id"], entity_type="voucher",
                    entity_id=v["id"], action="redeem",
                    after={"amount": cents_to_float(redeemed_sen), "outlet_id": outlet_id})
    return sales_je


async def redeem_in_sales(sales: dict, post_sales: Callable[[], Awaitable[dict]], *, user: dict) -> dict:
    """Finance memvalidasi laporan penjualan yang memakai voucher perusahaan (M-277): voucher terpakai senilai penuh dan
    jurnalnya terbit bersama jurnal penjualan. Percobaan ulang atas laporan yang sama tidak memakai voucher dua kali."""
    v = await find_by_code(sales["voucher_code"])
    if not v:
        raise ValidationError(f"Voucher {sales['voucher_code']} tidak ditemukan. Tolak laporan ini agar toko menghapus vouchernya.")
    if v["status"] == "redeemed" and v.get("redeemed_ref") == sales["id"]:
        return await post_sales()
    await _assert_usable(v, on=sales["sales_date"])
    return await _redeem(v, read_cents(v, "value"), outlet_id=sales["outlet_id"], ref=sales["id"], user=user,
                         sales_date=sales["sales_date"], post_sales=post_sales)


async def release_from_sales(sales: dict, *, user: dict) -> None:
    """M-462: laporan yang dibuka kembali memegang vouchernya sampai disahkan lagi. Kode yang dihapus atau diganti saat
    diperbaiki dilepas di sini: jurnal pemakaiannya dibalik di tanggal penjualan dan voucher bisa dipakai lagi, kecuali
    masa berlakunya sudah lewat."""
    from services._finance.journals import reverse_journal
    held = await get_db().vouchers.find({"redeemed_ref": sales["id"], "status": "redeemed", "deleted_at": None,
                                         "code": {"$ne": sales.get("voucher_code")}}, {"_id": 0}).to_list(None)
    for v in held:
        async def _write():
            je = v.get("journal_entry_redeem_id")
            rev = await reverse_journal(je, user=user, reason=f"Voucher {v['code']} dilepas dari laporan penjualan",
                                        allow_sources=("voucher_redeem",), entry_date=sales["sales_date"]) if je else None
            late = _is_expired(v, _today())             # dilepas sesudah masa berlakunya: tidak bisa dipakai lagi
            await claim_transition(
                "vouchers", v["id"], "redeemed", "expired" if late else "issued", extra_filter={"redeemed_ref": sales["id"]},
                set_fields={**dual("redeemed_amount", 0), "redeemed_at": None, "redeemed_outlet_id": None, "redeemed_ref": None,
                            "redeemed_by": None, "journal_entry_redeem_id": None, "updated_at": _now(),
                            **({"expired_at": _now(), "expired_by": "system"} if late else {})},
                push={"release_history": {"at": _now(), "by": user["id"], "sales_id": sales["id"],
                                          "reversal_je_id": (rev or {}).get("id")}})
        await run_in_transaction(_write)
        await audit_log(user_id=user["id"], entity_type="voucher", entity_id=v["id"], action="release",
                        after={"sales_id": sales["id"]})


async def redeemed_since(since: datetime, *, outlet_ids: Optional[list[str]], limit: int) -> list[dict]:
    """Voucher perusahaan yang dipakai sejak `since`, terbaru dulu; `outlet_ids` None = semua toko."""
    q: dict = {"status": "redeemed", "deleted_at": None, "redeemed_at": {"$gte": since.isoformat()}}
    if outlet_ids is not None:
        q["redeemed_outlet_id"] = {"$in": outlet_ids}
    return await get_db().vouchers.find(q, {"_id": 0}).sort("redeemed_at", -1).limit(limit).to_list(limit)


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


async def expire_due_vouchers(*, today: Optional[str] = None, code: Optional[str] = None) -> dict:
    """Tandai voucher `issued` yang lewat `expire_date` menjadi `expired` — dijalankan job harian `voucher_expiry_check`
    (L-55 / R2-18, audit data 2026-12-12: dulu hanya ditandai saat redeem dicoba, sehingga daftar & laporan voucher
    "beredar" memuat voucher mati). Atomik per dokumen (filter `status: issued`): voucher yang sedang/sudah di-redeem
    tidak tersentuh, dan redeem bersamaan tetap satu pemenang (`claimed` di `redeem_voucher`). Yang dipegang laporan
    penjualan dilewati: tamunya sudah memakainya, tinggal disahkan Finance. `code` = hanya voucher itu.

    Tanpa jurnal: semua tujuan voucher HR (marketing/customer_comp/staff/replacement) adalah voucher GRATIS — tidak ada
    pendapatan diterima di muka, jadi tidak ada breakage (PSAK 72 hanya untuk voucher yang dijual). Akrual beban saat
    terbit (Dr Beban / Cr Kewajiban Voucher, `post_for_voucher_issue`) untuk voucher yang kedaluwarsa masih tersisa di
    akun kewajiban — perlakuannya (balik akrual?) perlu konfirmasi akuntan, belum diotomatiskan."""
    from core.clock import today_str
    today = (today or today_str())[:10]
    db = get_db()
    held = await outlet_reads.codes_held_by_sales()
    q = {"status": "issued", "deleted_at": None, "expire_date": {"$type": "string", "$gt": "", "$lt": today},
         **({"code": code} if code else {})}
    ids = [d["id"] async for d in db.vouchers.find(q, {"_id": 0, "id": 1, "code": 1, "expire_date": 1})
           if _is_expired(d, today) and d["code"] not in held]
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
