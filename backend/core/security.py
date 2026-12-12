"""Auth, JWT, RBAC dependency."""
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from urllib.parse import urlparse

from fastapi import Depends, Header, Request

from .config import settings
from .db import get_db
from .exceptions import ForbiddenError, UnauthorizedError


# ---------- Password hashing ----------
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"),
                         bcrypt.gensalt(rounds=settings.bcrypt_cost)).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:  # noqa: BLE001
        return False


# ---------- JWT ----------
def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_access_token(user_id: str, claims: dict) -> str:
    payload = {
        "sub": user_id,
        "type": "access",
        "iat": int(_now().timestamp()),
        "exp": int((_now() + timedelta(minutes=settings.access_token_minutes)).timestamp()),
        **claims,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_refresh_token(user_id: str) -> tuple[str, str, datetime]:
    """Returns (token, jti, expires_at)."""
    jti = str(uuid.uuid4())
    exp = _now() + timedelta(days=settings.refresh_token_days)
    payload = {
        "sub": user_id,
        "type": "refresh",
        "jti": jti,
        "iat": int(_now().timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm), jti, exp


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except jwt.ExpiredSignatureError as e:
        raise UnauthorizedError("Token expired", code="TOKEN_EXPIRED") from e
    except jwt.InvalidTokenError as e:
        raise UnauthorizedError("Invalid token", code="INVALID_TOKEN") from e


# ---------- Current user dependency ----------
ACCESS_COOKIE = "aurora_at"
REFRESH_COOKIE = "aurora_rt"
_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin") or request.headers.get("referer")
    if not origin:
        return True  # SameSite=Lax already withholds the cookie on cross-site sub-requests
    hosts = {h.strip().lower() for v in (request.headers.get("x-forwarded-host"), request.headers.get("host"))
             if v for h in v.split(",")}
    return urlparse(origin).netloc.lower() in hosts


async def current_user(request: Request, authorization: str | None = Header(default=None)) -> dict:
    """Bearer header (API clients) or httpOnly cookie (web app, FE-06)."""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
    else:
        token = request.cookies.get(ACCESS_COOKIE)
        if not token:
            raise UnauthorizedError("Missing bearer token")
        if request.method in _UNSAFE and not _same_origin(request):
            raise ForbiddenError("Cross-origin request ditolak", code="CSRF_ORIGIN_MISMATCH")
    payload = decode_token(token)
    if payload.get("type") != "access":
        raise UnauthorizedError("Wrong token type")
    user_id = payload.get("sub")
    if not user_id:
        raise UnauthorizedError("Invalid token claims")
    db = get_db()
    user = await db.users.find_one({"id": user_id, "deleted_at": None})
    if not user:
        raise UnauthorizedError("User not found or disabled")
    if not is_active_user(user):
        raise UnauthorizedError("User disabled")
    # CTL-01: routers read user["permissions"] — resolve once per request
    user["permissions"] = sorted(await get_user_permissions(user))
    return user


# ---------- Pengguna aktif: SATU definisi untuk semua kanal ----------
def is_active_user(user: dict | None) -> bool:
    """S-12 / R3-02 (audit data 2026-12-12): aturan yang sama dengan login — belum dihapus DAN `status == "active"`.

    Dipakai HTTP (`current_user`, login, refresh), bot WA/otomasi AI (`load_active_user`), Telegram & digest. Flag lama
    `is_active`/`active` = False juga dianggap nonaktif (dulu satu-satunya cek di bot WA).
    """
    return bool(user) and user.get("deleted_at") is None and user.get("status") == "active" \
        and user.get("is_active") is not False and user.get("active") is not False


async def load_active_user(user_id: str | None) -> dict | None:
    """Pengguna aktif + `permissions` terisi (untuk kanal non-HTTP: bot WA, otomasi, Telegram); None bila tidak aktif."""
    if not user_id or not isinstance(user_id, str):
        return None
    user = await get_db().users.find_one({"id": user_id, "deleted_at": None, "status": "active"})
    if not is_active_user(user):
        return None
    user["permissions"] = sorted(await get_user_permissions(user))
    return user


# ---------- Permission resolution ----------
async def get_user_permissions(user: dict) -> set[str]:
    """Resolve effective permissions from role_ids."""
    db = get_db()
    role_ids = user.get("role_ids", [])
    if not role_ids:
        return set()
    cursor = db.roles.find({"id": {"$in": role_ids}})
    perms: set[str] = set()
    async for r in cursor:
        perms.update(r.get("permissions", []))
    return perms


async def users_with_any_perm(perms: list[str] | tuple[str, ...], *,
                              projection: dict | None = None) -> list[dict]:
    """Pengguna AKTIF yang memegang salah satu `perms` (atau '*') — cara resmi mencari penerima/penyetuju per izin.

    Izin tidak pernah disimpan di dokumen `users`; izin diturunkan dari `role_ids` → `roles.permissions` (sama dengan
    `get_user_permissions`). Query `users.permissions` selalu kosong tanpa error (audit skema data B10).
    """
    db = get_db()
    wanted = list(dict.fromkeys([*perms, "*"]))
    role_ids = [r["id"] async for r in db.roles.find(
        {"deleted_at": None, "permissions": {"$in": wanted}}, {"_id": 0, "id": 1})]
    if not role_ids:
        return []
    return [u async for u in db.users.find(
        {"deleted_at": None, "status": "active", "role_ids": {"$in": role_ids}},
        projection or {"_id": 0, "password_hash": 0})]


def require_perm(*perms: str):
    """FastAPI dependency: ensures user has ALL given perms (or '*' super)​."""
    async def dep(user: dict = Depends(current_user)) -> dict:
        user_perms = await get_user_permissions(user)
        if "*" in user_perms:
            return user
        missing = [p for p in perms if p not in user_perms]
        if missing:
            raise ForbiddenError(
                f"Missing permission: {', '.join(missing)}",
                code="INSUFFICIENT_PERMISSION",
            )
        return user
    return dep


def require_any_perm(*perms: str):
    """FastAPI dependency: ensures user has AT LEAST ONE of the given perms (or '*' super)."""
    async def dep(user: dict = Depends(current_user)) -> dict:
        user_perms = await get_user_permissions(user)
        if "*" in user_perms:
            return user
        if any(p in user_perms for p in perms):
            return user
        raise ForbiddenError(
            f"Requires any of: {', '.join(perms)}",
            code="INSUFFICIENT_PERMISSION",
        )
    return dep


async def is_super(user: dict) -> bool:
    perms = await get_user_permissions(user)
    return "*" in perms


def scoped_outlet_ids(user: dict) -> list[str] | None:
    """DUP-03/SEC-06: None = unrestricted (super or '*' outlet grant); else the user's outlet list."""
    if "*" in (user.get("permissions") or []) or "*" in (user.get("outlet_ids") or []):
        return None
    return list(user.get("outlet_ids") or [])


def resolve_outlet_filter(user: dict, outlet_id: str | None = None) -> list[str] | None:
    """Outlet filter for list/aggregate queries. None = unrestricted; [] = nothing visible.

    A requested outlet outside the caller's scope yields [] (never silently widened), and a scoped
    user without any outlet grant sees nothing. A `brand_id` query on the request (core.scope) narrows
    the result to that brand's outlets.
    """
    from core.scope import request_brand_outlets

    scope = scoped_outlet_ids(user)
    brand = request_brand_outlets()
    if outlet_id:
        if brand is not None and outlet_id not in brand:
            return []
        return [outlet_id] if scope is None or outlet_id in scope else []
    if brand is not None:
        return brand if scope is None else [o for o in brand if o in scope]
    return scope


def enforce_outlet_scope(user: dict, outlet_id: str | None) -> None:
    """Raises if user cannot access outlet (super / '*' grant always passes)."""
    scope = scoped_outlet_ids(user)
    if scope is None or not outlet_id or outlet_id in scope:
        return
    raise ForbiddenError("Outlet not in your scope", code="OUTLET_OUT_OF_SCOPE")
