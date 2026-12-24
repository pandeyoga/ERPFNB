"""Global search across master entities.

S-20 / P1-11 (audit data 2026-12-12): hasil pencarian global (terbuka untuk semua pengguna login) dulu mengembalikan
dokumen UTUH — termasuk `password_hash` pengguna dan NIK/NPWP/rekening karyawan & vendor. Sekarang hanya field tampilan
(proyeksi daftar-putih per jenis); hasil "Users" hanya untuk pemegang `admin.user.read`, email disamarkan bagi yang
tidak berhak membaca PII (`core.pii`).
"""
import re

from core.db import get_db, serialize

# Field tampilan per jenis hasil (yang dipakai GlobalSearch.jsx + id untuk navigasi)
_FIELDS: dict[str, tuple[str, ...]] = {
    "items": ("id", "code", "name", "sku", "unit_default", "category_id"),
    "vendors": ("id", "code", "name"),
    "employees": ("id", "code", "full_name", "position", "outlet_id", "status"),
    "outlets": ("id", "code", "name", "brand_id"),
    "brands": ("id", "code", "name"),
    "chart_of_accounts": ("id", "code", "name", "type"),
    "users": ("id", "full_name", "email", "status"),
}


# KU-BH-1: jenis hasil yang butuh izin baca (awalan kode izin) — dulu staf dapur menemukan vendor & akun buku besar
_READERS: dict[str, tuple[str, ...]] = {
    "vendors": ("admin.master_data", "procurement.vendor", "procurement.po", "finance."),
    "chart_of_accounts": ("admin.master_data", "finance."),
    "users": ("admin.user.read",),
}


async def global_search(query: str, *, limit_per_type: int = 5, user: dict | None = None) -> dict:
    """Search items, vendors, employees, brands, outlets, COA, doc_no in transactional."""
    if not query or len(query) < 2:
        return {"items": [], "vendors": [], "employees": [], "outlets": [],
                "brands": [], "coa": [], "users": []}
    from core.pii import can_read_pii, mask_fields
    db = get_db()
    rx = {"$regex": re.escape(query), "$options": "i"}
    perms = set((user or {}).get("permissions") or [])
    is_super = "*" in perms

    async def search(col: str, name_field: str = "name", extra_fields: list[str] = None,
                     outlet_scoped: bool = False) -> list[dict]:
        need = _READERS.get(col)
        if need and user is not None and not is_super and not any(p.startswith(need) for p in perms):
            return []
        extra_fields = extra_fields or []
        or_clauses = [{name_field: rx}, {"code": rx}]
        for f in extra_fields:
            or_clauses.append({f: rx})
        proj = {"_id": 0, **{f: 1 for f in _FIELDS[col]}}
        q: dict = {"deleted_at": None, "$or": or_clauses}
        if outlet_scoped and user is not None:
            from core.security import scoped_query
            q = scoped_query(user, q)  # P1-16: karyawan toko lain tidak muncul bagi akun berlingkup toko
        cursor = db[col].find(q, proj).limit(limit_per_type)
        return [serialize(d) async for d in cursor]

    users = await search("users", name_field="full_name", extra_fields=["email"])
    if user is not None and not can_read_pii(user):
        users = [mask_fields(u, ("email",)) for u in users]
    return {
        "items": await search("items", extra_fields=["sku"]),
        "vendors": await search("vendors"),
        "employees": await search("employees", name_field="full_name", outlet_scoped=True),
        "outlets": await search("outlets"),
        "brands": await search("brands"),
        "coa": await search("chart_of_accounts"),
        "users": users,
    }
