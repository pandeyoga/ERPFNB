"""AP settlement — single write-path for 'a GR got paid' (goods_receipts + ap_ledgers) dan, sejak P1-5 / L-11,
'hutang tanpa GR (saldo awal) dibayar' (`apply_ap_payment`, hanya ap_ledgers).

F2 (ADR-0012, rencana §6): saldo hutang = `balance_sen` (int). Potong/kembalikan saldo + catat/hapus entri `payments`
dalam SATU update pipeline (`money.inc_pipeline` + `$concatArrays`/`$filter`; cermin rupiah diturunkan dari sen).
Syarat "bayar ≤ saldo" dan status lunas dibandingkan dalam sen TANPA toleransi 0,01 (R6-06). Saldo GR
(`goods_receipts.paid_amount`) masih rupiah float sampai fase F4 — toleransinya tetap.
"""
from __future__ import annotations

from datetime import datetime, timezone

from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import HALF_UP, SEN_PER_RUPIAH, MoneyError, cents_to_float, dual, inc_pipeline, read_cents, to_cents
from core.status_labels import moved_on
from utils.rupiah import rp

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
                                     "balance_sen": {"$gt": 0}}, {"_id": 0}).sort("invoice_date", 1).to_list(None)


async def refresh_ap_status(db, ap_id: str, *, now: str) -> None:
    """Turunkan `status`/`paid_at` hutang dari saldo & pembayaran TERKINI dengan update bersyarat (P1-7 / L-32).

    Dulu: `$inc` atomik lalu `$set {"balance": <snapshot>, "status": ...}` dengan filter hanya `id` — pembayaran/nota
    paralel yang selesai belakangan menimpa saldo yang sudah dikurangi pihak lain (lost update) dan status bisa mundur.
    Sekarang saldo HANYA diubah `$inc`; status = transisi bersyarat (status asal + kondisi saldo di filter); pembulatan
    saldo memakai compare-and-set pada nilai saldo yang dibaca. F2: saldo dalam sen — lunas = tepat 0 sen (tanpa
    toleransi, tanpa pembulatan susulan)."""
    await db.ap_ledgers.update_one(
        {"id": ap_id, "status": {"$in": ["open", "partial"]}, "balance_sen": {"$lte": 0}},
        {"$set": {"status": "paid", "paid_at": now}})
    await db.ap_ledgers.update_one(
        {"id": ap_id, "status": {"$in": ["open", "paid"]}, "balance_sen": {"$gt": 0}, "payments.0": {"$exists": True}},
        {"$set": {"status": "partial", "paid_at": None}})
    await db.ap_ledgers.update_one(
        {"id": ap_id, "status": {"$in": ["partial", "paid"]}, "balance_sen": {"$gt": 0}, "payments.0": {"$exists": False}},
        {"$set": {"status": "open", "paid_at": None}})


async def _round_cas(db, coll: str, flt: dict, field: str) -> None:
    """Rapikan drift float (`$inc` berulang) dengan compare-and-set pada nilai yang dibaca — tidak menimpa `$inc` lain."""
    doc = await db[coll].find_one(flt, {field: 1, "id": 1})
    raw = (doc or {}).get(field)
    if isinstance(raw, (int, float)) and round(raw, 2) != raw:
        await db[coll].update_one({"id": doc["id"], field: raw}, {"$set": {field: round(raw, 2)}})


async def refresh_gr_payment_status(db, gr_id: str, *, now: str) -> None:
    """`payment_status` GR = f(paid_amount + credited_amount, grand_total) TERKINI, lewat update bersyarat (P1-7 / L-32).
    Satu aturan untuk pembayaran, pembatalan pembayaran, dan nota debit (dulu tiga salinan, masing-masing men-`$set`
    angka dari snapshot sendiri → lost update saat paralel).

    P4 / G19 (ADR-0015): `grand_total` dibaca dari `grand_total_sen` (rupiah = sen / 100 — ekspresi yang sama dengan
    cermin `money.inc_pipeline`), bukan cermin tersimpan; `paid_amount`/`credited_amount` GR belum di MONEY_SPEC."""
    settled = {"$add": [{"$ifNull": ["$paid_amount", 0]}, {"$ifNull": ["$credited_amount", 0]}]}
    grand_total = {"$divide": [{"$ifNull": ["$grand_total_sen", 0]}, SEN_PER_RUPIAH]}
    due = {"$subtract": [grand_total, 0.01]}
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


def _amount_sen(amount) -> int:
    """Nominal pembayaran (rupiah dari PAY) → sen; satu-satunya konversi masuk modul ini."""
    try:
        return to_cents(amount or 0, rounding=HALF_UP)
    except MoneyError as e:
        raise ValidationError(str(e), field="amount")


def _lit(v):
    """Konstanta di ekspresi pipeline: teks berawalan `$` dibungkus `$literal` (bukan path field)."""
    return {"$literal": v} if isinstance(v, str) and v.startswith("$") else v


def _push_payment(entry: dict) -> dict:
    """Tahap pipeline: tambah satu entri ke `payments` (pengganti `$push` di update pipeline)."""
    return {"$concatArrays": [{"$ifNull": ["$payments", []]}, [{k: _lit(v) for k, v in entry.items()}]]}


def _pull_payment(payment_id: str) -> dict:
    """Tahap pipeline: buang entri `payments` milik `payment_id` (pengganti `$pull`)."""
    return {"$filter": {"input": {"$ifNull": ["$payments", []]}, "as": "p",
                        "cond": {"$ne": ["$$p.payment_id", _lit(payment_id)]}}}


async def _settle_ap(db, ap: dict, *, amount_sen: int, payment_ref, payment_id, payment_date, now: str) -> bool:
    """Potong saldo AP bersyarat (FIN-07) dalam sen: saldo ≥ nominal PERSIS (R6-06: 224.000,01 atas sisa 224.000
    ditolak). False = pembayaran ini sudah tercatat (idempoten)."""
    if payment_id and any(p.get("payment_id") == payment_id for p in ap.get("payments", [])):
        return False
    entry = {"payment_id": payment_id, **dual("amount", amount_sen), "payment_ref": payment_ref,
             "payment_date": payment_date, "at": now}
    res = await db.ap_ledgers.update_one(
        {"id": ap["id"], "balance_sen": {"$gte": amount_sen}, "payments.payment_id": {"$ne": payment_id},
         "status": {"$in": ["open", "partial"]}},
        [*inc_pipeline("balance", -amount_sen),
         {"$set": {"updated_at": now, "payments": _push_payment(entry)}}],  # money-ok: entri = dual("amount") di atas
    )
    if res.modified_count == 0:
        fresh = await db.ap_ledgers.find_one({"id": ap["id"]})
        if payment_id and any(p.get("payment_id") == payment_id for p in (fresh or {}).get("payments", [])):
            return False
        if (fresh or {}).get("status") not in ("open", "partial"):
            raise ConflictError(moved_on("Hutang ini", (fresh or {}).get("status"), "tidak bisa dibayar"))
        left = read_cents(fresh or {}, "balance")
        digits = 2 if amount_sen % SEN_PER_RUPIAH or left % SEN_PER_RUPIAH else 0
        raise ValidationError(f"Pembayaran {rp(cents_to_float(amount_sen), digits)} melebihi sisa hutangnya, "
                              f"{rp(cents_to_float(left), digits)}")
    await refresh_ap_status(db, ap["id"], now=now)
    return True


async def _unsettle_ap(db, flt: dict, *, amount_sen: int, payment_id: str, now: str):
    """Kebalikan `_settle_ap` (kompensasi fallback): kembalikan saldo + hapus entri pembayaran, satu update."""
    return await db.ap_ledgers.update_one(
        {**flt, "deleted_at": None, "payments.payment_id": payment_id, "balance_sen": {"$exists": True}},
        [*inc_pipeline("balance", amount_sen),
         {"$set": {"updated_at": now, "payments": _pull_payment(payment_id)}}])  # money-ok: hanya membuang entri


async def apply_ap_payment(db, *, ap_ledger_id: str, amount: float, payment_ref: str | None = None,
                           payment_id: str | None = None, payment_date: str | None = None) -> None:
    """L-11 (audit 2026-12-12): hutang tanpa GR (saldo awal hutang dari impor) dilunasi lewat Payment / Payment Run
    dengan aturan yang sama dengan hutang GR — idempoten per payment_id, `$inc` bersyarat, lebih bayar ditolak."""
    now = datetime.now(timezone.utc).isoformat()
    amount_sen = _amount_sen(amount)
    if amount_sen <= 0:
        return
    ap = await db.ap_ledgers.find_one({"id": ap_ledger_id, "deleted_at": None})
    if not ap:
        raise NotFoundError("Hutang (AP) tidak ditemukan")
    if ap.get("gr_id"):
        raise ValidationError("Hutang dari GR dibayar lewat gr_id", field="ap_ledger_id")
    await _settle_ap(db, ap, amount_sen=amount_sen, payment_ref=payment_ref, payment_id=payment_id,
                     payment_date=payment_date, now=now)


async def revert_ap_payment(db, *, ap_ledger_id: str, amount: float, payment_id: str) -> None:
    """Kompensasi apply_ap_payment bila jurnal bank yang menyusul gagal (fallback tanpa transaksi)."""
    now = datetime.now(timezone.utc).isoformat()
    res = await _unsettle_ap(db, {"id": ap_ledger_id}, amount_sen=_amount_sen(amount), payment_id=payment_id, now=now)
    if res.modified_count:
        await refresh_ap_status(db, ap_ledger_id, now=now)


async def apply_gr_payment(db, *, gr_id: str, amount: float, payment_ref: str | None = None,
                           payment_id: str | None = None, payment_date: str | None = None) -> None:
    """FIN-07: idempotent per payment_id, atomic $inc, overpayment rejected (not clamped)."""
    now = datetime.now(timezone.utc).isoformat()
    amount_sen = _amount_sen(amount)
    amount = cents_to_float(amount_sen)     # GR (F4) masih rupiah
    if amount_sen <= 0:
        return
    ap = await db.ap_ledgers.find_one({"gr_id": gr_id, "deleted_at": None})
    gr = await db.goods_receipts.find_one({"id": gr_id})
    if gr and gr.get("status") in ("reversing", "reversed"):
        raise ConflictError("GR sudah/sedang dibatalkan — tidak bisa dibayar")
    if ap:
        assert_payable(ap)
        if not await _settle_ap(db, ap, amount_sen=amount_sen, payment_ref=payment_ref, payment_id=payment_id,
                                payment_date=payment_date, now=now):
            return  # already applied

    if gr:
        await db.goods_receipts.update_one({"id": gr_id}, {"$inc": {"paid_amount": amount}, "$set": {"updated_at": now}})
        await refresh_gr_payment_status(db, gr_id, now=now)   # F3c: debit note (credited_amount) ikut dihitung


async def revert_gr_payment(db, *, gr_id: str, amount: float, payment_id: str) -> None:
    """FIN-04: compensation for apply_gr_payment when the bank JE that should follow it fails."""
    now = datetime.now(timezone.utc).isoformat()
    amount_sen = _amount_sen(amount)
    amount = cents_to_float(amount_sen)     # GR (F4) masih rupiah
    res = await _unsettle_ap(db, {"gr_id": gr_id}, amount_sen=amount_sen, payment_id=payment_id, now=now)
    if res.modified_count:
        ap = await db.ap_ledgers.find_one({"gr_id": gr_id, "deleted_at": None}, {"id": 1})
        if ap:
            await refresh_ap_status(db, ap["id"], now=now)
        res_gr = await db.goods_receipts.update_one({"id": gr_id}, {"$inc": {"paid_amount": -amount},
                                                                     "$set": {"updated_at": now}})
        if res_gr.matched_count:
            await refresh_gr_payment_status(db, gr_id, now=now)


async def payment_ap(db, *, gr_id: str | None, ap_ledger_id: str | None) -> dict | None:
    """Catatan hutang yang dilunasi sebuah Payment (lewat GR atau langsung); None = Payment biaya, atau GR tanpa hutang."""
    if gr_id:
        return await db.ap_ledgers.find_one({"gr_id": gr_id, "deleted_at": None}, {"_id": 0})
    return await get_ap(db, ap_ledger_id) if ap_ledger_id else None


async def unsettle_payment(db, *, gr_id: str | None, ap_ledger_id: str | None, amount: float, payment_id: str) -> None:
    """M-467: Payment yang sudah dibayar dibatalkan → hutang & GR-nya terbuka lagi sebesar yang dibayar. Beda dari
    `revert_*` (kompensasi, diam bila entrinya tidak ada): entri yang hilang = galat, supaya jurnal tidak terbalik sendirian."""
    if not (gr_id or ap_ledger_id):
        return
    ap = await payment_ap(db, gr_id=gr_id, ap_ledger_id=ap_ledger_id)
    if not ap and gr_id:                 # GR lama tanpa catatan hutang: hanya `paid_amount` GR yang bertambah saat dibayar
        now = datetime.now(timezone.utc).isoformat()
        await db.goods_receipts.update_one({"id": gr_id}, {"$inc": {"paid_amount": -cents_to_float(_amount_sen(amount))},
                                                           "$set": {"updated_at": now}})
        await refresh_gr_payment_status(db, gr_id, now=now)
        return
    if not any(p.get("payment_id") == payment_id for p in (ap or {}).get("payments") or []):
        raise ConflictError("Pelunasan hutang dari Payment ini tidak ditemukan di buku hutang, jadi tidak bisa dibatalkan "
                            "otomatis. Hubungi admin sistem")
    if gr_id:
        await revert_gr_payment(db, gr_id=gr_id, amount=amount, payment_id=payment_id)
    else:
        await revert_ap_payment(db, ap_ledger_id=ap_ledger_id, amount=amount, payment_id=payment_id)


async def payment_applied(db, payment_id: str) -> bool:
    """True bila pelunasan AP dari `payment_id` sudah tercatat di ap_ledgers (apply_gr_payment) — dipakai penyapu klaim
    untuk memastikan Payment yang macet `paying` belum memotong hutang sebelum klaimnya dilepas (L-33 / R2-08)."""
    return bool(await db.ap_ledgers.find_one({"payments.payment_id": payment_id, "deleted_at": None}, {"_id": 1}))
