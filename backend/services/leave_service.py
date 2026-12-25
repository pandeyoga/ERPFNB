"""Leave Request service."""
from datetime import datetime
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition
from core.scope import outlet_condition, and_outlet_scope
from core.db import get_db, serialize
from core.clock import now_local
from utils.mongo_regex import prefix_match
from core.exceptions import ForbiddenError, NotFoundError, ValidationError
from core.status_labels import moved_on
from models.leave_request import LEAVE_TYPES, make_leave_request
from services import approval_service
from core.clock import now_iso as _now
from utils.rupiah import angka


# HR/manager perms that MAY act on any employee's leave record (not just their own).
# Same list as _HR_LEAVE_VIEW_PERMS in routers/leave.py — kept here to keep the
# service self-contained (SoC + easier to unit-test).
_HR_LEAVE_MANAGE_PERMS = ("hr.leave.approve", "hr.leave.read", "hr.employee.read")


async def own_employee_ids(user: Optional[dict]) -> set[str]:
    """ID karyawan milik pengguna: `employees.id` yang tertaut (L-17 / L-46) + `users.id` (cuti lama sebelum migrasi
    `data_migrations.employee_identity`)."""
    if not user:
        return set()
    from services.self_service import employee_of
    emp = await employee_of(user)
    return {user["id"], *([emp["id"]] if emp else [])}


async def employee_refs(ref: Optional[str]) -> list[str]:
    """Semua id yang merujuk orang yang sama dengan `ref` (employees.id ATAU users.id) — untuk filter/ringkasan cuti."""
    if not ref:
        return []
    from services.self_service import employee_of
    db = get_db()
    ids = {ref}
    emp = await db.employees.find_one({"id": ref, "deleted_at": None}, {"_id": 0, "id": 1, "user_id": 1})
    if emp and emp.get("user_id"):
        ids.add(emp["user_id"])
    u = await db.users.find_one({"id": ref, "deleted_at": None}, {"_id": 0, "id": 1, "email": 1})
    linked = await employee_of(u) if u else None
    if linked:
        ids.add(linked["id"])
    return sorted(ids)


async def resolve_employee(ref: Optional[str]) -> dict:
    """L-17 / A3-07 (E-24): `employee_id` cuti SELALU `employees.id` karyawan nyata, ditentukan server.
    Klien lama mengirim `users.id` → dipetakan ke karyawan yang tertaut; tanpa tautan → ditolak (dulu tersimpan
    sebagai users.id tanpa outlet sehingga tidak terbaca payroll/rekap SDM)."""
    from services.self_service import employee_of
    db = get_db()
    emp = await db.employees.find_one({"id": ref, "deleted_at": None}, {"_id": 0}) if ref else None
    if not emp and ref:
        u = await db.users.find_one({"id": ref, "deleted_at": None}, {"_id": 0, "id": 1, "email": 1})
        emp = await employee_of(u) if u else None
    if not emp:
        raise ValidationError("Karyawan tidak ditemukan — akun belum tertaut ke data karyawan (minta HR menautkan).",
                              field="employee_id", code="EMPLOYEE_NOT_LINKED")
    return emp


async def employee_scope_doc(employee_id: str) -> dict:
    """`{"outlet_id": ...}` karyawan (untuk cek lingkup toko pembaca cuti, S-09); `{}` bila karyawan tidak ada.
    P3 / G8: dulu query langsung di `routers/leave.py`."""
    emp = await get_db().employees.find_one({"id": employee_id, "deleted_at": None}, {"_id": 0, "outlet_id": 1})
    return emp or {}


def compute_days(start_date: str, end_date: Optional[str]) -> float:
    """L-17 / A3-07 (E-24): jumlah hari cuti dihitung server dari tanggal (hari kalender, inklusif — operasional F&B
    buka 7 hari, aturan yang sama dengan kode lama); `days_count` kiriman klien diabaikan."""
    try:
        sd = datetime.strptime(start_date, "%Y-%m-%d")
        ed = datetime.strptime(end_date or start_date, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise ValidationError("Format tanggal harus YYYY-MM-DD", field="start_date")
    if ed < sd:
        raise ValidationError("end_date tidak boleh sebelum start_date", field="end_date")
    return float((ed - sd).days + 1)


async def _caller_can_manage(user_id: str) -> bool:
    from core.security import get_user_permissions
    caller = await get_db().users.find_one({"id": user_id, "deleted_at": None})
    if not caller:
        return False
    perms = await get_user_permissions(caller)
    return "*" in perms or "hr.leave.approve" in perms


async def _assert_can_manage_leave(user_id: str, leave_doc: dict) -> None:
    """IDOR guard for write actions (PATCH/DELETE/submit/cancel) on a leave record.

    Allow if the caller IS the leave owner (employee_id = karyawan tertaut / users.id lama), is super (*),
    or holds an HR/manager leave-manage permission. Otherwise raise 403.
    """
    from core.security import attach_outlet_scope, ensure_doc_scope, get_user_permissions
    db = get_db()
    caller = await db.users.find_one({"id": user_id, "deleted_at": None})
    if leave_doc.get("employee_id") == user_id or (
            caller and leave_doc.get("employee_id") in await own_employee_ids(caller)):
        return
    if not caller:
        raise ForbiddenError("User tidak ditemukan", code="LEAVE_OWNERSHIP_REQUIRED")
    perms = await get_user_permissions(caller)
    if "*" in perms or any(p in perms for p in _HR_LEAVE_MANAGE_PERMS):
        # S-09: HR/manajer hanya cuti karyawan toko dalam lingkupnya (404 di luar lingkup)
        caller["permissions"] = sorted(perms)
        ensure_doc_scope(await attach_outlet_scope(caller), leave_doc, label="Cuti")
        return
    raise ForbiddenError(
        "Tidak boleh mengubah/menghapus data cuti karyawan lain",
        code="LEAVE_OWNERSHIP_REQUIRED",
    )


# Annual leave entitlement per type (days/year). Single source of truth shared by
# create-time enforcement and the usage-summary endpoint.
LEAVE_QUOTAS = {
    "annual": 12, "sick": 14, "personal": 3, "emergency": 3,
    "maternity": 90, "paternity": 3, "other": 5,
}


async def _used_leave_days(db, employee_id: str, leave_type: str, year: str,
                           exclude_id: Optional[str] = None) -> float:
    """Sum committed days (submitted + approved) for an employee/type/year.

    Counts in-flight (submitted) + approved so concurrent requests can't collectively
    overbook the quota. Drafts/rejected/cancelled are excluded.
    """
    match = {
        "employee_id": employee_id,
        "leave_type": leave_type,
        "status": {"$in": ["submitted", "awaiting_approval", "approved"]},   # termasuk persetujuan bertingkat
        "deleted_at": None,
        "start_date": prefix_match(year),  # S-22: tahun dari start_date klien
    }
    if exclude_id:
        match["id"] = {"$ne": exclude_id}
    rows = await db.leave_requests.aggregate([
        {"$match": match},
        {"$group": {"_id": None, "total": {"$sum": "$days_count"}}},
    ]).to_list(1)
    # money-ok: jumlah hari cuti, bukan nominal
    return float(rows[0]["total"]) if rows else 0.0


async def _assert_within_quota(db, *, employee_id: str, leave_type: str,
                               start_date: str, days_count: float,
                               exclude_id: Optional[str] = None) -> None:
    """Reject a leave request that would exceed the employee's remaining quota.

    Callers may bypass with payload {"allow_over_quota": true} for special cases
    (e.g. approved unpaid / extended leave).
    """
    quota = LEAVE_QUOTAS.get(leave_type)
    if not quota:
        return  # untracked type → no quota ceiling
    year = (start_date or "")[:4] or str(now_local().year)  # L-37: tahun WIB
    used = await _used_leave_days(db, employee_id, leave_type, year, exclude_id=exclude_id)
    remaining = quota - used
    if days_count > remaining:
        label = next((t["name"] for t in LEAVE_TYPES if t["code"] == leave_type), leave_type)
        raise ValidationError(
            f"{angka(days_count, 2)} hari melebihi sisa jatah {label} tahun {year}: sisa {angka(max(remaining, 0), 2)} dari {quota} hari, "
            f"terpakai {angka(used, 2)}. Kurangi jumlah harinya, atau hubungi HR bila perlu cuti di luar jatah.",
            field="days_count",
        )


async def _next_doc_no(db) -> str:
    from utils.number_series import next_doc_no  # SSOT-12: atomic counter (no count+1 race)
    return await next_doc_no("LR")


async def create_leave_request(payload: dict, *, user_id: str) -> dict:
    db = get_db()
    # L-17 / A3-07: karyawan nyata (employees.id) — users.id dipetakan, tanpa tautan ditolak; outlet dari data karyawan
    emp = await resolve_employee(payload.get("employee_id") or user_id)
    employee_id = emp["id"]
    employee_name = emp.get("full_name") or emp.get("name", "Unknown")
    outlet_id = emp.get("outlet_id") or payload.get("outlet_id")

    leave_type = payload.get("leave_type", "personal")
    if leave_type not in [lt["code"] for lt in LEAVE_TYPES]:
        raise ValidationError(f"Jenis cuti tidak valid: {leave_type}", field="leave_type")
    start_date = payload.get("start_date")
    end_date = payload.get("end_date") or start_date
    if not start_date:
        raise ValidationError("start_date wajib", field="start_date")

    days_count = compute_days(start_date, end_date)   # L-17: dari tanggal, bukan dari klien

    doc_no = await _next_doc_no(db)
    # ENFORCE quota (reject over-quota unless explicitly overridden). RC-7 business rule.
    # L-17: pengecualian kuota hanya untuk penyetuju cuti (HR) — karyawan tidak bisa melewati kuotanya sendiri
    if not (payload.get("allow_over_quota") and await _caller_can_manage(user_id)):
        await _assert_within_quota(
            db, employee_id=employee_id, leave_type=leave_type,
            start_date=start_date, days_count=days_count,
        )
    doc = make_leave_request(
        employee_id=employee_id,
        employee_name=employee_name,
        outlet_id=outlet_id,
        leave_type=leave_type,
        start_date=start_date,
        end_date=end_date,
        days_count=days_count,
        notes=payload.get("notes"),
        attachment_url=payload.get("attachment_url"),
        created_by=user_id,
        doc_no=doc_no,
    )
    await db.leave_requests.insert_one(doc)
    await audit_log(user_id=user_id, entity_type="leave_request", entity_id=doc["id"], action="create")
    return serialize(doc)


# Status cuti yang benar-benar ditulis modul ini dan masih "berlaku" untuk cakupan (L-59 / A3-21): disetujui atau
# menunggu persetujuan (`submitted` satu tahap, `awaiting_approval` bertingkat). `pending` tidak pernah ditulis.
COVERAGE_STATUSES = ("approved", "submitted", "awaiting_approval")


async def leaves_overlapping(start: str, end: str) -> list[dict]:
    """Fungsi baca resmi: cuti (disetujui/menunggu) yang bersinggungan dengan `[start, end]` — cakupan cuti per toko."""
    return await get_db().leave_requests.find({"deleted_at": None, "status": {"$in": list(COVERAGE_STATUSES)},
                                               "start_date": {"$lte": end}, "end_date": {"$gte": start}},
                                              {"_id": 0}).to_list(None)


async def list_leave_requests(
    *,
    employee_id: Optional[str | list[str]] = None,
    outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    leave_type: Optional[str] = None,
    period: Optional[str] = None,
    page: int = 1,
    per_page: int = 50,
    pending_approval: bool = False,
    user_id: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None,
) -> tuple[list[dict], dict]:
    db = get_db()
    q: dict = and_outlet_scope({"deleted_at": None}, outlet_ids)  # lingkup pembaca (S-09)
    if isinstance(employee_id, (list, set, tuple)):   # karyawan sendiri: employees.id + users.id lama (L-17)
        q["employee_id"] = {"$in": sorted(employee_id)}
    elif employee_id:
        q["employee_id"] = {"$in": await employee_refs(employee_id)}
    if outlet_condition(outlet_id) is not None:  # konteks brand/toko (core/scope.py)
        q["outlet_id"] = outlet_condition(outlet_id)
    if status:
        q["status"] = status
    elif pending_approval:
        q["status"] = {"$in": ["submitted", "awaiting_approval"]}
    if leave_type:
        q["leave_type"] = leave_type
    if period:
        q["start_date"] = prefix_match(period)  # S-22

    total = await db.leave_requests.count_documents(q)
    skip = (page - 1) * per_page
    items = await db.leave_requests.find(q).sort("created_at", -1).skip(skip).limit(per_page).to_list(per_page)
    return [serialize(d) for d in items], {
        "total": total, "page": page, "per_page": per_page,
        "total_pages": max(1, (total + per_page - 1) // per_page),
    }


async def get_leave_request(leave_id: str) -> Optional[dict]:
    db = get_db()
    doc = await db.leave_requests.find_one({"id": leave_id, "deleted_at": None})
    return serialize(doc) if doc else None


async def update_leave_request(leave_id: str, payload: dict, *, user_id: str) -> Optional[dict]:
    db = get_db()
    doc = await db.leave_requests.find_one({"id": leave_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Leave request")
    await _assert_can_manage_leave(user_id, doc)
    if doc.get("status") not in ("draft",):
        raise ValidationError("Hanya leave request berstatus draft yang bisa diedit")
    # L-17: days_count & outlet_id ditentukan server (tanggal & data karyawan), bukan dari klien
    allowed = ["leave_type", "start_date", "end_date", "notes", "attachment_url"]
    upd = {k: v for k, v in payload.items() if k in allowed}
    if "leave_type" in upd and upd["leave_type"] not in [lt["code"] for lt in LEAVE_TYPES]:
        raise ValidationError(f"Jenis cuti tidak valid: {upd['leave_type']}", field="leave_type")
    if {"start_date", "end_date", "leave_type"} & set(upd):
        start = upd.get("start_date") or doc.get("start_date")
        end = upd.get("end_date") or doc.get("end_date") or start
        upd["end_date"] = end
        upd["days_count"] = compute_days(start, end)
        await _assert_within_quota(db, employee_id=doc["employee_id"], leave_type=upd.get("leave_type") or doc.get("leave_type"),
                                   start_date=start, days_count=upd["days_count"], exclude_id=leave_id)
    upd["updated_at"] = _now()
    # P1-7: edit hanya selama masih draft (edit ∥ ajukan tidak mengubah cuti yang sudah diajukan)
    res = await db.leave_requests.update_one({"id": leave_id, "deleted_at": None, "status": "draft"}, {"$set": upd})
    if not res.matched_count:
        from core.exceptions import ConflictError
        raise ConflictError("Cuti sudah diajukan/berubah — muat ulang halaman")
    return await get_leave_request(leave_id)


async def delete_leave_request(leave_id: str, *, user_id: str) -> bool:
    db = get_db()
    doc = await db.leave_requests.find_one({"id": leave_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Leave request")
    await _assert_can_manage_leave(user_id, doc)
    if doc.get("status") not in ("draft", "rejected"):
        raise ValidationError("Hanya leave request draft/rejected yang bisa dihapus")
    res = await db.leave_requests.update_one(
        {"id": leave_id, "deleted_at": None, "status": {"$in": ["draft", "rejected"]}},
        {"$set": {"deleted_at": _now(), "updated_at": _now()}}
    )
    if not res.modified_count:
        from core.exceptions import ConflictError
        raise ConflictError("Cuti sudah berubah (diajukan/dihapus pengguna lain) — muat ulang halaman")
    return True


async def submit_leave_request(leave_id: str, *, user_id: str) -> dict:
    db = get_db()
    doc = await db.leave_requests.find_one({"id": leave_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Leave request")
    await _assert_can_manage_leave(user_id, doc)
    if doc.get("status") != "draft":
        raise ValidationError(moved_on("Cuti ini", doc.get("status"), "tidak bisa diajukan lagi"))
    now = _now()
    # P1-7 (audit data 2026-12-12, L-27): ajukan ganda → satu yang menang (notifikasi penyetuju sekali)
    await claim_transition("leave_requests", leave_id, "draft", "submitted",
                           set_fields={"submitted_at": now, "updated_at": now, "approval_chain": []})
    entity = serialize(await db.leave_requests.find_one({"id": leave_id}))
    # Notify approvers
    try:
        user = serialize(await db.users.find_one({"id": user_id})) or {}
        await approval_service.notify_pending_approvers("leave_request", entity, triggered_by=user)
    except Exception:
        pass
    return entity


async def cancel_leave_request(leave_id: str, *, user_id: str) -> dict:
    db = get_db()
    doc = await db.leave_requests.find_one({"id": leave_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Leave request")
    await _assert_can_manage_leave(user_id, doc)
    if doc.get("status") in ("approved",):
        raise ValidationError("Leave request yang sudah disetujui tidak dapat dibatalkan")
    if doc.get("status") == "cancelled":
        return serialize(doc)
    # P1-7 (G1): batal ∥ setujui → satu menang; cuti yang baru disetujui tidak ikut "dibatalkan" (dulu tanpa syarat)
    await claim_transition("leave_requests", leave_id, doc.get("status"), "cancelled", set_fields={"updated_at": _now()},
                           message="Status cuti sudah berubah (diproses penyetuju) — muat ulang halaman")
    return serialize(await db.leave_requests.find_one({"id": leave_id}))


async def get_leave_summary(employee_id: str) -> dict:
    """Get leave usage summary for an employee for the current year (employees.id atau users.id — L-17)."""
    db = get_db()
    year = str(now_local().year)  # L-37: tahun berjalan WIB, bukan UTC
    pipeline = [
        {"$match": {
            "employee_id": {"$in": await employee_refs(employee_id)},
            "status": "approved",
            "deleted_at": None,
            "start_date": prefix_match(year),
        }},
        {"$group": {
            "_id": "$leave_type",
            "total_days": {"$sum": "$days_count"},
            "count": {"$sum": 1},
        }},
    ]
    rows = await db.leave_requests.aggregate(pipeline).to_list(20)
    result = {r["_id"]: {"total_days": r["total_days"], "count": r["count"]} for r in rows}
    summary = {}
    for lt_code, quota in LEAVE_QUOTAS.items():
        used = result.get(lt_code, {}).get("total_days", 0)
        summary[lt_code] = {"quota": quota, "used": used, "remaining": max(0, quota - used)}
    return summary
