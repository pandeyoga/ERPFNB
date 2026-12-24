"""Phase B — Approval Matrix global admin endpoints.

Visual workflow builder backend. Supports:
  - permission-based steps (legacy, default)
  - role-based steps (NEW)
  - specific-user-based steps (NEW)
  - tier conditions: outlet/brand filtering (NEW)

Endpoints:
  GET    /api/admin/approval-matrix/workflows                  list all workflows
  GET    /api/admin/approval-matrix/workflows/{entity_type}    get active workflow for entity
  POST   /api/admin/approval-matrix/workflows                  create/update (creates new version)
  DELETE /api/admin/approval-matrix/workflows/{workflow_id}    deactivate

  GET    /api/admin/approval-matrix/users                       searchable user list for builder
  GET    /api/admin/approval-matrix/roles                       searchable role list for builder
  GET    /api/admin/approval-matrix/permissions                 perm catalog for builder
  GET    /api/admin/approval-matrix/entity-types                supported entity types

  POST   /api/admin/approval-matrix/preview                     simulate workflow with sample entity

P3 / G8–G9: validasi & penyimpanan versi + daftar pembantu builder di `services/_approval/matrix.py`; body = model
`models.admin_in.ApprovalWorkflowIn` / `ApprovalPreviewIn`.
"""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import ValidationError, ok_envelope
from core.money import HALF_UP, cents_to_float, to_cents
from core.perms_catalog import PERMISSIONS_CATALOG
from core.security import require_perm
from models.admin_in import ApprovalPreviewIn, ApprovalWorkflowIn
from services import approval_service
from services._approval import matrix as matrix_svc
from services._approval.step_perms import step_issues

router = APIRouter(prefix="/api/admin/approval-matrix", tags=["approval-matrix"])


# ============================================================================
# Workflow CRUD
# ============================================================================


@router.get("/workflows")
async def list_workflows(user: dict = Depends(require_perm("admin.approval.read"))):
    """List one workflow row per entity_type (latest active version)."""
    out = []
    for et, label in approval_service.ENTITY_LABELS.items():
        wf = await approval_service.get_workflow(et)
        out.append({
            "entity_type": et,
            "entity_label": label,
            "workflow": wf,  # may be None
        })
    return ok_envelope({"items": out, "total": len(out)})


@router.get("/workflows/{entity_type}")
async def get_workflow(
    entity_type: str,
    user: dict = Depends(require_perm("admin.approval.read")),
):
    if entity_type not in approval_service.ENTITY_LABELS:
        raise ValidationError(f"Entity type tidak dikenal: {entity_type}")
    wf = await approval_service.get_workflow(entity_type)
    return ok_envelope({"entity_type": entity_type, "workflow": wf,
                        "issues": step_issues(entity_type, ((wf or {}).get("rule_data") or {}).get("tiers"))})


@router.post("/workflows")
async def upsert_workflow(
    payload: ApprovalWorkflowIn,
    user: dict = Depends(require_perm("admin.approval.write")),
):
    """Create a NEW version of the workflow for entity_type. Previous versions
    are deactivated. This preserves history.

    Body:
    {
      entity_type: str,
      amount_field: str?,
      tiers: [
        {
          min_amount: number,
          max_amount: number?,
          label: str,
          condition_outlet_ids: [str]?,
          condition_brand_ids: [str]?,
          steps: [
            {
              label: str,
              match_mode: "permission"|"role"|"user",
              any_of_perms: [str]?,
              any_of_role_ids: [str]?,
              any_of_user_ids: [str]?,
              deadline_hours: int?,
              escalate_to_perms: [str]?,   # dibaca checker SLA (_approval/escalation.py)
            }
          ]
        }
      ]
    }
    """
    payload = ApprovalWorkflowIn.coerce(payload)
    return ok_envelope(await matrix_svc.create_workflow_version(payload.sent(), user=user))


@router.delete("/workflows/{workflow_id}")
async def deactivate_workflow(
    workflow_id: str,
    user: dict = Depends(require_perm("admin.approval.write")),
):
    await matrix_svc.deactivate_workflow(workflow_id, user=user)
    return ok_envelope({"id": workflow_id, "active": False})


# ============================================================================
# Builder lookups (users / roles / perms / entity types)
# ============================================================================


@router.get("/users")
async def list_users_for_builder(
    q: Optional[str] = Query(None, description="search term (name/email)"),
    limit: int = Query(50, le=200),
    user: dict = Depends(require_perm("admin.approval.read")),
):
    items = await matrix_svc.builder_users(q=q, limit=limit)
    return ok_envelope({"items": items, "total": len(items)})


@router.get("/roles")
async def list_roles_for_builder(
    user: dict = Depends(require_perm("admin.approval.read")),
):
    items = await matrix_svc.builder_roles()
    return ok_envelope({"items": items, "total": len(items)})


@router.get("/permissions")
async def list_perms_for_builder(
    user: dict = Depends(require_perm("admin.approval.read")),
):
    return ok_envelope({"items": PERMISSIONS_CATALOG})


@router.get("/entity-types")
async def list_entity_types(
    user: dict = Depends(require_perm("admin.approval.read")),
):
    items = []
    for et, label in approval_service.ENTITY_LABELS.items():
        wf = await approval_service.get_workflow(et)
        items.append({
            "value": et, "label": label,
            "has_workflow": wf is not None,
            "version": (wf or {}).get("version"),
        })
    return ok_envelope({"items": items})


# ============================================================================
# Preview simulator
# ============================================================================


@router.post("/preview")
async def preview_workflow(
    payload: ApprovalPreviewIn,
    user: dict = Depends(require_perm("admin.approval.read")),
):
    """Simulate which tier + which approvers would be selected for a sample entity.

    Body:
      { entity_type, sample: { amount, outlet_id?, brand_id? } }
    Returns:
      { tier, steps_resolved: [{label, mode, approvers: [...]}] }
    """
    body = ApprovalPreviewIn.coerce(payload).sent()
    et = body.get("entity_type")
    sample = body.get("sample") or {}
    if et not in approval_service.ENTITY_LABELS:
        raise ValidationError(f"Entity type tidak dikenal: {et}")
    wf = await approval_service.get_workflow(et)
    if not wf:
        return ok_envelope({"has_workflow": False})
    amount = cents_to_float(to_cents(sample.get("amount", 0) or 0, rounding=HALF_UP))  # nominal sampel → 2 desimal
    fake_entity = {
        "outlet_id": sample.get("outlet_id"),
        "brand_id": sample.get("brand_id"),
    }
    from services._approval.evaluator import _tier_for_amount  # DUP-01: not re-exported by the facade
    tier = _tier_for_amount(wf, amount, entity=fake_entity)
    if not tier:
        return ok_envelope({"has_workflow": True, "tier": None, "amount": amount})

    async def _resolve(step):
        approvers = await approval_service._resolve_eligible_approvers(
            step, outlet_id=sample.get("outlet_id"),
        )
        return [
            {"id": a["id"], "full_name": a.get("full_name"), "outlet_ids": a.get("outlet_ids") or []}
            for a in approvers
        ]

    steps_resolved = []
    for step in (tier.get("steps") or []):
        mode = step.get("match_mode") or "permission"
        resolved = await _resolve(step)
        steps_resolved.append({
            "label": step.get("label"),
            "match_mode": mode,
            "deadline_hours": step.get("deadline_hours"),
            "any_of_perms": step.get("any_of_perms"),
            "any_of_role_ids": step.get("any_of_role_ids"),
            "any_of_user_ids": step.get("any_of_user_ids"),
            "approvers": resolved,
            "approvers_count": len(resolved),
        })

    return ok_envelope({
        "has_workflow": True,
        "amount": amount,
        "tier": {
            "label": tier.get("label"),
            "min_amount": tier.get("min_amount"),
            "max_amount": tier.get("max_amount"),
            "condition_outlet_ids": tier.get("condition_outlet_ids") or [],
            "condition_brand_ids": tier.get("condition_brand_ids") or [],
        },
        "steps_resolved": steps_resolved,
    })
