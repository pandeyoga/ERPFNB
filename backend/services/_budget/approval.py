"""Budget approval workflow operations."""
from __future__ import annotations

from typing import Optional

from core.claims import claim_transition
from core.db import get_db, serialize as _ser
from core.status_labels import moved_on

from services._budget._common import _now
from services._budget.crud import get_budget


async def submit_for_approval(budget_id: str, *, user_id: str) -> Optional[dict]:
    """Draft → Submitted. Wire to configurable approval engine."""
    db = get_db()
    doc = await db.budgets.find_one({"id": budget_id, "deleted_at": None})
    if not doc:
        raise ValueError("Budget not found")
    if doc.get("approval_status") != "draft":
        raise ValueError(moved_on("Budget ini", doc.get("approval_status"), "tidak bisa diajukan lagi"))
    now = _now()
    # P1-7 (audit data 2026-12-12): transisi atomik — ajukan ganda / ajukan ∥ edit → satu menang, sisanya 409
    await claim_transition("budgets", budget_id, "draft", "submitted", field="approval_status", set_fields={
        "submitted_at": now, "submitted_by": user_id,
        "approval_chain": [],
        "updated_at": now, "updated_by": user_id,
    })
    entity = await get_budget(budget_id)
    try:
        from services import approval_service as _appsvc
        user_doc = await db.users.find_one({"id": user_id})
        triggered_by = _ser(user_doc) if user_doc else {}
        await _appsvc.notify_pending_approvers("budget", entity, triggered_by=triggered_by)
    except Exception:
        pass
    return entity


async def approve_budget(budget_id: str, *, user_id: str) -> Optional[dict]:
    """Submitted/awaiting_approval → Approved via configurable approval engine."""
    db = get_db()
    doc = await db.budgets.find_one({"id": budget_id, "deleted_at": None})
    if not doc:
        raise ValueError("Budget not found")
    if doc.get("approval_status") not in ("submitted", "awaiting_approval"):
        raise ValueError(moved_on("Budget ini", doc.get("approval_status"), "tidak bisa disetujui"))
    user_doc = await db.users.find_one({"id": user_id})
    from services import approval_service as _appsvc
    user_obj = _ser(user_doc) if user_doc else {"id": user_id}
    await _appsvc.approve("budget", budget_id, user=user_obj)
    return await get_budget(budget_id)


async def reject_budget(budget_id: str, reason: str, *, user_id: str) -> Optional[dict]:
    """Submitted → Rejected via configurable approval engine."""
    db = get_db()
    doc = await db.budgets.find_one({"id": budget_id, "deleted_at": None})
    if not doc:
        raise ValueError("Budget not found")
    if doc.get("approval_status") not in ("submitted", "awaiting_approval"):
        raise ValueError(moved_on("Budget ini", doc.get("approval_status"), "tidak bisa ditolak"))
    user_doc = await db.users.find_one({"id": user_id})
    from services import approval_service as _appsvc
    user_obj = _ser(user_doc) if user_doc else {"id": user_id}
    await _appsvc.reject("budget", budget_id, user=user_obj, reason=reason)
    # Reset approval_status to draft so it can be edited+resubmitted
    await db.budgets.update_one(
        {"id": budget_id, "approval_status": "rejected"},
        {"$set": {"approval_status": "draft", "updated_at": _now()}},
    )
    return await get_budget(budget_id)


async def lock_budget(budget_id: str, *, user_id: str) -> Optional[dict]:
    """Approved → Locked. Executive role required."""
    db = get_db()
    doc = await db.budgets.find_one({"id": budget_id, "deleted_at": None})
    if not doc:
        raise ValueError("Budget not found")
    if doc.get("approval_status") != "approved":
        raise ValueError(moved_on("Budget ini", doc.get("approval_status"), "tidak bisa dikunci"))
    await claim_transition("budgets", budget_id, "approved", "locked", field="approval_status", set_fields={
        "locked_at": _now(),
        "locked_by": user_id,
        "updated_at": _now(),
        "updated_by": user_id,
    })
    return await get_budget(budget_id)


async def unlock_budget(budget_id: str, *, user_id: str) -> Optional[dict]:
    """Locked → Approved. Admin only. CTL-07: only a locked budget can be unlocked."""
    db = get_db()
    b = await db.budgets.find_one({"id": budget_id, "deleted_at": None})
    if not b or b.get("approval_status") != "locked":
        from core.exceptions import ValidationError
        raise ValidationError(moved_on("Budget ini", (b or {}).get("approval_status"), "tidak bisa dibuka kuncinya"))
    await claim_transition("budgets", budget_id, "locked", "approved", field="approval_status", set_fields={
        "locked_at": None,
        "locked_by": None,
        "updated_at": _now(),
        "updated_by": user_id,
    })
    return await get_budget(budget_id)
