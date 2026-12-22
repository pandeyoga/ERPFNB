"""Audit log helper (sync, in-band).

P0-2 (audit data 2026-12-12, S-02 / E-04): `before`/`after` disaring REKURSIF sebelum disimpan — nilai kunci sensitif
(password/hash, token, secret, api key, PIN, OTP, …) diganti `[REDACTED]`. Berlaku untuk semua pemanggil, jadi
`after=serialize(doc)` dari dokumen yang masih memuat `password_hash` tetap aman. Entri lama dibersihkan oleh
`services.data_migrations.redact_audit_log_secrets` (startup, idempoten).
"""
import uuid
from datetime import datetime, timezone
from typing import Any

from .db import get_db

REDACTED = "[REDACTED]"

# Nama kunci (huruf kecil, '-' → '_') yang nilainya selalu rahasia.
SENSITIVE_KEYS = frozenset({
    "password", "passwd", "pwd", "new_password", "old_password", "current_password", "password_confirm",
    "password_hash", "hashed_password",
    "pin", "pin_hash", "pin_code", "otp", "otp_code", "otp_hash", "code_hash", "mfa_secret", "totp_secret",
    "mfa_pending_secret", "mfa_recovery_hashes", "recovery_code", "recovery_codes",
    "token", "token_hash", "access_token", "refresh_token", "id_token", "session_token", "bot_token",
    "secret", "client_secret", "webhook_secret", "secret_key", "api_key", "apikey", "access_key", "private_key",
    "encryption_key", "authorization", "cookie", "set_cookie",
})
_SENSITIVE_PARTS = ("password", "passwd", "secret")
_SENSITIVE_SUFFIXES = ("_token", "_api_key", "_apikey", "_access_key_id", "_private_key", "_pin_hash", "_password_hash")


def is_sensitive_key(key: Any) -> bool:
    k = str(key).strip().lower().replace("-", "_")
    return k in SENSITIVE_KEYS or any(p in k for p in _SENSITIVE_PARTS) or k.endswith(_SENSITIVE_SUFFIXES)


def redact(value: Any, _depth: int = 0) -> Any:
    """Salinan `value` dengan nilai kunci sensitif diganti REDACTED (dict/list/tuple bersarang). None/boolean dibiarkan
    (bukan rahasia; mis. `is_secret: True` tetap informatif)."""
    if _depth > 20:
        return value
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if is_sensitive_key(k) and v is not None and not isinstance(v, bool):
                out[k] = REDACTED
            else:
                out[k] = redact(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(v, _depth + 1) for v in value]
    return value


async def log(
    *,
    user_id: str | None,
    entity_type: str,
    entity_id: str | None,
    action: str,
    before: Any = None,
    after: Any = None,
    reason: str | None = None,
) -> None:
    """Write an audit entry. Failures are swallowed (defensive) but logged."""
    try:
        db = get_db()
        doc = {
            "id": str(uuid.uuid4()),
            "user_id": user_id,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "action": action,
            "before": redact(before),
            "after": redact(after),
            "reason": reason,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        await db.audit_log.insert_one(doc)
    except Exception:  # noqa: BLE001
        import logging
        logging.getLogger("aurora.audit").exception("Audit log write failed")
