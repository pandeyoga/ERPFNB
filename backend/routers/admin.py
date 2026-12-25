"""/api/admin router — users, roles, audit log, permissions catalog, business rules.

P3 / G8–G9: router hanya mem-parsing body (model Pydantic), memeriksa izin, memanggil service, dan membentuk amplop
respons. Aturan & akses data pengguna/peran/log audit di `services/user_admin_service.py`; aturan bisnis di
`services/business_rules_service.py` & `services/approval_service.py` (workflow persetujuan).
"""
from typing import Literal, Optional

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, EmailStr, Field

from core.exceptions import ValidationError, ok_envelope
from core.perms_catalog import PERMISSIONS_CATALOG
from core.security import require_any_perm, require_perm
from models.admin_in import BusinessRuleIn, SeedDefaultsIn
from models.auth_in import MfaResetIn
from services import approval_service, business_rules_service
from services import user_admin_service as users_svc

router = APIRouter(prefix="/api/admin", tags=["admin"])


# ---------- USERS ----------
class UserCreateIn(BaseModel):
    email: EmailStr
    full_name: str
    password: str = Field(min_length=8)
    role_ids: list[str] = []
    outlet_ids: list[str] = []
    brand_ids: list[str] = []
    phone: Optional[str] = None
    default_portal: Optional[str] = None
    default_outlet_id: Optional[str] = None
    status: Literal["active", "disabled", "locked"] = "active"   # R3-02: enum, bukan teks bebas


class UserUpdateIn(BaseModel):
    full_name: Optional[str] = None
    phone: Optional[str] = None
    role_ids: Optional[list[str]] = None
    outlet_ids: Optional[list[str]] = None
    brand_ids: Optional[list[str]] = None
    default_portal: Optional[str] = None
    default_outlet_id: Optional[str] = None
    status: Optional[Literal["active", "disabled", "locked"]] = None
    avatar_url: Optional[str] = None


class PasswordResetIn(BaseModel):
    new_password: str = Field(min_length=8)


@router.get("/users")
async def list_users(
    q: Optional[str] = None,
    status: Optional[str] = None,
    role_id: Optional[str] = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("admin.user.read")),
):
    items, total = await users_svc.list_users(q=q, status=status, role_id=role_id, page=page, per_page=per_page)
    return ok_envelope(items, {"page": page, "per_page": per_page, "total": total})


@router.post("/users")
async def create_user(payload: UserCreateIn, user: dict = Depends(require_perm("admin.user.create"))):
    return ok_envelope(await users_svc.create_user(payload.model_dump(), actor=user))


@router.get("/users/{user_id}")
async def get_user(user_id: str, user: dict = Depends(require_perm("admin.user.read"))):
    return ok_envelope(await users_svc.get_user(user_id))


@router.patch("/users/{user_id}")
async def update_user(user_id: str, payload: UserUpdateIn, user: dict = Depends(require_perm("admin.user.update"))):
    return ok_envelope(await users_svc.update_user(user_id, payload.model_dump(exclude_unset=True), actor=user))


@router.post("/users/{user_id}/reset-password")
async def reset_password(user_id: str, payload: PasswordResetIn,
                          user: dict = Depends(require_perm("admin.user.reset_password"))):
    await users_svc.reset_password(user_id, payload.new_password, actor=user)
    return ok_envelope({"message": "Password reset"})


@router.post("/users/{user_id}/mfa/reset")
async def reset_user_mfa(user_id: str, payload: MfaResetIn | None = Body(default=None),
                         user: dict = Depends(require_perm("admin.user.mfa_reset"))):
    """Reset 2FA user lain (HP hilang): data 2FA dihapus & semua sesinya berakhir. Bukan untuk akun sendiri."""
    out = await users_svc.reset_mfa(user_id, actor=user, reason=payload.reason if payload else None)
    return ok_envelope({"message": "2FA direset", **out})


@router.delete("/users/{user_id}")
async def disable_user(user_id: str, user: dict = Depends(require_perm("admin.user.disable"))):
    await users_svc.disable_user(user_id, actor=user)
    return ok_envelope({"message": "User disabled"})


# ---------- ROLES ----------
# Peran dapat dikonfigurasi penuh: peran bawaan (is_system) boleh diubah dan dikembalikan ke `default_permissions`;
# hanya peran Super Admin (berisi "*") yang terkunci. Tidak ada izin di luar katalog, tidak ada eskalasi melebihi hak
# pengubah, dan sistem tidak boleh kehilangan pemegang admin.role.manage terakhir (anti terkunci).
class RoleCreateIn(BaseModel):
    code: str
    name: str
    description: Optional[str] = None
    permissions: list[str] = []


class RoleUpdateIn(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    permissions: Optional[list[str]] = None


class RoleDuplicateIn(BaseModel):
    code: str
    name: str
    description: Optional[str] = None


@router.get("/roles")
async def list_roles(user: dict = Depends(require_perm("admin.role.manage"))):
    return ok_envelope(await users_svc.list_roles())


@router.post("/roles")
async def create_role(payload: RoleCreateIn, user: dict = Depends(require_perm("admin.role.manage"))):
    return ok_envelope(await users_svc.create_role(code=payload.code, name=payload.name,
                                                   description=payload.description,
                                                   permissions=payload.permissions, actor=user))


@router.patch("/roles/{role_id}")
async def update_role(role_id: str, payload: RoleUpdateIn, user: dict = Depends(require_perm("admin.role.manage"))):
    return ok_envelope(await users_svc.update_role(role_id, payload.model_dump(exclude_unset=True), actor=user))


@router.post("/roles/{role_id}/reset")
async def reset_role(role_id: str, user: dict = Depends(require_perm("admin.role.manage"))):
    """Kembalikan peran bawaan ke izin default-nya."""
    return ok_envelope(await users_svc.reset_role(role_id, actor=user))


@router.post("/roles/{role_id}/duplicate")
async def duplicate_role(role_id: str, payload: RoleDuplicateIn, user: dict = Depends(require_perm("admin.role.manage"))):
    return ok_envelope(await users_svc.duplicate_role(role_id, code=payload.code, name=payload.name,
                                                      description=payload.description, actor=user))


@router.get("/roles/{role_id}/users")
async def role_users(role_id: str, user: dict = Depends(require_perm("admin.role.manage"))):
    return ok_envelope(await users_svc.role_users(role_id))


@router.get("/roles/{role_id}/history")
async def role_history(role_id: str, limit: int = Query(30, ge=1, le=200),
                       user: dict = Depends(require_perm("admin.role.manage"))):
    """Riwayat perubahan peran: izin ditambah/dicabut per perubahan, siapa & kapan."""
    return ok_envelope(await users_svc.role_history(role_id, limit))


@router.delete("/roles/{role_id}")
async def delete_role(role_id: str, user: dict = Depends(require_perm("admin.role.manage"))):
    await users_svc.delete_role(role_id, actor=user)
    return ok_envelope({"message": "Role deleted"})


@router.get("/users/{user_id}/effective-permissions")
async def user_effective_permissions(user_id: str, user: dict = Depends(require_perm("admin.role.manage"))):
    """Izin efektif user = gabungan semua perannya, dengan asal peran per izin."""
    return ok_envelope(await users_svc.user_effective_permissions(user_id))


# ---------- PERMISSIONS CATALOG ----------
@router.get("/permissions")
async def permissions_catalog(grouped: bool = False, user: dict = Depends(require_any_perm(
        "admin.role.manage", "admin.user.read", "admin.user.create", "admin.user.update"))):  # S-33: dulu cukup login
    """Datar (kompatibel) atau `?grouped=true`: portal → modul → izin (label ID, aksi, sensitif, dependensi)."""
    if grouped:
        from core.perms_registry import grouped as _grouped
        return ok_envelope(_grouped())
    return ok_envelope(PERMISSIONS_CATALOG)


# ---------- AUDIT LOG ----------
@router.get("/audit-log")
async def list_audit_log(
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    user_id: Optional[str] = None,
    action: Optional[str] = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_perm("admin.audit_log.read")),
):
    rows, meta = await users_svc.list_audit_log(user=user, entity_type=entity_type, entity_id=entity_id,
                                                user_id=user_id, action=action, page=page, per_page=per_page)
    return ok_envelope(rows, meta)


# ---------- BUSINESS RULES — APPROVAL WORKFLOWS + SELF-SERVICE CONFIG ----------
def _rule_perms(rule_type: Optional[str]) -> tuple[str, ...]:
    """Salah satu izin ini cukup untuk jenis aturan itu; pemilik hanya memegang Control limits (keputusan 2026-12-25)."""
    if rule_type == "approval_workflow":
        return ("admin.workflow.manage",)
    return ("admin.business_rules.manage", *(["admin.control_limits.manage"] if rule_type == "control_limits_policy" else []))


# G3 / S-33 (audit data 2026-12-12): gerbang izin di route (salah satu izin aturan); izin per rule_type tetap dicek di
# handler. Dulu cukup login — pengguna tanpa peran mencapai handler & memuat dokumen sebelum 403.
_RULES_DEP = require_any_perm("admin.workflow.manage", "admin.business_rules.manage", "admin.control_limits.manage")


async def _require_rule_perm(user: dict, *rule_types: Optional[str]) -> None:
    """Dispatch izin per rule_type (satu endpoint, beberapa izin). Mengubah/menyalin: jenis asal DAN jenis tujuannya."""
    perms = await _user_perms(user)
    for rule_type in rule_types:
        needed = _rule_perms(rule_type)
        if "*" not in perms and not perms & set(needed):
            from core.exceptions import ForbiddenError
            raise ForbiddenError(f"Missing permission: {needed[0]}")


async def _existing_rule_type(rule_id: str) -> Optional[str]:
    """rule_type aturan yang ada (404 "Rule" bila tidak ada/terhapus) — dibaca sebelum cek izin, seperti dulu."""
    return (await business_rules_service.get_rule(rule_id)).get("rule_type")


@router.get("/business-rules")
async def list_business_rules(
    rule_type: Optional[str] = "approval_workflow",
    entity_type: Optional[str] = None,
    scope_type: Optional[str] = None,
    scope_id: Optional[str] = None,
    active: Optional[bool] = None,
    effective_on: Optional[str] = None,
    user: dict = Depends(_RULES_DEP),
):
    # permission gating per rule_type (single endpoint, dual-perm dispatch)
    await _require_rule_perm(user, rule_type)
    return ok_envelope(await business_rules_service.list_rules_admin(
        rule_type=rule_type, entity_type=entity_type, scope_type=scope_type, scope_id=scope_id, active=active,
        effective_on=effective_on))


@router.get("/business-rules/timeline")
async def business_rules_timeline(
    rule_type: Optional[str] = None,
    scope_type: Optional[str] = None,
    scope_id: Optional[str] = None,
    user: dict = Depends(_RULES_DEP),
):
    """Return all versions for selected scope/rule_type with overlap flags.
    Mostly used by the configuration timeline page (non-approval rule types).
    """
    await _require_rule_perm(user, rule_type)
    rows = await business_rules_service.get_timeline(
        rule_type=rule_type, scope_type=scope_type, scope_id=scope_id
    )
    return ok_envelope(rows)


@router.get("/business-rules/effective")
async def effective_business_rules(
    rule_type: str, scope_type: str = Query("group", pattern="^(group|brand|outlet)$"), scope_id: str = "*",
    on_date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    user: dict = Depends(_RULES_DEP),
):
    """Nilai yang berlaku di lingkup ini per isian, asalnya, dan aturan toko/brand di bawahnya yang lebih longgar."""
    await _require_rule_perm(user, rule_type)
    return ok_envelope(await business_rules_service.overview(rule_type, scope_type, scope_id, on_date))


@router.get("/business-rules/{rule_id}")
async def get_business_rule(rule_id: str, user: dict = Depends(_RULES_DEP)):
    doc = await business_rules_service.get_rule(rule_id)
    await _require_rule_perm(user, doc.get("rule_type"))
    return ok_envelope(doc)


_REPLACE = Query(False, description="true = akhiri aturan aktif yang bentrok; tanpa ini jawabannya 409 RULE_OVERLAP berisi akibatnya")


@router.post("/business-rules")
async def create_business_rule(payload: BusinessRuleIn, replace: bool = _REPLACE, user: dict = Depends(_RULES_DEP)):
    body = payload.sent()
    rt = body.get("rule_type", "approval_workflow")
    await _require_rule_perm(user, rt)

    if rt == "approval_workflow":
        return ok_envelope(await approval_service.create_workflow(body, user=user))
    return ok_envelope(await business_rules_service.create_rule(body, user=user, replace=replace))


@router.patch("/business-rules/{rule_id}")
async def update_business_rule(rule_id: str, payload: BusinessRuleIn, replace: bool = _REPLACE,
                               user: dict = Depends(_RULES_DEP)):
    rt = await _existing_rule_type(rule_id)
    await _require_rule_perm(user, rt, payload.sent().get("rule_type", rt))

    if rt == "approval_workflow":
        return ok_envelope(await approval_service.update_workflow(rule_id, payload.sent(), user=user))
    return ok_envelope(await business_rules_service.update_rule(rule_id, payload.sent(), user=user, replace=replace))


@router.post("/business-rules/{rule_id}/duplicate")
async def duplicate_business_rule(rule_id: str, payload: Optional[BusinessRuleIn] = None,
                                   user: dict = Depends(_RULES_DEP)):
    """Salin aturan sebagai draf; body opsional = override (scope, tanggal berlaku, rule_data, nama)."""
    rt = await _existing_rule_type(rule_id)
    await _require_rule_perm(user, rt, payload.sent().get("rule_type", rt) if payload else rt)
    if rt == "approval_workflow":
        raise ValidationError("Duplicate workflow saat ini didukung lewat halaman Workflow")
    return ok_envelope(await business_rules_service.duplicate_rule(rule_id, payload.sent() if payload else {},
                                                                   user=user))


@router.post("/business-rules/{rule_id}/archive")
async def archive_business_rule(rule_id: str, user: dict = Depends(_RULES_DEP)):
    rt = await _existing_rule_type(rule_id)
    await _require_rule_perm(user, rt)
    if rt == "approval_workflow":
        # delegate to approval_service update path
        return ok_envelope(await approval_service.update_workflow(rule_id, {"active": False}, user=user))
    return ok_envelope(await business_rules_service.archive_rule(rule_id, user=user))


@router.post("/business-rules/{rule_id}/activate")
async def activate_business_rule(rule_id: str, replace: bool = _REPLACE, user: dict = Depends(_RULES_DEP)):
    rt = await _existing_rule_type(rule_id)
    await _require_rule_perm(user, rt)
    if rt == "approval_workflow":
        return ok_envelope(await approval_service.update_workflow(rule_id, {"active": True}, user=user))
    return ok_envelope(await business_rules_service.activate_rule(rule_id, user=user, replace=replace))


@router.delete("/business-rules/{rule_id}")
async def delete_business_rule(rule_id: str, user: dict = Depends(_RULES_DEP)):
    rt = await _existing_rule_type(rule_id)
    await _require_rule_perm(user, rt)
    if rt == "approval_workflow":
        await approval_service.delete_workflow(rule_id, user=user)
    else:
        await business_rules_service.delete_rule(rule_id, user=user)
    return ok_envelope({"message": "Rule deleted"})


@router.post("/business-rules/seed-defaults")
async def seed_default_workflows(payload: Optional[SeedDefaultsIn] = None, user: dict = Depends(_RULES_DEP)):
    """Seed defaults. By default (no `rule_type` in payload), seeds approval_workflow.
    Pass {"rule_type": "config"} to seed the 4 self-service config rule types.
    """
    payload = payload or SeedDefaultsIn()
    rt = payload.rule_type or "approval_workflow"
    await _require_rule_perm(user, rt if rt == "approval_workflow" else None)

    if rt == "approval_workflow":
        n = await approval_service.seed_defaults(user_id=user["id"], overwrite=payload.overwrite)
        return ok_envelope({"inserted": n, "kind": "approval_workflow"})
    if rt == "config":
        n = await business_rules_service.seed_defaults(user=user, overwrite=payload.overwrite)
        return ok_envelope({"inserted": n, "kind": "config"})
    raise ValidationError(f"rule_type tidak didukung untuk seed-defaults: {rt}")


@router.get("/approval-entity-types")
async def approval_entity_types(user: dict = Depends(require_perm("admin.workflow.manage"))):
    """All configurable entity types for approval workflow editor."""
    from services.approval_service import ENTITY_LABELS
    return ok_envelope([
        {"value": k, "label": v}
        for k, v in ENTITY_LABELS.items()
    ])
    return ok_envelope([
        {"value": "purchase_request",  "label": "Purchase Request (PR)"},
        {"value": "purchase_order",    "label": "Purchase Order (PO)"},
        {"value": "stock_adjustment",  "label": "Stock Adjustment"},
        {"value": "payment_request",   "label": "Payment Request (PAY)"},
        {"value": "employee_advance",  "label": "Employee Advance (EA)"},
    ])


@router.get("/configuration/rule-types")
async def list_config_rule_types(user: dict = Depends(require_perm("admin.business_rules.manage"))):
    """List of self-service configuration rule types managed via /admin/configuration/* UI."""
    return ok_envelope([
        {"value": rt, "label": label}
        for rt, label in business_rules_service.RULE_TYPE_LABELS.items()
    ])


# Helper used by perm dispatch ABOVE — defined late to access app context
async def _user_perms(user: dict) -> set[str]:
    from core.security import get_user_permissions
    return await get_user_permissions(user)
