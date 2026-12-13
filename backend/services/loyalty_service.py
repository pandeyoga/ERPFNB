"""Loyalty transaction service."""
from datetime import datetime, timezone
from typing import List, Optional
from motor.motor_asyncio import AsyncIOMotorDatabase
import logging
import uuid

from pymongo.errors import DuplicateKeyError

from core.exceptions import ConflictError
from services._money.spec import mark

from models.loyalty_transaction import (
    LoyaltyTransactionInDB,
    LoyaltyTransactionResponse,
)
from services.customer_service import update_customer_points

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
) -> LoyaltyTransactionInDB:
    """Create loyalty transaction and update customer points.
    
    Args:
        transaction_type: earn, redeem, adjustment, expire
        points: Positive for earn, negative for redeem/expire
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


async def has_transaction_for_refs(db: AsyncIOMotorDatabase, reference_type: str, reference_ids: list[str]) -> bool:
    """Sudah ada transaksi poin untuk salah satu referensi ini? (struk kasir: kunci `outlet:struk` + format lama
    `struk`, SEC-01 / DUP-09). P3 / G8: dulu query langsung di `routers/outlet.py`."""
    return bool(await db.loyalty_transactions.find_one(
        {"reference_type": reference_type, "reference_id": {"$in": list(reference_ids)}}, {"_id": 1}))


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


