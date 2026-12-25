"""Customer service for CRM/Loyalty."""
from datetime import datetime, timezone
from typing import Optional
from motor.motor_asyncio import AsyncIOMotorDatabase
from passlib.context import CryptContext
from pymongo.errors import DuplicateKeyError

from core.audit import log as audit_log
from core.exceptions import ConflictError, ForbiddenError, ValidationError
from core.pii import mask_fields
from core.security import dummy_password_hash, run_hash  # S-13: bcrypt di threadpool, bukan event loop
from core.validators import validate_password_strength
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


# ── Jejak audit member (SEC-5) ────────────────────────────────────────────────────────────────────────────────────
EDIT_IDENTITY_PERM = "admin.loyalty.edit_identity"
IDENTITY_FIELDS = ("full_name", "phone", "email")      # menentukan siapa pemilik akun → izin terpisah
AUDIT_ENTITY = "loyalty_customer"


class IdentityTakenError(ValueError):
    """Nomor HP/email sudah dipakai member lain. Pesannya untuk STAF; route publik/member menggantinya dengan pesan umum
    supaya tidak memastikan siapa yang terdaftar (SEC-10)."""


def member_actor(customer_id: str) -> str:
    """Pelaku di audit_log bila member mengubah akunnya sendiri (bukan pengguna ERP)."""
    return f"customer:{customer_id}"


def _audit_diff(before: dict, after: dict) -> tuple[dict, dict]:
    """Nilai sebelum/sesudah TERSAMAR (UU PDP: jejak audit tanpa data pribadi utuh). Samaran yang kebetulan sama diberi
    tanda, supaya ringkasan audit tetap menyebut field yang berubah."""
    b, a = mask_fields(before, before), mask_fields(after, after)
    return b, {k: f"{v} (diubah)" if v is not None and v == b.get(k) else v for k, v in a.items()}


async def audit_member_created(customer_doc: dict, actor: Optional[str]) -> None:
    """Catat member baru (daftar sendiri, admin, kasir, reservasi) di audit_log dengan identitas tersamar."""
    await audit_log(user_id=actor, entity_type=AUDIT_ENTITY, entity_id=customer_doc["id"], action="create",
                    after=mask_fields({k: customer_doc.get(k) for k in IDENTITY_FIELDS}, IDENTITY_FIELDS))


async def create_customer(db: AsyncIOMotorDatabase, customer_data: CustomerCreate, *,
                          actor: Optional[str] = None) -> CustomerInDB:
    """Create new customer. `actor` = staf yang membuat; kosong = member mendaftar sendiri."""
    validate_password_strength(customer_data.password, field="password")   # SEC-8: aturan yang sama dengan staf
    # Check if email already exists
    existing = await db.customers.find_one({"email": customer_data.email.lower()})
    if existing:
        raise IdentityTakenError("Email sudah terdaftar")
    if customer_data.phone:
        require_phone(customer_data.phone)
    if customer_data.phone and await get_customer_by_phone(db, customer_data.phone):
        raise IdentityTakenError("Nomor HP sudah terdaftar")
    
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
        raise IdentityTakenError("Nomor HP atau email sudah terdaftar")
    await audit_member_created(customer_doc, actor or member_actor(customer_id))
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


def require_phone(phone: str | None) -> str:
    """Kunci nomor HP yang masuk akal (10–15 digit termasuk kode negara, batas E.164); selain itu ditolak.

    Dulu "12" diterima saat mendaftar, padahal nomor HP adalah identitas akun dan tujuan WhatsApp."""
    key = phone_key(phone)
    if not key or not 10 <= len(key) <= 15:
        raise ValidationError("Nomor HP tidak valid. Tulis lengkap, mis. 0812 3456 7890.", field="phone", code="PHONE_INVALID")
    return key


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
    db: AsyncIOMotorDatabase, phone: str, *, actor: Optional[str] = None
) -> CustomerInDB:
    """Auto-create loyalty customer from phone number.

    Called by cashier when a customer's phone is not yet registered.
    - phone is the primary identifier
    - email is generated as an internal placeholder
    - password awal acak (tidak diketahui siapa pun), bukan nomor HP
    - full_name = 'Member XXXX' (last 4 digits)
    """
    normalized = f"+{require_phone(phone)}"

    # Check if already exists (race-condition guard)
    existing = await get_customer_by_phone(db, normalized)
    if existing:
        return existing

    last4 = normalized[-4:] if len(normalized) >= 4 else normalized
    full_name = f"Member {last4}"

    # Internal placeholder email (not exposed to customer)
    digits_only = re.sub(r"\D", "", normalized)
    email = f"{digits_only}@loyalty.fnbgroup.id"

    # SEC-03: password awal acak (bukan nomor HP) dan tidak ditampilkan ke siapa pun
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
    await audit_member_created(customer_doc, actor)
    return CustomerInDB(**customer_doc)


def number_replaced(stored: dict) -> dict:
    """Field yang ikut berubah saat STAF mengganti nomor HP member (dibetulkan di admin, atau lewat impor data).

    Yang memegang nomor lama bisa jadi orang lain (kasir salah ketik): sesinya berakhir, tautan sandinya mati, dan sandi
    yang lahir dari nomor itu dihapus. Sandi yang dibuat member sendiri saat mendaftar di web tetap berlaku."""
    out = {"token_version": int(stored.get("token_version") or 0) + 1, "password_link": {}, "password_link_quota": {}}
    if stored.get("password_set_at") or stored.get("is_auto_created"):
        out.update(hashed_password=None, password_set_at=None)
    return out


def import_ready(stored: Optional[dict], incoming: dict) -> dict:
    """Baris impor member (Data Management): kunci nomor selalu mengikuti nomornya, dan nomor yang berganti diperlakukan
    seperti dibetulkan admin. `incoming` boleh hanya sebagian field."""
    if "phone" not in incoming:
        return {k: v for k, v in incoming.items() if k != "phone_key"} if stored else incoming
    key = phone_key(incoming["phone"])
    out = {**incoming, "phone_key": key}
    if stored and key != (stored.get("phone_key") or phone_key(stored.get("phone"))):
        out.update(number_replaced(stored))
    return out


async def update_customer(db: AsyncIOMotorDatabase, customer_id: str, update_data: CustomerUpdate, *, actor: str,
                          may_edit_identity: bool = True) -> Optional[CustomerInDB]:
    """Ubah profil member; hanya field yang benar-benar berubah yang disimpan dan dicatat di audit_log.

    SEC-5: nama, nomor HP, dan email menentukan siapa pemilik akun. `may_edit_identity=False` → perubahan pada field itu
    ditolak (formulir yang mengirim ulang nilai yang sama tetap diterima). None bila member tidak ada."""
    customer = await get_customer_by_id(db, customer_id)
    if not customer:
        return None
    changes: dict = {}
    for k, v in update_data.dict(exclude_unset=True).items():
        old = getattr(customer, k)
        v = v.strip() if isinstance(v, str) else v
        same = phone_key(v) == phone_key(old) if k == "phone" else (v or None) == (old or None)
        if v is not None and not same:
            changes[k] = v
    if not changes:
        return customer
    if not may_edit_identity and any(k in changes for k in IDENTITY_FIELDS):
        raise ForbiddenError("Anda belum punya izin mengubah nama, nomor HP, atau email member. Minta admin memberi izin "
                             f"\"Ubah identitas member\" ({EDIT_IDENTITY_PERM}).", code="INSUFFICIENT_PERMISSION")
    if changes.get("full_name") == "":
        raise ValueError("Nama member wajib diisi")
    if "phone" in changes:
        # POS-05: phone is the member identity — keep it canonical and unique
        key = require_phone(changes["phone"])
        other = await get_customer_by_phone(db, changes["phone"])
        if other and other.id != customer_id:
            raise IdentityTakenError("Nomor HP sudah dipakai member lain")
        changes["phone"] = "+" + key

    flt, extra = {"id": customer_id}, {}
    if "phone" in changes:
        # M-289: tautan sandi yang terkirim ke nomor lama tidak boleh berlaku lagi
        extra = {"phone_key": changes["phone"][1:], "password_link": {}}
        if actor != member_actor(customer_id):
            stored = await db.customers.find_one(flt, {"_id": 0, "token_version": 1, "password_set_at": 1, "is_auto_created": 1}) or {}
            extra.update(number_replaced(stored))
            # penerima tautan bisa membuat sandi tepat saat nomornya dibetulkan → bandingkan-lalu-simpan
            flt["token_version"] = stored.get("token_version")
    try:
        # money-ok: CustomerUpdate hanya nama/HP/tanggal lahir/gender — tanpa field uang
        res = await db.customers.update_one(flt, {"$set": {**changes, **extra, "updated_at": datetime.now(timezone.utc)}})
    except DuplicateKeyError:
        raise IdentityTakenError("Nomor HP sudah dipakai member lain")
    if not res.matched_count:
        raise ConflictError("Data member ini baru saja berubah. Muat ulang halaman, lalu simpan lagi.")
    before, after = _audit_diff({k: getattr(customer, k) for k in changes}, changes)
    await audit_log(user_id=actor, entity_type=AUDIT_ENTITY, entity_id=customer_id, action="update",
                    before=before, after=after)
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
        raise ValueError("Poin member tidak cukup")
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
    """Ganti sandi member. Aturan sandi = aturan staf (SEC-8). `token_version` naik (SEC-9): semua token sesi lama
    ditolak di permintaan berikutnya — pemanggil memberi token baru untuk sesi yang sedang dipakai."""
    customer = await get_customer_by_id(db, customer_id)
    if not customer:
        raise ValueError("Akun tidak ditemukan")
    if not customer.hashed_password or not await run_hash(verify_password, current_password, customer.hashed_password):
        raise ValueError("Password saat ini salah")
    validate_password_strength(new_password, field="new_password")
    if await run_hash(verify_password, new_password, customer.hashed_password):
        raise ValueError("Password baru harus berbeda dari password saat ini")

    # compare-and-set pada hash yang baru diverifikasi: dua penggantian bersamaan → hanya satu yang berlaku
    res = await db.customers.update_one(
        {"id": customer_id, "hashed_password": customer.hashed_password},
        {
            "$set": {
                "hashed_password": await run_hash(hash_password, new_password),
                "updated_at": datetime.now(timezone.utc),
            },
            "$inc": {"token_version": 1},
        },
    )
    if not res.matched_count:
        raise ValueError("Password baru saja diganti di perangkat lain. Silakan masuk ulang.")
    await audit_log(user_id=member_actor(customer_id), entity_type=AUDIT_ENTITY, entity_id=customer_id,
                    action="change_password")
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
