"""Runtime: approve / reject + DB helpers for approval engine.

Audit data 2026-12-12 A2-02 / R1-03 (P0-7): status & `approval_chain` dulu ditulis `update_one({"id"})` tanpa
syarat → 3 penyetuju bersamaan atas satu langkah sama-sama "berhasil" (audit 3×, `completed` 3× ke pemanggil yang
menjalankan efek samping), approve ∥ reject bisa saling timpa. Sekarang tulis lewat `core/claims.claim_transition`
dengan syarat status asal + panjang `approval_chain` yang dibaca: hanya satu keputusan per langkah yang menang,
sisanya 409; audit & notifikasi hanya untuk pemenang."""
import logging
from typing import Optional

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.claims import claim_transition
from core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from core.security import get_user_permissions

from services._approval.constants import (
    ENTITY_COLLECTIONS,
    ENTITY_FILTERS,
    ENTITY_STATUS_FIELD,
    _now,
)
from services._approval.evaluator import evaluate
from services._approval.notifications import (
    notify_creator,
    notify_pending_approvers,
)
from services._approval.permissions import (
    _user_has_any_perm,
    _user_matches_step,
    enforce_sod,
    log_sod_override,
)

logger = logging.getLogger("aurora.approval")


def _collection_for(entity_type: str) -> str:
    col = ENTITY_COLLECTIONS.get(entity_type)
    if not col:
        raise ValidationError(f"Tipe entity tidak didukung: {entity_type}")
    return col


async def _write_decision(entity_type: str, entity_id: str, *, from_status: str, to_status: str,
                          prior_len: int, set_fields: dict) -> dict:
    """Tulis keputusan approval secara atomik: hanya bila status masih `from_status` DAN belum ada entri chain ke-
    `prior_len` (tidak ada keputusan lain yang masuk sejak entitas dibaca). Kalah balapan → `ConflictError` (409)."""
    return await claim_transition(
        _collection_for(entity_type), entity_id, from_status, to_status,
        field=ENTITY_STATUS_FIELD.get(entity_type, "status"), set_fields=set_fields,
        extra_filter={f"approval_chain.{prior_len}": {"$exists": False}},
        message="Dokumen sudah diputuskan pengguna lain (approve/reject bersamaan) — muat ulang halaman")


async def _get_entity(entity_type: str, entity_id: str) -> dict:
    db = get_db()
    col = _collection_for(entity_type)
    doc = await db[col].find_one({**ENTITY_FILTERS.get(entity_type, {}), "id": entity_id, "deleted_at": None})
    if not doc:
        raise NotFoundError(f"{entity_type} tidak ditemukan")
    return serialize(doc)


async def approve(
    entity_type: str, entity_id: str, *, user: dict, note: Optional[str] = None,
) -> dict:
    """Append a step approval; advance status to approved when all steps are done."""
    entity = await _get_entity(entity_type, entity_id)

    # Status must be approvable: submitted | awaiting_approval | draft (for some)
    cur_status = entity.get(ENTITY_STATUS_FIELD.get(entity_type, "status"))
    if cur_status not in ("submitted", "awaiting_approval"):
        if cur_status in ("approved", "rejected", "cancelled", "paying", "paid"):
            raise ConflictError(f"Status saat ini tidak dapat di-approve: {cur_status}")
        raise ValidationError(f"Status saat ini tidak dapat di-approve: {cur_status}")
    # SEC-04: segregation of duties — creator cannot approve; one user cannot approve two steps.
    # P2-5 / L-42: satu aturan SoD bersama (`enforce_sod`); dokumen keuangan (Payment, invoice AR) boleh dikecualikan
    # dengan izin eksplisit `finance.sod.override` (tercatat di audit log), jenis lain tetap ketat.
    sod_override = await enforce_sod(entity_type, entity, user, action="approve", log=False)
    if any(c.get("action") == "approved" and c.get("approver_id") == user["id"]
           for c in (entity.get("approval_chain") or [])):
        raise ForbiddenError("Anda sudah menyetujui step sebelumnya (SoD)", code="APPROVAL_SOD_VIOLATION")

    state = await evaluate(entity_type, entity)
    if state["is_rejected"]:
        raise ValidationError("Entity sudah ditolak")
    if state["is_complete"]:
        raise ValidationError("Approval sudah selesai")
    step_idx = state["current_step_idx"]
    if step_idx is None:
        raise ValidationError("Tidak ada step approval yang dibutuhkan")
    step = (state["steps"] or [])[step_idx]
    required = step.get("any_of_perms") or []
    mode = step.get("match_mode") or "permission"

    if not await _user_matches_step(user, step, entity_type=entity_type):
        if mode == "user":
            users_required = step.get("any_of_user_ids") or []
            msg = (f"Step '{step.get('label')}' hanya bisa di-approve oleh user spesifik "
                   f"({len(users_required)} user). Anda bukan salah satunya.")
        elif mode == "role":
            roles_required = step.get("any_of_role_ids") or []
            msg = (f"Step '{step.get('label')}' memerlukan role spesifik "
                   f"({len(roles_required)} role). Role Anda tidak match.")
        else:
            msg = (f"Anda tidak memiliki permission untuk step '{step.get('label')}'. "
                   f"Diperlukan salah satu: {', '.join(required) or '(tidak terdefinisi)'}")
        raise ForbiddenError(msg, code="APPROVAL_PERM_MISSING")

    chain = list(entity.get("approval_chain") or [])
    prior_len = len(chain)
    user_perms = await get_user_permissions(user)
    if "*" in user_perms:
        matched = "*"
    elif mode == "user":
        matched = f"user:{user['id']}"
    elif mode == "role":
        user_roles = set(user.get("role_ids") or [])
        rids = step.get("any_of_role_ids") or []
        match_rid = next((r for r in rids if r in user_roles), None)
        matched = f"role:{match_rid}" if match_rid else "role"
    else:
        matched = next((p for p in required if p in user_perms), None)
    chain.append({
        "level": len(chain) + 1,
        "step_idx": step_idx,
        "step_label": step.get("label"),
        "action": "approved",
        "approver_id": user["id"],
        "approver_name": user.get("full_name"),
        "matched_perm": matched,
        "at": _now(),
        "note": note,
    })

    # Re-evaluate after appending
    new_state = await evaluate(entity_type, {**entity, "approval_chain": chain})
    final_status = "approved" if new_state["is_complete"] else "awaiting_approval"

    update = {"approval_chain": chain}
    if final_status == "approved":
        update["approved_at"] = _now()

    after = await _write_decision(entity_type, entity_id, from_status=cur_status, to_status=final_status,
                                  prior_len=prior_len, set_fields=update)
    await audit_log(
        user_id=user["id"], entity_type=entity_type, entity_id=entity_id,
        action="approve_step", reason=note,
    )
    if sod_override:
        await log_sod_override(entity_type, entity, user, action="approve")

    after_serialized = serialize(after)
    new_eval = await evaluate(entity_type, after_serialized)

    # ---- Notifications ----
    try:
        if new_state["is_complete"]:
            # Final approval → notify creator
            await notify_creator(entity_type, after_serialized, kind="approved", actor=user)
        else:
            # Intermediate → notify next-step approvers
            await notify_pending_approvers(entity_type, after_serialized, state=new_eval, triggered_by=user)
    except Exception as e:  # noqa: BLE001
        logger.exception(f"Approval notification dispatch failed: {e}")

    return {
        "entity": after_serialized,
        "state": new_eval,
        "completed": new_state["is_complete"],
    }


async def reject(
    entity_type: str, entity_id: str, *, user: dict, reason: str,
) -> dict:
    if not reason or not reason.strip():
        raise ValidationError("Alasan reject wajib")
    entity = await _get_entity(entity_type, entity_id)

    cur_status = entity.get(ENTITY_STATUS_FIELD.get(entity_type, "status"))
    if cur_status not in ("submitted", "awaiting_approval", "draft"):
        if cur_status in ("approved", "rejected", "cancelled", "paying", "paid"):
            raise ConflictError(f"Status saat ini tidak dapat di-reject: {cur_status}")
        raise ValidationError(f"Status saat ini tidak dapat di-reject: {cur_status}")

    state = await evaluate(entity_type, entity)
    step_idx = state["current_step_idx"] if state["current_step_idx"] is not None else 0
    steps = state["steps"] or []
    step = steps[step_idx] if 0 <= step_idx < len(steps) else {"label": "Reject", "any_of_perms": []}
    required = step.get("any_of_perms") or []
    mode = step.get("match_mode") or "permission"
    if mode in ("role", "user"):
        allowed = await _user_matches_step(user, step, entity_type=entity_type)
    else:
        allowed = await _user_has_any_perm(user, required, entity_type=entity_type)
    if not allowed:
        raise ForbiddenError(
            f"Anda tidak memiliki permission untuk reject di step '{step.get('label')}'. "
            f"Diperlukan salah satu: {', '.join(required) or '(tidak terdefinisi)'}",
            code="APPROVAL_PERM_MISSING",
        )

    chain = list(entity.get("approval_chain") or [])
    prior_len = len(chain)
    chain.append({
        "level": len(chain) + 1,
        "step_idx": step_idx,
        "step_label": step.get("label"),
        "action": "rejected",
        "approver_id": user["id"],
        "approver_name": user.get("full_name"),
        "at": _now(),
        "note": reason,
    })

    after = await _write_decision(entity_type, entity_id, from_status=cur_status, to_status="rejected",
                                  prior_len=prior_len, set_fields={"approval_chain": chain, "rejected_reason": reason})
    await audit_log(
        user_id=user["id"], entity_type=entity_type, entity_id=entity_id,
        action="reject_step", reason=reason,
    )

    after_serialized = serialize(after)

    # ---- Notification ----
    try:
        await notify_creator(entity_type, after_serialized, kind="rejected", actor=user, reason=reason)
    except Exception as e:  # noqa: BLE001
        logger.exception(f"Reject notification dispatch failed: {e}")

    return {
        "entity": after_serialized,
        "state": await evaluate(entity_type, after_serialized),
    }
