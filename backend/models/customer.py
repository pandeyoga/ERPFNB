"""Customer model for CRM/Loyalty system."""
from typing import Optional
from pydantic import BaseModel, EmailStr

from models._time import UtcDatetime


class CustomerBase(BaseModel):
    """Base customer fields."""
    email: EmailStr
    full_name: str
    phone: Optional[str] = None
    date_of_birth: Optional[str] = None  # YYYY-MM-DD
    gender: Optional[str] = None  # male, female, other


class CustomerCreate(CustomerBase):
    """Customer creation (registration). Aturan sandi dicek service (`validate_password_strength`, sama dengan staf)."""
    password: str


class CustomerUpdate(BaseModel):
    """Customer profile update."""
    full_name: Optional[str] = None
    phone: Optional[str] = None
    date_of_birth: Optional[str] = None
    gender: Optional[str] = None


class CustomerInDB(CustomerBase):
    """Customer as stored in database."""
    id: str
    hashed_password: Optional[str] = None
    email_verified: bool = False
    is_active: bool = True
    loyalty_tier: str = "bronze"  # bronze, silver, gold
    total_points: int = 0
    lifetime_points: int = 0  # For tier calculation
    referral_code: Optional[str] = None  # Unique referral code e.g. TORA-XK9M
    token_version: int = 0  # SEC-9: naik saat ganti sandi/dinonaktifkan → token sesi lama ditolak
    created_at: UtcDatetime
    updated_at: UtcDatetime

    class Config:
        from_attributes = True


class CustomerResponse(CustomerBase):
    """Customer response (public)."""
    id: str
    email_verified: bool
    loyalty_tier: str
    total_points: int
    lifetime_points: int
    referral_code: Optional[str] = None
    date_of_birth: Optional[str] = None
    created_at: UtcDatetime

    class Config:
        from_attributes = True


class LoyaltyCardResponse(BaseModel):
    """Digital loyalty card data."""
    customer_id: str
    customer_name: str
    loyalty_tier: str
    total_points: int
    card_number: str  # Format: TORA-XXXX-XXXX
    qr_data: str  # QR code data
    tier_benefits: dict


def generate_card_number(customer_id: str) -> str:
    """Generate loyalty card number from customer ID."""
    # Format: TORA-XXXX-XXXX (first 4 and last 4 chars of UUID)
    clean_id = customer_id.replace("-", "").upper()
    return f"TORA-{clean_id[:4]}-{clean_id[-4:]}"


# Batas tier (poin seumur hidup, bukan sisa poin), dari yang terendah. Satu-satunya sumber: aplikasi member membacanya
# lewat GET /api/loyalty/me/stats (GKM-10: layar dulu menulis batasnya sendiri, 5.000 dan 15.000).
TIERS = (("bronze", 0), ("silver", 1000), ("gold", 5000))


def calculate_tier(lifetime_points: int) -> str:
    """Tier dari poin seumur hidup, lihat `TIERS`."""
    return next(name for name, floor in reversed(TIERS) if lifetime_points >= floor or floor == 0)


def next_tier(lifetime_points: int) -> Optional[tuple[str, int]]:
    """(nama, batas) tier berikutnya; None bila sudah tertinggi."""
    return next(((name, floor) for name, floor in TIERS if floor > lifetime_points), None)


def get_tier_benefits(tier: str) -> dict:
    """Get benefits for each tier."""
    benefits = {
        "bronze": {
            "discount": "5%",
            "points_multiplier": 1.0,
            "birthday_bonus": 100,
            "perks": ["Earn 1 point per Rp 10.000", "Birthday bonus points"]
        },
        "silver": {
            "discount": "10%",
            "points_multiplier": 1.2,
            "birthday_bonus": 250,
            "perks": ["Earn 1.2x points", "10% discount on all purchases", "Birthday bonus points", "Priority support"]
        },
        "gold": {
            "discount": "15%",
            "points_multiplier": 1.5,
            "birthday_bonus": 500,
            "perks": ["Earn 1.5x points", "15% discount on all purchases", "Birthday bonus points", "VIP support", "Exclusive events"]
        }
    }
    return benefits.get(tier, benefits["bronze"])
