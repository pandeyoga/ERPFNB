"""Loyalty transaction service."""
from datetime import datetime, timezone
from typing import List, Optional
from motor.motor_asyncio import AsyncIOMotorDatabase
import logging
import re
import uuid

from pymongo.errors import DuplicateKeyError

from core.exceptions import ConflictError
from core.money import MoneyError, cents_to_float, dual, to_cents
from services._money.spec import mark

from models.loyalty_transaction import (
    LoyaltyTransactionInDB,
    LoyaltyTransactionResponse,
)
from services.customer_service import record_purchase, set_purchase_stats, update_customer_points
from utils.rupiah import rp

log = logging.getLogger("aurora.loyalty")


async def create_transaction(
    db: AsyncIOMotorDatabase,
    customer_id: str,
    transaction_type: str,
    points: int,
    description: str,
    reference_type: Optional[str] = None,
    reference_id: Optional[str] = None,
    created_by: Optional[str] = None,
    outlet_id: Optional[str] = None,
    amount_sen: Optional[int] = None,
) -> LoyaltyTransactionInDB:
    """Create loyalty transaction and update customer points.
    
    Args:
        transaction_type: earn, redeem, adjustment, expire
        points: Positive for earn, negative for redeem/expire
        amount_sen: nominal belanja (sen) bila baris ini belanja member — ikut menambah total belanja, kunjungan, dan
            kunjungan terakhir (M-297). Kosong = bukan belanja (penyesuaian, penukaran).
    """
    # Create transaction record
    transaction_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    
    transaction_doc = {
        "id": transaction_id,
        "customer_id": customer_id,
        "transaction_type": transaction_type,
        "points": points,
        "description": description,
        "reference_type": reference_type,
        "reference_id": reference_id,
        "created_at": now,
        "created_by": created_by,
        "outlet_id": outlet_id,  # POS-04: which outlet/terminal granted or redeemed the points
        **({} if amount_sen is None else dual("amount", amount_sen)),
        **mark("loyalty_transactions"),   # P3/F6 (ADR-0012): koleksi sen bertanda; poin BUKAN uang
    }
    
    # POS-04: the ledger row is written FIRST — the unique (reference_type, reference_id) index makes
    # a retried/duplicated award fail here, before any points move. CTL-13: the balance change itself
    # is atomic and raises if insufficient; then the row is rolled back.
    is_lifetime = transaction_type == "earn"  # Only earning adds to lifetime
    try:
        await db.loyalty_transactions.insert_one(transaction_doc)
    except DuplicateKeyError:
        raise ConflictError(f"Transaksi poin untuk referensi {reference_id} sudah tercatat")
    try:
        if amount_sen is not None:
            await record_purchase(db, customer_id, points=points, amount_sen=amount_sen, at=now)
        else:
            await update_customer_points(db, customer_id, points, is_lifetime=is_lifetime)
    except Exception:
        await db.loyalty_transactions.delete_one({"id": transaction_id})
        raise

    return LoyaltyTransactionInDB(**transaction_doc)


async def get_customer_transactions(
    db: AsyncIOMotorDatabase,
    customer_id: str,
    limit: int = 50,
    skip: int = 0
) -> List[LoyaltyTransactionResponse]:
    """Get customer transaction history."""
    transactions = await customer_transaction_docs(db, customer_id, limit=limit, skip=skip)
    return [LoyaltyTransactionResponse(**t) for t in transactions]


async def customer_transaction_docs(db: AsyncIOMotorDatabase, customer_id: str, *, limit: int = 50,
                                    skip: int = 0) -> list[dict]:
    """Riwayat poin pelanggan (dokumen mentah, terbaru dulu) — satu query untuk riwayat & ringkasan dasbor loyalty
    (`routers/loyalty.py` /me/stats; P3 / G8: dulu query langsung di router)."""
    cursor = db.loyalty_transactions.find({"customer_id": customer_id}).sort("created_at", -1).skip(skip).limit(limit)
    return await cursor.to_list(length=limit)


def receipt_key(order_ref: str) -> str:
    """Nomor struk tanpa beda huruf dan spasi: "uji 001" dan "UJI001" struk yang sama. Dulu dibandingkan apa adanya, jadi
    satu struk bisa mendapat poin dua kali."""
    return re.sub(r"\s+", "", order_ref or "").upper()


async def receipt_awarded(db: AsyncIOMotorDatabase, outlet_id: str, order_ref: str) -> bool:
    """Struk ini sudah mendapat poin di toko itu? Baris baru berkunci `toko:STRUK` (`receipt_key`); baris lama tersimpan
    persis seperti diketik (`toko:struk`, atau `struk` saja sebelum DUP-09) dan tetap dikenali."""
    key = receipt_key(order_ref)
    gap = r"\s*"        # awalan toko dibandingkan peka huruf, jadi pencariannya tetap memakai index
    return bool(await db.loyalty_transactions.find_one({"reference_type": "cashier_entry", "$or": [
        {"reference_id": {"$in": [f"{outlet_id}:{key}", key, order_ref.strip()]}},
        {"reference_id": {"$regex": f"^{re.escape(outlet_id)}:(?i:{gap.join(re.escape(ch) for ch in key)})$"}}]}, {"_id": 1}))


_CASHIER_NOTE = re.compile(r"^Kasir – Rp ([\d.,]+)$")     # keterangan otomatis kasir sebelum nominal disimpan sendiri


async def backfill_purchase_stats() -> dict:
    """M-297, sekali saat boot: baris poin kasir lama tidak menyimpan nominal, dan total belanja/kunjungan member tidak
    pernah diperbarui. Nominal dibaca dari keterangan otomatisnya, lalu angka member dihitung ulang dari buku poin.
    Kasir yang menulis catatan sendiri → nominal tidak diketahui (dilaporkan), kunjungannya tetap dihitung."""
    from core.db import get_db
    db = get_db()
    filled, unparsed, members = 0, 0, set()
    async for t in db.loyalty_transactions.find(
            {"reference_type": "cashier_entry", "transaction_type": "earn", "amount_sen": None},
            {"_id": 0, "id": 1, "customer_id": 1, "description": 1}):
        members.add(t["customer_id"])
        found = _CASHIER_NOTE.match(t.get("description") or "")
        try:
            amount = to_cents(re.sub(r"\D", "", found.group(1))) if found else None
        except MoneyError:
            amount = None
        if amount is None:
            unparsed += 1
            continue
        await db.loyalty_transactions.update_one({"id": t["id"]}, {
            "$set": {**dual("amount", amount), "description": f"Kasir – {rp(cents_to_float(amount))}"}})   # dulu "Rp 10,000,000"
        filled += 1
    done = 0
    for cid in sorted(members):
        rows = await db.loyalty_transactions.find(
            {"customer_id": cid, "transaction_type": "earn",
             "$or": [{"reference_type": "cashier_entry"}, {"amount_sen": {"$gt": 0}}]},
            {"_id": 0, "amount_sen": 1, "created_at": 1}).to_list(None)
        await set_purchase_stats(db, cid, amount_sen=sum(r.get("amount_sen") or 0 for r in rows), visits=len(rows),
                                 last_at=max(r["created_at"] for r in rows))
        done += 1
    if unparsed:
        log.warning("backfill belanja member: %s baris kasir tanpa nominal yang bisa dibaca", unparsed)
    return {"transactions": filled, "customers": done, "unparsed_amounts": unparsed}


def calculate_points_from_amount(amount: float, tier_multiplier: float = 1.0) -> int:
    """Calculate loyalty points from purchase amount.
    
    Rule: Rp 10,000 = 1 point (before multiplier)
    
    Args:
        amount: Purchase amount in Rupiah
        tier_multiplier: Tier-based multiplier (1.0 for bronze, 1.2 for silver, 1.5 for gold)
    
    Returns:
        Points earned (rounded down)
    """
    base_points = int(amount / 10000)
    return int(base_points * tier_multiplier)


TIER_MULTIPLIERS = {
    "bronze": 1.0,
    "silver": 1.2,
    "gold": 1.5,
    "platinum": 2.0,
}


