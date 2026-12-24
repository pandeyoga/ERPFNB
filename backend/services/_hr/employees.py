"""HR sub-module: daftar karyawan untuk layar SDM (`GET /api/hr/employees`).

P3 / G8 (audit data 2026-12-12, De3): query dulu ditulis langsung di `routers/hr.py`; dipindah ke sini tanpa mengubah
bentuk respons. Lingkup toko pembaca (A3-13 / S-09) tetap dipasang lewat `and_outlet_scope` (None = tingkat Group).
"""
import re
from typing import Optional

from core.db import get_db
from core.scope import and_outlet_scope


async def list_employees(*, q: Optional[str] = None, status: Optional[str] = None, page: int = 1, per_page: int = 20,
                         outlet_ids: Optional[list[str]] = None) -> tuple[list[dict], dict]:
    """Karyawan aktif (belum dihapus) dalam lingkup toko `outlet_ids`, dicari di nama/email/kode, urut nama."""
    db = get_db()
    query = and_outlet_scope({"deleted_at": None}, outlet_ids)  # A3-13: hanya karyawan toko dalam lingkup
    if status:
        query["status"] = status
    if q:
        rx = {"$regex": re.escape(q), "$options": "i"}
        # L-59 / A3-21: kode karyawan tersimpan di `code`
        query["$or"] = [{"full_name": rx}, {"email": rx}, {"code": rx}]
    skip = (page - 1) * per_page
    employees = await db.employees.find(query).sort("full_name", 1).skip(skip).limit(per_page).to_list(per_page)
    total = await db.employees.count_documents(query)
    for emp in employees:
        emp.pop("_id", None)
    return employees, {"page": page, "per_page": per_page, "total": total}


async def _account_links() -> tuple[list[dict], dict[str, tuple[dict, str]]]:
    """(akun pengguna, {employee_id: (akun, "akun" | "email")}) — aturan tautan sama dengan `self_service.employee_of`:
    tautan resmi `user_id` diutamakan; email hanya bila tepat satu karyawan memakainya dan belum tertaut ke akun lain."""
    db = get_db()
    users = await db.users.find({"deleted_at": None}, {"_id": 0, "id": 1, "email": 1, "full_name": 1, "status": 1,
                                                      "outlet_ids": 1}).sort("full_name", 1).to_list(None)
    emps = await db.employees.find({"deleted_at": None, "$or": [{"user_id": {"$nin": [None, ""]}},
                                                               {"email": {"$nin": [None, ""]}}]},
                                   {"_id": 0, "id": 1, "user_id": 1, "email": 1}).to_list(None)
    by_user: dict[str, list[dict]] = {}
    by_email: dict[str, list[dict]] = {}
    for e in emps:
        if e.get("user_id"):
            by_user.setdefault(e["user_id"], []).append(e)
        if e.get("email"):
            by_email.setdefault(e["email"].strip().lower(), []).append(e)
    links: dict[str, tuple[dict, str]] = {}
    for u in users:
        official = by_user.get(u["id"])
        if official:
            links.update({e["id"]: (u, "akun") for e in official})
            continue
        same = by_email.get((u.get("email") or "").strip().lower(), [])
        if len(same) == 1 and not same[0].get("user_id"):
            links[same[0]["id"]] = (u, "email")
    return users, links


async def account_summary_map(employee_ids: list[str]) -> dict[str, Optional[dict]]:
    """M-339: akun login tiap karyawan untuk Master Data (None = belum tertaut → Pengajuan Saya & slip gaji tertutup)."""
    _users, links = await _account_links()
    return {i: {"user_id": links[i][0]["id"], "email": links[i][0].get("email"), "name": links[i][0].get("full_name"),
                "active": links[i][0].get("status") == "active", "via": links[i][1]} if i in links else None
            for i in employee_ids}


async def list_accounts(*, outlet_ids: Optional[list[str]] = None) -> list[dict]:
    """M-339: akun aktif yang bisa dipilih HR untuk ditautkan, beserta karyawan yang sudah memakainya. HR berlingkup toko
    hanya melihat akun toko yang sama atau akun yang belum diberi toko; karyawan toko lain tidak disebut namanya."""
    users, links = await _account_links()
    owner = {u["id"]: eid for eid, (u, _via) in links.items()}
    emps = {e["id"]: e async for e in get_db().employees.find(
        {"id": {"$in": list(owner.values())}}, {"_id": 0, "id": 1, "code": 1, "full_name": 1, "outlet_id": 1})}
    out = []
    for u in users:
        own = set(u.get("outlet_ids") or [])
        if u.get("status") != "active" or (outlet_ids is not None and own and not own & set(outlet_ids)):
            continue
        e = emps.get(owner.get(u["id"]))
        if e and outlet_ids is not None and e.get("outlet_id") not in outlet_ids:
            e = {"id": None, "code": None, "full_name": "karyawan toko lain"}
        out.append({"id": u["id"], "name": u.get("full_name"), "email": u.get("email"),
                    "employee": {k: e.get(k) for k in ("id", "code", "full_name")} if e else None})
    return out
