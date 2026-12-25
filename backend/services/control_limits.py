"""Batas kontrol yang bisa diganti pemilik di Admin › Business Rules › Control limits (aturan `control_limits_policy`).

Keputusan pemilik 2026-12-25. Satu tempat untuk angka batas yang dipakai lintas modul: persetujuan selisih opname dan
kehilangan kiriman antar toko, batas insentif dan kasbon, serta hari peringatan uang yang belum masuk bank. Pemakai batas
memanggil `get_limits(...)`; jangan menulis angka bawaan sendiri di modul lain.

Lingkup digabung per kunci: Group → brand → toko (yang lebih khusus menang), kunci yang kosong memakai bawaan
(`_business_rules/inherit.py`).
"""
from __future__ import annotations

from typing import Any, Optional

from core.exceptions import ValidationError

RULE_TYPE = "control_limits_policy"

DEFAULT_LIMITS: dict[str, Any] = {
    "opname_approval_idr": 500_000,         # selisih opname (nilai mutlak) DI ATAS ini menunggu pengesahan; 0 = semua
    "transfer_loss_approval_idr": 500_000,  # barang kurang saat terima kiriman antar toko DI ATAS ini butuh persetujuan
    "incentive_max_pct": 0.05,              # rasio terhadap penjualan; di atasnya ditolak
    "advance_max_salary_multiple": 1.0,     # kasbon + sisa kasbon ≤ N × gaji pokok sebulan; None = tanpa batas
    "cash_deposit_days": 2,                 # uang tunai toko belum disetor lebih dari N hari → peringatan
    "card_settlement_days": 3,              # uang kartu/QRIS belum masuk bank lebih dari N hari → peringatan
}
UNLIMITED = frozenset({"advance_max_salary_multiple"})    # boleh null = tanpa batas
_LABELS = {
    "opname_approval_idr": "Batas selisih opname",
    "transfer_loss_approval_idr": "Batas barang kurang saat kiriman antar toko",
    "incentive_max_pct": "Batas persen insentif",
    "advance_max_salary_multiple": "Batas kasbon",
    "cash_deposit_days": "Hari peringatan setoran tunai",
    "card_settlement_days": "Hari peringatan uang kartu/QRIS",
}
_MAX = {"incentive_max_pct": 1, "advance_max_salary_multiple": 24, "cash_deposit_days": 60, "card_settlement_days": 60}
_WHOLE = {"cash_deposit_days", "card_settlement_days"}


def validate_limits(rule_data: dict) -> None:
    """Tolak isian yang tidak bisa dipakai. Kunci tak dikenal ditolak supaya salah ketik tidak diam-diam diabaikan."""
    for key, val in rule_data.items():
        field = f"rule_data.{key}"
        if key not in DEFAULT_LIMITS:
            raise ValidationError(f"Batas \"{key}\" tidak dikenal", field=field)
        label = _LABELS[key]
        if val is None:
            if key in UNLIMITED:
                continue
            raise ValidationError(f"{label} wajib diisi", field=field)
        if isinstance(val, bool) or not isinstance(val, (int, float)) or val != val:
            raise ValidationError(f"{label} harus angka", field=field)
        if val < 0:
            raise ValidationError(f"{label} tidak boleh negatif", field=field)
        top = _MAX.get(key)
        if top is not None and val > top:
            shown = "100%" if key == "incentive_max_pct" else top
            raise ValidationError(f"{label} paling besar {shown}", field=field)
        if key in _WHOLE and val != int(val):
            raise ValidationError(f"{label} harus bilangan bulat", field=field)


async def get_limits(*, outlet_id: Optional[str] = None, brand_id: Optional[str] = None,
                     on_date: Optional[str] = None) -> dict[str, Any]:
    """Batas yang berlaku untuk toko ini (brand diambil dari tokonya bila tidak diberikan). Tanpa toko = tingkat Group."""
    from services.business_rules_service import resolve     # impor lokal: hindari siklus dengan validasi aturan
    return (await resolve(RULE_TYPE, outlet_id=outlet_id, brand_id=brand_id, on_date=on_date)).values


async def get_limit(key: str, *, outlet_id: Optional[str] = None, brand_id: Optional[str] = None,
                    on_date: Optional[str] = None) -> tuple[Any, Optional[dict]]:
    """Satu batas beserta aturan asalnya (None = masih bawaan), untuk pesan yang menyebut sejak kapan batas itu berlaku."""
    from services.business_rules_service import resolve     # impor lokal: hindari siklus dengan validasi aturan
    eff = await resolve(RULE_TYPE, outlet_id=outlet_id, brand_id=brand_id, on_date=on_date)
    return eff.values[key], eff.sources[key]
