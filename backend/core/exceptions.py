"""Custom exceptions and unified error envelope."""
from typing import Any


class AuroraException(Exception):
    status_code: int = 400
    code: str = "GENERIC_ERROR"

    def __init__(self, message: str, *, code: str | None = None,
                 status_code: int | None = None, field: str | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status_code:
            self.status_code = status_code
        self.field = field


class NotFoundError(AuroraException):
    status_code = 404
    code = "NOT_FOUND"


class UnauthorizedError(AuroraException):
    status_code = 401
    code = "UNAUTHORIZED"


class ForbiddenError(AuroraException):
    status_code = 403
    code = "FORBIDDEN"


class ValidationError(AuroraException):
    status_code = 400
    code = "VALIDATION_ERROR"


class ConflictError(AuroraException):
    status_code = 409
    code = "CONFLICT"


class TooManyRequestsError(AuroraException):
    status_code = 429
    code = "RATE_LIMIT_EXCEEDED"


def wait_label(seconds: int) -> str:
    """Lama menunggu yang enak dibaca: "40 detik", "12 menit"."""
    return f"{seconds} detik" if seconds < 90 else f"{-(-seconds // 60)} menit"


def require_fields(payload: Any, *fields: str) -> None:
    """Field wajib di body dict → 400 dengan pesan jelas (bukan KeyError → 500). Dipakai juga oleh Asisten AI untuk
    memperbaiki usulannya sendiri."""
    if not isinstance(payload, dict):
        raise ValidationError("Body harus berupa objek JSON")
    missing = [f for f in fields if payload.get(f) in (None, "")]
    if missing:
        raise ValidationError(f"Field wajib belum diisi: {', '.join(missing)}", field=missing[0])


# P1-10 (audit data 2026-12-12 L-39/L-38/L-37): galat validasi body (Pydantic) → pesan Bahasa Indonesia per field.
_PYD_MSG = {
    "missing": "Wajib diisi",
    "extra_forbidden": "Field tidak dikenal — tidak diizinkan",
    "float_type": "Harus berupa angka (bukan teks)",
    "float_parsing": "Harus berupa angka",
    "int_type": "Harus berupa bilangan bulat",
    "int_parsing": "Harus berupa bilangan bulat",
    "int_from_float": "Harus berupa bilangan bulat",
    "finite_number": "Harus angka hingga (bukan NaN/Infinity)",
    "greater_than": "Harus lebih besar dari {gt}",
    "greater_than_equal": "Minimal {ge}",
    "less_than": "Harus lebih kecil dari {lt}",
    "less_than_equal": "Maksimal {le}",
    "string_type": "Harus berupa teks",
    "string_too_short": "Minimal {min_length} karakter",
    "string_too_long": "Maksimal {max_length} karakter",
    "string_pattern_mismatch": "Format tidak valid",
    "bool_type": "Harus true/false",
    "bool_parsing": "Harus true/false",
    "literal_error": "Nilai tidak dikenal — pilih salah satu: {expected}",
    "enum": "Nilai tidak dikenal — pilih salah satu: {expected}",
    "list_type": "Harus berupa daftar (array)",
    "too_short": "Minimal {min_length} baris",
    "too_long": "Maksimal {max_length} baris",
    "model_type": "Harus berupa objek",
    "model_attributes_type": "Harus berupa objek",
    "dict_type": "Harus berupa objek",
    "json_invalid": "Body bukan JSON yang valid",
    "date_from_datetime_parsing": "Tanggal tidak valid",
}


# Nama kolom di layar untuk isian dokumen berbaris (PO, GR, PR, jurnal, invoice, …)
_FIELD_LABEL = {
    "qty": "jumlah", "qty_received": "qty diterima", "qty_rejected": "qty ditolak", "qty_ordered": "qty order",
    "unit": "satuan", "unit_cost": "harga satuan", "unit_price": "harga satuan", "est_cost": "perkiraan harga",
    "discount": "diskon", "tax_rate": "pajak (%)", "amount": "nominal", "dr": "debit", "cr": "kredit",
    "item_name": "nama barang", "description": "keterangan", "payment_terms_days": "termin pembayaran (hari)",
}
_BOUNDS = {"greater_than", "greater_than_equal", "less_than", "less_than_equal"}


def _num(v: float) -> str:
    """100.0 → "100", 0.01 → "0,01", 1e13 → "10.000.000.000.000"."""
    return f"{v:,.4f}".rstrip("0").rstrip(".").translate(str.maketrans(",.", ".,"))


def _where(typ: str, loc: tuple) -> str:
    """Letak galat untuk awal pesan: "Baris 2, harga satuan: ". Tanpa ini pengguna hanya membaca "Maksimal 100"."""
    name = next((p for p in reversed(loc) if isinstance(p, str)), "")
    row = next((p for p in loc if isinstance(p, int)), None)
    label = _FIELD_LABEL.get(name, "" if row is None else name)
    if row is not None and isinstance(loc[-1], str):
        return f"Baris {row + 1}, {label}: "
    return f"{label[0].upper()}{label[1:]}: " if label and row is None and typ in _BOUNDS else ""


def pydantic_errors(errors: list) -> list[dict]:
    """`RequestValidationError.errors()` → daftar galat amplop standar `{code, field, message}` (pesan ID).

    `field` = lokasi bertitik tanpa awalan `body` (mis. `lines.0.qty`). Galat kustom (PydanticCustomError) sudah
    berbahasa Indonesia; tipe yang tidak dikenal memakai pesan aslinya."""
    out = []
    for e in errors or []:
        typ, ctx = e.get("type") or "", e.get("ctx") or {}
        tmpl = _PYD_MSG.get(typ)
        msg = e.get("msg") or "tidak valid"
        if tmpl:
            try:
                msg = tmpl.format(**{k: _num(v) if isinstance(v, float) else str(v).replace(" or ", " atau ")
                                     for k, v in ctx.items()})
            except (KeyError, IndexError):
                msg = tmpl.split(" {")[0]
            msg = _where(typ, e.get("loc") or ()) + msg
        elif typ == "value_error":
            msg = msg.removeprefix("Value error, ")
        out.append({"code": "VALIDATION_ERROR",
                    "field": ".".join(str(p) for p in e.get("loc", []) if p != "body"),
                    "message": msg})
    return out


def ok_envelope(data: Any = None, meta: dict | None = None) -> dict:
    return {"success": True, "data": data, "errors": None, "meta": meta}


def error_envelope(code: str, message: str, field: str | None = None) -> dict:
    err = {"code": code, "message": message}
    if field:
        err["field"] = field
    return {"success": False, "data": None, "errors": [err], "meta": None}
