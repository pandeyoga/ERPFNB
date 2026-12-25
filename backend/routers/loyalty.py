"""Customer loyalty API routes."""
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, EmailStr, Field
from typing import List
import jwt
from datetime import datetime, timedelta, timezone
import os

from core.security import require_perm, run_hash, token_revoked
from core.exceptions import ok_envelope

from core.config import settings
from core.db import get_db
from core.clock import to_utc_iso, today_local
from models.customer import (
    CustomerCreate,
    CustomerResponse,
    CustomerUpdate,
    LoyaltyCardResponse,
    generate_card_number,
    get_tier_benefits,
)
from models.loyalty_transaction import LoyaltyTransactionResponse
from services.customer_service import (
    IdentityTakenError,
    create_customer,
    authenticate_customer,
    change_customer_password,
    get_customer_by_id,
    hash_password,
    member_actor,
    require_phone,
    update_customer,
)
from services import member_password, public_form_limits
from services.admin_loyalty_service import adjust_points
from services.loyalty_service import (
    customer_transaction_docs,
    get_customer_transactions,
)

router = APIRouter(prefix="/api/loyalty", tags=["loyalty"])
security = HTTPBearer(auto_error=False)
# SEC-10: jawaban publik tidak memastikan apakah sebuah nomor HP/email terdaftar (staf mendapat pesan rinci di admin)
REGISTER_FAILED = ("Pendaftaran belum berhasil. Jika Anda pernah menjadi member, silakan masuk. Jika belum, periksa lagi "
                   "nomor HP dan email Anda atau hubungi outlet kami.")
PHONE_NOT_USABLE = "Nomor HP ini tidak bisa dipakai. Periksa lagi nomornya atau hubungi outlet kami."
LOYALTY_COOKIE = "loyalty_at"  # FE-06: customer session in httpOnly cookie


def _set_customer_cookie(response: Response, token: str) -> None:
    response.set_cookie(LOYALTY_COOKIE, token, httponly=True, secure=settings.cookie_secure, samesite="lax",
                        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60, path="/api/loyalty")

# JWT settings untuk customer loyalty (terpisah dari ERP JWT)
# Menggunakan JWT_SECRET dari .env (A5 fix: SEC-002 + unify secrets)
SECRET_KEY = os.environ["JWT_SECRET"]  # SEC-13: same secret as ERP, fail fast
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24 * 7  # 7 hari untuk customer loyalty


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class LoginResponse(BaseModel):
    """Token sesi hanya di cookie httpOnly (SEC-11) — tidak ikut di isi jawaban, jadi tidak terbaca skrip halaman."""
    token_type: str = "cookie"
    customer: CustomerResponse


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


def create_access_token(customer_id: str, token_version: int = 0) -> str:
    """Token sesi member. `tv` = versi token akun (SEC-9; pola sesi staf `core.security.session_claims`)."""
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode = {
        "sub": customer_id,
        "exp": expire,
        "type": "customer",
        "tv": token_version,
    }
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


async def get_current_customer(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(security)):
    """Get current authenticated customer from JWT (Bearer header or httpOnly cookie)."""
    token = credentials.credentials if credentials else request.cookies.get(LOYALTY_COOKIE)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    if not credentials and request.method in ("POST", "PUT", "PATCH", "DELETE"):
        from core.security import _same_origin
        if not _same_origin(request):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-origin request ditolak")
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        customer_id: str = payload.get("sub")
        token_type: str = payload.get("type")
        
        if customer_id is None or token_type != "customer":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid authentication credentials"
            )
    except jwt.ExpiredSignatureError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has expired"
        )
    except jwt.InvalidTokenError:
        # PyJWT 2.x base class for all JWT decode errors (signature mismatch,
        # invalid claims, malformed token, etc). Note: `jwt.JWTError` is from
        # `python-jose` (different library) and does NOT exist in PyJWT — using
        # it crashes with AttributeError -> HTTP 500 for non-customer tokens.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials"
        )
    
    db = get_db()
    customer = await get_customer_by_id(db, customer_id)
    if customer is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )
    if not customer.is_active:
        # akun dinonaktifkan / data dihapus (KP-23 UU PDP) → token lama tidak berlaku lagi
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Akun tidak aktif")
    # SEC-9: ganti sandi / penonaktifan menaikkan versi. Token lama tanpa `tv` = versi 0 → tetap berlaku sampai itu terjadi
    if token_revoked(payload, {"token_version": customer.token_version}):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sesi sudah berakhir, silakan masuk ulang")

    return customer


def _start_session(response: Response, customer) -> None:
    """Pasang cookie sesi member (httpOnly) untuk versi token akun saat ini."""
    _set_customer_cookie(response, create_access_token(customer.id, customer.token_version))


class CustomerRegister(CustomerCreate):
    """Pendaftaran member mandiri (web). KP-23 / UU 27/2022 Pasal 20 ayat (2) huruf a & Pasal 22: persetujuan keanggotaan
    WAJIB dicentang; promosi WA/email = persetujuan terpisah & opsional (Pasal 22 ayat (4): dapat dibedakan jelas)."""
    consent_membership: bool = False
    consent_marketing_whatsapp: bool = False
    consent_marketing_email: bool = False
    consent_text_version: str | None = Field(None, max_length=40)


class ConsentChange(BaseModel):
    purpose: str = Field(..., max_length=40)
    action: str = Field(..., max_length=10)
    consent_text_version: str | None = Field(None, max_length=40)


@router.post("/register", response_model=LoginResponse, status_code=status.HTTP_201_CREATED)
async def register_customer(customer_data: CustomerRegister, response: Response):
    """Register new customer — hanya dengan persetujuan keanggotaan (KP-23; dicatat di ledger persetujuan)."""
    from core.exceptions import ValidationError
    from services import consent_service
    if not customer_data.consent_membership:
        raise ValidationError("Centang persetujuan keanggotaan loyalty untuk mendaftar (UU PDP)",
                              code="CONSENT_REQUIRED", field="consent_membership")
    db = get_db()
    if customer_data.phone:
        await public_form_limits.take("register", customer_data.phone)

    try:
        customer = await create_customer(db, customer_data)
    except IdentityTakenError:
        # waktu jawab disamakan dengan pendaftaran yang berhasil melewati hashing (pola S-27 di login)
        await run_hash(hash_password, customer_data.password)
        raise ValidationError(REGISTER_FAILED)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
    evidence = {"method": "centang_form_web",
                "text_version": customer_data.consent_text_version or consent_service.POLICY_VERSION}
    for purpose, given in (("loyalty_membership", True),
                           ("marketing_whatsapp", customer_data.consent_marketing_whatsapp and bool(customer.phone)),
                           ("marketing_email", customer_data.consent_marketing_email)):
        if given:
            await consent_service.record(subject_type="customer", subject_id=customer.id, purpose=purpose,
                                         action="grant", channel="web", evidence=evidence,
                                         recorded_by=f"customer:{customer.id}")
    
    # Auto-login after registration
    _start_session(response, customer)
    return LoginResponse(customer=CustomerResponse(**customer.dict()))


@router.post("/login", response_model=LoginResponse)
async def login_customer(login_data: LoginRequest, response: Response):
    """Customer login by email."""
    db = get_db()
    
    customer = await authenticate_customer(db, login_data.email, login_data.password)
    if not customer:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email atau password salah"
        )
    
    _start_session(response, customer)
    return LoginResponse(customer=CustomerResponse(**customer.dict()))


@router.post("/logout")
async def logout_customer(response: Response):
    response.delete_cookie(LOYALTY_COOKIE, path="/api/loyalty", secure=settings.cookie_secure, httponly=True, samesite="lax")
    return {"message": "Logged out"}


class PhoneLoginRequest(BaseModel):
    phone: str
    password: str


@router.post("/login-phone", response_model=LoginResponse)
async def login_customer_by_phone(payload: PhoneLoginRequest, response: Response):
    """Customer login by phone number."""
    from services.customer_service import authenticate_customer_by_phone

    db = get_db()
    phone = payload.phone.strip()

    customer = await authenticate_customer_by_phone(db, phone, payload.password)
    if not customer:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Nomor HP atau password salah"
        )

    _start_session(response, customer)
    return LoginResponse(customer=CustomerResponse(**customer.dict()))


class ForgotPasswordRequest(BaseModel):
    phone: str = Field(..., max_length=40)


class SetPasswordRequest(BaseModel):
    link: str = Field(..., max_length=200)
    new_password: str = Field(..., max_length=200)


@router.post("/password/forgot")
async def forgot_password(payload: ForgotPasswordRequest, background: BackgroundTasks):
    """Lupa sandi (M-289): jawaban sama untuk nomor yang terdaftar maupun tidak; tautannya dikirim sesudah menjawab."""
    require_phone(payload.phone)
    await public_form_limits.take("password_forgot", payload.phone)
    active = await member_password.ready()
    if active:
        background.add_task(member_password.forgot, payload.phone)
    return ok_envelope({"whatsapp_active": active,
                        "message": member_password.FORGOT_ANSWER if active else
                        "Tautan sandi belum bisa dikirim. Hubungi toko tempat Anda mendaftar."})


@router.post("/password/set", response_model=LoginResponse)
async def set_password_from_link(payload: SetPasswordRequest, response: Response):
    """Buat sandi dari tautan WhatsApp (sekali pakai), lalu langsung masuk. Sesi lama member berakhir."""
    customer = await member_password.set_password(payload.link, payload.new_password)
    _start_session(response, customer)
    return LoginResponse(customer=CustomerResponse(**customer.dict()))


@router.get("/me", response_model=CustomerResponse)
async def get_current_customer_profile(
    customer=Depends(get_current_customer),
    db=Depends(get_db),
):
    """Get current customer profile — auto-generate referral code if missing."""
    # Ensure referral_code exists (backfill for old accounts)
    if not customer.referral_code:
        from services.customer_service import generate_referral_code
        from utils.codes import set_unique_code
        code = await set_unique_code(db.customers, {"id": customer.id}, "referral_code", generate_referral_code)
        customer = customer.copy(update={"referral_code": code})
    return CustomerResponse(**customer.dict())


@router.get("/me/stats")
async def get_customer_stats(
    customer=Depends(get_current_customer),
    db=Depends(get_db),
):
    """Rich stats for the enhanced loyalty dashboard.
    
    Returns:
    - available_rewards: count of rewards the customer can redeem right now
    - points_to_next_tier / next_tier / next_tier_threshold: poin seumur hidup yang masih dibutuhkan (`models.customer.TIERS`)
    - is_birthday_month: True if today is in the customer's birthday month
    - recent_transactions: last 5 transactions
    - referral_code: customer's referral code
    """
    from services.reward_service import get_all_rewards

    # Count redeemable rewards
    rewards = await get_all_rewards(db, is_active=True, limit=100)
    available = sum(1 for r in rewards if r.points_required <= customer.total_points)

    # Tier berikutnya: aturan yang sama dengan yang menaikkan tier (poin seumur hidup)
    from models.customer import next_tier
    next_tier_name, next_tier_threshold = next_tier(customer.lifetime_points) or (None, None)
    points_to_next = next_tier_threshold - customer.lifetime_points if next_tier_threshold else 0
    tier_progress_pct = int(max(0, customer.lifetime_points) * 100 / next_tier_threshold) if next_tier_threshold else 0

    # Birthday check
    is_birthday_month = False
    birthday_bonus = 0
    if customer.date_of_birth:
        try:
            today = today_local()  # L-37: bulan ulang tahun menurut WIB
            bday_month = int(customer.date_of_birth.split("-")[1])
            if today.month == bday_month:
                is_birthday_month = True
                from models.customer import get_tier_benefits
                benefits = get_tier_benefits(customer.loyalty_tier)
                birthday_bonus = benefits.get("birthday_bonus", 0)
        except Exception:
            pass

    # Recent 5 transactions
    raw_txns = await customer_transaction_docs(db, customer.id, limit=5)
    recent_txns = []
    for t in raw_txns:
        recent_txns.append({
            "id": t.get("id", ""),
            "points": t.get("points", 0),
            "type": t.get("transaction_type", "adjustment"),
            "description": t.get("description", ""),
            "created_at": to_utc_iso(t.get("created_at")) or "",
        })

    return {
        "available_rewards": available,
        "total_rewards": len(rewards),
        "points_to_next_tier": points_to_next,
        "next_tier": next_tier_name,
        "next_tier_threshold": next_tier_threshold,
        "tier_progress_pct": tier_progress_pct,
        "is_birthday_month": is_birthday_month,
        "birthday_bonus": birthday_bonus,
        "recent_transactions": recent_txns,
        "referral_code": customer.referral_code,
        "total_points": customer.total_points,
        "loyalty_tier": customer.loyalty_tier,
        "lifetime_points": customer.lifetime_points,
    }
@router.put("/me", response_model=CustomerResponse)
async def update_customer_profile(
    update_data: CustomerUpdate,
    customer = Depends(get_current_customer)
):
    """Update customer profile."""
    db = get_db()
    try:
        updated_customer = await update_customer(db, customer.id, update_data, actor=member_actor(customer.id))
    except IdentityTakenError:
        from core.exceptions import ValidationError
        raise ValidationError(PHONE_NOT_USABLE, field="phone")

    if not updated_customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )
    
    return CustomerResponse(**updated_customer.dict())


@router.get("/me/consents")
async def my_consents(customer=Depends(get_current_customer)):
    """Status persetujuan saya per tujuan + teks persetujuan (UU 27/2022 Pasal 7 & 21)."""
    from services import consent_service
    st = await consent_service.subject_status("customer", customer.id, history=False)
    texts = {k: v["text"] for k, v in consent_service.PURPOSES.items()}
    return ok_envelope({"policy_version": consent_service.POLICY_VERSION,
                        "status": {k: {**v, "text": texts.get(k)} for k, v in st["status"].items()}})


@router.post("/me/consents")
async def change_my_consent(payload: ConsentChange, customer=Depends(get_current_customer)):
    """Beri / tarik persetujuan saya (Pasal 9: penarikan kapan saja; berlaku seketika untuk pengiriman promosi).
    Menarik persetujuan keanggotaan tidak menghapus data — penghapusan lewat permintaan ke pengelola (Pasal 8)."""
    from core.exceptions import ValidationError
    from services import consent_service
    if payload.purpose not in ("loyalty_membership", "marketing_whatsapp", "marketing_email"):
        raise ValidationError("purpose tidak dikenal", field="purpose")
    evidence = {"method": "akun_loyalty_web",
                "text_version": payload.consent_text_version or consent_service.POLICY_VERSION}
    ev = await consent_service.record(subject_type="customer", subject_id=customer.id, purpose=payload.purpose,
                                      action=payload.action, channel="web", evidence=evidence,
                                      recorded_by=f"customer:{customer.id}")
    return ok_envelope(ev)


@router.post("/me/change-password")
async def change_password(
    payload: ChangePasswordRequest,
    response: Response,
    customer = Depends(get_current_customer)
):
    """Ganti sandi (butuh sandi saat ini). Sesi di perangkat lain berakhir; sesi ini mendapat cookie baru (SEC-9)."""
    db = get_db()
    try:
        await change_customer_password(
            db,
            customer.id,
            payload.current_password,
            payload.new_password,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    _start_session(response, await get_customer_by_id(db, customer.id))
    return ok_envelope({"message": "Password berhasil diubah. Perangkat lain perlu masuk ulang."})


@router.get("/card", response_model=LoyaltyCardResponse)
async def get_loyalty_card(customer = Depends(get_current_customer)):
    """Get digital loyalty card."""
    card_number = generate_card_number(customer.id)
    tier_benefits = get_tier_benefits(customer.loyalty_tier)
    
    # QR data format: LOYALTY:{customer_id}
    qr_data = f"LOYALTY:{customer.id}"
    
    return LoyaltyCardResponse(
        customer_id=customer.id,
        customer_name=customer.full_name,
        loyalty_tier=customer.loyalty_tier,
        total_points=customer.total_points,
        card_number=card_number,
        qr_data=qr_data,
        tier_benefits=tier_benefits
    )


@router.get("/transactions", response_model=List[LoyaltyTransactionResponse])
async def get_transaction_history(
    limit: int = Query(50, ge=1, le=200),
    skip: int  = Query(0,  ge=0),
    customer = Depends(get_current_customer)
):
    """Get customer transaction history."""
    db = get_db()
    transactions = await get_customer_transactions(db, customer.id, limit=limit, skip=skip)
    return transactions


# Admin endpoint untuk manual points adjustment
# A5 fix: SEC-005 — require_perm("admin.loyalty.manage") agar hanya ERP admin yang bisa akses
@router.post("/admin/adjust-points")
async def adjust_customer_points(
    customer_id: str,
    points: int,
    description: str,
    admin_user: dict = Depends(require_perm("admin.loyalty.manage")),
):
    """Manual points adjustment — admin ERP only (dilindungi RBAC). Aturan sama dengan route admin (SEC-7)."""
    db = get_db()
    
    customer = await get_customer_by_id(db, customer_id)
    if not customer:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Customer not found"
        )
    
    try:
        transaction, updated_customer = await adjust_points(db, customer_id, points, description,
                                                            actor=admin_user["id"], reference_type="manual")
        return {
            "success": True,
            "transaction": LoyaltyTransactionResponse(**transaction.dict()),
            "customer": CustomerResponse(**updated_customer.dict())
        }
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )
