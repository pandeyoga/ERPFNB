"""/api/master — master data CRUD per entity.
Generic pattern but each has its own validation.
"""
import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pymongo.errors import DuplicateKeyError

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.exceptions import ForbiddenError, ConflictError, NotFoundError, ok_envelope, ValidationError
from core.security import (current_user, enforce_outlet_scope, ensure_doc_scope, load_scoped, require_any_perm,
                           scoped_query)
from services._journal._common import check_payment_method_master
from services import master_refs

router = APIRouter(prefix="/api/master", tags=["master"])

# Map URL slug → Mongo collection + uniq field for code
_ENTITIES: dict[str, dict] = {
    "groups":           {"col": "groups",            "uniq": None},
    "brands":           {"col": "brands",            "uniq": "code"},
    "outlets":          {"col": "outlets",           "uniq": "code"},
    "items":            {"col": "items",             "uniq": "code"},
    "categories":       {"col": "categories",        "uniq": "code"},
    "vendors":          {"col": "vendors",           "uniq": "code"},
    "employees":        {"col": "employees",         "uniq": "code"},
    "chart-of-accounts": {"col": "chart_of_accounts", "uniq": "code"},
    "coa":              {"col": "chart_of_accounts", "uniq": "code"},  # Alias
    "tax-codes":        {"col": "tax_codes",         "uniq": "code"},
    "payment-methods":  {"col": "payment_methods",   "uniq": "code"},
    "bank-accounts":    {"col": "bank_accounts",     "uniq": "code"},
    "number-series":    {"col": "number_series",     "uniq": "code"},
    "regions":          {"col": "regions",           "uniq": "code"},  # wilayah harga (Sourcing); outlets.region_id
}

_NAME_FIELDS: dict[str, str] = {
    "employees": "full_name",
}


# CTL-09: sensitive masters need explicit read permission; employee pay/ID fields are masked otherwise
_READ_PERMS: dict[str, tuple] = {
    "bank-accounts": ("admin.master_data.manage", "finance.bank_reconciliation", "finance.payment.create",
                      "finance.payment.approve", "finance.ap.read"),
    "number-series": ("admin.master_data.manage",),
}
_EMP_SENSITIVE = ("basic_salary", "salary", "bank_account", "bank_account_no", "bank_name", "npwp", "nik",
                  "allowances", "bpjs_number")


def _can(user: dict, perms: tuple) -> bool:
    up = set(user.get("permissions") or [])
    return "*" in up or any(p in up for p in perms)


def _guard_read(entity: str, user: dict) -> None:
    need = _READ_PERMS.get(entity)
    if need and not _can(user, need):
        raise ForbiddenError(f"Tidak punya akses baca {entity}", code="INSUFFICIENT_PERMISSION")


def _mask(entity: str, doc: dict, user: dict) -> dict:
    if entity == "employees" and not _can(user, ("admin.master_data.manage", "hr.employee.read", "hr.payroll.read")):
        for k in _EMP_SENSITIVE:
            doc.pop(k, None)
        # P1-11 / KP-05: daftar karyawan terbuka untuk semua pengguna login → kontak/identitas disamarkan
        from core.pii import for_user
        doc = for_user(doc, user)
    return doc


# Karyawan dikelola di modul SDM (audit 30 Nov F2): HR (hr.write) boleh menulis entitas employees saja.
_WRITE_DEP = require_any_perm("admin.master_data.manage", "hr.write", "finance.coa.manage")


def _guard_write(entity: str, user: dict) -> None:
    """Admin data master boleh semua; HR (`hr.write`) hanya karyawan; Finance (`finance.coa.manage`) hanya COA."""
    if entity == "employees" and _can(user, ("hr.write",)):
        return
    if entity in ("chart-of-accounts", "coa") and _can(user, ("finance.coa.manage",)):
        return
    if not _can(user, ("admin.master_data.manage",)):
        raise ForbiddenError(f"Tidak punya akses ubah {entity}", code="INSUFFICIENT_PERMISSION")


async def _coa_has_postings(db, coa_id: str) -> bool:
    from services._finance.journals import account_has_postings  # P2-3: dibaca lewat modul pemilik jurnal
    return await account_has_postings(coa_id)


_SALARY_READERS = ("admin.master_data.manage", "hr.employee.read", "hr.payroll.read", "hr.advance.approve")
_EMP_STATUSES = ("active", "leave", "terminated")


def _clean_employee_payload(payload: dict) -> None:
    """CTL-10: pay lives only in Salary Master; employee form shows it read-only."""
    from services._hr_payroll.salary_master import LEGACY_EMPLOYEE_SALARY_FIELDS
    payload.pop("salary_summary", None)
    sent = [f for f in LEGACY_EMPLOYEE_SALARY_FIELDS if payload.get(f) not in (None, "", 0)]
    if sent:
        raise ValidationError("Gaji dikelola di Salary Master (HR → Payroll → Salary Master), bukan di data karyawan",
                              field=sent[0])
    for f in LEGACY_EMPLOYEE_SALARY_FIELDS:
        payload.pop(f, None)
    if "status" in payload and payload["status"] not in _EMP_STATUSES:
        raise ValidationError(f"Status karyawan tidak valid (pilih: {', '.join(_EMP_STATUSES)})", field="status")


async def _with_salary(entity: str, docs: list[dict], user: dict) -> list[dict]:
    if entity != "employees" or not docs or not _can(user, _SALARY_READERS):
        return docs
    from services._hr_payroll.salary_master import salary_summary_map
    summaries = await salary_summary_map([d["id"] for d in docs])
    for d in docs:
        d["salary_summary"] = summaries.get(d["id"])
    return docs


async def _check_employee_outlet(db, outlet_id, *, required: bool) -> None:
    """CTL-10: employees must belong to an existing outlet (per-outlet payroll & SC allocation)."""
    if not outlet_id:
        if required:
            raise ValidationError("Outlet wajib diisi untuk karyawan", field="outlet_id")
        return
    if not await db.outlets.find_one({"id": outlet_id, "deleted_at": None}, {"_id": 1}):
        raise ValidationError("Outlet tidak ditemukan", field="outlet_id")


async def _check_employee_identity(db, payload: dict, *, exclude_id: str | None = None) -> None:
    """L-46 / A3-11 (E-52): satu akun ↔ satu karyawan. Email dinormalkan (huruf kecil, tanpa spasi) & unik;
    `user_id` harus akun yang ada dan belum tertaut ke karyawan lain (dulu tautan ganda → slip/kasbon tampil ke orang lain)."""
    import re as _re
    others = {"deleted_at": None, **({"id": {"$ne": exclude_id}} if exclude_id else {})}
    if "email" in payload:
        email = (payload.get("email") or "").strip().lower() or None
        payload["email"] = email
        if email and await db.employees.find_one(
                {**others, "email": {"$regex": f"^{_re.escape(email)}$", "$options": "i"}}, {"_id": 1}):
            raise ConflictError(f"Email '{email}' sudah dipakai karyawan lain", field="email")
    if "user_id" in payload:
        uid = payload.get("user_id") or None
        payload["user_id"] = uid
        if uid is not None:
            if not isinstance(uid, str) or not await db.users.find_one({"id": uid, "deleted_at": None}, {"_id": 1}):
                raise ValidationError("Akun pengguna untuk karyawan tidak ditemukan", field="user_id")
            if await db.employees.find_one({**others, "user_id": uid}, {"_id": 1}):
                raise ConflictError("Akun ini sudah tertaut ke karyawan lain", field="user_id")


# S-21 / R6-03 (E-47): daftar putih field per koleksi — dulu body PATCH/POST di-`$set` utuh (mass assignment: field
# persetujuan/sistem apa pun bisa ditulis). Field di luar daftar ditolak 400, KECUALI nilainya sama dengan dokumen
# tersimpan (form master mengirim ulang seluruh dokumen; gema field lama diabaikan, tidak ditulis). Field sistem
# (id, jejak audit) selalu dibuang. Menambah field master baru → tambahkan di sini.
_SYSTEM_FIELDS = frozenset({"_id", "id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at",
                            "salary_summary"})
_COMMON = ("code", "name", "active", "notes", "description")
_FIELDS: dict[str, frozenset] = {k: frozenset(_COMMON + v) for k, v in {
    "groups": ("legal_name", "npwp", "address", "fiscal_year_start", "currency_default", "logo_url", "settings",
               "phone", "email"),
    "brands": ("group_id", "logo_url", "color", "name_local"),
    "outlets": ("brand_id", "group_id", "region_id", "address", "phone", "email", "manager_user_id", "open_time",
                "close_time", "sales_schema_id", "petty_cash_policy_id", "service_policy_id", "incentive_policy_id",
                "city", "province", "latitude", "longitude", "npwp", "timezone", "type"),
    "items": ("sku", "name_local", "category_id", "unit_default", "conversion_units", "is_direct_purchase",
              "contra_account_id", "image_url", "par_level", "par_levels", "barcode", "brand_ids", "item_type",
              "type", "tags", "storage", "shelf_life_days", "min_order_qty", "default_vendor_id",
              "track_batch", "track_expiry"),
    "categories": ("type", "parent_id", "gl_account_id"),
    "vendors": ("npwp", "address", "contact_name", "phone", "email", "bank_account", "bank_name", "bank_account_no",
                "bank_account_name", "default_payment_terms_days", "default_payment_method", "pkp", "is_pkp",
                "region_id", "category_ids", "city", "tax_code_id", "withholding_tax_code"),
    "employees": ("full_name", "position", "department", "outlet_id", "brand_id", "status", "join_date",
                  "end_date", "termination_date", "bank_account", "bank_name", "bank_account_no", "bank_account_name",
                  "npwp", "nik", "ptkp_status", "bpjs_enrolled", "bpjs_number", "user_id", "phone", "email",
                  "address", "gender", "birth_date", "job_title", "level", "employment_type", "allowances"),
    "chart_of_accounts": ("name_id", "type", "parent_id", "level", "normal_balance", "is_postable", "tax_code_id",
                          "category"),
    "tax_codes": ("rate", "gl_account_payable_id", "gl_account_receivable_id", "type"),
    "payment_methods": ("type", "bank_account_id", "gl_account_id"),
    "bank_accounts": ("bank", "account_number", "account_name", "currency", "gl_account_id", "outlet_id", "branch"),
    "number_series": ("prefix", "padding", "reset", "current_value", "format"),
    "regions": (),
}.items()}


def _whitelisted(cfg: dict, payload: dict, before: Optional[dict] = None) -> dict:
    """Field yang boleh ditulis untuk koleksi `cfg` (S-21). Gema nilai tersimpan diabaikan; selain itu → 400."""
    allowed = _FIELDS.get(cfg["col"], frozenset(_COMMON))
    out: dict = {}
    bad: list[str] = []
    for k, v in (payload or {}).items():
        if k in _SYSTEM_FIELDS:
            continue
        if k in allowed:
            out[k] = v
        elif before is not None and k in before and before.get(k) == v:
            continue
        else:
            bad.append(k)
    if bad:
        raise ValidationError(f"Field tidak dikenal / tidak boleh diubah lewat data master: {', '.join(sorted(bad))}",
                              field=sorted(bad)[0])
    return out


def _check_item_flags(patch: dict) -> None:
    """ADR-0013 / L-48: flag pelacakan batch/kedaluwarsa harus boolean (teks "false" dulu terbaca benar)."""
    for k in ("track_batch", "track_expiry"):
        if k in patch and not isinstance(patch[k], bool):
            raise ValidationError(f"{k} harus true/false", field=k)


# S-21 / R6-03: rujukan akun GL di master (kategori, metode bayar, rekening, kode pajak, item) harus akun COA yang ada &
# aktif — dulu id apa pun tersimpan lewat Master Data (rekening kas/bank bisa menunjuk akun beban/pendapatan, melewati
# validasi `cash_bank_service.save_account`). Hanya nilai yang BERUBAH yang dicek (gema form tidak memblokir edit lain).
_GL_REF_FIELDS = ("gl_account_id", "contra_account_id", "gl_account_payable_id", "gl_account_receivable_id")


async def _check_gl_refs(db, cfg: dict, patch: dict, before: Optional[dict] = None) -> None:
    for f in _GL_REF_FIELDS:
        v = patch.get(f)
        if f not in patch or v in (None, "") or (before is not None and before.get(f) == v):
            continue
        coa = await db.chart_of_accounts.find_one({"id": v, "deleted_at": None}, {"_id": 0, "type": 1, "active": 1}) \
            if isinstance(v, str) else None
        if not coa or coa.get("active") is False:
            raise ValidationError("Akun GL tidak ditemukan atau nonaktif", field=f)
        if cfg["col"] == "bank_accounts" and f == "gl_account_id" and coa.get("type") not in (None, "asset"):
            raise ValidationError(f"Akun GL rekening harus akun aset (kas/bank), bukan {coa.get('type')}", field=f)


async def _guard_item_change(db, item_id: str, before: dict, patch: dict) -> None:
    """L-34 / A2-15: satuan dasar item yang sudah bermutasi tidak boleh diganti — qty tersimpan dalam satuan dasar
    (L-16), mengganti `unit_default` membuat saldo lama terbaca dalam satuan lain."""
    _check_item_flags(patch)
    from services._inventory.units import same_unit
    from services._inventory.valuation import has_stock_activity
    new = patch.get("unit_default")
    if "unit_default" in patch and not same_unit(new, before.get("unit_default")) and await has_stock_activity(item_id):
        raise ValidationError(
            f"Item sudah punya mutasi stok dalam satuan '{before.get('unit_default')}' — satuan dasar tidak bisa diganti. "
            "Tambahkan konversi satuan (conversion_units) atau buat item baru.", field="unit_default")


# P1-16 / S-09: master per toko (karyawan: identitas & gaji) dibaca sesuai lingkup toko pengguna. Master referensi
# (vendor, item, COA, toko, …) tetap terbuka untuk semua pengguna login.
_OUTLET_SCOPED = frozenset({"employees"})


def _get_entity(slug: str) -> dict:
    cfg = _ENTITIES.get(slug)
    if not cfg:
        raise NotFoundError(f"Entity '{slug}' not supported")
    return cfg


@router.get("/{entity}")
async def list_entity(
    entity: str,
    q: Optional[str] = None,
    active: Optional[bool] = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=500),
    user: dict = Depends(current_user),
):
    """Master data list — readable by any authenticated user.
    Outlet managers etc. need to see vendors, items, GL accounts, etc."""
    cfg = _get_entity(entity)
    _guard_read(entity, user)
    db = get_db()
    query: dict = {"deleted_at": None}
    if active is not None:
        query["active"] = active
    if q:
        rx = {"$regex": re.escape(q), "$options": "i"}  # SEC-15
        name_field = _NAME_FIELDS.get(cfg["col"], "name")
        or_clauses = [{name_field: rx}]
        if cfg["uniq"]:
            or_clauses.append({cfg["uniq"]: rx})
        query["$or"] = or_clauses
    if entity in _OUTLET_SCOPED:
        query = scoped_query(user, query)  # P1-16 / S-09: karyawan toko lain tidak terlihat oleh akun berlingkup toko
    skip = (page - 1) * per_page
    sort_field = _NAME_FIELDS.get(cfg["col"], "name")
    cursor = db[cfg["col"]].find(query).sort(sort_field, 1).skip(skip).limit(per_page)
    items = await cursor.to_list(per_page)
    total = await db[cfg["col"]].count_documents(query)
    docs = await _with_salary(entity, [_mask(entity, serialize(d), user) for d in items], user)
    return ok_envelope(docs, {"page": page, "per_page": per_page, "total": total})


@router.get("/{entity}/{id_}")
async def get_entity(entity: str, id_: str,
                     user: dict = Depends(current_user)):
    """Master data detail — readable by any authenticated user."""
    cfg = _get_entity(entity)
    _guard_read(entity, user)
    db = get_db()
    d = await db[cfg["col"]].find_one({"id": id_, "deleted_at": None})
    if not d:
        raise NotFoundError(entity)
    if entity in _OUTLET_SCOPED:
        ensure_doc_scope(user, d, label=entity)  # P1-16: di luar lingkup toko = 404
    return ok_envelope((await _with_salary(entity, [_mask(entity, serialize(d), user)], user))[0])


@router.post("/{entity}")
async def create_entity(entity: str, payload: dict,
                         user: dict = Depends(_WRITE_DEP)):
    _guard_write(entity, user)
    cfg = _get_entity(entity)
    db = get_db()
    if entity == "employees":
        _clean_employee_payload(payload)
        await _check_employee_outlet(db, payload.get("outlet_id"), required=True)
        enforce_outlet_scope(user, payload.get("outlet_id"))  # P1-16: HR berlingkup toko hanya untuk tokonya
        await _check_employee_identity(db, payload)
        payload.setdefault("status", "active")
    payload = _whitelisted(cfg, payload)
    if cfg["col"] == "payment_methods":   # L-41: tipe dari kamus; voucher/other wajib akun GL (bukan Kas diam-diam)
        payload["type"] = await check_payment_method_master(payload)
    if cfg["col"] == "items":
        _check_item_flags(payload)
    await master_refs.check_master_refs(cfg["col"], payload)  # P2-3: rujukan ada & aktif; klasifikasi COA wajib
    await _check_gl_refs(db, cfg, payload)
    if cfg["uniq"]:
        code = payload.get(cfg["uniq"])
        if not code:
            raise ValidationError(f"Field '{cfg['uniq']}' wajib diisi", field=cfg["uniq"])
        if await db[cfg["col"]].find_one({cfg["uniq"]: code, "deleted_at": None}):
            raise ConflictError(f"{cfg['uniq']} '{code}' sudah ada", field=cfg["uniq"])
    doc = dict(payload)
    doc["id"] = str(uuid.uuid4())
    doc["created_at"] = datetime.now(timezone.utc).isoformat()
    doc["updated_at"] = datetime.now(timezone.utc).isoformat()
    doc["deleted_at"] = None
    doc["created_by"] = user["id"]
    doc.setdefault("active", True)
    try:
        await db[cfg["col"]].insert_one(doc)
    except DuplicateKeyError as e:
        # Belt-and-suspenders: index might still be non-partial in older deployments
        raise ConflictError(
            f"Duplicate key on {cfg['col']}: {e.details.get('keyValue', {})}",
            field=cfg["uniq"],
        )
    await audit_log(user_id=user["id"], entity_type=cfg["col"], entity_id=doc["id"],
                    action="create", after=serialize(doc))
    return ok_envelope(serialize(doc))


@router.patch("/{entity}/{id_}")
async def update_entity(entity: str, id_: str, payload: dict,
                         user: dict = Depends(_WRITE_DEP)):
    _guard_write(entity, user)
    cfg = _get_entity(entity)
    db = get_db()
    before = await db[cfg["col"]].find_one({"id": id_, "deleted_at": None})
    if not before:
        raise NotFoundError(entity)
    if entity in _OUTLET_SCOPED:
        ensure_doc_scope(user, before, label=entity)  # P1-16: karyawan toko lain = 404
    if entity == "employees":
        _clean_employee_payload(payload)
        if "outlet_id" in payload:
            await _check_employee_outlet(db, payload.get("outlet_id"), required=True)
            enforce_outlet_scope(user, payload.get("outlet_id"))
        await _check_employee_identity(db, payload, exclude_id=id_)   # L-46: email ternormalisasi & tautan unik
    patch = _whitelisted(cfg, payload, before)  # S-21: id/jejak audit/field tak dikenal tidak pernah di-$set
    await _check_gl_refs(db, cfg, patch, before)
    if cfg["col"] == "items":
        await _guard_item_change(db, id_, before, patch)
    if cfg["col"] == "payment_methods" and any(k in patch and patch[k] != before.get(k)
                                               for k in ("type", "gl_account_id", "bank_account_id")):
        patch["type"] = await check_payment_method_master({**before, **patch})   # L-41 (form menggemakan semua field)
    # P2-3: rujukan yang diubah & klasifikasi COA (CTL-09: jenis/saldo normal beku setelah berjurnal — di servis)
    await master_refs.check_master_refs(cfg["col"], patch, before)
    # CTL-09: number series counters are system-managed
    if entity == "number-series" and "*" not in (user.get("permissions") or []):
        raise ForbiddenError("Number series hanya bisa diubah SUPER_ADMIN")
    if entity == "number-series":
        # DB-02: the live counter field is `current_value` (others kept for legacy docs)
        for k in ("current_value", "current", "counter", "next", "last_no", "seq"):
            if k in patch and float(patch[k] or 0) < float(before.get(k) or 0):
                raise ValidationError("Counter number series tidak boleh diturunkan (nomor dokumen bentrok)")
        if float(before.get("current_value") or 0) > 0:
            for k in ("code", "format", "prefix", "reset", "padding"):
                if k in patch and patch[k] != before.get(k):
                    raise ValidationError(f"'{k}' number series yang sudah dipakai tidak boleh diubah")
    if cfg["uniq"] and cfg["uniq"] in patch:
        new_code = patch[cfg["uniq"]]
        if new_code != before.get(cfg["uniq"]):
            if await db[cfg["col"]].find_one({cfg["uniq"]: new_code, "deleted_at": None, "id": {"$ne": id_}}):
                raise ConflictError(f"{cfg['uniq']} '{new_code}' sudah ada", field=cfg["uniq"])
    patch["updated_at"] = datetime.now(timezone.utc).isoformat()
    patch["updated_by"] = user["id"]
    after = await db[cfg["col"]].find_one_and_update({"id": id_}, {"$set": patch}, return_document=True)
    if cfg["col"] == "items" and any(after.get(k) and not before.get(k) for k in ("track_batch", "track_expiry")):
        from services._inventory.batches import sync_item
        await sync_item(id_)  # ADR-0013: stok yang sudah ada → batch tanpa nomor (Σ batch = stok buku)
    await audit_log(user_id=user["id"], entity_type=cfg["col"], entity_id=id_,
                    action="update", before=serialize(before), after=serialize(after))
    return ok_envelope(serialize(after))


@router.delete("/{entity}/{id_}")
async def delete_entity(entity: str, id_: str,
                          user: dict = Depends(_WRITE_DEP)):
    _guard_write(entity, user)
    cfg = _get_entity(entity)
    db = get_db()
    if entity == "number-series":
        raise ForbiddenError("Number series tidak boleh dihapus")
    if entity in _OUTLET_SCOPED:  # P1-16: karyawan toko lain = 404
        await load_scoped(cfg["col"], id_, user, label=entity, projection={"_id": 0, "outlet_id": 1})
    if cfg["col"] == "chart_of_accounts" and await _coa_has_postings(db, id_):
        raise ValidationError("COA sudah punya jurnal — nonaktifkan (active=false), jangan dihapus")
    if cfg["col"] == "vendors":  # R2-04: RESTRICT — hutang terbuka / PO aktif tidak boleh kehilangan vendornya
        from services.procurement_service import vendor_open_obligations
        ob = await vendor_open_obligations(id_)
        if ob["open_ap"] or ob["open_po"]:
            raise ConflictError(f"Vendor masih punya {ob['open_ap']} hutang terbuka dan {ob['open_po']} PO aktif — "
                                "lunasi/batalkan dulu atau nonaktifkan (active=false)", code="VENDOR_IN_USE")
    if cfg["col"] == "items":
        # L-34 / A2-15 (R2-04): RESTRICT — item bersaldo/bermutasi tidak boleh dihapus (saldo & nilai jadi yatim)
        from services._inventory.valuation import has_stock_activity
        if await has_stock_activity(id_):
            raise ConflictError("Item sudah punya mutasi stok — nonaktifkan (active=false), jangan dihapus")
    await master_refs.ensure_deletable(cfg["col"], id_)  # P2-3: RESTRICT — master yang masih dirujuk dokumen aktif
    res = await db[cfg["col"]].update_one(
        {"id": id_, "deleted_at": None},
        {"$set": {"deleted_at": datetime.now(timezone.utc).isoformat()}},
    )
    if not res.matched_count:
        raise NotFoundError(entity)
    await audit_log(user_id=user["id"], entity_type=cfg["col"], entity_id=id_, action="delete")
    return ok_envelope({"message": "Deleted"})


# Note: `/coa` alias endpoint was removed 2026-07-18 because it was shadowed by
# the parameterized `/{entity}` route above (FastAPI matches literal `/coa` to
# the parametric route with entity="coa"). The `_ENTITIES["coa"]` mapping still
# provides backward compatibility — GET /api/master/coa continues to work.
