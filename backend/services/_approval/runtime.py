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

from services._approval.authority import decide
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
from services._approval.permissions import log_sod_override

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
    low_funds_reason: Optional[str] = None,
) -> dict:
    """Append a step approval; advance status to approved when all steps are done.
    Payment melebihi saldo rekeningnya → `low_funds_reason` wajib di tiap tahap (M-019)."""
    entity = await _get_entity(entity_type, entity_id)

    # Status must be approvable: submitted | awaiting_approval | draft (for some)
    cur_status = entity.get(ENTITY_STATUS_FIELD.get(entity_type, "status"))
    if cur_status not in ("submitted", "awaiting_approval"):
        if cur_status != "draft":
            raise ConflictError("Dokumen ini sudah diputuskan atau dibatalkan, jadi tidak bisa disetujui lagi. Muat ulang halaman.")
        raise ValidationError("Dokumen ini belum diajukan, jadi belum bisa disetujui.")
    state = await evaluate(entity_type, entity)
    if state["is_rejected"]:
        raise ValidationError("Entity sudah ditolak")
    if state["is_complete"]:
        raise ValidationError("Approval sudah selesai")
    # Satu aturan dengan antrean, Pusat Persetujuan & panel dokumen: berwenang di tahap ini, bukan pembuatnya, belum
    # menyetujui tahap lain. P2-5 / L-42: pengecualian pembuat hanya dokumen keuangan + izin eksplisit (dicatat di bawah).
    verdict = await decide(entity_type, entity, user, state=state, warn=False)
    if not verdict["can_approve"]:
        if verdict["code"] == "NOT_PENDING":
            raise ValidationError("Tidak ada step approval yang dibutuhkan")
        raise ForbiddenError(verdict["reason"], code=verdict["code"])
    sod_override = verdict["sod_override"]
    step_idx = verdict["step_idx"]
    step = state["steps"][step_idx]
    required = step.get("any_of_perms") or []
    mode = step.get("match_mode") or "permission"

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

    from services.cash_bank_service import funds_guard, low_funds_fields
    from services.payment_service import funds_source
    src = funds_source(entity) if entity_type == "payment_request" else {"account_id": None, "amount": 0}
    async with funds_guard(**src, user=user, entity=(entity_type, entity_id), reason=low_funds_reason,
                           action="setujui") as low:
        after = await _write_decision(entity_type, entity_id, from_status=cur_status, to_status=final_status,
                                      prior_len=prior_len, set_fields={**update, **low_funds_fields(entity, low)})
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
        raise ConflictError("Dokumen ini sudah diputuskan atau dibatalkan, jadi tidak bisa ditolak lagi. Muat ulang halaman.")

    state = await evaluate(entity_type, entity)
    # Draft belum masuk antrean, tetapi penyetuju tahap pertama boleh menolaknya: dinilai seperti dokumen yang diajukan.
    field = ENTITY_STATUS_FIELD.get(entity_type, "status")
    verdict = await decide(entity_type, {**entity, field: "submitted"}, user, state=state, warn=False)
    if not verdict["can_reject"]:
        raise ForbiddenError(verdict["reason"], code=verdict["code"])
    step_idx = verdict["step_idx"]
    step = state["steps"][step_idx]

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
