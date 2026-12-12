"""AP settlement — single write-path for 'a GR got paid' (goods_receipts + ap_ledgers) dan, sejak P1-5 / L-11,
'hutang tanpa GR (saldo awal) dibayar' (`apply_ap_payment`, hanya ap_ledgers)."""
from __future__ import annotations

from datetime import datetime, timezone

from core.exceptions import ConflictError, NotFoundError, ValidationError

# P1-17 (three-way match): AP GR dengan selisih harga invoice vs PO di luar toleransi belum boleh dibayar
MATCH_BLOCKED = ("variance",)


def assert_payable(ap: dict | None) -> None:
    if ap and ap.get("match_status") in MATCH_BLOCKED:
        raise ConflictError("Hutang GR punya selisih three-way match (harga invoice vs PO) yang belum disetujui",
                            code="MATCH_VARIANCE")


async def get_ap(db, ap_ledger_id: str) -> dict | None:
    return await db.ap_ledgers.find_one({"id": ap_ledger_id, "deleted_at": None}, {"_id": 0})


async def open_ap_without_gr(db) -> list[dict]:
    """L-11: hutang terbuka tanpa GR (saldo awal hutang dari impor) — kandidat Payment."""
    return await db.ap_ledgers.find({"deleted_at": None, "gr_id": None, "status": {"$in": ["open", "partial"]},
                                     "balance": {"$gt": 0.01}}, {"_id": 0}).sort("invoice_date", 1).to_list(None)


async def refresh_ap_status(db, ap_id: str, *, now: str) -> None:
    """Turunkan `status`/`paid_at` hutang dari saldo & pembayaran TERKINI dengan update bersyarat (P1-7 / L-32).

    Dulu: `$inc` atomik lalu `$set {"balance": <snapshot>, "status": ...}` dengan filter hanya `id` — pembayaran/nota
    paralel yang selesai belakangan menimpa saldo yang sudah dikurangi pihak lain (lost update) dan status bisa mundur.
    Sekarang saldo HANYA diubah `$inc`; status = transisi bersyarat (status asal + kondisi saldo di filter); pembulatan
    saldo memakai compare-and-set pada nilai saldo yang dibaca."""
    await db.ap_ledgers.update_one(
        {"id": ap_id, "status": {"$in": ["open", "partial"]}, "balance": {"$lte": 0.01}},
        {"$set": {"status": "paid", "paid_at": now}})
    await db.ap_ledgers.update_one(
        {"id": ap_id, "status": {"$in": ["open", "paid"]}, "balance": {"$gt": 0.01}, "payments.0": {"$exists": True}},
        {"$set": {"status": "partial", "paid_at": None}})
    await db.ap_ledgers.update_one(
        {"id": ap_id, "status": {"$in": ["partial", "paid"]}, "balance": {"$gt": 0.01}, "payments.0": {"$exists": False}},
        {"$set": {"status": "open", "paid_at": None}})
    await _round_cas(db, "ap_ledgers", {"id": ap_id}, "balance")


async def _round_cas(db, coll: str, flt: dict, field: str) -> None:
    """Rapikan drift float (`$inc` berulang) dengan compare-and-set pada nilai yang dibaca — tidak menimpa `$inc` lain."""
    doc = await db[coll].find_one(flt, {field: 1, "id": 1})
    raw = (doc or {}).get(field)
    if isinstance(raw, (int, float)) and round(raw, 2) != raw:
        await db[coll].update_one({"id": doc["id"], field: raw}, {"$set": {field: round(raw, 2)}})


async def refresh_gr_payment_status(db, gr_id: str, *, now: str) -> None:
    """`payment_status` GR = f(paid_amount + credited_amount, grand_total) TERKINI, lewat update bersyarat (P1-7 / L-32).
    Satu aturan untuk pembayaran, pembatalan pembayaran, dan nota debit (dulu tiga salinan, masing-masing men-`$set`
    angka dari snapshot sendiri → lost update saat paralel)."""
    settled = {"$add": [{"$ifNull": ["$paid_amount", 0]}, {"$ifNull": ["$credited_amount", 0]}]}
    due = {"$subtract": [{"$ifNull": ["$grand_total", 0]}, 0.01]}
    await db.goods_receipts.update_one(
        {"id": gr_id, "paid_amount": {"$lt": 0}}, {"$set": {"paid_amount": 0.0}})
    await db.goods_receipts.update_one(
        {"id": gr_id, "payment_status": {"$ne": "paid"}, "$expr": {"$gte": [settled, due]}},
        {"$set": {"payment_status": "paid", "paid_at": now}})
    await db.goods_receipts.update_one(
        {"id": gr_id, "payment_status": {"$ne": "partial"},
         "$expr": {"$and": [{"$lt": [settled, due]}, {"$gt": [settled, 0.01]}]}},
        {"$set": {"payment_status": "partial", "paid_at": None}})
    await db.goods_receipts.update_one(
        {"id": gr_id, "payment_status": {"$ne": "unpaid"}, "$expr": {"$lte": [settled, 0.01]}},
        {"$set": {"payment_status": "unpaid", "paid_at": None}})
    await _round_cas(db, "goods_receipts", {"id": gr_id}, "paid_amount")


async def _settle_ap(db, ap: dict, *, amount: float, payment_ref, payment_id, payment_date, now: str) -> bool:
    """$inc bersyarat di AP (FIN-07). False = pembayaran ini sudah tercatat (idempoten)."""
    if payment_id and any(p.get("payment_id") == payment_id for p in ap.get("payments", [])):
        return False
    res = await db.ap_ledgers.update_one(
        {"id": ap["id"], "balance": {"$gte": amount - 0.01}, "payments.payment_id": {"$ne": payment_id},
         "status": {"$in": ["open", "partial"]}},
        {"$inc": {"balance": -amount},
         "$set": {"updated_at": now},
         "$push": {"payments": {"payment_id": payment_id, "amount": amount,
                                "payment_ref": payment_ref, "payment_date": payment_date, "at": now}}},
    )
    if res.modified_count == 0:
        fresh = await db.ap_ledgers.find_one({"id": ap["id"]})
        if payment_id and any(p.get("payment_id") == payment_id for p in (fresh or {}).get("payments", [])):
            return False
        if (fresh or {}).get("status") not in ("open", "partial"):
            raise ConflictError(f"Hutang berstatus {(fresh or {}).get('status')} — tidak bisa dibayar")
        raise ValidationError(
            f"Pembayaran {amount} melebihi saldo AP {float((fresh or {}).get('balance', 0)):.2f}")
    await refresh_ap_status(db, ap["id"], now=now)
    return True


async def apply_ap_payment(db, *, ap_ledger_id: str, amount: float, payment_ref: str | None = None,
                           payment_id: str | None = None, payment_date: str | None = None) -> None:
    """L-11 (audit 2026-12-12): hutang tanpa GR (saldo awal hutang dari impor) dilunasi lewat Payment / Payment Run
    dengan aturan yang sama dengan hutang GR — idempoten per payment_id, `$inc` bersyarat, lebih bayar ditolak."""
    now = datetime.now(timezone.utc).isoformat()
    amount = round(float(amount or 0), 2)
    if amount <= 0:
        return
    ap = await db.ap_ledgers.find_one({"id": ap_ledger_id, "deleted_at": None})
    if not ap:
        raise NotFoundError("Hutang (AP) tidak ditemukan")
    if ap.get("gr_id"):
        raise ValidationError("Hutang dari GR dibayar lewat gr_id", field="ap_ledger_id")
    await _settle_ap(db, ap, amount=amount, payment_ref=payment_ref, payment_id=payment_id,
                     payment_date=payment_date, now=now)


async def revert_ap_payment(db, *, ap_ledger_id: str, amount: float, payment_id: str) -> None:
    """Kompensasi apply_ap_payment bila jurnal bank yang menyusul gagal (fallback tanpa transaksi)."""
    now = datetime.now(timezone.utc).isoformat()
    amount = round(float(amount or 0), 2)
    res = await db.ap_ledgers.update_one(
        {"id": ap_ledger_id, "deleted_at": None, "payments.payment_id": payment_id},
        {"$inc": {"balance": amount}, "$pull": {"payments": {"payment_id": payment_id}},
         "$set": {"updated_at": now}})
    if res.modified_count:
        await refresh_ap_status(db, ap_ledger_id, now=now)


async def apply_gr_payment(db, *, gr_id: str, amount: float, payment_ref: str | None = None,
                           payment_id: str | None = None, payment_date: str | None = None) -> None:
    """FIN-07: idempotent per payment_id, atomic $inc, overpayment rejected (not clamped)."""
    now = datetime.now(timezone.utc).isoformat()
    amount = round(float(amount or 0), 2)
    if amount <= 0:
        return
    ap = await db.ap_ledgers.find_one({"gr_id": gr_id, "deleted_at": None})
    gr = await db.goods_receipts.find_one({"id": gr_id})
    if gr and gr.get("status") in ("reversing", "reversed"):
        raise ConflictError("GR sudah/sedang dibatalkan — tidak bisa dibayar")
    if ap:
        assert_payable(ap)
        if not await _settle_ap(db, ap, amount=amount, payment_ref=payment_ref, payment_id=payment_id,
                                payment_date=payment_date, now=now):
            return  # already applied

    if gr:
        await db.goods_receipts.update_one({"id": gr_id}, {"$inc": {"paid_amount": amount}, "$set": {"updated_at": now}})
        await refresh_gr_payment_status(db, gr_id, now=now)   # F3c: debit note (credited_amount) ikut dihitung


async def revert_gr_payment(db, *, gr_id: str, amount: float, payment_id: str) -> None:
    """FIN-04: compensation for apply_gr_payment when the bank JE that should follow it fails."""
    now = datetime.now(timezone.utc).isoformat()
    amount = round(float(amount or 0), 2)
    res = await db.ap_ledgers.update_one(
        {"gr_id": gr_id, "deleted_at": None, "payments.payment_id": payment_id},
        {"$inc": {"balance": amount}, "$pull": {"payments": {"payment_id": payment_id}},
         "$set": {"updated_at": now}})
    if res.modified_count:
        ap = await db.ap_ledgers.find_one({"gr_id": gr_id, "deleted_at": None}, {"id": 1})
        if ap:
            await refresh_ap_status(db, ap["id"], now=now)
        res_gr = await db.goods_receipts.update_one({"id": gr_id}, {"$inc": {"paid_amount": -amount},
                                                                     "$set": {"updated_at": now}})
        if res_gr.matched_count:
            await refresh_gr_payment_status(db, gr_id, now=now)


async def payment_applied(db, payment_id: str) -> bool:
    """True bila pelunasan AP dari `payment_id` sudah tercatat di ap_ledgers (apply_gr_payment) — dipakai penyapu klaim
    untuk memastikan Payment yang macet `paying` belum memotong hutang sebelum klaimnya dilepas (L-33 / R2-08)."""
    return bool(await db.ap_ledgers.find_one({"payments.payment_id": payment_id, "deleted_at": None}, {"_id": 1}))
