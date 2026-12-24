"""Reward model for loyalty program."""
from typing import Literal, Optional
from pydantic import BaseModel, Field, computed_field

from models.money_in import PosMoney

from models._time import UtcDatetime


MIN_REWARD_POINTS = 1   # SEC-6: reward gratis/bernilai negatif tidak boleh dibuat atau ditukar

# Isi hadiah (M-284). `fixed` = potongan rupiah, `item` = barang/menu/layanan yang diserahkan (tanpa potongan harga).
DiscountType = Literal["percentage", "fixed", "item"]
BENEFIT_UNSET = "Nilai potongan belum diatur"


def reward_benefit(category: Optional[str], discount_type: Optional[str], discount_value: Optional[float]) -> dict:
    """Satu penentu isi hadiah untuk kasir, member, admin & Daily Sales → {"discount_type", "discount_value",
    "benefit_label"}. Voucher lama tanpa jenis/nilai → `discount_type: None` + label "belum diatur" (dulu ditampilkan
    sebagai potongan Rp10.000 yang tidak pernah ditetapkan siapa pun)."""
    if category != "voucher" or discount_type == "item":
        label = {"merchandise": "Hadiah barang", "experience": "Layanan khusus"}.get(category or "", "Gratis barang atau menu")
        return {"discount_type": "item", "discount_value": None, "benefit_label": label}
    if discount_value and discount_value > 0:
        if discount_type == "percentage":
            shown = f"{discount_value:g}".replace(".", ",")
            return {"discount_type": discount_type, "discount_value": discount_value, "benefit_label": f"Potongan {shown}%"}
        if discount_type == "fixed":
            shown = f"{discount_value:,.0f}".replace(",", ".")
            return {"discount_type": discount_type, "discount_value": discount_value, "benefit_label": f"Potongan Rp{shown}"}
    return {"discount_type": None, "discount_value": None, "benefit_label": BENEFIT_UNSET}


class RewardBase(BaseModel):
    """Base reward fields."""
    name: str
    description: str
    points_required: int
    category: str  # voucher, merchandise, experience
    image_url: Optional[str] = None
    stock: Optional[int] = None  # None = unlimited
    is_active: bool = True
    discount_type: Optional[str] = None       # DiscountType; longgar di model baca (data lama), ketat di model masukan
    discount_value: Optional[float] = None    # persen (percentage) atau rupiah (fixed)
    validity_days: Optional[int] = None       # masa berlaku kode; None = voucher 30 hari, hadiah lain tanpa batas


class RewardCreate(RewardBase):
    """Create reward."""
    # hanya di model masukan: data lama yang poinnya salah harus tetap bisa dibaca admin
    points_required: int = Field(..., ge=MIN_REWARD_POINTS)
    discount_type: Optional[DiscountType] = None
    discount_value: Optional[PosMoney] = None
    validity_days: Optional[int] = Field(None, ge=1, le=3650)


class RewardUpdate(BaseModel):
    """Update reward."""
    name: Optional[str] = None
    description: Optional[str] = None
    points_required: Optional[int] = Field(None, ge=MIN_REWARD_POINTS)
    category: Optional[str] = None
    image_url: Optional[str] = None
    stock: Optional[int] = None
    is_active: Optional[bool] = None
    discount_type: Optional[DiscountType] = None
    discount_value: Optional[PosMoney] = None
    validity_days: Optional[int] = Field(None, ge=1, le=3650)


class RewardInDB(RewardBase):
    """Reward in database."""
    id: str
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @computed_field
    @property
    def benefit_label(self) -> str:
        return reward_benefit(self.category, self.discount_type, self.discount_value)["benefit_label"]

    class Config:
        from_attributes = True


class RewardResponse(BaseModel):
    """Reward response."""
    id: str
    name: str
    description: str
    points_required: int
    category: str
    image_url: Optional[str] = None
    stock: Optional[int] = None
    is_active: bool
    discount_type: Optional[str] = None
    discount_value: Optional[float] = None
    validity_days: Optional[int] = None
    benefit_label: Optional[str] = None
    created_at: UtcDatetime
    redemption_count: Optional[int] = 0

    class Config:
        from_attributes = True


class RewardAdminResponse(RewardResponse):
    """Reward response with admin stats."""
    redemption_count: int = 0


class RedemptionCreate(BaseModel):
    """Redeem reward request."""
    reward_id: str


class RedemptionResponse(BaseModel):
    """Redemption response."""
    id: str
    customer_id: str
    reward_id: str
    reward_name: str
    points_used: int
    voucher_code: Optional[str] = None
    benefit_label: Optional[str] = None
    status: str  # pending, claimed, expired
    created_at: UtcDatetime
    expires_at: Optional[UtcDatetime] = None

    class Config:
        from_attributes = True
