"""Customer service for CRM/Loyalty."""
from datetime import datetime, timezone
from typing import Optional
from motor.motor_asyncio import AsyncIOMotorDatabase
from passlib.context import CryptContext
from pymongo.errors import DuplicateKeyError

from core.security import dummy_password_hash, run_hash  # S-13: bcrypt di threadpool, bukan event loop
import re
import uuid

from utils.codes import insert_with_unique_code, secure_code
from core.money import SEN_PER_RUPIAH, dual, require_cents
from services._money.spec import mark

REFERRAL_CODE_LEN = 8


def generate_referral_code() -> str:
    """Kode referral `TORA-XXXXXXXX` (S-32 / R6-10): 8 karakter CSPRNG (≈ 40 bit), dulu 4 karakter dari `random`.
    Unik dijaga index `customers_referral_code_unique` + `insert_with_unique_code`."""
    return f"TORA-{secure_code(REFERRAL_CODE_LEN)}"

from models.customer import (
    CustomerCreate,
    CustomerInDB,
    CustomerUpdate,
    calculate_tier,
)

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    """Hash password using bcrypt."""
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify password against hash."""
    return pwd_context.verify(plain_password, hashed_password)


async def create_customer(db: AsyncIOMotorDatabase, customer_data: CustomerCreate) -> CustomerInDB:
    """Create new customer."""
    # Check if email already exists
    existing = await db.customers.find_one({"email": customer_data.email.lower()})
    if existing:
        raise ValueError("Email already registered")
    if customer_data.phone and await get_customer_by_phone(db, customer_data.phone):
        raise ValueError("Nomor HP sudah terdaftar")
    
    # Create customer document
    customer_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    
    customer_doc = {
        "id": customer_id,
        "email": customer_data.email.lower(),
        "full_name": customer_data.full_name,
        "phone": phone_e164(customer_data.phone) or customer_data.phone,
        "phone_key": phone_key(customer_data.phone),
        "date_of_birth": customer_data.date_of_birth,
        "gender": customer_data.gender,
        "hashed_password": await run_hash(hash_password, customer_data.password),
        "email_verified": False,
        "is_active": True,
        "loyalty_tier": "bronze",
        "total_points": 0,
        "lifetime_points": 0,
        "referral_code": generate_referral_code(),
        "created_at": now,
        "updated_at": now,
        "deleted_at": None,
        **mark("customers"),   # P3/F6 (ADR-0012): koleksi sen — dokumen baru langsung bertanda (tanpa total belanja)
    }
    
    try:
        await insert_with_unique_code(db.customers, customer_doc, "referral_code", generate_referral_code)
    except DuplicateKeyError:
        raise ValueError("Nomor HP atau email sudah terdaftar")
    return CustomerInDB(**customer_doc)


async def get_customer_by_email(db: AsyncIOMotorDatabase, email: str) -> Optional[CustomerInDB]:
    """Get customer by email."""
    customer_doc = await db.customers.find_one({"email": email.lower()})
    if customer_doc:
        return CustomerInDB(**customer_doc)
    return None


async def get_customer_by_id(db: AsyncIOMotorDatabase, customer_id: str) -> Optional[CustomerInDB]:
    """Get customer by ID."""
    customer_doc = await db.customers.find_one({"id": customer_id})
    if customer_doc:
        return CustomerInDB(**customer_doc)
    return None


async def get_customer_by_phone(db: AsyncIOMotorDatabase, phone: str) -> Optional[CustomerInDB]:
    """Get customer by phone number.
    
    Normalizes phone: strips spaces/dashes, handles +62 / 08xx variants.
    """
    key = phone_key(phone)
    if not key:
        return None
    customer_doc = await db.customers.find_one({"phone_key": key, "deleted_at": None})
    if not customer_doc:
        # legacy rows written before phone_key existed
        variants = _phone_variants(_normalize_phone(phone)) | {"+" + key, key, "0" + key[2:]}
        customer_doc = await db.customers.find_one(
            {"phone": {"$in": list(variants)}, "deleted_at": None}, sort=[("created_at", 1)])
    if customer_doc:
        return CustomerInDB(**customer_doc)
    return None


def _normalize_phone(phone: str) -> str:
    """Strip spaces, dashes, parentheses from phone string."""
    import re
    return re.sub(r"[\s\-\(\)]", "", phone or "").strip()


def _phone_variants(phone: str) -> set[str]:
    """Generate common Indonesian phone variants to match in DB."""
    variants = {phone}
    if phone.startswith("+62"):
        local = "0" + phone[3:]
        variants.add(local)
        variants.add(phone[1:])  # without +
    elif phone.startswith("62"):
        local = "0" + phone[2:]
        variants.add(local)
        variants.add("+" + phone)
    elif phone.startswith("0"):
        intl = "+62" + phone[1:]
        variants.add(intl)
        variants.add("62" + phone[1:])
    return variants


def phone_key(phone: str | None) -> str | None:
    """POS-05/DB-01: one canonical identity key for an Indonesian mobile number (digits, 62-prefixed).

    '0813 9284-7589', '+6281392847589' and '6281392847589' all map to '6281392847589'.
    Stored on every customer as `phone_key` (unique index) so the same person can never be
    registered twice in different formats.
    """
    digits = re.sub(r"\D", "", phone or "")
    if not digits:
        return None
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    elif digits.startswith("8"):
        digits = "62" + digits
    return digits


def phone_e164(phone: str | None) -> str | None:
    key = phone_key(phone)
    return f"+{key}" if key else None


async def authenticate_customer(db: AsyncIOMotorDatabase, email: str, password: str) -> Optional[CustomerInDB]:
    """Authenticate customer."""
    customer = await get_customer_by_email(db, email)
    # S-27 / R3-16: akun tak dikenal tetap menjalankan bcrypt (hash dummy) — waktu respons tidak membedakan akun
    stored = (customer.hashed_password if customer else None) or await dummy_password_hash()
    if not await run_hash(verify_password, password or "", stored) or not customer:
        return None
    if not customer.is_active:
        return None
    return customer


async def authenticate_customer_by_phone(
    db: AsyncIOMotorDatabase, phone: str, password: str
) -> Optional[CustomerInDB]:
    """Authenticate customer by phone number + password."""
    customer = await get_customer_by_phone(db, phone)
    # S-27 / R3-16: akun tak dikenal tetap menjalankan bcrypt (hash dummy) — waktu respons tidak membedakan akun
    stored = (customer.hashed_password if customer else None) or await dummy_password_hash()
    if not await run_hash(verify_password, password or "", stored) or not customer:
        return None
    if not customer.is_active:
        return None
    return customer


async def create_customer_from_phone(
    db: AsyncIOMotorDatabase, phone: str
) -> CustomerInDB:
    """Auto-create loyalty customer from phone number.

    Called by cashier when a customer's phone is not yet registered.
    - phone is the primary identifier
    - email is generated as an internal placeholder
    - initial password = normalized phone number
    - full_name = 'Member XXXX' (last 4 digits)
    - customer can change name/password after first login
    """
    normalized = phone_e164(phone)
    if not normalized:
        raise ValueError("Nomor HP tidak valid")

    # Check if already exists (race-condition guard)
    existing = await get_customer_by_phone(db, normalized)
    if existing:
        return existing

    last4 = normalized[-4:] if len(normalized) >= 4 else normalized
    full_name = f"Member {last4}"

    # Internal placeholder email (not exposed to customer)
    digits_only = re.sub(r"\D", "", normalized)
    email = f"{digits_only}@loyalty.fnbgroup.id"

    # SEC-03: random initial password (never the phone number); customer resets via OTP/forgot-password
    import secrets as _secrets
    initial_password = _secrets.token_urlsafe(12)

    customer_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)

    customer_doc = {
        "id": customer_id,
        "email": email,
        "full_name": full_name,
        "phone": normalized,
        "phone_key": phone_key(normalized),
        "date_of_birth": None,
        "gender": None,
        "hashed_password": await run_hash(hash_password, initial_password),
        "email_verified": False,
        "is_active": True,
        "is_auto_created": True,       # flag: created by cashier
        "loyalty_tier": "bronze",
        "total_points": 0,
        "lifetime_points": 0,
        "referral_code": generate_referral_code(),
        "created_at": now,
        "updated_at": now,
        "deleted_at": None,
        **mark("customers"),   # P3/F6 (ADR-0012): koleksi sen — dokumen baru langsung bertanda (tanpa total belanja)
    }

    try:
        await insert_with_unique_code(db.customers, customer_doc, "referral_code", generate_referral_code)
    except DuplicateKeyError:
        # concurrent cashier request created this member first (unique phone_key) → reuse it
        existing = await get_customer_by_phone(db, normalized)
        if existing:
            return existing
        raise
    return CustomerInDB(**customer_doc)


async def update_customer(db: AsyncIOMotorDatabase, customer_id: str, update_data: CustomerUpdate) -> Optional[CustomerInDB]:
    """Update customer profile."""
    update_dict = {k: v for k, v in update_data.dict(exclude_unset=True).items() if v is not None}
    if not update_dict:
        return await get_customer_by_id(db, customer_id)
    
    if "phone" in update_dict:
        # POS-05: phone is the member identity — keep it canonical and unique
        key = phone_key(update_dict["phone"])
        if not key:
            raise ValueError("Nomor HP tidak valid")
        other = await get_customer_by_phone(db, update_dict["phone"])
        if other and other.id != customer_id:
            raise ValueError("Nomor HP sudah dipakai member lain")
        update_dict["phone"] = "+" + key
        update_dict["phone_key"] = key
    update_dict["updated_at"] = datetime.now(timezone.utc)

    try:
        # money-ok: CustomerUpdate hanya nama/HP/tanggal lahir/gender — tanpa field uang
        await db.customers.update_one(
            {"id": customer_id},
            {"$set": update_dict}
        )
    except DuplicateKeyError:
        raise ValueError("Nomor HP sudah dipakai member lain")

    return await get_customer_by_id(db, customer_id)


async def update_customer_points(db: AsyncIOMotorDatabase, customer_id: str, points_delta: int, is_lifetime: bool = True) -> Optional[CustomerInDB]:
    """Update customer points and recalculate tier.
    
    Args:
        customer_id: Customer ID
        points_delta: Points to add (positive) or subtract (negative)
        is_lifetime: Whether to update lifetime_points (True for earning, False for redemption)
    """
    # CTL-13/INV-03: atomic conditional $inc — concurrent redeems can never push points below 0
    flt: dict = {"id": customer_id}
    if points_delta < 0:
        flt["total_points"] = {"$gte": -points_delta}
    inc = {"total_points": points_delta}
    if is_lifetime and points_delta > 0:
        inc["lifetime_points"] = points_delta
    res = await db.customers.update_one(flt, {"$inc": inc, "$set": {"updated_at": datetime.now(timezone.utc)}})
    if res.matched_count == 0:
        if not await db.customers.find_one({"id": customer_id}):
            return None
        raise ValueError("Insufficient points")
    customer = await get_customer_by_id(db, customer_id)
    new_tier = calculate_tier(customer.lifetime_points)
    if new_tier != customer.loyalty_tier:
        await db.customers.update_one({"id": customer_id}, {"$set": {"loyalty_tier": new_tier}})
    
    return await get_customer_by_id(db, customer_id)


async def record_purchase(db: AsyncIOMotorDatabase, customer_id: str, *, points: int, amount_sen: int,
                          at: datetime) -> Optional[CustomerInDB]:
    """Belanja member (M-297): poin, total belanja, jumlah kunjungan, dan kunjungan terakhir berubah dalam SATU update
    atomik. Ketiga angka itu sumber analisa pelanggan (`crm_analytics_service`). `points` boleh 0 (belanja kecil)."""
    def plus(field: str, n: int) -> dict:       # member lama belum punya field-nya → mulai dari 0
        return {"$add": [{"$ifNull": [f"${field}", 0]}, n]}

    pts, spend = max(int(points), 0), require_cents(amount_sen, "Nominal belanja")
    await db.customers.update_one({"id": customer_id}, [
        {"$set": {"total_points": plus("total_points", pts), "lifetime_points": plus("lifetime_points", pts),
                  "visit_count": plus("visit_count", 1), "total_spend_sen": plus("total_spend_sen", spend),
                  "last_transaction_at": at, "updated_at": at}},
        {"$set": {"total_spend": {"$divide": ["$total_spend_sen", SEN_PER_RUPIAH]}}}])
    return await update_customer_points(db, customer_id, 0)      # poin sudah masuk; hitung ulang tier & kembalikan


async def set_purchase_stats(db: AsyncIOMotorDatabase, customer_id: str, *, amount_sen: int, visits: int,
                             last_at: datetime) -> None:
    """Isi ulang total belanja/kunjungan member dari buku poin (`loyalty_service.backfill_purchase_stats`)."""
    await db.customers.update_one({"id": customer_id}, {"$set": {
        **dual("total_spend", amount_sen), "visit_count": visits, "last_transaction_at": last_at}})


async def change_customer_password(
    db: AsyncIOMotorDatabase,
    customer_id: str,
    current_password: str,
    new_password: str,
) -> bool:
    """Change customer password.

    Verifies current password before updating.
    Raises ValueError on validation errors:
      - "Customer not found"
      - "Incorrect current password"
      - "Password must be at least 8 characters"
      - "New password must be different from current password"
    Returns True on success.
    """
    customer = await get_customer_by_id(db, customer_id)
    if not customer:
        raise ValueError("Customer not found")

    if not await run_hash(verify_password, current_password, customer.hashed_password):
        raise ValueError("Incorrect current password")

    if len(new_password) < 8:
        raise ValueError("Password must be at least 8 characters")

    if await run_hash(verify_password, new_password, customer.hashed_password):
        raise ValueError("New password must be different from current password")

    await db.customers.update_one(
        {"id": customer_id},
        {
            "$set": {
                "hashed_password": await run_hash(hash_password, new_password),
                "updated_at": datetime.now(timezone.utc),
            }
        },
    )
    return True


# ── Hapus data subjek (UU 27/2022 PDP; KP-23 / S-20) ─────────────────────────────────────────────────────────────
# Field PII pelanggan loyalty yang dikosongkan saat penghapusan. Saldo poin, tier, kode referral & riwayat transaksi poin
# tetap (bukan identitas; diperlukan untuk kewajiban yang belum selesai & rekonsiliasi), dirujuk lewat `id` acak.
CUSTOMER_PII_FIELDS = ("full_name", "first_name", "last_name", "email", "phone", "phone_key", "date_of_birth", "gender",
                       "address", "notes", "hashed_password", "avatar_url")
ERASED_NAME = "Data dihapus"


def erased_email(customer_id: str) -> str:
    """Email pengganti yang unik & lolos validasi EmailStr (domain placeholder internal yang sama dengan member kasir)."""
    return f"dihapus-{customer_id}@loyalty.fnbgroup.id"


async def get_customer_identity(db: AsyncIOMotorDatabase, customer_id: str) -> Optional[dict]:
    """Identitas kontak pelanggan (untuk kunci hash ledger persetujuan) — None bila tidak ada."""
    doc = await db.customers.find_one({"id": customer_id}, {"_id": 0, "id": 1, "phone": 1, "phone_key": 1,
                                                            "email": 1, "erased_at": 1})
    return doc


async def search_customer_docs(db: AsyncIOMotorDatabase, term: str, *, limit: int) -> list[dict]:
    """Cari pelanggan loyalty (dokumen mentah) dari nomor HP (varian 08/62/+62 & awalan) atau nama — pencarian kasir
    `GET /api/outlet/loyalty/lookup`. P3 / G8: dulu query langsung di `routers/outlet.py`."""
    normalized = _normalize_phone(term)
    cursor = db.customers.find({"$or": [
        {"phone": {"$in": list(_phone_variants(normalized))}},
        {"phone": {"$regex": f"^{re.escape(normalized)}", "$options": "i"}},
        {"full_name": {"$regex": re.escape(term), "$options": "i"}},
    ]}).limit(limit)
    return await cursor.to_list(limit)


async def customer_docs_by_ids(db: AsyncIOMotorDatabase, customer_ids: list[str],
                               projection: Optional[dict] = None) -> dict[str, dict]:
    """{id: dokumen pelanggan} untuk memperkaya daftar (voucher, riwayat). P3 / G8: dulu query di `routers/outlet.py`."""
    ids = [c for c in dict.fromkeys(customer_ids) if c]
    if not ids:
        return {}
    return {c["id"]: c async for c in db.customers.find({"id": {"$in": ids}}, projection)}


async def anonymize_customer(db: AsyncIOMotorDatabase, customer_id: str, *, erased_by: str) -> Optional[dict]:
    """Anonimkan PII pelanggan (atomik bersyarat `erased_at` kosong — penghapusan ganda tidak menulis ulang).
    Return {"fields": [...]} bila berhasil, None bila sudah terhapus sebelumnya / tidak ada."""
    now = datetime.now(timezone.utc)
    set_fields = {f: None for f in CUSTOMER_PII_FIELDS}
    set_fields.update({"full_name": ERASED_NAME, "email": erased_email(customer_id), "is_active": False,
                       "erased_at": now, "erased_by": erased_by, "updated_at": now, "deleted_at": now})
    # money-ok: anonimisasi PII (CUSTOMER_PII_FIELDS + nama/email/status) — tanpa field uang
    res = await db.customers.update_one({"id": customer_id, "erased_at": None}, {"$set": set_fields})
    return {"fields": list(CUSTOMER_PII_FIELDS)} if res.modified_count else None
