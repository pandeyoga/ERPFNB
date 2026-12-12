"""Auth service: register, login, refresh, logout, change pwd."""
import uuid
from datetime import datetime, timedelta, timezone

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.exceptions import (
    NotFoundError,
    UnauthorizedError,
)
from core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
    get_user_permissions,
    is_active_user,
)
from core.validators import validate_password_strength


async def _user_to_safe_dict(user: dict) -> dict:
    """Strip sensitive fields & include effective permissions."""
    safe = serialize(user)
    safe.pop("password_hash", None)
    safe.pop("failed_login_count", None)
    safe.pop("locked_until", None)
    perms = await get_user_permissions(user)
    safe["permissions"] = sorted(list(perms))
    return safe


DEMO_EMAIL = "admin@fnbgroup.id"
DEMO_PASSWORD = "Demo@2026"
_demo_cache: dict = {"at": 0.0, "value": False}


async def demo_accounts_active() -> bool:
    """True bila akun demo bawaan aktif dan masih memakai password publik. Di-cache 60 dtk (verifikasi bcrypt mahal)."""
    import time
    if time.monotonic() - _demo_cache["at"] < 60:
        return _demo_cache["value"]
    u = await get_db().users.find_one({"email": DEMO_EMAIL, "deleted_at": None, "status": "active"},
                                      {"_id": 0, "password_hash": 1})
    value = bool(u and verify_password(DEMO_PASSWORD, u.get("password_hash", "")))
    _demo_cache.update(at=time.monotonic(), value=value)
    return value


async def login(email: str, password: str) -> dict:
    db = get_db()
    email_lc = email.lower().strip()
    user = await db.users.find_one({"email": email_lc, "deleted_at": None})
    if not user:
        raise UnauthorizedError("Email atau password salah", code="INVALID_CREDENTIALS")
    # Lockout check
    locked_until = user.get("locked_until")
    lock_expired = False
    if locked_until:
        try:
            if datetime.fromisoformat(locked_until) > datetime.now(timezone.utc):
                raise UnauthorizedError(
                    "Akun terkunci sementara, coba lagi nanti", code="ACCOUNT_LOCKED"
                )
            lock_expired = True  # SEC-12: counter restarts after lockout window
        except (TypeError, ValueError):
            pass
    if not verify_password(password, user.get("password_hash", "")):
        # Increment failed count, lockout if >= 5
        new_count = (0 if lock_expired else user.get("failed_login_count", 0)) + 1
        update: dict = {"failed_login_count": new_count, "locked_until": None}
        if new_count >= 5:
            update["locked_until"] = (datetime.now(timezone.utc)
                                       + timedelta(minutes=15)).isoformat()
        await db.users.update_one({"id": user["id"]}, {"$set": update})
        raise UnauthorizedError("Email atau password salah", code="INVALID_CREDENTIALS")
    if not is_active_user(user):   # S-12: satu definisi pengguna aktif (core.security)
        raise UnauthorizedError("Akun dinonaktifkan", code="USER_DISABLED")

    # Reset fails, set last login
    await db.users.update_one(
        {"id": user["id"]},
        {"$set": {
            "last_login_at": datetime.now(timezone.utc).isoformat(),
            "failed_login_count": 0,
            "locked_until": None,
        }},
    )

    perms = await get_user_permissions(user)  # ensure permissions are loadable (warm cache)
    _ = perms
    access = create_access_token(user["id"], {
        "email": user["email"],
        "name": user["full_name"],
    })
    refresh, jti, exp = create_refresh_token(user["id"])
    await db.refresh_tokens.insert_one({
        "id": str(uuid.uuid4()), "jti": jti, "user_id": user["id"],
        "expires_at": exp,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "revoked_at": None,
    })
    await audit_log(user_id=user["id"], entity_type="auth", entity_id=user["id"],
                    action="login")

    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "user": await _user_to_safe_dict(user),
    }


async def refresh_session(refresh_token: str) -> dict:
    """A13 fix: SEC-011 — Refresh token rotation.
    Setiap /refresh menghasilkan refresh_token baru (JTI baru), lama di-revoke.
    """
    db = get_db()
    payload = decode_token(refresh_token)
    if payload.get("type") != "refresh":
        raise UnauthorizedError("Wrong token type")
    jti = payload.get("jti")
    user = await db.users.find_one({"id": payload["sub"], "deleted_at": None})
    if not is_active_user(user):
        raise UnauthorizedError("User not found or disabled")
    # SEC-12: atomic claim-and-revoke (concurrent refresh with the same token → only one wins)
    now_iso = datetime.now(timezone.utc).isoformat()
    res = await db.refresh_tokens.update_one(
        {"jti": jti, "revoked_at": None},
        {"$set": {"revoked_at": now_iso}},
    )
    if res.modified_count == 0:
        raise UnauthorizedError("Refresh token revoked", code="REFRESH_REVOKED")

    # Issue new access + refresh token
    access = create_access_token(user["id"], {
        "email": user["email"], "name": user["full_name"],
    })
    new_refresh, new_jti, new_exp = create_refresh_token(user["id"])
    await db.refresh_tokens.insert_one({
        "id": str(uuid.uuid4()),
        "jti": new_jti,
        "user_id": user["id"],
        "expires_at": new_exp,  # SEC-16: datetime so the TTL index applies
        "created_at": now_iso,
        "revoked_at": None,
    })
    return {"access_token": access, "refresh_token": new_refresh, "token_type": "bearer"}


async def logout(user_id: str, refresh_token: str | None = None) -> None:
    db = get_db()
    if refresh_token:
        try:
            payload = decode_token(refresh_token)
            jti = payload.get("jti")
            if jti:
                await db.refresh_tokens.update_one(
                    {"jti": jti},
                    {"$set": {"revoked_at": datetime.now(timezone.utc).isoformat()}},
                )
        except Exception:  # noqa: BLE001
            pass
    await audit_log(user_id=user_id, entity_type="auth", entity_id=user_id, action="logout")


async def change_password(user_id: str, old_password: str, new_password: str) -> None:
    # A10 fix: SEC-006 — Gunakan password strength validator
    validate_password_strength(new_password, field="new_password")
    db = get_db()
    user = await db.users.find_one({"id": user_id, "deleted_at": None})
    if not user:
        raise NotFoundError("User")
    if not verify_password(old_password, user.get("password_hash", "")):
        raise UnauthorizedError("Password lama salah", code="INVALID_CREDENTIALS")
    await db.users.update_one(
        {"id": user_id},
        {"$set": {"password_hash": hash_password(new_password),
                 "updated_at": datetime.now(timezone.utc).isoformat()}},
    )
    await audit_log(user_id=user_id, entity_type="user", entity_id=user_id,
                    action="change_password")
    await revoke_all_refresh_tokens(user_id)  # SEC-12


async def me(user: dict) -> dict:
    return await _user_to_safe_dict(user)


async def revoke_all_refresh_tokens(user_id: str) -> None:
    """SEC-12: invalidate every session of a user (password change/reset, disable)."""
    await get_db().refresh_tokens.update_many(
        {"user_id": user_id, "revoked_at": None},
        {"$set": {"revoked_at": datetime.now(timezone.utc).isoformat()}},
    )
