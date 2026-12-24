"""Budget CRUD operations."""
from __future__ import annotations

import asyncio as _aio
from typing import Optional

from core.db import get_db, serialize
from utils.mongo_regex import prefix_match
from models.budget import make_budget_doc

from services._budget._common import _enrich_lines, _check_editable, _now


async def create_budget(payload: dict, *, user_id: str) -> dict:
    from core.exceptions import ValidationError, require_fields
    from services.master_refs import require_ref
    require_fields(payload, "period")
    db = get_db()
    if payload.get("scope") in ("outlet", "brand") and not (payload.get("outlet_id") or payload.get("brand_id")):
        # M-475: dulu diam-diam menjadi anggaran Group (di layar "Per toko" tanpa toko)
        what = "toko" if payload["scope"] == "outlet" else "brand"
        raise ValidationError(f"Pilih {what} untuk anggaran per {what}", field=f"{payload['scope']}_id")
    await require_ref("outlets", payload.get("outlet_id"), field="outlet_id")
    await require_ref("brands", payload.get("brand_id"), field="brand_id")
    lines = await _enrich_lines(payload.get("lines", []))
    scope = payload.get("scope", "outlet")
    # Auto-detect scope from provided IDs
    if not payload.get("outlet_id") and not payload.get("brand_id"):
        scope = "group"
    elif not payload.get("outlet_id") and payload.get("brand_id"):
        scope = "brand"
    doc = make_budget_doc(
        name=payload.get("name") or f"Budget {payload.get('period')} - {scope.capitalize()}",
        period=payload["period"],
        period_type=payload.get("period_type", "monthly"),
        scope=scope,
        outlet_id=payload.get("outlet_id"),
        brand_id=payload.get("brand_id"),
        lines=lines,
        notes=payload.get("notes"),
        created_by=user_id,
    )
    await db.budgets.insert_one(doc)
    return serialize(doc)


def access_match(access) -> dict:
    """P1-16: filter Mongo budget dalam akses user (`LedgerScope` dari `services._finance.scope.ledger_scope`).

    Budget toko → `outlet_id` dalam akses; budget brand → hanya bila user memegang semua toko brand itu;
    budget Group → hanya user tingkat Group. `{}` = tanpa batas.
    """
    if access is None or access.is_all:
        return {}
    ors: list[dict] = []
    if access.outlet_ids:
        ors.append({"outlet_id": {"$in": access.outlet_ids}})
    if access.brand_ids:
        ors.append({"scope": "brand", "outlet_id": {"$in": [None, ""]}, "brand_id": {"$in": access.brand_ids}})
    return {"$or": ors} if ors else {"id": {"$in": []}}


def in_access(access, doc: dict) -> bool:
    """Versi Python dari `access_match` untuk satu dokumen budget (atau target budget baru)."""
    if access is None or access.is_all:
        return True
    if doc.get("outlet_id"):
        return doc["outlet_id"] in (access.outlet_ids or [])
    if doc.get("scope") == "brand" and doc.get("brand_id"):
        return doc["brand_id"] in access.brand_ids
    return False


async def list_budgets(
    period: Optional[str] = None,
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    scope: Optional[str] = None,
    approval_status: Optional[str] = None,
    period_type: Optional[str] = None,
    year: Optional[str] = None,
    access=None,
) -> list[dict]:
    db = get_db()
    q: dict = {"deleted_at": None, "status": "active"}
    if period:
        q["period"] = period
    if outlet_id:
        q["outlet_id"] = outlet_id
    if brand_id and not outlet_id:
        # Konteks brand: budget brand itu + budget per toko milik brand itu
        from core.scope import brand_outlet_ids
        q["$or"] = [{"brand_id": brand_id}, {"outlet_id": {"$in": await brand_outlet_ids(brand_id)}}]
    elif brand_id:
        q["brand_id"] = brand_id
    if scope:
        q["scope"] = scope
    if approval_status:
        q["approval_status"] = {"$in": [s.strip() for s in approval_status.split(",") if s.strip()]}
    if period_type:
        q["period_type"] = period_type
    if year:
        # Filter by year prefix (works for YYYY, YYYY-MM, YYYY-QN)
        q["period"] = prefix_match(year)  # S-22
    if m := access_match(access):  # P1-16: lingkup akses ditambahkan terakhir
        q = {"$and": [q, m]}
    items = await db.budgets.find(q).sort([("period", -1), ("scope", 1)]).to_list(200)
    # B3 fix: batch lookup outlets+brands (was N+1 find_one per item)
    out_ids = list({i["outlet_id"] for i in items if i.get("outlet_id")})
    brd_ids = list({i["brand_id"] for i in items if i.get("brand_id")})
    outlets_list, brands_list = await _aio.gather(
        db.outlets.find({"id": {"$in": out_ids}}, {"id": 1, "name": 1, "_id": 0}).to_list(len(out_ids) + 1),
        db.brands.find({"id": {"$in": brd_ids}}, {"id": 1, "name": 1, "_id": 0}).to_list(len(brd_ids) + 1),
    ) if (out_ids or brd_ids) else ([], [])
    outlet_map = {o["id"]: o["name"] for o in outlets_list}
    brand_map = {b["id"]: b["name"] for b in brands_list}
    makers = {u["id"]: u.get("full_name") async for u in db.users.find(
        {"id": {"$in": list({i["submitted_by"] for i in items if i.get("submitted_by")})}}, {"_id": 0, "id": 1, "full_name": 1})}
    result = []
    for item in items:
        s = serialize(item)
        s["outlet_name"] = outlet_map.get(item.get("outlet_id"))
        s["brand_name"] = brand_map.get(item.get("brand_id"))
        s["submitted_by_name"] = makers.get(item.get("submitted_by"))
        result.append(s)
    return result


async def get_budget(budget_id: str) -> Optional[dict]:
    db = get_db()
    doc = await db.budgets.find_one({"id": budget_id, "deleted_at": None})
    if not doc:
        return None
    result = serialize(doc)
    if doc.get("outlet_id"):
        o = await db.outlets.find_one({"id": doc["outlet_id"]})
        result["outlet_name"] = o.get("name") if o else None
    if doc.get("brand_id"):
        b = await db.brands.find_one({"id": doc["brand_id"]})
        result["brand_name"] = b.get("name") if b else None
    return result


async def update_budget(budget_id: str, payload: dict, *, user_id: str) -> Optional[dict]:
    db = get_db()
    try:
        await _check_editable(budget_id)
    except PermissionError as e:
        raise ValueError(str(e))

    updates: dict = {"updated_at": _now(), "updated_by": user_id}
    if "name" in payload:
        updates["name"] = payload["name"]
    if "notes" in payload:
        updates["notes"] = payload["notes"]
    if "lines" in payload:
        updates["lines"] = await _enrich_lines(payload["lines"])
    if updates:
        # P1-7: tulis hanya bila budget masih bisa diedit (dulu cek lalu tulis: edit ∥ approve/lock → budget terkunci
        # ikut berubah)
        res = await db.budgets.update_one(
            {"id": budget_id, "deleted_at": None, "approval_status": {"$nin": ["approved", "locked"]}},
            {"$set": updates})
        if not res.matched_count:
            raise ValueError("Budget sudah di-approve/di-lock atau dihapus — muat ulang halaman")
    return await get_budget(budget_id)


async def delete_budget(budget_id: str, *, user_id: str) -> bool:
    db = get_db()
    b = await db.budgets.find_one({"id": budget_id, "deleted_at": None})
    if b and (b.get("approval_status") in ("approved", "locked") or b.get("locked_at")):
        from core.exceptions import ValidationError
        raise ValidationError("Budget yang sudah approved/locked tidak bisa dihapus (CTL-07)")
    # P1-7 (G1): arsip atomik dengan syarat yang sama dengan cek di atas — hapus ∥ approve/lock tidak menghapus budget
    # yang baru saja disetujui
    res = await db.budgets.update_one(
        {"id": budget_id, "deleted_at": None, "approval_status": {"$nin": ["approved", "locked"]}, "locked_at": None},
        {"$set": {"status": "archived", "deleted_at": _now(), "updated_by": user_id}}
    )
    if b and not res.modified_count:
        from core.exceptions import ConflictError
        raise ConflictError("Budget berubah (di-approve/di-lock/dihapus pengguna lain) — muat ulang halaman")
    return True
