"""Reward service for loyalty program."""
import re
from datetime import datetime, timezone, timedelta
from typing import List, Optional
from motor.motor_asyncio import AsyncIOMotorDatabase
import uuid

from core.audit import log as audit_log
from core.clock import business_day_bounds, local_date_str, parse_instant, to_utc_iso, today_str
from core.exceptions import ConflictError, ValidationError

from models.reward import (
    MIN_REWARD_POINTS,
    RewardCreate,
    RewardInDB,
    RewardUpdate,
    RedemptionResponse,
    reward_benefit,
)
from services import outlet_reads
from services.loyalty_service import create_transaction
from services.customer_service import get_customer_by_id
from utils.codes import insert_with_unique_code, secure_code, set_unique_code


VOUCHER_CODE_LEN = 10
VOUCHER_VALIDITY_DAYS = 30                                        # voucher tanpa `validity_days`
_NULLABLE = {"stock", "image_url", "discount_type", "discount_value", "validity_days"}      # boleh dikosongkan lagi


def generate_voucher_code() -> str:
    """Kode voucher 10 karakter CSPRNG (≈ 50 bit; S-32 / R6-10 — dulu `random`). Unik: index
    `redemptions_voucher_code_unique` + `insert_with_unique_code`."""
    return secure_code(VOUCHER_CODE_LEN)


async def _audit_reward(actor: Optional[str], reward_id: str, action: str, before: Optional[dict], after: dict) -> None:
    await audit_log(user_id=actor, entity_type="loyalty_reward", entity_id=reward_id, action=action,
                    before=before, after=after)


def _checked_benefit(category: str, discount_type: Optional[str], discount_value: Optional[float]) -> dict:
    """Jenis & nilai yang disimpan; voucher tanpa keduanya ditolak (M-284: kasir tidak tahu harus memberi apa)."""
    if category != "voucher":
        if discount_type in ("percentage", "fixed"):
            raise ValidationError("Potongan harga hanya untuk kategori Voucher. Ganti kategorinya, atau kosongkan jenis "
                                  "potongan.", field="discount_type")
        return {"discount_type": "item", "discount_value": None}
    if discount_type is None:
        raise ValidationError("Pilih isi voucher: potongan persen, potongan rupiah, atau gratis barang/menu.",
                              field="discount_type")
    if discount_type == "item":
        return {"discount_type": "item", "discount_value": None}
    if not discount_value or discount_value <= 0:
        raise ValidationError("Isi nilai potongan voucher (lebih dari 0).", field="discount_value")
    if discount_type == "percentage" and discount_value > 100:
        raise ValidationError("Potongan persen paling besar 100.", field="discount_value")
    return {"discount_type": discount_type, "discount_value": discount_value}


async def create_reward(db: AsyncIOMotorDatabase, reward_data: RewardCreate, *,
                        actor: Optional[str] = None) -> RewardInDB:
    """Create new reward."""
    reward_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    
    reward_doc = {
        "id": reward_id,
        "name": reward_data.name,
        "description": reward_data.description,
        "points_required": reward_data.points_required,
        "category": reward_data.category,
        "image_url": reward_data.image_url,
        "stock": reward_data.stock,
        "is_active": reward_data.is_active,
        **_checked_benefit(reward_data.category, reward_data.discount_type, reward_data.discount_value),
        "validity_days": reward_data.validity_days,
        "created_at": now,
        "updated_at": now,
    }
    
    await db.rewards.insert_one(reward_doc)
    await _audit_reward(actor, reward_id, "create", None, reward_data.model_dump())
    return RewardInDB(**reward_doc)


async def get_all_rewards(
    db: AsyncIOMotorDatabase,
    category: Optional[str] = None,
    is_active: Optional[bool] = True,
    limit: int = 50,
    skip: int = 0,
    search: Optional[str] = None,
) -> List[RewardInDB]:
    """Katalog reward untuk member. Reward lama yang poinnya di bawah minimum tidak ditampilkan (SEC-6: tidak bisa
    ditukar sampai admin memperbaikinya; daftar admin `get_all_rewards_with_stats` tetap memuatnya)."""
    query: dict = {"points_required": {"$gte": MIN_REWARD_POINTS}}
    if category:
        query["category"] = category
    if is_active is not None:
        query["is_active"] = is_active
    if search:
        query["name"] = {"$regex": re.escape(search), "$options": "i"}
    
    cursor = db.rewards.find(query).sort("points_required", 1).skip(skip).limit(limit)
    rewards = await cursor.to_list(length=limit)
    
    return [RewardInDB(**r) for r in rewards]


async def get_all_rewards_with_stats(
    db: AsyncIOMotorDatabase,
    category: Optional[str] = None,
    is_active: Optional[bool] = None,
    limit: int = 100,
    skip: int = 0,
    search: Optional[str] = None,
) -> List[dict]:
    """Get all rewards enriched with redemption_count stats."""
    query = {}
    if category:
        query["category"] = category
    if is_active is not None:
        query["is_active"] = is_active
    if search:
        query["name"] = {"$regex": re.escape(search), "$options": "i"}

    cursor = db.rewards.find(query).sort("points_required", 1).skip(skip).limit(limit)
    rewards = await cursor.to_list(length=limit)

    if not rewards:
        return []

    # Aggregate redemption counts for all reward ids
    reward_ids = [r["id"] for r in rewards]
    pipeline = [
        {"$match": {"reward_id": {"$in": reward_ids}}},
        {"$group": {"_id": "$reward_id", "count": {"$sum": 1}}},
    ]
    count_map = {}
    async for row in db.redemptions.aggregate(pipeline):
        count_map[row["_id"]] = row["count"]

    enriched = []
    for r in rewards:
        r_dict = dict(r)
        # Remove MongoDB _id (ObjectId) which is not JSON serializable
        r_dict.pop("_id", None)
        r_dict["redemption_count"] = count_map.get(r["id"], 0)
        r_dict["benefit_label"] = reward_benefit(r.get("category"), r.get("discount_type"),
                                                 r.get("discount_value"))["benefit_label"]
        # Ensure datetime fields are serialized properly
        for field in ("created_at", "updated_at"):
            if field in r_dict:
                r_dict[field] = to_utc_iso(r_dict[field])
        enriched.append(r_dict)

    return enriched


async def get_reward_by_id(db: AsyncIOMotorDatabase, reward_id: str) -> Optional[RewardInDB]:
    """Get reward by ID."""
    reward_doc = await db.rewards.find_one({"id": reward_id})
    if reward_doc:
        return RewardInDB(**reward_doc)
    return None


async def update_reward(
    db: AsyncIOMotorDatabase,
    reward_id: str,
    update_data: RewardUpdate,
    *,
    actor: Optional[str] = None,
) -> Optional[RewardInDB]:
    """Update reward. Hanya field yang berubah yang disimpan & dicatat di audit_log; null mengosongkan field `_NULLABLE`
    (mis. stok kembali tanpa batas), untuk field lain diabaikan."""
    reward = await get_reward_by_id(db, reward_id)
    if not reward:
        return None
    changes = {k: v for k, v in update_data.dict(exclude_unset=True).items()
               if (v is not None or k in _NULLABLE) and v != getattr(reward, k, None)}
    if changes.keys() & {"category", "discount_type", "discount_value"}:
        want = {k: changes.get(k, getattr(reward, k)) for k in ("category", "discount_type", "discount_value")}
        if changes.get("category", "voucher") != "voucher" and "discount_type" not in changes:
            want["discount_type"] = None                    # pindah ke barang/pengalaman: potongan lama gugur
        fixed = _checked_benefit(**want)
        changes = {k: v for k, v in {**changes, **fixed}.items() if v != getattr(reward, k, None)}
    if not changes:
        return reward
    if changes.get("is_active") and changes.get("points_required", reward.points_required) < MIN_REWARD_POINTS:
        raise ValidationError(f"Perbaiki dulu poin reward ini (minimal {MIN_REWARD_POINTS} poin), lalu aktifkan lagi.",
                              field="points_required")

    await db.rewards.update_one(
        {"id": reward_id},
        {"$set": {**changes, "updated_at": datetime.now(timezone.utc)}}
    )
    await _audit_reward(actor, reward_id, "update", {k: getattr(reward, k, None) for k in changes}, changes)
    return await get_reward_by_id(db, reward_id)


async def restock_reward(
    db: AsyncIOMotorDatabase,
    reward_id: str,
    add_stock: int,
    *,
    actor: Optional[str] = None,
) -> Optional[RewardInDB]:
    """Increment reward stock. Only works for limited-stock rewards."""
    if add_stock <= 0:
        raise ValueError("add_stock must be a positive integer")

    reward = await get_reward_by_id(db, reward_id)
    if not reward:
        return None

    if reward.stock is None:
        raise ValueError("This reward has unlimited stock. Set a stock limit first via edit.")

    await db.rewards.update_one(
        {"id": reward_id},
        {"$inc": {"stock": add_stock}, "$set": {"updated_at": datetime.now(timezone.utc)}}
    )
    updated = await get_reward_by_id(db, reward_id)
    await _audit_reward(actor, reward_id, "restock", {"stock": updated.stock - add_stock}, {"stock": updated.stock})
    return updated


async def update_redemption_status(
    db: AsyncIOMotorDatabase,
    redemption_id: str,
    new_status: str,
    updated_by: Optional[str] = None,
) -> Optional[dict]:
    """Update redemption status with allowed transitions."""
    ALLOWED_STATUSES = {"pending", "claimed", "expired"}
    if new_status not in ALLOWED_STATUSES:
        raise ValueError(f"Invalid status. Must be one of: {', '.join(ALLOWED_STATUSES)}")

    doc = await db.redemptions.find_one({"id": redemption_id})
    if not doc:
        return None

    current = doc.get("status")
    # Transition rules: claimed is final (cannot revert)
    if current == "claimed" and new_status != "claimed":
        raise ValueError("Claimed redemptions cannot be changed.")

    update = {
        "status": new_status,
        "updated_at": datetime.now(timezone.utc),
    }
    if updated_by:
        update["updated_by"] = updated_by
    # dibedakan dari kedaluwarsa menurut tanggal (`expired_by: system`): yang dimatikan admin tidak berlaku lagi di laporan
    update["expired_by"] = (updated_by or "admin") if new_status == "expired" else None

    # P1-7 / L-27 (A2-18): compare-and-set pada status yang dibaca — dulu `update_one({"id"})` tanpa syarat: admin
    # menandai "expired" ∥ kasir mengklaim voucher → klaim tertimpa (voucher terpakai tapi tercatat kedaluwarsa).
    res = await db.redemptions.update_one({"id": redemption_id, "status": current}, {"$set": update})
    if not res.matched_count:
        raise ConflictError("Status redemption sudah berubah (mis. baru saja diklaim di outlet) — muat ulang halaman",
                            code="INVALID_STATE")
    return await db.redemptions.find_one({"id": redemption_id})


async def expire_due_redemptions(db: AsyncIOMotorDatabase, *, now: Optional[datetime] = None, customer_id: Optional[str] = None,
                                 code: Optional[str] = None) -> dict:
    """Tandai voucher reward loyalty (`redemptions`) `pending` yang lewat `expires_at` menjadi `expired` — job harian
    `voucher_expiry_check` (L-55 / R2-18, audit data 2026-12-12: dulu hanya ditandai saat voucher dibuka di kasir/daftar
    pelanggan). Atomik per dokumen (filter `status: pending`): klaim kasir yang bersamaan tidak tertimpa. Tanpa jurnal:
    voucher ditukar dengan poin loyalty, bukan dijual — tidak ada kewajiban kas/breakage tercatat di GL.
    Berlaku sampai akhir hari terakhirnya (WIB), sama dengan voucher perusahaan; yang dipegang laporan penjualan dilewati.
    `customer_id`/`code` = hanya voucher itu."""
    today = local_date_str(now) if now else today_str()
    q: dict = {"status": "pending", "expires_at": {"$type": "date", "$lt": parse_instant(business_day_bounds(today)[0])}}
    held = await outlet_reads.codes_held_by_sales()
    if code in held:
        return {"expired": 0}
    q["voucher_code"] = code or {"$nin": held}
    if customer_id:
        q["customer_id"] = customer_id
    now = now or datetime.now(timezone.utc)
    res = await db.redemptions.update_many(
        q, {"$set": {"status": "expired", "expired_at": now, "expired_by": "system", "updated_at": now}})
    return {"expired": res.modified_count}


async def list_all_redemptions_filtered(
    db: AsyncIOMotorDatabase,
    limit: int = 50,
    skip: int = 0,
    status_filter: Optional[str] = None,
    search: Optional[str] = None,
) -> dict:
    """List redemptions with filters and customer enrichment."""
    # First find matching customers if search query
    customer_id_filter = None
    if search:
        customer_docs = await db.customers.find(
            {
                "$or": [
                    {"full_name": {"$regex": re.escape(search), "$options": "i"}},
                    {"email": {"$regex": re.escape(search), "$options": "i"}},
                ]
            },
            {"id": 1}
        ).to_list(length=200)
        customer_id_filter = [c["id"] for c in customer_docs]

    query = {}
    if status_filter and status_filter != "all":
        query["status"] = status_filter
    if search:
        search_conditions = [
            {"voucher_code": {"$regex": re.escape(search), "$options": "i"}},
            {"reward_name": {"$regex": re.escape(search), "$options": "i"}},
        ]
        if customer_id_filter:
            search_conditions.append({"customer_id": {"$in": customer_id_filter}})
        query["$or"] = search_conditions

    total = await db.redemptions.count_documents(query)
    cursor = db.redemptions.find(query).sort("created_at", -1).skip(skip).limit(limit)
    docs = await cursor.to_list(length=limit)

    # Enrich with customer info
    cids = list({d.get("customer_id") for d in docs})
    customer_map = {}
    if cids:
        async for c in db.customers.find(
            {"id": {"$in": cids}},
            {"id": 1, "email": 1, "full_name": 1},
        ):
            customer_map[c["id"]] = {"email": c.get("email"), "full_name": c.get("full_name")}

    benefits = await redemption_benefits(docs)
    items = []
    for d in docs:
        cid = d.get("customer_id")
        ci = customer_map.get(cid, {})
        items.append({
            "id": d.get("id"),
            "customer_id": cid,
            "customer_email": ci.get("email"),
            "customer_name": ci.get("full_name"),
            "reward_id": d.get("reward_id"),
            "reward_name": d.get("reward_name"),
            "points_used": d.get("points_used"),
            "voucher_code": d.get("voucher_code"),
            "benefit_label": benefits[d.get("id")]["benefit_label"],
            "status": d.get("status"),
            "created_at": to_utc_iso(d.get("created_at")),
            "expires_at": to_utc_iso(d.get("expires_at")),
        })

    return {"items": items, "total": total, "limit": limit, "skip": skip}


async def redemption_benefits(docs: List[dict]) -> dict:
    """{redemption_id: {"discount_type", "discount_value", "benefit_label"}} — isi yang dikunci saat hadiah ditukar;
    penukaran lama (tanpa salinan) memakai data rewardnya sekarang."""
    from core.db import get_db
    old = {d.get("reward_id") for d in docs if not d.get("discount_type")}
    rewards = {r["id"]: r async for r in get_db().rewards.find(
        {"id": {"$in": list(old)}}, {"_id": 0, "id": 1, "category": 1, "discount_type": 1, "discount_value": 1})} if old else {}
    out = {}
    for d in docs:
        src = d if d.get("discount_type") else rewards.get(d.get("reward_id")) or {"category": "voucher"}
        out[d.get("id")] = reward_benefit(src.get("reward_category") or src.get("category"), src.get("discount_type"),
                                          src.get("discount_value"))
    return out


async def assign_missing_redemption_codes() -> dict:
    """M-285: penukaran lama hadiah barang/pengalaman yang belum diambil tidak punya kode, jadi kasir tidak bisa
    memprosesnya → beri kode unik (migrasi sekali jalan, idempoten). Tanpa kedaluwarsa baru."""
    from core.db import get_db
    db = get_db()
    changed = 0
    async for d in db.redemptions.find({"status": "pending", "voucher_code": None}, {"_id": 0, "id": 1}):
        await set_unique_code(db.redemptions, {"id": d["id"], "status": "pending", "voucher_code": None}, "voucher_code",
                              generate_voucher_code)
        changed += 1
    return {"changed": changed}


async def redeem_reward(
    db: AsyncIOMotorDatabase,
    customer_id: str,
    reward_id: str,
) -> RedemptionResponse:
    """Redeem reward for customer."""
    customer = await get_customer_by_id(db, customer_id)
    if not customer:
        raise ValueError("Customer not found")
    
    reward = await get_reward_by_id(db, reward_id)
    if not reward:
        raise ValueError("Reward not found")
    
    if not reward.is_active:
        raise ValueError("Reward ini sedang tidak tersedia. Pilih reward lain.")

    if reward.points_required < MIN_REWARD_POINTS:   # SEC-6: data lama — jangan pernah memberi poin atau reward gratis
        raise ValueError("Reward ini belum bisa ditukar karena jumlah poinnya belum diatur. Hubungi outlet kami.")

    benefit = reward_benefit(reward.category, reward.discount_type, reward.discount_value)
    if benefit["discount_type"] is None:   # voucher lama tanpa jenis/nilai: poin terpotong untuk kode yang belum ada isinya
        raise ValueError("Reward ini belum bisa ditukar karena nilai potongannya belum diatur. Hubungi outlet kami.")
    
    if customer.total_points < reward.points_required:
        raise ValueError(f"Poin belum cukup. Reward ini butuh {reward.points_required} poin, saldo Anda "
                         f"{customer.total_points} poin.")
    
    if reward.stock is not None and reward.stock <= 0:
        raise ValueError("Stok reward ini habis. Pilih reward lain.")
    
    # M-285: semua kategori mendapat kode — kasir menyerahkan barang/layanan lewat Voucher Redemption yang sama
    voucher_code = generate_voucher_code()
    days = reward.validity_days or (VOUCHER_VALIDITY_DAYS if reward.category == "voucher" else None)
    redemption_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    
    redemption_doc = {
        "id": redemption_id,
        "customer_id": customer_id,
        "reward_id": reward_id,
        "reward_name": reward.name,
        "points_used": reward.points_required,
        "voucher_code": voucher_code,
        # M-284: dikunci saat ditukar — mengubah reward tidak mengubah voucher yang sudah dipegang member
        "reward_category": reward.category,
        "discount_type": benefit["discount_type"],
        "discount_value": benefit["discount_value"],
        "status": "pending",
        "created_at": now,
        "expires_at": now + timedelta(days=days) if days else None,
    }
    
    # INV-03/CTL-13: reserve stock atomically → deduct points atomically → only then issue voucher
    if reward.stock is not None:
        res = await db.rewards.update_one({"id": reward_id, "stock": {"$gt": 0}}, {"$inc": {"stock": -1}})
        if res.modified_count == 0:
            raise ValueError("Stok reward ini habis. Pilih reward lain.")
    try:
        await create_transaction(
            db=db,
            customer_id=customer_id,
            transaction_type="redeem",
            points=-reward.points_required,
            description=f"Redeemed: {reward.name}",
            reference_type="redemption",
            reference_id=redemption_id,
        )
    except Exception:
        if reward.stock is not None:
            await db.rewards.update_one({"id": reward_id}, {"$inc": {"stock": 1}})
        raise
    # S-32: kode voucher unik — tabrakan (sangat jarang) dibuat ulang, bukan 500 setelah poin terpotong
    await insert_with_unique_code(db.redemptions, redemption_doc, "voucher_code", generate_voucher_code)
    
    return RedemptionResponse(**redemption_doc, benefit_label=benefit["benefit_label"])


async def get_customer_redemptions(
    db: AsyncIOMotorDatabase,
    customer_id: str,
    limit: int = 50,
    skip: int = 0,
) -> List[RedemptionResponse]:
    """Get customer's redemption history."""
    cursor = db.redemptions.find({"customer_id": customer_id}).sort("created_at", -1).skip(skip).limit(limit)
    redemptions = await cursor.to_list(length=limit)
    benefits = await redemption_benefits(redemptions)
    # datetime naif dari MongoDB = UTC; tanpa offset browser membacanya sebagai jam lokal (kedaluwarsa bergeser 7 jam)
    return [RedemptionResponse(**{**r, "created_at": parse_instant(r["created_at"]),
                                  "expires_at": parse_instant(r.get("expires_at")),
                                  "benefit_label": benefits[r["id"]]["benefit_label"]}) for r in redemptions]
