"""Matriks Persetujuan (Admin › Approval Matrix): validasi & penyimpanan versi workflow, daftar pembantu builder.

P3 / G8: dipindah apa adanya dari routers/approval_matrix.py (router: izin, model body, bentuk respons). Workflow
disimpan sebagai `business_rules` (rule_type `approval_workflow`); mesin persetujuan membacanya lewat
`workflow.get_workflow`. Pesan galat 400 & urutan validasi tidak berubah.
"""
from __future__ import annotations

import re
import uuid
from typing import Optional

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.exceptions import NotFoundError, ValidationError
from core.perms_catalog import PERMISSIONS_CATALOG

from services._approval.constants import ENTITY_LABELS, _now


def _validate_step(step: dict, idx: int) -> None:
    mode = step.get("match_mode") or "permission"
    if mode not in ("permission", "role", "user"):
        raise ValidationError(f"Step {idx + 1}: match_mode harus permission/role/user")
    if mode == "permission":
        if not (step.get("any_of_perms") or []):
            raise ValidationError(f"Step {idx + 1}: permission mode butuh any_of_perms",
                                  field="any_of_perms")
    elif mode == "role":
        if not (step.get("any_of_role_ids") or []):
            raise ValidationError(f"Step {idx + 1}: role mode butuh any_of_role_ids",
                                  field="any_of_role_ids")
    elif mode == "user":
        if not (step.get("any_of_user_ids") or []):
            raise ValidationError(f"Step {idx + 1}: user mode butuh any_of_user_ids",
                                  field="any_of_user_ids")
    if not step.get("label"):
        raise ValidationError(f"Step {idx + 1}: label wajib", field="label")


def _validate_tier(tier: dict, idx: int) -> None:
    if "min_amount" not in tier:
        raise ValidationError(f"Tier {idx + 1}: min_amount wajib", field="min_amount")
    if not (tier.get("steps") or []):
        raise ValidationError(f"Tier {idx + 1}: minimal 1 step", field="steps")
    for s_idx, step in enumerate(tier["steps"]):
        _validate_step(step, s_idx)


async def validate_workflow(payload: dict) -> None:
    """`payload` = `{entity_type, tiers: [...]}` (field yang dikirim). Struktur dulu, lalu rujukan outlet/brand/user/
    peran/izin harus ada."""
    if not payload.get("entity_type"):
        raise ValidationError("entity_type wajib", field="entity_type")
    if payload["entity_type"] not in ENTITY_LABELS:
        raise ValidationError(f"Entity type tidak dikenal: {payload['entity_type']}",
                              field="entity_type")
    tiers = payload.get("tiers") or []
    if not tiers:
        raise ValidationError("Minimal 1 tier", field="tiers")
    for t_idx, t in enumerate(tiers):
        _validate_tier(t, t_idx)
    from services._approval.step_perms import reject_maker_steps
    reject_maker_steps(payload["entity_type"], tiers)

    # Validate user/role/perm IDs actually exist
    db = get_db()
    # B10 fix: batch-lookup outlet + brand IDs from all tiers at once (was N+1 per tier)
    all_outlet_ids = list({uid for t in tiers for uid in (t.get("condition_outlet_ids") or [])})
    all_brand_ids = list({bid for t in tiers for bid in (t.get("condition_brand_ids") or [])})
    existing_outlets = set()
    existing_brands = set()
    if all_outlet_ids:
        ol_docs = await db.outlets.find({"id": {"$in": all_outlet_ids}}, {"id": 1, "_id": 0}).to_list(len(all_outlet_ids))
        existing_outlets = {d["id"] for d in ol_docs}
    if all_brand_ids:
        br_docs = await db.brands.find({"id": {"$in": all_brand_ids}}, {"id": 1, "_id": 0}).to_list(len(all_brand_ids))
        existing_brands = {d["id"] for d in br_docs}

    all_user_ids: set[str] = set()
    all_role_ids: set[str] = set()
    all_perms: set[str] = set()
    for t in tiers:
        # Conditions — use pre-loaded sets
        for uid in (t.get("condition_outlet_ids") or []):
            if uid not in existing_outlets:
                raise ValidationError(f"Outlet condition tidak ditemukan: {uid[:8]}")
        for bid in (t.get("condition_brand_ids") or []):
            if bid not in existing_brands:
                raise ValidationError(f"Brand condition tidak ditemukan: {bid[:8]}")
        for step in (t.get("steps") or []):
            for uid in (step.get("any_of_user_ids") or []):
                all_user_ids.add(uid)
            for rid in (step.get("any_of_role_ids") or []):
                all_role_ids.add(rid)
            for p in (step.get("any_of_perms") or []):
                all_perms.add(p)

    if all_user_ids:
        found = await db.users.count_documents({"id": {"$in": list(all_user_ids)}, "deleted_at": None})
        if found < len(all_user_ids):
            raise ValidationError("Ada user_id yang tidak valid / tidak aktif")
    if all_role_ids:
        found = await db.roles.count_documents({"id": {"$in": list(all_role_ids)}, "deleted_at": None})
        if found < len(all_role_ids):
            raise ValidationError("Ada role_id yang tidak valid")
    if all_perms:
        catalog = {p["code"] for p in PERMISSIONS_CATALOG}
        unknown = [p for p in all_perms if p not in catalog]
        if unknown:
            raise ValidationError(f"Permission tidak dikenal: {', '.join(unknown[:3])}")


async def create_workflow_version(payload: dict, *, user: dict) -> dict:
    """Versi BARU workflow untuk `entity_type`; versi aktif sebelumnya dinonaktifkan (riwayat tetap)."""
    await validate_workflow(payload)
    db = get_db()
    et = payload["entity_type"]
    # Deactivate previous active rules for this entity
    await db.business_rules.update_many(
        {"rule_type": "approval_workflow", "rule_data.entity_type": et,
         "active": True, "deleted_at": None},
        {"$set": {"active": False, "updated_at": _now()}},
    )
    # Compute next version
    last = await db.business_rules.find_one(
        {"rule_type": "approval_workflow", "rule_data.entity_type": et},
        sort=[("version", -1)],
    )
    next_v = ((last or {}).get("version", 0) or 0) + 1

    doc = {
        "id": str(uuid.uuid4()),
        "rule_type": "approval_workflow",
        "name": payload.get("name") or f"Workflow {et} v{next_v}",
        "description": payload.get("description") or "",
        "active": True,
        "version": next_v,
        "rule_data": {
            "entity_type": et,
            "amount_field": payload.get("amount_field"),
            "tiers": payload.get("tiers") or [],
        },
        "created_at": _now(),
        "updated_at": _now(),
        "created_by": user["id"],
        "deleted_at": None,
    }
    await db.business_rules.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="approval_workflow",
                    entity_id=doc["id"], action="create")
    return serialize(doc)


async def deactivate_workflow(workflow_id: str, *, user: dict) -> None:
    res = await get_db().business_rules.update_one(
        {"id": workflow_id, "deleted_at": None},
        {"$set": {"active": False, "updated_at": _now()}},
    )
    if res.matched_count == 0:
        raise NotFoundError("Workflow")
    await audit_log(user_id=user["id"], entity_type="approval_workflow",
                    entity_id=workflow_id, action="deactivate")


async def builder_users(*, q: Optional[str], limit: int) -> list[dict]:
    """Pengguna aktif untuk pemilih langkah "User Spesifik" (nama/email, maks. `limit`)."""
    query: dict = {"deleted_at": None, "status": "active"}
    if q:
        rx = {"$regex": re.escape(q), "$options": "i"}
        query["$or"] = [{"full_name": rx}, {"email": rx}]
    items = []
    async for u in get_db().users.find(
        query,
        {"id": 1, "full_name": 1, "email": 1, "role_ids": 1, "outlet_ids": 1},
    ).sort("full_name", 1).limit(limit):
        items.append({
            "id": u["id"],
            "full_name": u.get("full_name") or u.get("email"),
            "email": u.get("email"),
            "role_ids": u.get("role_ids") or [],
            "outlet_ids": u.get("outlet_ids") or [],
        })
    return items


async def builder_roles() -> list[dict]:
    """Peran aktif untuk pemilih langkah "Role" (tanpa daftar izin; hanya jumlahnya)."""
    items = []
    async for r in get_db().roles.find(
        {"deleted_at": None},
        {"id": 1, "code": 1, "name": 1, "permissions": 1, "is_system": 1},
    ).sort("name", 1):
        items.append({
            "id": r["id"],
            "code": r.get("code"),
            "name": r.get("name"),
            "is_system": r.get("is_system", False),
            "perm_count": len(r.get("permissions") or []),
        })
    return items
