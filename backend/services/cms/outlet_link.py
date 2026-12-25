"""Tautan toko di situs (`public_outlets`, CMS) → toko operasional (`outlets`, ERP) — M-257.

Reservasi online disimpan pada toko ERP, jadi toko situs hanya bisa menawarkannya bila `erp_outlet_id` menunjuk toko ERP
yang masih aktif. Tautan dibuat admin di CMS Studio; otomatis HANYA bila kode atau nama persis sama (beda huruf besar /
spasi diabaikan) dan pasangannya tunggal di kedua sisi — tebakan "mirip" bisa mengirim tamu ke toko yang salah.

Nilai `erp_outlet_id`: id toko = tertaut; "" = sengaja tidak ditautkan (tidak disentuh tautan otomatis);
None / tidak ada = belum pernah diatur.
"""
from typing import Optional

from core.db import get_db
from core.exceptions import ValidationError
from services.cms._common import NOW, PUBLISHED

_ERP_ACTIVE = {"deleted_at": None, "active": {"$ne": False}}


def _key(value) -> str:
    return " ".join(str(value or "").split()).casefold()


async def _names(ids: set[str]) -> dict[str, dict]:
    if not ids:
        return {}
    rows = await get_db().outlets.find({"id": {"$in": list(ids)}, "deleted_at": None},
                                       {"_id": 0, "id": 1, "name": 1, "active": 1}).to_list(500)
    return {r["id"]: r for r in rows}


async def require_erp_outlet(erp_outlet_id: str) -> None:
    if not await get_db().outlets.find_one({"id": erp_outlet_id, "deleted_at": None}, {"_id": 1}):
        raise ValidationError("Outlet ERP tidak ditemukan. Pilih outlet lain dari daftar.", field="erp_outlet_id")


async def with_link_info(rows: list[dict]) -> list[dict]:
    """Tambahkan `erp_outlet_name` & `accepts_reservations` (tertaut ke toko ERP yang aktif) ke daftar toko situs."""
    erp = await _names({r["erp_outlet_id"] for r in rows if r.get("erp_outlet_id")})
    return [{**r, "erp_outlet_name": (erp.get(r.get("erp_outlet_id")) or {}).get("name"),
             "accepts_reservations": (erp.get(r.get("erp_outlet_id")) or {"active": False}).get("active") is not False}
            for r in rows]


async def linked_erp_outlet_id(site_outlet_id: str) -> Optional[str]:
    """Id toko ERP aktif untuk toko yang dipilih tamu: toko situs lewat tautannya, atau toko ERP itu sendiri (daftar
    cadangan saat CMS kosong). None = toko itu tidak menerima reservasi online."""
    db = get_db()
    site = await db.public_outlets.find_one({"id": site_outlet_id, "deleted_at": None}, {"_id": 0, "erp_outlet_id": 1})
    target = site.get("erp_outlet_id") if site else site_outlet_id
    if not isinstance(target, str) or not target:
        return None
    return target if await db.outlets.find_one({"id": target, **_ERP_ACTIVE}, {"_id": 1}) else None


async def site_outlet_name(site_outlet_id: str) -> Optional[str]:
    """Nama toko yang dipilih tamu di situs, juga bila belum tertaut; None = pilihan itu tidak dikenal (M-309)."""
    db = get_db()
    row = await db.public_outlets.find_one({"id": site_outlet_id, "deleted_at": None}, {"_id": 0, "name": 1}) \
        or await db.outlets.find_one({"id": site_outlet_id, "deleted_at": None}, {"_id": 0, "name": 1})
    return (row or {}).get("name")


async def guest_contact(erp_outlet_id: Optional[str]) -> dict:
    """{name, phone} toko ERP seperti yang dilihat tamu di situs (CMS › Outlets); yang kosong diisi data toko ERP (S1)."""
    db, fields = get_db(), {"_id": 0, "name": 1, "phone": 1, "whatsapp": 1, "status": 1}
    sites = await db.public_outlets.find({"erp_outlet_id": erp_outlet_id, "deleted_at": None}, fields).sort("created_at", 1).to_list(20) \
        if erp_outlet_id else []
    site = next((s for s in sites if s.get("status") == PUBLISHED), sites[0] if sites else {})
    erp = await db.outlets.find_one({"id": erp_outlet_id}, fields) or {}
    phone = next((str(p).strip() for p in (site.get("phone"), site.get("whatsapp"), erp.get("phone")) if str(p or "").strip()), None)
    return {"name": site.get("name") or erp.get("name"), "phone": phone}


async def auto_link_outlets(site_outlet_id: Optional[str] = None) -> dict:
    """Tautkan toko situs yang belum pernah diatur ke toko ERP berkode/bernama persis sama (idempoten; dijalankan saat
    boot dan saat toko situs dibuat — `site_outlet_id` membatasi ke satu toko). → {"changed", "unlinked"}."""
    db = get_db()
    fields = {"_id": 0, "id": 1, "code": 1, "name": 1, "erp_outlet_id": 1}
    sites = await db.public_outlets.find({"deleted_at": None}, fields).to_list(1000)
    erp = await db.outlets.find(_ERP_ACTIVE, fields).to_list(1000)
    taken = {s["erp_outlet_id"] for s in sites if s.get("erp_outlet_id")}

    def same(a: dict, b: dict) -> bool:
        return any(_key(a.get(f)) and _key(a.get(f)) == _key(b.get(f)) for f in ("code", "name"))

    res = {"changed": 0, "unlinked": 0}
    for site in sites:
        if site.get("erp_outlet_id") is not None or site_outlet_id not in (None, site["id"]):
            continue
        hits = [o for o in erp if same(site, o)]
        if len(hits) != 1 or hits[0]["id"] in taken or sum(same(s, hits[0]) for s in sites) != 1:
            res["unlinked"] += 1
            continue
        r = await db.public_outlets.update_one(
            {"id": site["id"], "erp_outlet_id": None}, {"$set": {"erp_outlet_id": hits[0]["id"], "updated_at": NOW()}})
        res["changed"] += r.modified_count
    return res
