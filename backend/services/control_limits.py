"""Batas kontrol yang bisa diganti pemilik di Admin › Business Rules › Control limits (aturan `control_limits_policy`).

Keputusan pemilik 2026-12-25. Satu tempat untuk angka batas yang dipakai lintas modul: persetujuan selisih opname dan
kehilangan kiriman antar toko, batas insentif dan kasbon, serta hari peringatan uang yang belum masuk bank. Pemakai batas
memanggil `get_limits(...)`; jangan menulis angka bawaan sendiri di modul lain.

Lingkup digabung per kunci: Group → brand → toko (yang lebih khusus menang), kunci yang kosong memakai bawaan.
"""
from __future__ import annotations

from typing import Any, Optional

from core.db import get_db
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
_NULLABLE = {"advance_max_salary_multiple"}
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
            if key in _NULLABLE:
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
    from services.business_rules_service import get_active_rule  # impor lokal: hindari siklus dengan validasi aturan
    if outlet_id and not brand_id:
        o = await get_db().outlets.find_one({"id": outlet_id}, {"_id": 0, "brand_id": 1})
        brand_id = (o or {}).get("brand_id")
    out = dict(DEFAULT_LIMITS)
    for scope_type, scope_id in (("group", "*"), ("brand", brand_id), ("outlet", outlet_id)):
        if not scope_id:
            continue
        rule = await get_active_rule(rule_type=RULE_TYPE, scope_type=scope_type, scope_id=scope_id, on_date=on_date)
        for key, val in ((rule or {}).get("rule_data") or {}).items():
            if key in out and (val is not None or key in _NULLABLE):
                out[key] = val
    return out
