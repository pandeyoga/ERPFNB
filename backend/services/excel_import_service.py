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
import re
import uuid

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from core.db import get_db
from core.exceptions import ValidationError
from core.money import HALF_UP, cents_to_float, to_cents
from core.clock import now_iso as _now
from services.master_refs import guard_employee_exit
from services.master_service import check_employee_identity

logger = logging.getLogger("aurora.excel_import")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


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

def parse_excel(entity_type: str, file_bytes: bytes) -> dict:
    """Parse Excel file and validate data.
    
    Returns:
    {
        "entity_type": str,
        "total_rows": int,
        "valid_rows": list[dict],  # rows that passed validation
        "invalid_rows": list[dict], # rows with errors: {row_num, data, errors}
        "summary": {"valid": int, "invalid": int}
    }
    """
    if entity_type not in ENTITY_CONFIGS:
        raise ValidationError(f"Entity type tidak didukung: {entity_type}")

    config = ENTITY_CONFIGS[entity_type]

    MAX_ROWS = 1000  # Sprint D guardrail

    try:
        # Read Excel (skip example row 2, start from row 3)
        df = pd.read_excel(io.BytesIO(file_bytes), header=0)
        df = df.iloc[1:]  # Skip example row
        df = df.dropna(how="all")  # Drop empty rows
    except Exception as e:
        raise ValidationError(f"Gagal membaca file Excel: {str(e)}")

    # Guardrail: cap at MAX_ROWS
    if len(df) > MAX_ROWS:
        logger.warning(f"File has {len(df)} rows, capping at {MAX_ROWS}")
        df = df.iloc[:MAX_ROWS]

    # Map header labels to field keys
    column_mapping = {}
    for field_key, header_label, _ in config["template_columns"]:
        # Find column by matching header (case-insensitive, strip whitespace and *)
        clean_label = header_label.replace("*", "").strip()
        for col in df.columns:
            if clean_label.lower() in str(col).lower():
                column_mapping[col] = field_key
                break

    valid_rows = []
    invalid_rows = []

    for idx, row in df.iterrows():
        row_num = idx + 3  # Excel row number (header=1, example=2, data starts=3)
        row_data = {}
        errors = []

        # Map columns to fields
        for col, field_key in column_mapping.items():
            value = row[col]
            if pd.isna(value):
                value = None
            else:
                value = str(value).strip()
            row_data[field_key] = value

        # Validate required fields
        for required_field in config["required_fields"]:
            if not row_data.get(required_field):
                errors.append(f"{required_field} is required")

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

    return {
        "entity_type": entity_type,
        "total_rows": len(df),
        "valid_rows": valid_rows,
        "invalid_rows": invalid_rows,
        "summary": {
            "valid": len(valid_rows),
            "invalid": len(invalid_rows),
        },
    }


def _validate_entity_data(entity_type: str, data: dict) -> list[str]:
    """Entity-specific validation rules."""
    errors = []

    if entity_type == "items":
        if data.get("category") and data["category"] not in ["Kitchen", "Bar", "Beverage", "Cleaning", "Packaging"]:
            errors.append("category must be one of: Kitchen, Bar, Beverage, Cleaning, Packaging")
        if data.get("unit") and data["unit"] not in ["pcs", "kg", "liter", "box", "pack"]:
            errors.append("unit must be one of: pcs, kg, liter, box, pack")
        if data.get("cost_method") and data["cost_method"] not in ["avg", "fifo", "std"]:
            errors.append("cost_method must be one of: avg, fifo, std")

    elif entity_type == "coa":
        if data.get("type") and str(data["type"]).lower() not in ["asset", "liability", "equity", "revenue", "cogs", "expense"]:
            errors.append("type must be one of: asset, liability, equity, revenue, cogs, expense")
        if data.get("normal_balance") and str(data["normal_balance"]).lower() not in ["dr", "cr", "debit", "credit"]:
            errors.append("normal_balance must be Dr or Cr")

    elif entity_type == "employees":
        if data.get("status") and str(data["status"]).lower() not in ["active", "leave", "terminated"]:
            errors.append("status must be one of: active, leave, terminated")
        if data.get("email") and not _EMAIL_RE.match(data["email"]):
            errors.append(f"Email Akun Login tidak valid: {data['email']}")

    return errors


# ============================================================================
# IMPORT (UPSERT)
# ============================================================================

async def commit_import(entity_type: str, valid_rows: list[dict], user_id: str) -> dict:
    """Import valid rows to database (upsert based on unique key).
    
    Returns:
    {
        "created": int,
        "updated": int,
        "skipped": int,
        "errors": list[dict],  # {data, error}
    }
    """
    if entity_type not in ENTITY_CONFIGS:
        raise ValidationError(f"Entity type tidak didukung: {entity_type}")

    config = ENTITY_CONFIGS[entity_type]
    collection_name = config["collection"]
    unique_key = config["unique_key"]

    db = get_db()
    collection = db[collection_name]

    created = 0
    updated = 0
    skipped = 0
    errors = []

    for row_data in valid_rows:
        try:
            unique_value = row_data.get(unique_key)
            if not unique_value:
                errors.append({"data": row_data, "error": f"{unique_key} is required for upsert"})
                skipped += 1
                continue

            # Check if exists
            existing = await collection.find_one({unique_key: unique_value, "deleted_at": None})

            # Prepare document
            doc = _prepare_document(entity_type, row_data, user_id, is_update=bool(existing))
            if entity_type == "employees":
                outlet = await db.outlets.find_one({"code": doc.pop("_outlet_code", None), "deleted_at": None})
                if not outlet:
                    errors.append({"data": row_data, "error": "outlet_code tidak ditemukan"})
                    skipped += 1
                    continue
                doc["outlet_id"], doc["brand_id"] = outlet["id"], outlet.get("brand_id")
                if existing:   # M-341: berkasbon → tidak bisa ditandai keluar lewat impor (tanpa konfirmasi sadar)
                    await guard_employee_exit(existing, doc, confirmed=False)
                doc.update(await _employee_account(row_data.get("email"), existing))
            if entity_type == "coa":
                pc = doc.pop("_parent_code", None)
                parent = await db.chart_of_accounts.find_one({"code": pc, "deleted_at": None}) if pc else None
                doc["parent_id"] = parent["id"] if parent else None

            # L-10 (audit 2026-12-12): upsert atomik pada kunci alami yang AKTIF — dulu find_one lalu insert_one (impor
            # paralel/ulang bisa menyisipkan dua kali) dan update_one tanpa `deleted_at` bisa menimpa baris terhapus.
            on_insert = {k: doc.pop(k) for k in ("id", "created_at", "created_by", "active") if k in doc}
            doc.pop("deleted_at", None)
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

        except Exception as e:
            logger.error(f"Error importing row {row_data}: {str(e)}")
            errors.append({"data": row_data, "error": str(e)})
            skipped += 1

    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "errors": errors,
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
        doc["payment_terms_days"] = int(row_data.get("payment_terms_days") or 30)
        doc["bank_name"] = row_data.get("bank_name")
        doc["bank_account"] = row_data.get("bank_account")
        if doc["bank_account"]:
            doc["bank_account_no"] = str(doc["bank_account"])   # M-389: nama baku yang dibaca Master Data & Payment
        if not is_update:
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
        doc["payment_terms_days"] = int(row_data.get("payment_terms_days") or 14)
        if not is_update:
            doc["created_at"] = _now()
        doc["updated_at"] = _now()

    return doc
