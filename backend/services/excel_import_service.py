"""Bulk Excel Import Service

Supports template generation, parsing, validation, and import for master data:
- Items (inventory items)
- Vendors
- Employees
- Chart of Accounts (COA)
- Customers

Features:
- Download Excel template with headers
- Parse uploaded Excel file
- Validate data with detailed error reporting per row
- Upsert (create/update) based on unique key
- Return summary (created/updated/skipped/errors)
"""
import io
import logging
import uuid
from datetime import datetime

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from pymongo.errors import DuplicateKeyError

from core.db import get_db
from core.exceptions import AuroraException, ValidationError
from core.money import HALF_UP, MoneyError, cents_to_float, to_cents
from core.clock import now_iso as _now
from services._hr_payroll import own_pay
from services.master_refs import guard_employee_exit
from services.master_service import EMPLOYEE_FORMATS, check_employee_identity
from utils.mongo_regex import exact_ci

logger = logging.getLogger("aurora.excel_import")
MAX_ROWS = 1000  # Sprint D guardrail


# ============================================================================
# ENTITY CONFIGURATIONS
# ============================================================================

ENTITY_CONFIGS = {
    "items": {
        "collection": "items",
        "label": "Inventory Items",
        "unique_key": "code",  # upsert based on code
        "template_columns": [
            ("code", "Item Code*", "SKU001"),
            ("name", "Item Name*", "Minyak Goreng 1L"),
            ("category", "Category*", "Kitchen / Bar / Beverage"),
            ("unit", "Unit*", "pcs / kg / liter"),
            ("min_stock", "Min Stock", "10"),
            ("max_stock", "Max Stock", "100"),
            ("reorder_point", "Reorder Point", "20"),
            ("cost_method", "Cost Method", "avg / fifo / std"),
            ("std_cost", "Standard Cost", "15000"),
        ],
        "required_fields": ["code", "name", "category", "unit"],
    },
    "vendors": {
        "collection": "vendors",
        "label": "Vendors / Suppliers",
        "unique_key": "code",
        "template_columns": [
            ("code", "Vendor Code*", "VEN001"),
            ("name", "Vendor Name*", "PT Supplier ABC"),
            ("contact_person", "Contact Person", "Budi Santoso"),
            ("phone", "Phone", "021-12345678"),
            ("email", "Email", "vendor@example.com"),
            ("address", "Address", "Jl. Sudirman No. 123"),
            ("city", "City", "Jakarta"),
            ("payment_terms_days", "Payment Terms (days)", "30"),
            ("bank_name", "Bank Name", "BCA"),
            ("bank_account", "Bank Account Number", "1234567890"),
        ],
        "required_fields": ["code", "name"],
    },
    "employees": {
        "collection": "employees",
        "label": "Employees",
        "unique_key": "code",
        "template_columns": [
            ("code", "Employee Code*", "EMP-0100"),
            ("full_name", "Full Name*", "John Doe"),
            ("outlet_code", "Outlet Code*", "CFS"),
            ("position", "Position", "Cashier / Chef / Manager"),
            ("department", "Department", "Outlet / Kitchen / Finance"),
            ("join_date", "Join Date", "2026-01-15"),
            ("npwp", "NPWP", ""),
            ("status", "Status (active/leave/terminated)", "active"),
            ("email", "Email Akun Login", "nama@contoh.com"),   # M-339: opsional; kosong/tanpa kolom = tautan tetap
        ],
        "required_fields": ["code", "full_name", "outlet_code"],
    },
    "coa": {
        "collection": "chart_of_accounts",
        "label": "Chart of Accounts",
        "unique_key": "code",
        "template_columns": [
            ("code", "Account Code*", "1103"),
            ("name", "Account Name*", "Kas Bank BCA"),
            ("type", "Account Type*", "asset / liability / equity / revenue / cogs / expense"),
            ("parent_code", "Parent Account Code", "1100"),
            ("is_header", "Is Header", "FALSE"),
            ("normal_balance", "Normal Balance*", "Dr / Cr"),
        ],
        "required_fields": ["code", "name", "type", "normal_balance"],
    },
    "customers": {
        "collection": "ar_customers",
        "label": "AR Customers",
        "unique_key": "code",
        "template_columns": [
            ("code", "Customer Code*", "CUST001"),
            ("name", "Customer Name*", "PT Client XYZ"),
            ("contact_person", "Contact Person", "Jane Doe"),
            ("phone", "Phone", "021-98765432"),
            ("email", "Email", "customer@example.com"),
            ("address", "Address", "Jl. Thamrin No. 456"),
            ("city", "City", "Jakarta"),
            ("credit_limit", "Credit Limit", "50000000"),
            ("payment_terms_days", "Payment Terms (days)", "14"),
        ],
        "required_fields": ["code", "name"],
    },
}


# ============================================================================
# TEMPLATE GENERATION
# ============================================================================

def generate_template(entity_type: str) -> bytes:
    """Generate Excel template with headers and example data."""
    if entity_type not in ENTITY_CONFIGS:
        raise ValidationError(f"Entity type tidak didukung: {entity_type}")

    config = ENTITY_CONFIGS[entity_type]
    wb = Workbook()
    ws = wb.active
    # Sanitize sheet title (Excel doesn't allow: / \ ? * [ ] :)
    sheet_title = config["label"].replace("/", "-").replace("\\", "-")[:31]
    ws.title = sheet_title

    # Header row styling
    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")

    # Write headers
    for col_idx, (field_key, header_label, example) in enumerate(config["template_columns"], start=1):
        cell = ws.cell(row=1, column=col_idx)
        cell.value = header_label
        cell.fill = header_fill
        cell.font = header_font

    # Write example row
    for col_idx, (field_key, header_label, example) in enumerate(config["template_columns"], start=1):
        ws.cell(row=2, column=col_idx, value=example)

    # Auto-size columns
    for col in ws.columns:
        max_length = 0
        column = col[0].column_letter
        for cell in col:
            if cell.value:
                max_length = max(max_length, len(str(cell.value)))
        ws.column_dimensions[column].width = min(max_length + 2, 50)

    # Save to bytes
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output.getvalue()


# ============================================================================
# PARSING & VALIDATION
# ============================================================================

def _cell(value) -> str | None:
    """Isi sel sebagai teks; kosong → None. Sel tanggal → YYYY-MM-DD (dulu ikut membawa jam)."""
    if pd.isna(value):
        return None
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    return str(value).strip() or None


def _is_sample(config: dict, row_data: dict) -> bool:
    """Baris contoh bawaan template yang belum diubah — dikenali dari isinya. Dulu baris ke-2 selalu dibuang, sehingga
    pengguna yang mengganti contohnya (sesuai petunjuk di layar) kehilangan data pertamanya tanpa pesan."""
    return bool(row_data) and all((row_data[k] or "").casefold() == example.casefold()
                                  for k, _label, example in config["template_columns"] if k in row_data)


def parse_excel(entity_type: str, file_bytes: bytes) -> dict:
    """Parse Excel file and validate data.
    
    Returns:
    {
        "entity_type": str,
        "total_rows": int,
        "valid_rows": list[dict],  # rows that passed validation
        "valid_row_nums": list[int], # nomor baris Excel dari valid_rows (urutan sama)
        "invalid_rows": list[dict], # rows with errors: {row_num, data, errors}
        "sample_skipped": bool,     # baris contoh template dilewati
        "summary": {"valid": int, "invalid": int}
    }
    """
    if entity_type not in ENTITY_CONFIGS:
        raise ValidationError(f"Entity type tidak didukung: {entity_type}")

    config = ENTITY_CONFIGS[entity_type]

    try:
        # dtype=object: angka dibaca apa adanya (kolom yang sebagian kosong dulu berubah jadi "1234567890.0")
        df = pd.read_excel(io.BytesIO(file_bytes), header=0, dtype=object)
        df = df.dropna(how="all")  # Drop empty rows
    except Exception as e:
        logger.info("Impor %s: berkas tidak terbaca (%s)", entity_type, type(e).__name__)
        raise ValidationError("Berkas ini tidak bisa dibaca sebagai Excel. Buka di Excel atau Google Sheets, simpan sebagai "
                              ".xlsx, lalu unggah lagi.")

    # Map header labels to field keys
    column_mapping = {}
    for field_key, header_label, _ in config["template_columns"]:
        # Find column by matching header (case-insensitive, strip whitespace and *)
        clean_label = header_label.replace("*", "").strip()
        for col in df.columns:
            if clean_label.lower() in str(col).lower():
                column_mapping[col] = field_key
                break

    rows = [(idx + 2, {f: _cell(row[col]) for col, f in column_mapping.items()})      # nomor baris Excel (judul = 1)
            for idx, row in df.iterrows()]
    data_rows = [(n, d) for n, d in rows if not _is_sample(config, d)]
    if len(data_rows) > MAX_ROWS:   # dulu kelebihannya dipotong tanpa pesan
        n, most = (f"{x:,}".replace(",", ".") for x in (len(data_rows), MAX_ROWS))
        raise ValidationError(f"Berkas berisi {n} baris, paling banyak {most} per unggahan. Bagi datanya menjadi beberapa berkas.")

    valid_rows = []
    valid_row_nums = []
    invalid_rows = []
    labels = {k: label.replace("*", "").strip() for k, label, _ in config["template_columns"]}
    unique_key = config["unique_key"]
    seen: dict[str, list[int]] = {}
    for n, d in data_rows:
        seen.setdefault(d.get(unique_key) or "", []).append(n)

    for row_num, row_data in data_rows:
        errors = []
        # Kode kembar di berkas yang sama: dulu baris terakhir menimpa baris sebelumnya tanpa pesan
        twins = [n for n in seen[row_data.get(unique_key) or ""] if n != row_num] if row_data.get(unique_key) else []
        if twins:
            errors.append(f"{labels[unique_key]} {row_data[unique_key]} dipakai juga di baris {', '.join(map(str, twins))}. "
                          "Satu kode hanya boleh untuk satu baris.")

        # Validate required fields
        for required_field in config["required_fields"]:
            if not row_data.get(required_field):
                errors.append(f"{labels[required_field]} wajib diisi")

        # Entity-specific validations
        validation_errors = _validate_entity_data(entity_type, row_data)
        errors.extend(validation_errors)

        if errors:
            invalid_rows.append({
                "row_num": row_num,
                "data": row_data,
                "errors": errors,
            })
        else:
            valid_rows.append(row_data)
            valid_row_nums.append(row_num)

    return {
        "entity_type": entity_type,
        "total_rows": len(data_rows),
        "valid_rows": valid_rows,
        "valid_row_nums": valid_row_nums,
        "invalid_rows": invalid_rows,
        "sample_skipped": len(data_rows) < len(rows),
        "summary": {
            "valid": len(valid_rows),
            "invalid": len(invalid_rows),
        },
    }


async def preview_file(entity_type: str, file_bytes: bytes) -> dict:
    """`parse_excel` + pemeriksaan yang butuh data tersimpan, supaya pratinjau tidak menyatakan sah baris yang pasti gagal."""
    out = parse_excel(entity_type, file_bytes)
    if entity_type != "employees":
        return out
    codes = {o["code"] async for o in get_db().outlets.find({"deleted_at": None}, {"_id": 0, "code": 1})}
    good = []
    for n, d in zip(out["valid_row_nums"], out["valid_rows"]):
        if d.get("outlet_code") in codes:
            good.append((n, d))
        else:
            out["invalid_rows"].append({"row_num": n, "data": d, "errors": [_unknown_outlet(d)]})
    out["invalid_rows"].sort(key=lambda r: r["row_num"])
    out["valid_row_nums"], out["valid_rows"] = [n for n, _ in good], [d for _, d in good]
    out["summary"] = {"valid": len(good), "invalid": len(out["invalid_rows"])}
    return out


def _unknown_outlet(row_data: dict) -> str:
    return f"Kode toko '{row_data.get('outlet_code')}' tidak ditemukan. Samakan dengan kode di Master Data › Outlets."


def _validate_entity_data(entity_type: str, data: dict) -> list[str]:
    """Entity-specific validation rules."""
    errors = []

    if entity_type == "items":
        if data.get("unit") and data["unit"] not in ["pcs", "kg", "liter", "box", "pack"]:
            errors.append("Unit harus salah satu dari: pcs, kg, liter, box, pack")
        if data.get("cost_method") and data["cost_method"] not in ["avg", "fifo", "std"]:
            errors.append("Cost Method harus salah satu dari: avg, fifo, std")

    elif entity_type == "coa":
        if data.get("type") and str(data["type"]).lower() not in ["asset", "liability", "equity", "revenue", "cogs", "expense"]:
            errors.append("Account Type harus salah satu dari: asset, liability, equity, revenue, cogs, expense")
        if data.get("normal_balance") and str(data["normal_balance"]).lower() not in ["dr", "cr", "debit", "credit"]:
            errors.append("Normal Balance harus Dr atau Cr")

    elif entity_type == "employees":
        if data.get("status") and str(data["status"]).lower() not in ["active", "leave", "terminated"]:
            errors.append("Status harus salah satu dari: active, leave, terminated")
        for field in ("email", "npwp"):
            valid, message = EMPLOYEE_FORMATS[field]
            if data.get(field) and not valid(str(data[field])):
                errors.append(f"{message} Kosongkan selnya bila belum ada.")

    return errors


# ============================================================================
# IMPORT (UPSERT)
# ============================================================================

# Kolom Excel → field dokumen, bila namanya berbeda (kolom lain: nama yang sama).
_DOC_FIELDS = {"bank_account": ("bank_account", "bank_account_no"), "parent_code": ("parent_id",), "is_header": ("is_postable",),
               "contact_person": ("contact_person", "contact_name"),
               "payment_terms_days": ("payment_terms_days", "default_payment_terms_days", "credit_terms_days")}


async def _item_fields(row_data: dict, existing: dict | None) -> tuple[dict, str | None]:
    """Satuan, kategori, dan par level di nama field yang dibaca seluruh aplikasi (`unit_default`, `category_id`,
    `par_level`) — dulu impor hanya menulis `unit`/`category`/`min_stock`, sehingga item hasil impor tampak tanpa satuan
    dan kategori. Aturan satuan sama dengan Master Data (L-34). → (field, peringatan)."""
    from services._inventory.units import same_unit
    from services._inventory.valuation import has_stock_activity
    unit, category = row_data.get("unit"), row_data.get("category")
    if unit and existing and existing.get("unit_default") and not same_unit(unit, existing["unit_default"]) \
            and await has_stock_activity(existing["id"]):
        raise ValidationError(f"Item sudah punya mutasi stok dalam satuan '{existing['unit_default']}', jadi satuannya tidak "
                              f"bisa diganti menjadi '{unit}'.")
    out: dict = {"unit_default": unit} if unit else {}
    par = row_data.get("reorder_point") or row_data.get("min_stock")
    if par:
        out["par_level"] = float(par)
    if not category:
        return out, None
    cat = await get_db().categories.find_one({"deleted_at": None, "$or": [{"name": exact_ci(category)}, {"code": exact_ci(category)}]})
    if cat:
        return {**out, "category_id": cat["id"]}, None
    return out, (f"Kategori '{category}' belum ada di Master Data › Categories, jadi kategori item ini "
                 f"{'tidak diubah' if existing else 'masih kosong'}.")


def _keep_stored(config: dict, row_data: dict, doc: dict) -> None:
    """Sel kosong (atau kolom yang tidak ada di berkas) = "tidak diubah" untuk data yang sudah tersimpan — dulu NPWP,
    telepon, rekening, batas kredit, dan status ikut terhapus/kembali ke bawaan. Mengosongkan isian dilakukan di layarnya."""
    for column, _label, _example in config["template_columns"]:
        if row_data.get(column) in (None, ""):
            for field in _DOC_FIELDS.get(column, (column,)):
                doc.pop(field, None)


def _row_error(e: Exception) -> str:
    """Alasan baris gagal dalam kalimat untuk pengguna; galat sistem tidak dibocorkan (rinciannya di log)."""
    if isinstance(e, AuroraException):
        return e.message
    if isinstance(e, DuplicateKeyError):
        return "Kode atau identitasnya sudah dipakai data lain. Periksa kode, NIK, dan email di baris ini."
    if isinstance(e, (ValueError, MoneyError)):
        return "Ada kolom angka yang isinya bukan angka. Tulis angkanya saja, tanpa huruf atau tanda titik."
    return "Gagal disimpan karena gangguan sistem. Impor ulang baris ini; bila berulang, hubungi Admin."


async def commit_import(entity_type: str, valid_rows: list[dict], user_id: str, row_nums: list[int] | None = None) -> dict:
    """Import valid rows to database (upsert based on unique key).
    
    Returns:
    {
        "created": int,
        "updated": int,
        "skipped": int,
        "errors": list[dict],    # {row_num, data, error}
        "warnings": list[dict],  # {row_num, data, message}: tersimpan, tetapi ada yang perlu ditindaklanjuti
    }
    """
    if entity_type not in ENTITY_CONFIGS:
        raise ValidationError(f"Entity type tidak didukung: {entity_type}")

    config = ENTITY_CONFIGS[entity_type]
    collection_name = config["collection"]
    unique_key = config["unique_key"]

    db = get_db()
    collection = db[collection_name]
    actor = await db.users.find_one({"id": user_id}, {"_id": 0, "id": 1, "email": 1}) or {"id": user_id}

    created = 0
    updated = 0
    skipped = 0
    errors = []
    warnings = []

    for i, row_data in enumerate(valid_rows):
        row_num = row_nums[i] if row_nums else None
        try:
            unique_value = row_data.get(unique_key)
            if not unique_value:
                errors.append({"row_num": row_num, "data": row_data, "error": "Kode wajib diisi"})
                skipped += 1
                continue

            # Check if exists
            existing = await collection.find_one({unique_key: unique_value, "deleted_at": None})

            # Prepare document
            doc = _prepare_document(entity_type, row_data, user_id, is_update=bool(existing))
            if entity_type == "employees":
                outlet = await db.outlets.find_one({"code": doc.pop("_outlet_code", None), "deleted_at": None})
                if not outlet:
                    errors.append({"row_num": row_num, "data": row_data, "error": _unknown_outlet(row_data)})
                    skipped += 1
                    continue
                doc["outlet_id"], doc["brand_id"] = outlet["id"], outlet.get("brand_id")
                if existing:   # M-341: berkasbon → tidak bisa ditandai keluar lewat impor (tanpa konfirmasi sadar)
                    await guard_employee_exit(existing, doc, confirmed=False)
                doc.update(await _employee_account(row_data.get("email"), existing))
            note = None
            if entity_type == "items":
                extra, note = await _item_fields(row_data, existing)
                doc.update(extra)
            if entity_type == "coa":
                pc = doc.pop("_parent_code", None)
                parent = await db.chart_of_accounts.find_one({"code": pc, "deleted_at": None}) if pc else None
                doc["parent_id"] = parent["id"] if parent else None

            if existing:
                _keep_stored(config, row_data, doc)
            if entity_type == "employees":      # NPWP, tanggal masuk, status, tautan akun milik pengimpornya sendiri
                await own_pay.guard_employee(existing, doc, actor)

            # L-10 (audit 2026-12-12): upsert atomik pada kunci alami yang AKTIF — dulu find_one lalu insert_one (impor
            # paralel/ulang bisa menyisipkan dua kali) dan update_one tanpa `deleted_at` bisa menimpa baris terhapus.
            on_insert = {k: doc.pop(k) for k in ("id", "created_at", "created_by", "active", "is_active") if k in doc}
            doc.pop("deleted_at", None)
            if existing and entity_type in ("vendors", "items") and existing.get("active") is None:
                doc["active"] = True     # hasil impor versi lama: tanpa tanda ini, layarnya menulis "nonaktif"
            on_insert.setdefault("id", str(uuid.uuid4()))
            on_insert.setdefault("created_at", _now())
            res = await collection.update_one(
                {unique_key: unique_value, "deleted_at": None},
                {"$set": doc, "$setOnInsert": on_insert}, upsert=True)
            if res.upserted_id is not None:
                created += 1
                logger.info(f"Created {entity_type}: {unique_key}={unique_value}")
            else:
                updated += 1
                logger.info(f"Updated {entity_type}: {unique_key}={unique_value}")
            if note:
                warnings.append({"row_num": row_num, "data": row_data, "message": note})
            if doc.get("email") and entity_type == "employees" and not (doc.get("user_id") or (existing or {}).get("user_id")):
                warnings.append({"row_num": row_num, "data": row_data, "message":
                                 f"Email {doc['email']} belum punya akun login, jadi karyawan ini belum tertaut. Buat "
                                 "akunnya di Admin › Pengguna dengan email yang sama."})

        except Exception as e:
            # tanpa isi baris: berkasnya memuat data pribadi (NPWP, email)
            logger.exception("Impor %s: baris %s (%s) gagal", entity_type, row_num, row_data.get(unique_key))
            errors.append({"row_num": row_num, "data": row_data, "error": _row_error(e)})
            skipped += 1

    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
        "warnings": warnings,
    }


async def _employee_account(email: str | None, existing: dict | None) -> dict:
    """M-339: kolom "Email Akun Login" → email karyawan + tautan ke akun ber-email itu (bila akunnya sudah ada). Satu akun
    satu karyawan: email/akun milik karyawan lain → galat baris (`check_employee_identity`). Kosong = tidak diubah."""
    if not email:
        return {}
    link: dict = {"email": email.strip().lower()}
    account = await get_db().users.find_one({"email": link["email"], "deleted_at": None}, {"_id": 0, "id": 1})
    if account:
        link["user_id"] = account["id"]
    await check_employee_identity(link, exclude_id=(existing or {}).get("id"))
    return link


def _prepare_document(entity_type: str, row_data: dict, user_id: str, is_update: bool) -> dict:
    """Prepare document for MongoDB insertion/update."""
    doc = {}

    if entity_type == "items":
        if not is_update:
            doc["id"] = str(uuid.uuid4())
        doc["code"] = row_data.get("code")
        doc["name"] = row_data.get("name")
        doc["category"] = row_data.get("category")
        doc["unit"] = row_data.get("unit")
        doc["min_stock"] = float(row_data.get("min_stock") or 0)
        doc["max_stock"] = float(row_data.get("max_stock") or 0)
        doc["reorder_point"] = float(row_data.get("reorder_point") or 0)
        doc["cost_method"] = row_data.get("cost_method") or "avg"
        doc["std_cost"] = float(row_data.get("std_cost") or 0)
        if not is_update:
            doc["active"] = True
            doc["created_at"] = _now()
            doc["created_by"] = user_id
        doc["updated_at"] = _now()
        doc["updated_by"] = user_id

    elif entity_type == "vendors":
        if not is_update:
            doc["id"] = str(uuid.uuid4())
        doc["code"] = row_data.get("code")
        doc["name"] = row_data.get("name")
        doc["contact_person"] = row_data.get("contact_person")
        doc["phone"] = row_data.get("phone")
        doc["email"] = row_data.get("email")
        doc["address"] = row_data.get("address")
        doc["city"] = row_data.get("city")
        # nama yang dibaca Master Data, PO & Payment (dulu hanya `contact_person`/`payment_terms_days`, tanpa `active`:
        # vendor hasil impor tampak nonaktif dan tanpa termin)
        doc["contact_name"] = doc["contact_person"]
        doc["payment_terms_days"] = doc["default_payment_terms_days"] = int(row_data.get("payment_terms_days") or 30)
        doc["bank_name"] = row_data.get("bank_name")
        doc["bank_account"] = row_data.get("bank_account")
        if doc["bank_account"]:
            doc["bank_account_no"] = str(doc["bank_account"])   # M-389: nama baku yang dibaca Master Data & Payment
        if not is_update:
            doc["active"] = True
            doc["created_at"] = _now()
        doc["updated_at"] = _now()

    elif entity_type == "employees":  # CTL-11: canonical employee fields (pay lives in Salary Master)
        if not is_update:
            doc["id"] = str(uuid.uuid4())
            doc["created_at"] = _now()
            doc["created_by"] = user_id
            doc["deleted_at"] = None
        doc["code"] = row_data.get("code")
        doc["full_name"] = row_data.get("full_name")
        doc["_outlet_code"] = row_data.get("outlet_code")
        doc["position"] = row_data.get("position")
        doc["department"] = row_data.get("department")
        doc["join_date"] = row_data.get("join_date")
        doc["npwp"] = row_data.get("npwp")
        doc["status"] = (row_data.get("status") or "active").strip().lower()
        doc["updated_at"] = _now()

    elif entity_type == "coa":  # CTL-11: canonical chart_of_accounts
        if not is_update:
            doc["id"] = str(uuid.uuid4())
            doc["created_at"] = _now()
            doc["deleted_at"] = None
            doc["active"] = True
        doc["code"] = str(row_data.get("code"))
        doc["name"] = row_data.get("name")
        doc["type"] = (row_data.get("type") or "").strip().lower()
        nb = (row_data.get("normal_balance") or "").strip().lower()
        doc["normal_balance"] = "Dr" if nb in ("dr", "debit", "d") else "Cr"
        doc["_parent_code"] = row_data.get("parent_code")
        doc["is_postable"] = str(row_data.get("is_header", "")).lower() not in ["true", "yes", "1"]
        doc["updated_at"] = _now()

    elif entity_type == "customers":
        if not is_update:
            doc["id"] = str(uuid.uuid4())
        doc["code"] = row_data.get("code")
        doc["name"] = row_data.get("name")
        doc["contact_person"] = row_data.get("contact_person")
        doc["phone"] = row_data.get("phone")
        doc["email"] = row_data.get("email")
        doc["address"] = row_data.get("address")
        doc["city"] = row_data.get("city")
        # Plafon kredit (master, bukan MONEY_SPEC) → dinormalisasi ke sen HALF_UP; teks tak terbaca = galat baris
        doc["credit_limit"] = cents_to_float(to_cents(row_data.get("credit_limit") or 0, rounding=HALF_UP))
        doc["payment_terms_days"] = doc["credit_terms_days"] = int(row_data.get("payment_terms_days") or 14)
        if not is_update:   # daftar Pelanggan AR hanya memuat `is_active` (`_ar/customer.list_customers`)
            doc.update({"is_active": True, "channel": "b2b", "created_by": user_id})
            doc["created_at"] = _now()
        doc["updated_at"] = _now()

    return doc
