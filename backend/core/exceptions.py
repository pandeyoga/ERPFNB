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
                msg = tmpl.format(**{k: str(v).replace(" or ", " atau ") for k, v in ctx.items()})
            except (KeyError, IndexError):
                msg = tmpl.split(" {")[0]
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
