"""Auth, JWT, RBAC dependency."""
import asyncio
import os
import uuid
import weakref
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

import bcrypt
import jwt
from urllib.parse import urlparse

from fastapi import Depends, Header, Request

from .config import settings
from .db import get_db
from .exceptions import ForbiddenError, NotFoundError, UnauthorizedError
from core.clock import now_utc as _now


# ---------- Password hashing ----------
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"),
                         bcrypt.gensalt(rounds=settings.bcrypt_cost)).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:  # noqa: BLE001
        return False


# S-14 / R3-08 (audit data 2026-12-12): bcrypt (cost 12, ±200 ms CPU) TIDAK boleh berjalan di thread event loop — satu
# worker uvicorn melayani semua pengguna, jadi 10 login salah paralel dulu membekukan seluruh API ±2 detik. Semua
# hash/verifikasi di jalur request lewat `run_hash` (thread pool + semafor: maks. N hash bersamaan per event loop).
_HASH_CONCURRENCY = max(1, int(os.environ.get("PASSWORD_HASH_CONCURRENCY", "4")))
_HASH_SLOTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()


def _hash_slots() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _HASH_SLOTS.get(loop)
    if sem is None:
        sem = _HASH_SLOTS[loop] = asyncio.Semaphore(_HASH_CONCURRENCY)
    return sem


async def run_hash(fn: Callable[..., Any], *args: Any) -> Any:
    """Jalankan fungsi hash/verifikasi sandi (bcrypt/passlib) di thread pool, dibatasi semafor."""
    from starlette.concurrency import run_in_threadpool
    async with _hash_slots():
        return await run_in_threadpool(fn, *args)


async def hash_password_async(password: str) -> str:
    return await run_hash(hash_password, password)


async def verify_password_async(password: str, hashed: str) -> bool:
    return bool(await run_hash(verify_password, password, hashed))


# S-27 / R3-16 (CWE-204): akun yang tidak ada dulu ditolak TANPA bcrypt (±200 ms lebih cepat) → selisih waktu membuka
# enumerasi email karyawan/pelanggan. Pemeriksaan untuk akun tak dikenal memakai hash dummy berbiaya sama.
_DUMMY_HASH: list[str] = []


def _make_dummy_hash() -> str:
    if not _DUMMY_HASH:
        import secrets as _secrets
        _DUMMY_HASH.append(hash_password(_secrets.token_urlsafe(24)))
    return _DUMMY_HASH[0]


async def dummy_password_hash() -> str:
    """Hash bcrypt acak (biaya = hash pengguna) untuk memverifikasi sandi akun yang tidak ada: `verify_password(sandi,
    dummy)` selalu False tetapi memakan waktu yang sama dengan akun sungguhan. Dibuat sekali per proses (thread pool)."""
    return _DUMMY_HASH[0] if _DUMMY_HASH else await run_hash(_make_dummy_hash)


# ---------- JWT ----------


def create_access_token(user_id: str, claims: dict) -> str:
    payload = {
        "sub": user_id,
        "type": "access",
        "iat": int(_now().timestamp()),
        "exp": int((_now() + timedelta(minutes=settings.access_token_minutes)).timestamp()),
        **claims,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_refresh_token(user_id: str, claims: dict | None = None) -> tuple[str, str, datetime]:
    """Returns (token, jti, expires_at)."""
    jti = str(uuid.uuid4())
    exp = _now() + timedelta(days=settings.refresh_token_days)
    payload = {
        **(claims or {}),
        "sub": user_id,
        "type": "refresh",
        "jti": jti,
        "iat": int(_now().timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm), jti, exp


# ---------- Pencabutan sesi (S-15 / R3-09) ----------
# `users.token_version` (tv): dinaikkan saat ganti/reset sandi, penonaktifan, dan deteksi pencurian refresh token →
# SEMUA token akses & refresh lama pengguna itu ditolak di request berikutnya (current_user sudah memuat ulang dokumen
# pengguna tiap request, jadi tanpa query tambahan). `users.revoked_sids`: sesi (keluarga refresh token = `sid`) yang
# di-logout — token akses sesi itu ditolak walau belum kedaluwarsa; daftar dipangkas ke N terbaru (token akses pendek).
REVOKED_SIDS_KEEP = 50
# Field internal dokumen pengguna yang tidak pernah dikirim ke klien (termasuk rahasia & status 2FA TOTP —
# `services/mfa_service.py`; yang publik hanya `mfa_enabled` / `mfa_enabled_at`).
MFA_PRIVATE_FIELDS = ("mfa_secret", "mfa_pending_secret", "mfa_pending_at", "mfa_recovery_hashes", "mfa_last_step",
                      "mfa_challenges")
USER_PRIVATE_FIELDS = ("password_hash", "token_version", "revoked_sids", "failed_login_count", "locked_until",
                       *MFA_PRIVATE_FIELDS)
USER_SAFE_PROJECTION = {f: 0 for f in USER_PRIVATE_FIELDS}


def token_version(user: dict | None) -> int:
    try:
        return int((user or {}).get("token_version") or 0)
    except (TypeError, ValueError):
        return 0


def session_claims(user: dict, sid: str | None = None) -> dict:
    """Klaim pengikat sesi untuk token akses/refresh: versi token pengguna (+ id sesi bila ada)."""
    out: dict = {"tv": token_version(user)}
    if sid:
        out["sid"] = sid
    return out


def token_revoked(payload: dict, user: dict) -> bool:
    """True bila token (akses/refresh) milik sesi yang sudah dicabut."""
    try:
        if int(payload.get("tv") or 0) != token_version(user):
            return True
    except (TypeError, ValueError):
        return True
    sid = payload.get("sid")
    return bool(sid) and sid in (user.get("revoked_sids") or [])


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
# 2FA wajib (setting MFA_REQUIRED_ROLES, `services/mfa_service.enroll_required`): sesi pengguna yang wajib 2FA tetapi
# belum enrol membawa klaim ini di token akses — hanya /api/auth/* (me, logout, refresh, ganti sandi, mfa/*) yang
# dilayani; route lain 403 MFA_ENROLL_REQUIRED sampai enrol (sesi baru tanpa klaim). Token internal agen AI/bot tidak
# membawa klaim (tidak login lewat sandi).
MFA_ENROLL_CLAIM = "mfa_enroll"
MFA_ENROLL_ALLOWED_PREFIX = "/api/auth/"


def mfa_enroll_error() -> ForbiddenError:
    return ForbiddenError("Aktifkan verifikasi 2 langkah (2FA) dulu — wajib untuk peran Anda", code="MFA_ENROLL_REQUIRED")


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
    if token_revoked(payload, user):   # S-15: logout / ganti-reset sandi / nonaktif mencabut token akses lama
        raise UnauthorizedError("Sesi sudah berakhir — silakan login ulang", code="TOKEN_REVOKED")
    mfa_enroll = bool(payload.get(MFA_ENROLL_CLAIM))
    if mfa_enroll and not request.url.path.startswith(MFA_ENROLL_ALLOWED_PREFIX):
        raise mfa_enroll_error()
    try:
        request.state.session_id = payload.get("sid")
        request.state.user_id = user_id   # log akses & audit unduhan (core/middleware.py)
        request.state.mfa_enroll = mfa_enroll
    except Exception:  # noqa: BLE001
        pass
    # CTL-01: routers read user["permissions"] — resolve once per request
    user["permissions"] = sorted(await get_user_permissions(user))
    await attach_outlet_scope(user)
    if payload.get("via"):      # token agen AI / WhatsApp: keputusan yang butuh alasan pengguna ditolak di sana (M-019)
        user["via"] = payload["via"]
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
    # A3-20: peran yang sudah dihapus (soft delete) tidak memberi izin lagi
    cursor = db.roles.find({"id": {"$in": role_ids}, "deleted_at": None})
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
    users = [u async for u in db.users.find(
        {"deleted_at": None, "status": "active", "role_ids": {"$in": role_ids}},
        projection or {"_id": 0, "password_hash": 0})]
    return await mark_group_scope(users) if projection is None or projection.get("outlet_ids") else users


async def mark_group_scope(users: list[dict]) -> list[dict]:
    """Beri penanda tingkat Group (`attach_outlet_scope`) ke banyak pengguna hasil query, supaya `outlet_in_scope`/
    `scoped_outlet_ids` menilai mereka sama seperti saat mereka login. Tanpa ini, orang keuangan yang daftar tokonya
    berisi SEMUA toko dianggap terbatas dan tidak pernah menerima pemberitahuan dokumen tingkat Group."""
    if not users:
        return users
    db = get_db()
    active = {o["id"] async for o in db.outlets.find({"deleted_at": None}, {"_id": 0, "id": 1})}
    super_roles = {r["id"] async for r in db.roles.find({"deleted_at": None, "permissions": "*"}, {"_id": 0, "id": 1})}
    for u in users:
        ids = {o for o in (u.get("outlet_ids") or []) if o}
        u[SCOPE_ALL_KEY] = "*" in ids or bool(super_roles & set(u.get("role_ids") or [])) or (bool(active) and active <= ids)
    return users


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


def perms_under(*prefixes: str) -> tuple[str, ...]:
    """Kode izin katalog yang SAMA dengan atau DI BAWAH prefiks (padanan `hasPerm` frontend untuk guard `g(...)`).

    Dipakai untuk `require_any_perm(*perms_under("finance.report", ...))` pada route bantu (S-33) yang dipanggil beberapa
    halaman: siapa pun yang lolos guard halaman pemanggil juga lolos route ini, tanpa menyalin daftar izin per halaman."""
    from core.perms_catalog import PERMISSIONS_CATALOG
    out = [p["code"] for p in PERMISSIONS_CATALOG if p["code"] != "*"
           and any(p["code"] == x or p["code"].startswith(x + ".") for x in prefixes)]
    return tuple(dict.fromkeys(out))


async def is_super(user: dict) -> bool:
    perms = await get_user_permissions(user)
    return "*" in perms


# ---------- Lingkup outlet (P0-10 / S-09: satu model lingkup, fail-closed) ----------
# Pengguna berlingkup GRUP = izin '*', `outlet_ids` berisi '*', atau `outlet_ids` mencakup SEMUA toko aktif (layar
# Pengguna menyimpan "semua toko" sebagai daftar id, bukan '*'; sama dengan `services/_finance/scope.ledger_scope`).
# Penanda yang terakhir dihitung sekali per request oleh `current_user` (`attach_outlet_scope`).
SCOPE_ALL_KEY = "_outlet_scope_all"


async def attach_outlet_scope(user: dict) -> dict:
    """Tandai `user[SCOPE_ALL_KEY]` = True bila `outlet_ids`-nya mencakup semua toko aktif (setara tingkat Group).

    Dipanggil `current_user`; pemuat pengguna di luar HTTP (bot, otomasi, job) boleh memanggilnya juga. Tanpa penanda,
    pengguna dengan daftar toko eksplisit diperlakukan terbatas (aman: fail-closed)."""
    ids = {o for o in (user.get("outlet_ids") or []) if o}
    if "*" in ids or "*" in (user.get("permissions") or []):
        user[SCOPE_ALL_KEY] = True
        return user
    full = False
    if ids:
        active = {o["id"] async for o in get_db().outlets.find({"deleted_at": None}, {"_id": 0, "id": 1})}
        full = bool(active) and active <= ids
    user[SCOPE_ALL_KEY] = full
    return user


def scoped_outlet_ids(user: dict) -> list[str] | None:
    """DUP-03/SEC-06: None = unrestricted (super, '*' outlet grant, or all active outlets); else the user's outlet list."""
    if "*" in (user.get("permissions") or []) or "*" in (user.get("outlet_ids") or []) or user.get(SCOPE_ALL_KEY):
        return None
    return list(user.get("outlet_ids") or [])


def has_group_scope(user: dict) -> bool:
    """True = pengguna tingkat Group (boleh dokumen tanpa toko / dokumen pusat)."""
    return scoped_outlet_ids(user) is None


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


def outlet_in_scope(user: dict, outlet_id: str | None) -> bool:
    """Toko `outlet_id` boleh diakses? Kosong/None = dokumen tingkat Group → hanya pengguna Group (fail-closed)."""
    scope = scoped_outlet_ids(user)
    if scope is None:
        return True
    return bool(outlet_id) and outlet_id in scope


def enforce_outlet_scope(user: dict, outlet_id: str | None) -> None:
    """Raises 403 if user cannot access outlet. Super / Group scope always passes.

    S-09 (audit 2026-12-12): `outlet_id` kosong TIDAK lagi lolos untuk pengguna terbatas (dulu fail-open) — dokumen
    tanpa toko adalah dokumen pusat. Untuk parameter filter opsional, panggil hanya bila nilainya diisi."""
    if outlet_in_scope(user, outlet_id):
        return
    if not outlet_id:
        raise ForbiddenError("Tanpa toko = data tingkat Group; akun Anda dibatasi per toko — pilih toko",
                             code="OUTLET_OUT_OF_SCOPE")
    raise ForbiddenError("Outlet not in your scope", code="OUTLET_OUT_OF_SCOPE")


def require_group_scope(user: dict, what: str = "Fitur ini") -> None:
    """403 untuk pengguna yang dibatasi per toko pada fitur tingkat Group (agregat/impor lintas toko tanpa filter)."""
    if not has_group_scope(user):
        raise ForbiddenError(f"{what} hanya untuk pengguna tingkat Group (akun Anda dibatasi per toko)",
                             code="OUTLET_OUT_OF_SCOPE")


def group_scope_dep(what: str):
    """Dependency router (`APIRouter(dependencies=[Depends(group_scope_dep(...))])`) untuk modul tingkat Group yang
    dokumennya tidak punya toko (rekonsiliasi bank, e-Faktur entitas, laporan terjadwal) — P1-16: akun berlingkup toko
    → 403. Izin per route tetap lewat `require_perm` di route (katalog agen & gerbang G3 membacanya)."""
    async def dep(user: dict = Depends(current_user)) -> dict:
        require_group_scope(user, what)
        return user
    return dep


def doc_in_scope(user: dict, doc: dict, fields: tuple[str, ...] = ("outlet_id",)) -> bool:
    """Dokumen dalam lingkup bila SALAH SATU field toko-nya (mis. from/to transfer) ada di lingkup pengguna.
    Dokumen tanpa nilai toko sama sekali hanya untuk pengguna Group (fail-closed)."""
    scope = scoped_outlet_ids(user)
    if scope is None:
        return True
    vals = [doc.get(f) for f in fields if doc.get(f)]
    return any(v in scope for v in vals)


def ensure_doc_scope(user: dict, doc: Optional[dict], fields: tuple[str, ...] = ("outlet_id",),
                     label: str = "Dokumen") -> dict:
    """404 bila dokumen tidak ada ATAU di luar lingkup (tidak membocorkan keberadaannya)."""
    if not doc or not doc_in_scope(user, doc, fields):
        raise NotFoundError(f"{label} tidak ditemukan")
    return doc


def scope_clause(user: dict, fields: str | tuple[str, ...] = "outlet_id",
                 outlet_id: Optional[str] = None) -> Optional[dict]:
    """Syarat Mongo lingkup toko pembaca (P1-16 / S-09, S-23): None = tanpa batas (Group, tanpa konteks brand/toko).

    Terbatas → `{field: {"$in": tokoSaya}}`; beberapa field (transfer: asal/tujuan) → `$or` (cukup SALAH SATU sisi).
    Dokumen tanpa toko (tingkat Group) tidak pernah cocok untuk pengguna terbatas (fail-closed). `outlet_id` yang diminta
    di luar lingkup → daftar kosong (tidak pernah diperluas). Hanya lingkup AKSES pengguna; konteks brand request
    (`resolve_outlet_filter`) sengaja tidak ikut agar daftar pengguna Group tidak berubah (dokumen pusat tetap tampil)."""
    scope = scoped_outlet_ids(user)
    if outlet_id:
        ids = [outlet_id] if scope is None or outlet_id in scope else []
    elif scope is None:
        return None
    else:
        ids = scope
    fs = (fields,) if isinstance(fields, str) else tuple(fields)
    conds = [{f: {"$in": list(ids)}} for f in fs]
    return conds[0] if len(conds) == 1 else {"$or": conds}


def scoped_query(user: dict, base: Optional[dict] = None, fields: str | tuple[str, ...] = "outlet_id", *,
                 outlet_id: Optional[str] = None) -> dict:
    """Query daftar/ekspor/agregat + syarat lingkup toko dirangkai TERAKHIR lewat `$and` (P1-16 / S-09, S-23).

    Filter pemanggil (termasuk `outlet_id` dari query string) tidak bisa menimpa lingkup: keduanya harus cocok. Pengguna
    Group (izin '*', toko '*', atau daftar toko yang mencakup semua toko aktif) → `base` apa adanya."""
    q = dict(base or {})
    clause = scope_clause(user, fields, outlet_id)
    if clause is not None:
        q = {"$and": [q, clause]} if q else clause
    return q


def filter_in_scope(user: dict, rows: list[dict], fields: tuple[str, ...] = ("outlet_id",)) -> list[dict]:
    """Saring baris hasil (agregat per toko yang sudah jadi) ke lingkup pengguna; baris tanpa toko = tingkat Group."""
    if scoped_outlet_ids(user) is None:
        return rows
    return [r for r in rows if doc_in_scope(user, r, fields)]


async def load_scoped(coll: str, id_: str, user: dict, *, fields: tuple[str, ...] = ("outlet_id",),
                      label: str = "Dokumen", id_field: str = "id", include_deleted: bool = False,
                      projection: Optional[dict] = None) -> dict:
    """Satu fungsi baca per-id yang menegakkan lingkup toko (S-09 / R6-02): dokumen di luar lingkup = 404."""
    q: dict = {id_field: id_}
    if not include_deleted:
        q["deleted_at"] = None
    doc = await get_db()[coll].find_one(q, projection if projection is not None else {"_id": 0})
    return ensure_doc_scope(user, doc, fields, label)
