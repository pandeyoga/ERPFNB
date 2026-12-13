"""Konfigurasi reservasi per toko & pemetaan toko website → toko ERP (G8 / P3: dulu query langsung di
routers/reservations.py)."""
from __future__ import annotations

from typing import Optional

from core.db import get_db, serialize
from core.exceptions import AuroraException
from services._reservation._common import _now

SETTINGS_TYPE = "reservation_settings"
# Field yang ditulis PUT /settings/{outlet_id} beserta bawaannya bila tidak dikirim (perilaku lama: ditimpa bawaan).
SETTINGS_DEFAULTS = {"time_slots": [], "area_options": [], "deposit_required": False, "deposit_amount": 0,
                     "max_pax": 20, "advance_days": 30, "notes_template": ""}


async def resolve_public_outlet(outlet_id: str) -> str:
    """Form publik (POS-08): website menampilkan `public_outlets` (CMS), reservasi disimpan pada `outlets` ERP.
    Id toko ERP aktif → apa adanya; id toko website → `erp_outlet_id`-nya; belum terhubung → 400 OUTLET_NOT_LINKED."""
    db = get_db()
    if await db.outlets.find_one({"id": outlet_id, "deleted_at": None}, {"_id": 1}):
        return outlet_id
    pub = await db.public_outlets.find_one({"id": outlet_id}, {"_id": 0, "erp_outlet_id": 1, "name": 1})
    if not pub or not isinstance(pub.get("erp_outlet_id"), str) or not pub["erp_outlet_id"]:
        raise AuroraException("Outlet ini belum menerima reservasi online (belum terhubung ke ERP)",
                              code="OUTLET_NOT_LINKED", field="outlet_id")
    return pub["erp_outlet_id"]


async def list_settings(outlet_id: Optional[str] = None) -> list[dict]:
    """Setelan reservasi (semua toko, atau satu toko)."""
    q: dict = {"type": SETTINGS_TYPE}
    if outlet_id:
        q["outlet_id"] = outlet_id
    items = await get_db().system_configs.find(
        q, {"id": 1, "key": 1, "value": 1, "group": 1, "description": 1, "_id": 0}).to_list(20)
    return [serialize(i) for i in items]


async def save_settings(outlet_id: str, payload: dict, *, user_id: str) -> dict:
    """Simpan setelan reservasi satu toko (upsert). Field yang tidak dikirim kembali ke `SETTINGS_DEFAULTS`."""
    db = get_db()
    await db.system_configs.update_one(
        {"type": SETTINGS_TYPE, "outlet_id": outlet_id},
        {"$set": {
            "type": SETTINGS_TYPE,
            "outlet_id": outlet_id,
            **{k: payload.get(k, v) for k, v in SETTINGS_DEFAULTS.items()},
            "updated_at": _now(),
            "updated_by": user_id,
        }},
        upsert=True,
    )
    doc = await db.system_configs.find_one({"type": SETTINGS_TYPE, "outlet_id": outlet_id})
    return serialize(doc) if doc else {}
