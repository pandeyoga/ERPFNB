"""Leave Request router."""
from typing import Optional
from fastapi import APIRouter, Body, Depends, Query

from core.exceptions import ForbiddenError, NotFoundError, ok_envelope, ValidationError
from core.security import current_user, ensure_doc_scope, get_user_permissions, load_scoped, scoped_outlet_ids
from models.hr_in import LeaveCreateIn, LeaveUpdateIn, NoteIn, ReasonIn  # P3 / G9: body bermodel
from models.leave_request import LEAVE_TYPES
from services import approval_service, leave_service

router = APIRouter(prefix="/api/hr/leaves", tags=["leave_requests"])

# Permissions that allow viewing OTHER employees' leave data/PII. Anyone holding
# one of these is an HR/manager actor; everyone else may only read their OWN data.
_HR_LEAVE_VIEW_PERMS = ("hr.leave.approve", "hr.leave.read", "hr.employee.read")


async def _assert_can_view_employee_leave(user: dict, employee_id: Optional[str],
                                          scope_doc: Optional[dict] = None) -> None:
    """IDOR guard: allow if the caller IS the employee, is super (*), or holds an
    HR/manager leave-view permission. Otherwise raise 403.

    Prevents any authenticated user from reading another employee's leave PII via
    /summary/{employee_id} or GET /{leave_id}.
    """
    if employee_id and (employee_id == user.get("id") or employee_id in await leave_service.own_employee_ids(user)):
        return
    perms = await get_user_permissions(user)
    if "*" in perms or any(p in perms for p in _HR_LEAVE_VIEW_PERMS):
        if scope_doc is not None:  # S-09: HR/manajer hanya cuti karyawan toko dalam lingkupnya (404 di luar)
            ensure_doc_scope(user, scope_doc, label="Cuti")
        return
    raise ForbiddenError(
        "Tidak boleh mengakses data cuti karyawan lain",
        code="LEAVE_OWNERSHIP_REQUIRED",
    )


@router.get("")
async def list_leaves(
    employee_id: Optional[str] = Query(default=None),
    outlet_id: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    leave_type: Optional[str] = Query(default=None),
    period: Optional[str] = Query(default=None),
    pending: bool = Query(default=False),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(current_user),
):
    # Non-HR users can only see their own leaves
    perms = await get_user_permissions(user)
    is_hr = "*" in perms or any(p in perms for p in _HR_LEAVE_VIEW_PERMS)
    # L-17: cuti milik sendiri = karyawan tertaut (employees.id) + users.id lama
    emp_id = employee_id if is_hr else await leave_service.own_employee_ids(user)
    items, meta = await leave_service.list_leave_requests(
        employee_id=emp_id, outlet_id=outlet_id, status=status,
        leave_type=leave_type, period=period, pending_approval=pending,
        page=page, per_page=per_page, outlet_ids=scoped_outlet_ids(user) if is_hr else None,
    )
    return ok_envelope({"items": await approval_service.attach_viewer("leave_request", items, user)}, meta)


@router.post("")
async def create_leave(body: LeaveCreateIn, user: dict = Depends(current_user)):
    payload = body.to_payload()
    # SEC-10: filing leave for another employee requires HR/approver permission
    emp_id = payload.get("employee_id")
    if emp_id and emp_id != user["id"]:
        perms = set(user.get("permissions") or [])
        own = emp_id in await leave_service.own_employee_ids(user)   # L-46: tautan resmi (user_id), bukan email bebas
        if not own and "*" not in perms and not perms & {"hr.leave.approve", "hr.employee.read", "hr.write"}:
            from core.exceptions import ForbiddenError
            raise ForbiddenError("Tidak boleh mengajukan cuti atas nama karyawan lain", code="LEAVE_NOT_OWNER")
        if not own:   # S-09: HR hanya untuk karyawan toko dalam lingkupnya
            ensure_doc_scope(user, await leave_service.resolve_employee(emp_id), label="Karyawan")
    doc = await leave_service.create_leave_request(payload, user_id=user["id"])
    return ok_envelope(doc)


@router.get("/types")
async def leave_types(_: dict = Depends(current_user)):
    return ok_envelope(LEAVE_TYPES)


@router.get("/summary/{employee_id}")
async def leave_summary(employee_id: str, user: dict = Depends(current_user)):
    emp = await leave_service.employee_scope_doc(employee_id)
    await _assert_can_view_employee_leave(user, employee_id, scope_doc=emp)
    return ok_envelope(await leave_service.get_leave_summary(employee_id))


@router.get("/{leave_id}")
async def get_leave(leave_id: str, user: dict = Depends(current_user)):
    doc = await leave_service.get_leave_request(leave_id)
    if not doc:
        raise NotFoundError("Leave request")
    await _assert_can_view_employee_leave(user, doc.get("employee_id"), scope_doc=doc)
    return ok_envelope(doc)


@router.patch("/{leave_id}")
async def update_leave(leave_id: str, body: LeaveUpdateIn, user: dict = Depends(current_user)):
    doc = await leave_service.update_leave_request(leave_id, body.to_payload(), user_id=user["id"])
    return ok_envelope(doc)


@router.delete("/{leave_id}")
async def delete_leave(leave_id: str, user: dict = Depends(current_user)):
    await leave_service.delete_leave_request(leave_id, user_id=user["id"])
    return ok_envelope({"deleted": True})


@router.post("/{leave_id}/submit")
async def submit_leave(leave_id: str, user: dict = Depends(current_user)):
    doc = await leave_service.submit_leave_request(leave_id, user_id=user["id"])
    return ok_envelope(doc)


@router.post("/{leave_id}/cancel")
async def cancel_leave(leave_id: str, user: dict = Depends(current_user)):
    doc = await leave_service.cancel_leave_request(leave_id, user_id=user["id"])
    return ok_envelope(doc)


@router.post("/{leave_id}/approve")
async def approve_leave(
    leave_id: str,
    body: NoteIn = Body(default=NoteIn()),
    user: dict = Depends(approval_service.require_approver("leave_request")),
):
    await load_scoped("leave_requests", leave_id, user, label="Cuti")  # S-09
    result = await approval_service.approve(
        "leave_request", leave_id, user=user, note=body.note
    )
    return ok_envelope(result)


@router.post("/{leave_id}/reject")
async def reject_leave(
    leave_id: str,
    body: ReasonIn,
    user: dict = Depends(approval_service.require_approver("leave_request")),
):
    reason = (body.reason or "").strip()
    if not reason:
        raise ValidationError("reason wajib", field="reason")
    await load_scoped("leave_requests", leave_id, user, label="Cuti")  # S-09
    result = await approval_service.reject(
        "leave_request", leave_id, user=user, reason=reason
    )
    return ok_envelope(result)
