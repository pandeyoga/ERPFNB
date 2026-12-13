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
