"""Konfigurasi reservasi per toko & pemetaan toko website → toko ERP (G8 / P3: dulu query langsung di
routers/reservations.py)."""
from __future__ import annotations

import re
from typing import Optional

from core.db import get_db, serialize
from core.exceptions import AuroraException
from services._reservation._common import _now
from services.cms.outlet_link import linked_erp_outlet_id

SETTINGS_TYPE = "reservation_settings"
# Field yang ditulis PUT /settings/{outlet_id} beserta bawaannya bila tidak dikirim (perilaku lama: ditimpa bawaan).
SETTINGS_DEFAULTS = {"time_slots": [], "area_options": [], "deposit_required": False, "deposit_amount": 0,
                     "max_pax": 20, "advance_days": 30, "notes_template": ""}


async def resolve_public_outlet(outlet_id: str) -> str:
    """Form publik (POS-08): website menampilkan toko CMS, reservasi disimpan pada toko ERP tautannya (M-257). Halaman
    reservasi sudah menandai toko yang belum tertaut (`accepts_reservations`); ini penjaga terakhirnya."""
    erp_id = await linked_erp_outlet_id(outlet_id)
    if not erp_id:
        raise AuroraException("Outlet ini belum menerima reservasi online. Hubungi outlet lewat telepon atau WhatsApp, "
                              "atau pilih outlet lain.", code="OUTLET_NOT_LINKED", field="outlet_id")
    return erp_id


async def list_settings(outlet_id: Optional[str] = None) -> list[dict]:
    """Setelan reservasi (semua toko, atau satu toko)."""
    q: dict = {"type": SETTINGS_TYPE}
    if outlet_id:
        q["outlet_id"] = outlet_id
    items = await get_db().system_configs.find(
        q, {"id": 1, "key": 1, "value": 1, "group": 1, "description": 1, "_id": 0}).to_list(20)
    return [serialize(i) for i in items]


async def public_settings(site_outlet_id: str) -> dict:
    """Jam, area, dan batas tamu toko yang dipilih di situs (R9; tanpa login, jadi hanya tiga field ini). Kosong = toko itu
    belum mengaturnya atau belum menerima reservasi online."""
    erp_id = await linked_erp_outlet_id(site_outlet_id)
    doc = await get_db().system_configs.find_one({"type": SETTINGS_TYPE, "outlet_id": erp_id}, {"_id": 0}) if erp_id else None
    doc = doc or {}
    return {"time_slots": [t for t in doc.get("time_slots") or [] if re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", str(t))],
            "area_options": doc.get("area_options") or [], "max_pax": doc.get("max_pax")}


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
