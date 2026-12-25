"""/api/master — master data CRUD per entity.
Generic pattern but each has its own validation.

P3 / G8 + G9: router memegang konfigurasi & aturan tanpa DB (peta entitas, daftar putih `_FIELDS` + aturan gema S-21,
izin baca/tulis, penyamaran, pembersihan payload) dan URUTAN validasi; langkah yang menyentuh DB ada di
`services/master_service.py`. Body = `models.master_in.MasterRecordIn` (dict terbatas — alasan di modul model).
"""
import re
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.audit import log as audit_log
from core.db import serialize
from core.exceptions import ForbiddenError, ConflictError, NotFoundError, ok_envelope, ValidationError
from core.security import (current_user, enforce_outlet_scope, ensure_doc_scope, load_scoped, require_any_perm,
                           scoped_query)
from models.master_in import MasterRecordIn
from services._inventory.units import clean_conversion_units
from services._journal._common import check_payment_method_master
from services._hr_payroll import own_pay
from services import hr_service, master_refs, master_service, petty_cash_rules, user_admin_service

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
_SORT_FIELDS = {**_NAME_FIELDS, "chart_of_accounts": "code"}    # daftar akun selalu urut kode, di semua pemilih akun


# CTL-09: sensitive masters need explicit read permission; employee pay/ID fields are masked otherwise
_READ_PERMS: dict[str, tuple] = {
    "bank-accounts": ("admin.master_data.manage", "finance.bank_reconciliation", "finance.payment.create",
                      "finance.payment.approve", "finance.ap.read", "finance.advance.disburse"),
    "number-series": ("admin.master_data.manage",),
}
# Data vendor terbuka untuk pemilih vendor di semua modul; rekening & NPWP hanya untuk yang membeli atau membayar
_VENDOR_BANK = ("bank_account", "bank_account_no", "bank_account_name", "npwp")
_VENDOR_BANK_READERS = ("admin.master_data.manage", "admin.master_data.write", "procurement.vendor.read", "finance.ap.read",
                        "finance.payment.create", "finance.payment.approve")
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
    if entity == "vendors":
        doc["bank_account_no"] = master_refs.vendor_bank_no(doc)      # M-389: rekening hasil impor lama ikut tampil
        if not _can(user, _VENDOR_BANK_READERS):
            doc = {k: v for k, v in doc.items() if k not in _VENDOR_BANK}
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


async def _coa_has_postings(coa_id: str) -> bool:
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


async def _with_account(entity: str, docs: list[dict], user: dict) -> list[dict]:
    """M-339: akun login tiap karyawan (None = belum tertaut) untuk pembaca data karyawan."""
    if entity != "employees" or not docs or not _can(user, ("admin.master_data.manage", "hr.write", "hr.employee.read")):
        return docs
    accounts = await hr_service.account_summary_map([d["id"] for d in docs])
    for d in docs:
        d["account_summary"] = accounts.get(d["id"])
    return docs


# CTL-10 (toko karyawan wajib ada) & L-46 / A3-11 (email unik ternormalisasi, satu akun ↔ satu karyawan): DB → service
_check_employee_outlet = master_service.check_employee_outlet
_check_employee_identity = master_service.check_employee_identity


# S-21 / R6-03 (E-47): daftar putih field per koleksi — dulu body PATCH/POST di-`$set` utuh (mass assignment: field
# persetujuan/sistem apa pun bisa ditulis). Field di luar daftar ditolak 400, KECUALI nilainya sama dengan dokumen
# tersimpan (form master mengirim ulang seluruh dokumen; gema field lama diabaikan, tidak ditulis). Field sistem
# (id, jejak audit) selalu dibuang. Menambah field master baru → tambahkan di sini.
_SYSTEM_FIELDS = frozenset({"_id", "id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at",
                            "salary_summary", "account_summary"})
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


def _check_item_flags(patch: dict, before: Optional[dict] = None) -> None:
    """ADR-0013 / L-48: flag pelacakan batch/kedaluwarsa harus boolean (teks "false" dulu terbaca benar).
    M-162: konversi satuan yang berubah dirapikan & diperiksa."""
    units = patch.get("conversion_units")
    if "conversion_units" in patch and units != (before or {}).get("conversion_units"):
        patch["conversion_units"] = clean_conversion_units(units, {**(before or {}), **patch}.get("unit_default"))
    for k in ("track_batch", "track_expiry"):
        if k in patch and not isinstance(patch[k], bool):
            raise ValidationError(f"{k} harus true/false", field=k)


# S-21 / R6-03: rujukan akun GL master harus akun COA yang ada & aktif (rekening kas/bank → akun aset); hanya nilai yang
# BERUBAH yang dicek — `master_service.check_gl_refs`.
_GL_REF_FIELDS = master_service.GL_REF_FIELDS


async def _check_gl_refs(cfg: dict, patch: dict, before: Optional[dict] = None) -> None:
    await master_service.check_gl_refs(cfg["col"], patch, before)


async def _guard_item_change(item_id: str, before: dict, patch: dict) -> None:
    """L-34 / A2-15: satuan dasar item yang sudah bermutasi tidak boleh diganti — qty tersimpan dalam satuan dasar
    (L-16), mengganti `unit_default` membuat saldo lama terbaca dalam satuan lain."""
    _check_item_flags(patch, before)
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


async def _access_review(entity: str, doc: dict, user: dict) -> Optional[dict]:
    """`meta.access_review` untuk toko baru/diaktifkan lagi: siapa yang perlu diberi akses (lihat fungsi servisnya)."""
    review = await user_admin_service.outlet_access_review(doc["id"], actor=user) if entity == "outlets" else None
    return {"access_review": review} if review else None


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
    sort_field = _SORT_FIELDS.get(cfg["col"], "name")
    items, total = await master_service.list_records(cfg["col"], query, sort_field=sort_field, skip=skip,
                                                     limit=per_page)
    docs = await _with_account(entity, await _with_salary(entity, [_mask(entity, d, user) for d in items], user), user)
    return ok_envelope(docs, {"page": page, "per_page": per_page, "total": total})


@router.get("/{entity}/{id_}")
async def get_entity(entity: str, id_: str,
                     user: dict = Depends(current_user)):
    """Master data detail — readable by any authenticated user."""
    cfg = _get_entity(entity)
    _guard_read(entity, user)
    d = await master_service.get_record(cfg["col"], id_)
    if not d:
        raise NotFoundError(entity)
    if entity in _OUTLET_SCOPED:
        ensure_doc_scope(user, d, label=entity)  # P1-16: di luar lingkup toko = 404
    docs = await _with_salary(entity, [_mask(entity, serialize(d), user)], user)
    return ok_envelope((await _with_account(entity, docs, user))[0])


@router.post("/{entity}")
async def create_entity(entity: str, payload: MasterRecordIn,
                         user: dict = Depends(_WRITE_DEP)):
    _guard_write(entity, user)
    cfg = _get_entity(entity)
    payload = MasterRecordIn.coerce(payload)
    if entity == "employees":
        _clean_employee_payload(payload)
        await _check_employee_outlet(payload.get("outlet_id"), required=True)
        enforce_outlet_scope(user, payload.get("outlet_id"))  # P1-16: HR berlingkup toko hanya untuk tokonya
        master_service.check_employee_formats(payload)
        await _check_employee_identity(payload)
        payload.setdefault("status", "active")
    if entity == "outlets":
        master_service.check_outlet_brand(payload)   # M-387
    payload = _whitelisted(cfg, payload)
    if entity == "employees":
        await own_pay.guard_employee(None, payload, user)
    if cfg["col"] == "payment_methods":   # L-41: tipe dari kamus; voucher/other wajib akun GL (bukan Kas diam-diam)
        payload["type"] = await check_payment_method_master(payload)
    if cfg["col"] == "items":
        _check_item_flags(payload)
    await master_refs.check_master_refs(cfg["col"], payload)  # P2-3: rujukan ada & aktif; klasifikasi COA wajib
    await _check_gl_refs(cfg, payload)
    if cfg["uniq"]:
        code = payload.get(cfg["uniq"])
        if not code:
            raise ValidationError(f"Field '{cfg['uniq']}' wajib diisi", field=cfg["uniq"])
        await master_service.ensure_code_unique(cfg["col"], cfg["uniq"], code)
    doc = await master_service.insert_record(cfg["col"], payload, user_id=user["id"], uniq=cfg["uniq"])
    await audit_log(user_id=user["id"], entity_type=cfg["col"], entity_id=doc["id"],
                    action="create", after=serialize(doc))
    return ok_envelope(serialize(doc), await _access_review(entity, doc, user))


@router.patch("/{entity}/{id_}")
async def update_entity(entity: str, id_: str, payload: MasterRecordIn,
                         user: dict = Depends(_WRITE_DEP)):
    _guard_write(entity, user)
    cfg = _get_entity(entity)
    payload = MasterRecordIn.coerce(payload)
    before = await master_service.get_record(cfg["col"], id_)
    if not before:
        raise NotFoundError(entity)
    if entity in _OUTLET_SCOPED:
        ensure_doc_scope(user, before, label=entity)  # P1-16: karyawan toko lain = 404
    reason = None
    if entity == "outlets":
        master_service.check_outlet_brand(payload, before)   # M-387
    if entity == "employees":
        reason = await master_refs.guard_employee_exit(before, payload,   # M-341: kasbon belum lunas
                                                       confirmed=payload.pop("confirm_open_advance", False) is True)
        _clean_employee_payload(payload)
        if "outlet_id" in payload:
            await _check_employee_outlet(payload.get("outlet_id"), required=True)
            enforce_outlet_scope(user, payload.get("outlet_id"))
        master_service.check_employee_formats(payload, before)
        await _check_employee_identity(payload, exclude_id=id_)   # L-46: email ternormalisasi & tautan unik
    if cfg["col"] == "chart_of_accounts":
        reason = await master_refs.guard_account_off(before, payload, confirmed=payload.pop("confirm_in_use", False) is True)
    patch = _whitelisted(cfg, payload, before)  # S-21: id/jejak audit/field tak dikenal tidak pernah di-$set
    if entity == "employees":
        await own_pay.guard_employee(before, patch, user)
    await _check_gl_refs(cfg, patch, before)
    if cfg["col"] == "items":
        await _guard_item_change(id_, before, patch)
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
        # money-ok: penghitung nomor seri dokumen, bukan nominal
        if float(before.get("current_value") or 0) > 0:
            for k in ("code", "format", "prefix", "reset", "padding"):
                if k in patch and patch[k] != before.get(k):
                    raise ValidationError(f"'{k}' number series yang sudah dipakai tidak boleh diubah")
    if cfg["uniq"] and cfg["uniq"] in patch:
        new_code = patch[cfg["uniq"]]
        if new_code != before.get(cfg["uniq"]):
            await master_service.ensure_code_unique(cfg["col"], cfg["uniq"], new_code, exclude_id=id_)
    after = await master_service.update_record(cfg["col"], id_, patch, user_id=user["id"])
    if cfg["col"] == "items" and any(after.get(k) and not before.get(k) for k in ("track_batch", "track_expiry")):
        from services._inventory.batches import sync_item
        await sync_item(id_)  # ADR-0013: stok yang sudah ada → batch tanpa nomor (Σ batch = stok buku)
    await audit_log(user_id=user["id"], entity_type=cfg["col"], entity_id=id_,
                    action="update", before=serialize(before), after=serialize(after), reason=reason)
    if reason and cfg["col"] == "chart_of_accounts":
        await petty_cash_rules.tell_finance(after, user=user)
    opened = before.get("active") is False and after.get("active") is not False   # toko dibuka lagi
    return ok_envelope(serialize(after), await _access_review(entity, after, user) if opened else None)


@router.delete("/{entity}/{id_}")
async def delete_entity(entity: str, id_: str,
                          user: dict = Depends(_WRITE_DEP)):
    _guard_write(entity, user)
    cfg = _get_entity(entity)
    if entity == "number-series":
        raise ForbiddenError("Number series tidak boleh dihapus")
    if entity in _OUTLET_SCOPED:  # P1-16: karyawan toko lain = 404
        emp = await load_scoped(cfg["col"], id_, user, label=entity, projection={"_id": 0, "id": 1, "outlet_id": 1, "user_id": 1})
        await own_pay.assert_not_own(emp, user, "Ini data karyawan Anda sendiri, jadi harus dihapus orang lain.")
    if cfg["col"] == "chart_of_accounts" and await _coa_has_postings(id_):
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
    if not await master_service.soft_delete_record(cfg["col"], id_):
        raise NotFoundError(entity)
    await audit_log(user_id=user["id"], entity_type=cfg["col"], entity_id=id_, action="delete")
    return ok_envelope({"message": "Deleted"})


# Note: `/coa` alias endpoint was removed 2026-07-18 because it was shadowed by
# the parameterized `/{entity}` route above (FastAPI matches literal `/coa` to
# the parametric route with entity="coa"). The `_ENTITIES["coa"]` mapping still
# provides backward compatibility — GET /api/master/coa continues to work.
