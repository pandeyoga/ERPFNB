"""Permission & step-matching helpers (perm | role | user modes)."""
from typing import Optional

from core.security import get_user_permissions

from services._approval.delegations import _check_delegation


async def _user_has_any_perm(user: dict, any_of_perms: list[str], *,
                              entity_type: Optional[str] = None) -> bool:
    if not any_of_perms:
        return True  # No requirement
    perms = await get_user_permissions(user)
    if "*" in perms:
        return True
    if any(p in perms for p in any_of_perms):
        return True
    # Check delegation
    return await _check_delegation(user["id"], any_of_perms, entity_type=entity_type)


async def _user_matches_step(user: dict, step: dict, *,
                              entity_type: Optional[str] = None,
                              perms: Optional[set] = None,
                              check_delegation: bool = True) -> bool:
    """Check if user is eligible to take this step.

    Backwards compatible:
      - If step has only `any_of_perms` (no match_mode), behaves as legacy.
      - If `match_mode` is set, uses that mode primarily; legacy perm check
        is still applied as fallback for "*" superusers.

    Satu aturan kelayakan untuk menyetujui DAN untuk antrean (`_approval/queue.py`). `perms` = izin yang sudah
    dihitung (hindari query per dokumen); `check_delegation=False` bila pengguna pasti tidak punya delegasi aktif.
    """
    if perms is None:
        perms = await get_user_permissions(user)
    if "*" in perms:
        return True

    mode = step.get("match_mode") or "permission"

    if mode == "user":
        user_ids = step.get("any_of_user_ids") or []
        if user_ids and user["id"] in user_ids:
            return True
        return False

    if mode == "role":
        role_ids = step.get("any_of_role_ids") or []
        user_role_ids = user.get("role_ids") or []
        if role_ids and any(rid in user_role_ids for rid in role_ids):
            return True
        return False

    # Default: permission mode (backwards compat)
    required = step.get("any_of_perms") or []
    if not required:
        return True
    if any(p in perms for p in required):
        return True
    if not check_delegation:
        return False
    return await _check_delegation(user["id"], required, entity_type=entity_type)


async def may_approve_type(user: dict, entity_type: str) -> bool:
    """G3 / S-33 (audit data 2026-12-12): apakah `user` SECARA PRINSIP boleh memutus dokumen `entity_type`?

    Gerbang route approve/reject (sebelum memuat dokumen): pengguna cocok dengan SALAH SATU step workflow aktif
    (mode izin/peran/pengguna, termasuk delegasi) atau memegang izin penyetuju bawaan jenis dokumen itu
    (`default_required_perms`). Step tanpa syarat (any_of_perms kosong) TIDAK memberi akses di gerbang ini — dulu
    dokumen tanpa workflow bisa diputus siapa pun yang login. Kelayakan step yang SEDANG berjalan tetap diperiksa
    engine (`runtime.approve/reject`)."""
    from services._approval.queue import default_required_perms
    from services._approval.workflow import get_workflow
    perms = set(user.get("permissions") or await get_user_permissions(user))
    if "*" in perms:
        return True
    steps: list[dict] = []
    wf = await get_workflow(entity_type)
    for tier in ((wf or {}).get("rule_data") or {}).get("tiers") or []:
        steps += tier.get("steps") or []
    defaults = default_required_perms(entity_type)
    if defaults:
        steps.append({"any_of_perms": defaults})
    for step in steps:
        mode = step.get("match_mode") or "permission"
        if mode == "permission" and not step.get("any_of_perms"):
            continue
        if await _user_matches_step(user, step, entity_type=entity_type, perms=perms):
            return True
    return False


def require_approver(entity_type: str):
    """FastAPI dependency untuk route approve/reject: 403 bila pengguna tidak mungkin menjadi penyetuju jenis dokumen
    ini (lihat `may_approve_type`)."""
    from fastapi import Depends

    from core.exceptions import ForbiddenError
    from core.security import current_user

    async def dep(user: dict = Depends(current_user)) -> dict:
        if await may_approve_type(user, entity_type):
            return user
        raise ForbiddenError("Anda bukan penyetuju dokumen jenis ini", code="INSUFFICIENT_PERMISSION")
    dep.__qualname__ = f"require_approver.<locals>.dep[{entity_type}]"
    return dep
