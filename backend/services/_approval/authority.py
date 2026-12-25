"""Satu aturan "siapa boleh memutus dokumen ini, di tahap ini" (SEC-4, M-109, M-110).

`decide()` dipakai SEMUA pintu: antrean & angkanya (`queue.build_queue`), Pusat Persetujuan (`routers/approvals.quick_action`),
panel halaman dokumen (`viewer` pada approval-state) dan eksekusi (`runtime.approve/reject`). Dulu tiap pintu punya aturan
sendiri: antrean berkata "menunggu Anda" lalu quick-action menolak, atau tahap manajer lolos dengan izin mengirim PO.

Aturannya, berurutan:
1. dokumen masih menunggu keputusan;
2. pengguna cocok dengan tahap yang sedang berjalan — langkah matriks (izin/peran/pengguna + delegasi) atau, tanpa matriks,
   izin penyetuju jenis dokumen itu (`queue.default_required_perms`; voucher/nota di atas ambang butuh izin nominal besar);
3. bukan pembuatnya (`enforce_sod`; pengecualian izin eksplisit hanya untuk dokumen keuangan);
4. belum menyetujui tahap lain dokumen yang sama (satu orang satu tahap).
Menolak hanya butuh 1–2: menghentikan dokumen tidak pernah menguntungkan pembuatnya.
"""
from __future__ import annotations

from typing import Optional

from core import perms_registry
from core.db import get_db
from core.exceptions import ForbiddenError
from core.security import get_user_permissions, outlet_in_scope

from services._approval.constants import ENTITY_COLLECTIONS, ENTITY_PENDING, ENTITY_STATUS_FIELD, entity_view
from services._approval.delegations import _check_delegation
from services._approval.evaluator import evaluate
from services._approval.permissions import FINANCE_SOD_TYPES, _user_matches_step, enforce_sod, involved_in

PENDING_STATUSES = ("submitted", "awaiting_approval", "pending_approval")
# Izin menyetujuinya bergantung nominal (`cash_bank_service.approval_denied`: ambang `VOUCHER_APPROVAL_THRESHOLD`)
_AMOUNT_LIMITED = {"cash_voucher": "total", "fund_transfer": "amount", "credit_note": "total"}


# Kasbon orang yang sendiri memutus kasbon (manajer HR) boleh diputus pemilik, dan hanya itu (keputusan pemilik 2026-12-25):
# `hr.advance.approve` juga membuka payroll dan kasbon semua karyawan, jadi bukan izin itu yang diberikan.
APPROVER_ADVANCE_PERM = "executive.advance.approve"


def pending_statuses(entity_type: str) -> tuple[str, ...]:
    return ENTITY_PENDING.get(entity_type, PENDING_STATUSES)


async def viewer_context(user: dict) -> dict:
    """Hal yang sama untuk semua dokumen satu pengguna (izin, delegasi, ambang, penyetuju lain) — sekali per antrean."""
    delegated = await get_db().approval_delegations.find_one(
        {"delegate_id": user["id"], "active": True, "deleted_at": None}, {"_id": 1})
    return {"perms": await get_user_permissions(user), "delegated": bool(delegated), "others": {}}


def _verdict(**kw) -> dict:
    return {"can_approve": False, "can_reject": False, "code": None, "reason": None, "warning": None,
            "sod_override": False, "step_idx": None, "step_label": None, "next_step_label": None, "steps_total": 0, **kw}


def step_label(step: dict, idx: int) -> str:
    return step.get("label") or f"Tahap {idx + 1}"


async def _denied_by_type(entity_type: str, entity: dict, user: dict, ctx: dict) -> Optional[dict]:
    """Tahap 2 untuk dokumen TANPA matriks persetujuan → None bila berwenang, selain itu {code, reason}."""
    from services._approval.queue import default_required_perms, holds_required
    perms = ctx["perms"]
    if entity_type in _AMOUNT_LIMITED:
        from services import cash_bank_service as cb
        if "voucher_threshold" not in ctx:
            ctx["voucher_threshold"] = await cb.approval_threshold()
        msg = cb.approval_denied(perms, entity.get(_AMOUNT_LIMITED[entity_type]) or 0, ctx["voucher_threshold"])
        return {"code": "VOUCHER_APPROVAL_REQUIRED", "reason": msg} if msg else None
    required = entity.get("required_perms") or default_required_perms(entity_type)
    if required and holds_required(entity_type, perms, required):
        return None
    # Delegasi hanya berlaku di mesin persetujuan (jenis di menu Delegasi), bukan modul yang memutus sendiri
    if (required and ctx["delegated"] and entity_type in ENTITY_COLLECTIONS
            and await _check_delegation(user["id"], required, entity_type=entity_type)):
        return None
    return {"code": "APPROVAL_PERM_MISSING", "reason": "Anda tidak berwenang memutus dokumen ini. "
            f"Butuh izin {perms_registry.names(required) or '(belum diatur)'}."}


async def _others_for(step: dict, entity: dict, user: dict, ctx: dict) -> int:
    """Berapa orang LAIN yang bisa mengambil `step` dokumen ini (bukan pengguna ini, pembuat, atau yang sudah menyetujui)."""
    from services._approval.notifications import _resolve_eligible_approvers
    key = (step.get("match_mode"), *(tuple(step.get(k) or ()) for k in ("any_of_perms", "any_of_role_ids", "any_of_user_ids")))
    if key not in ctx["others"]:
        ctx["others"][key] = await _resolve_eligible_approvers(step)
    taken = {user["id"], *involved_in(entity),
             *(c.get("approver_id") for c in entity.get("approval_chain") or [] if c.get("action") == "approved")}
    return sum(1 for u in ctx["others"][key]
               if u["id"] not in taken and outlet_in_scope(u, entity.get("outlet_id")))


async def _lower_step_warning(entity_type: str, entity: dict, user: dict, steps: list[dict], idx: int,
                              ctx: dict) -> Optional[str]:
    """M-109: penyetuju yang juga bisa mengambil tahap berikutnya diberi tahu akibatnya SEBELUM menyetujui tahap ini."""
    for i in range(idx + 1, len(steps)):
        if not await _user_matches_step(user, steps[i], entity_type=entity_type, perms=ctx["perms"],
                                        check_delegation=ctx["delegated"]):
            continue
        cur, later = step_label(steps[idx], idx), step_label(steps[i], i)
        msg = f"Bila Anda menyetujui tahap {cur}, tahap {later} harus disetujui orang lain (satu orang satu tahap)."
        if not await _others_for(steps[i], entity, user, ctx):
            msg += (f" Saat ini tidak ada orang lain yang berwenang di tahap {later}, jadi dokumen akan berhenti di sana — "
                    f"sebaiknya minta orang lain menyetujui tahap {cur}, lalu Anda menyetujui tahap {later}.")
        return msg
    return None


async def decide(entity_type: str, entity: dict, user: dict, *, state: Optional[dict] = None,
                 ctx: Optional[dict] = None, warn: bool = True) -> dict:
    """→ {can_approve, can_reject, code, reason, warning, sod_override, step_idx, step_label, next_step_label, steps_total}.

    `reason`/`code` = mengapa tidak bisa menyetujui (kalimat siap tampil). `state` = hasil `evaluate` bila sudah ada;
    lingkup toko diperiksa pemanggil (`load_scoped` / `doc_in_scope`)."""
    ctx = ctx or await viewer_context(user)
    entity = entity_view(entity_type, entity)
    status = entity.get(ENTITY_STATUS_FIELD.get(entity_type, "status"))
    state = state or await evaluate(entity_type, entity)
    steps, idx = state.get("steps") or [], state.get("current_step_idx")
    if status not in pending_statuses(entity_type) or idx is None or idx >= len(steps):
        return _verdict(code="NOT_PENDING", reason="Dokumen ini tidak sedang menunggu persetujuan")
    step = steps[idx]
    base = {"step_idx": idx, "step_label": step_label(step, idx), "steps_total": len(steps),
            "next_step_label": step_label(steps[idx + 1], idx + 1) if idx + 1 < len(steps) else None}

    # Pengajuan pribadi (reimburse, lembur): pemiliknya tidak memutus sama sekali
    from services._approval.queue import SELF_SERVICE_TYPES
    if entity_type in SELF_SERVICE_TYPES and entity.get("user_id") == user["id"]:
        return _verdict(**base, code="SELF_APPROVAL", reason="Tidak boleh memutus pengajuan sendiri")

    # Tahap matriks tanpa syarat apa pun = tidak terdefinisi, bukan "siapa saja": dinilai seperti dokumen tanpa matriks
    if state.get("has_workflow") and (step.get("any_of_perms") or (step.get("match_mode") or "permission") != "permission"):
        ok = await _user_matches_step(user, step, entity_type=entity_type, perms=ctx["perms"],
                                      check_delegation=ctx["delegated"])
        denied = None if ok else {"code": "APPROVAL_PERM_MISSING", "reason": _step_message(step, base["step_label"])}
    else:
        denied = await _denied_by_type(entity_type, entity, user, ctx)
    if denied and entity_type == "employee_advance" and APPROVER_ADVANCE_PERM in ctx["perms"] and await approver_borrows(entity):
        denied = None
    if denied:
        return _verdict(**base, **denied)

    if entity_type == "employee_advance" and await _own_advance(entity, user):
        return _verdict(**base, code="SELF_APPROVAL", reason="Ini kasbon Anda sendiri, jadi harus diputuskan orang lain")

    base["can_reject"] = True
    prior = next((c for c in entity.get("approval_chain") or []
                  if c.get("action") == "approved" and c.get("approver_id") == user["id"]), None)
    if prior:
        return _verdict(**base, code="APPROVAL_SOD_VIOLATION", reason=(
            f"Anda sudah menyetujui tahap {prior.get('step_label') or 'sebelumnya'} dokumen ini — tahap "
            f"{base['step_label']} harus disetujui orang lain (SoD: satu orang satu tahap)"))
    try:
        override = await enforce_sod(entity_type, entity, user, action="approve", log=False)
    except ForbiddenError as e:
        return _verdict(**base, code=e.code, reason=str(e))
    warning = await _lower_step_warning(entity_type, entity, user, steps, idx, ctx) if warn else None
    return _verdict(**base, can_approve=True, sod_override=override, warning=warning)


async def _own_advance(entity: dict, user: dict) -> bool:
    """Kasbon milik pemutusnya sendiri, juga bila yang membuatkan pengajuannya orang lain (M-357)."""
    from services._hr.request_notices import account_of
    return await account_of(entity) == user["id"]


async def approver_borrows(entity: dict) -> bool:
    """Kasbon milik orang yang izinnya sendiri menyetujui kasbon karyawan lain."""
    from services._approval.queue import default_required_perms, holds_required
    from services._hr.request_notices import account_of
    uid = await account_of(entity)
    owner = uid and await get_db().users.find_one({"id": uid, "deleted_at": None}, {"_id": 0, "id": 1, "role_ids": 1})
    return bool(owner) and holds_required("employee_advance", await get_user_permissions(owner),
                                          default_required_perms("employee_advance"))


def _step_message(step: dict, label: str) -> str:
    mode = step.get("match_mode") or "permission"
    if mode == "user":
        return f"Tahap {label} hanya bisa disetujui pengguna yang ditunjuk di matriks persetujuan — Anda tidak termasuk"
    if mode == "role":
        return f"Tahap {label} hanya bisa disetujui peran yang ditunjuk di matriks persetujuan — peran Anda tidak termasuk"
    return (f"Anda tidak berwenang di tahap {label}. Butuh izin "
            f"{perms_registry.names(step.get('any_of_perms') or []) or '(belum diatur)'}.")


async def with_viewer(entity_type: str, entity: dict, user: Optional[dict]) -> dict:
    """Keadaan persetujuan dokumen + `viewer` (keputusan untuk pengguna ini) — jawaban approval-state halaman dokumen."""
    state = await evaluate(entity_type, entity)
    if user is not None:
        state["viewer"] = await decide(entity_type, entity, user, state=state)
    return state


async def attach_viewer(entity_type: str, rows: list[dict], user: dict) -> list[dict]:
    """Isi `viewer` pada baris daftar yang menunggu keputusan: tombol Setujui di baris memakai aturan yang sama."""
    field = ENTITY_STATUS_FIELD.get(entity_type, "status")
    pending = [r for r in rows if r.get(field) in pending_statuses(entity_type)]
    if pending:
        ctx = await viewer_context(user)
        for r in pending:
            r["viewer"] = await decide(entity_type, r, user, ctx=ctx)
    return rows


async def cannot_act(entity_type: str, entity: dict, user: dict) -> bool:
    """Penerima notifikasi "menunggu persetujuan Anda" yang ternyata tidak bisa memutus (pembuat / sudah menyetujui)."""
    if any(c.get("action") == "approved" and c.get("approver_id") == user["id"] for c in entity.get("approval_chain") or []):
        return True
    if user["id"] not in involved_in(entity):
        return False
    if entity_type not in FINANCE_SOD_TYPES:
        return True
    from services._approval.permissions import has_sod_override
    return not await has_sod_override(user)
