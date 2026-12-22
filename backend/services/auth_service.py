"""Auth service: register, login, refresh, logout, change pwd.

Audit data 2026-12-12 (P1-8):
- S-13 / R3-07: hitungan gagal login ATOMIK (`$inc` + kunci bersyarat) — dulu baca-ubah-tulis, sehingga 20 percobaan
  paralel hanya terhitung 1 dan lockout 5× tidak pernah terpicu. Ganti sandi dengan sandi lama salah ikut dihitung.
- S-14 / R3-08: verifikasi/hash bcrypt lewat thread pool (`core.security.run_hash`), tidak membekukan event loop.
- S-15 / R3-09: token akses pendek (15 mnt) berklaim `tv` (versi token pengguna) + `sid` (sesi = keluarga refresh
  token). Logout mencabut sesinya (token akses lama 401), ganti/reset sandi & penonaktifan menaikkan `token_version`
  (semua sesi lama 401), pemakaian ulang refresh token yang sudah dirotasi mencabut seluruh keluarganya.
- S-19 / R3-13: login gagal & pemakaian ulang refresh token tercatat di audit_log.

2FA TOTP (`services/mfa_service.py`): sandi benar + 2FA aktif → `login` tidak membuat sesi, mengembalikan
`{mfa_required, mfa_token}`; sesi baru dibuat `verify_mfa_login` setelah kode 6 digit / kode pemulihan lolos. Hitungan
gagal login TIDAK direset sebelum faktor kedua lolos; kode salah ikut menambah hitungan (lockout yang sama).
Pengguna yang wajib 2FA (MFA_REQUIRED_ROLES) tetapi belum enrol mendapat token akses berklaim `mfa_enroll`
(`issue_session`) — hanya /api/auth/* yang dilayani sampai enrol.
"""
import hashlib
import re
import uuid
from datetime import datetime, timedelta, timezone

from pymongo import ReturnDocument

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.exceptions import (
    NotFoundError,
    UnauthorizedError,
    ValidationError,
)
from core.security import (
    MFA_ENROLL_CLAIM,
    REVOKED_SIDS_KEEP,
    USER_PRIVATE_FIELDS,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
    get_user_permissions,
    is_active_user,
    run_hash,
    session_claims,
    token_revoked,
    dummy_password_hash,
)
from core.validators import validate_password_strength
from services import mfa_service

LOCK_THRESHOLD = 5          # gagal berturut-turut sebelum akun dikunci
LOCK_MINUTES = 15
# Tab browser lain yang merotasi refresh cookie yang sama beberapa detik sebelumnya = balapan wajar, bukan pencurian
# (cookie baru sudah dipasang respons tab pemenang). Hanya untuk mode cookie; klien API (token di body) tanpa toleransi.
REFRESH_RACE_GRACE_SEC = 30


class RefreshRotatedElsewhere(UnauthorizedError):
    """Refresh cookie baru saja dirotasi request lain (tab lain) — sesi tetap sah, cookie baru sudah terpasang."""

    def __init__(self):
        super().__init__("Sesi sudah diperbarui oleh tab lain", code="REFRESH_ROTATED")


async def _user_to_safe_dict(user: dict) -> dict:
    """Strip sensitive fields & include effective permissions."""
    safe = serialize(user)
    for f in USER_PRIVATE_FIELDS:
        safe.pop(f, None)
    perms = await get_user_permissions(user)
    safe["permissions"] = sorted(list(perms))
    return safe


DEMO_EMAIL = "admin@fnbgroup.id"
DEMO_PASSWORD = "Demo@2026"
DEMO_EMAIL_DOMAIN = "@fnbgroup.id"   # semua akun seed demo (seed/seed_demo.py)
DEMO_CHECK_MAX = 30
_demo_cache: dict = {"at": 0.0, "value": False}


async def demo_accounts_active() -> bool:
    """True bila ADA akun demo bawaan (domain demo) yang aktif dan masih memakai password publik.

    S-30 / R3-20: dulu hanya admin yang diperiksa — instalasi yang mengganti password admin saja tetap menyimpan akun demo
    lain berpassword publik tanpa tanda apa pun. Verifikasi bcrypt mahal → admin dulu, berhenti di kecocokan pertama,
    maks. `DEMO_CHECK_MAX` akun; hasil di-cache 60 dtk (10 mnt bila tidak ada lagi — password acak tidak kembali sendiri)."""
    import time
    ttl = 60 if _demo_cache["value"] else 600
    if _demo_cache["at"] and time.monotonic() - _demo_cache["at"] < ttl:
        return _demo_cache["value"]
    rows = await get_db().users.find(
        {"email": {"$regex": f"{re.escape(DEMO_EMAIL_DOMAIN)}$"}, "deleted_at": None, "status": "active"},
        {"_id": 0, "email": 1, "password_hash": 1}).to_list(DEMO_CHECK_MAX)
    rows.sort(key=lambda u: (u.get("email") != DEMO_EMAIL, str(u.get("email"))))
    value = False
    for u in rows:
        if await run_hash(verify_password, DEMO_PASSWORD, u.get("password_hash") or ""):
            value = True
            break
    _demo_cache.update(at=time.monotonic(), value=value)
    return value


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _lock_active(user: dict) -> tuple[bool, bool]:
    """(terkunci_sekarang, kunci_lama_sudah_lewat)."""
    locked_until = user.get("locked_until")
    if not locked_until:
        return False, False
    try:
        if datetime.fromisoformat(str(locked_until)) > _now():
            return True, False
        return False, True   # SEC-12: counter restarts after lockout window
    except (TypeError, ValueError):
        return False, False


def lock_state(user: dict) -> tuple[bool, bool]:
    """(terkunci_sekarang, kunci_lama_sudah_lewat) — dipakai juga verifikasi 2FA (`mfa_service`)."""
    return _lock_active(user)


def account_locked_error() -> UnauthorizedError:
    """Akun terkunci setelah sandi/kode terbukti diketahui (langkah 2FA, konfirmasi pemilik) — boleh disebutkan."""
    return UnauthorizedError(f"Terlalu banyak percobaan gagal — login dikunci {LOCK_MINUTES} menit. Coba lagi nanti.",
                             code="ACCOUNT_LOCKED")


async def register_failed_attempt(user: dict, lock_expired: bool) -> int:
    return await _register_failed_attempt(user, lock_expired)


async def _register_failed_attempt(user: dict, lock_expired: bool) -> int:
    """S-13: tambah hitungan gagal secara atomik; kunci akun bila mencapai ambang. Return hitungan baru."""
    db = get_db()
    uid = user["id"]
    if lock_expired:
        # jendela kunci lama sudah lewat → hitungan mulai lagi dari 0 (sekali saja: bersyarat pada kunci lama)
        await db.users.update_one({"id": uid, "locked_until": user.get("locked_until")},
                                  {"$set": {"failed_login_count": 0, "locked_until": None}})
    doc = await db.users.find_one_and_update({"id": uid}, {"$inc": {"failed_login_count": 1}},
                                             projection={"_id": 0, "failed_login_count": 1},
                                             return_document=ReturnDocument.AFTER)
    count = int((doc or {}).get("failed_login_count") or 0)
    if count >= LOCK_THRESHOLD:
        now = _now()
        await db.users.update_one(
            {"id": uid, "$or": [{"locked_until": None}, {"locked_until": {"$lte": now.isoformat()}}]},
            {"$set": {"locked_until": (now + timedelta(minutes=LOCK_MINUTES)).isoformat()}})
    return count


def _email_ref(email: str) -> str:
    """Rujukan email untuk audit login gagal tanpa menyimpan alamatnya (PII)."""
    return hashlib.sha256(email.encode("utf-8")).hexdigest()[:16]


async def _audit_login_failed(email: str, user: dict | None, reason: str, ip: str | None) -> None:
    try:
        await audit_log(user_id=(user or {}).get("id"), entity_type="auth", entity_id=(user or {}).get("id") or "-",
                        action="login_failed", after={"reason": reason, "email_ref": _email_ref(email), "ip": ip})
    except Exception:  # noqa: BLE001 — audit tidak boleh menggagalkan respons 401
        pass


async def _issue_session(user: dict, *, family: str | None = None, parent_jti: str | None = None) -> tuple[dict, str]:
    """Token akses + refresh baru untuk satu sesi (keluarga refresh token = `sid`). Return (token, jti refresh).

    Kebijakan 2FA dievaluasi tiap token akses dibuat (login, refresh, ganti sandi): wajib tetapi belum enrol → klaim
    `mfa_enroll` (sesi dibatasi ke /api/auth/*); `mfa_enroll_required` ikut di hasil untuk klien."""
    sid = family or str(uuid.uuid4())
    claims = session_claims(user, sid)
    enroll = await mfa_service.enroll_required(user)
    extra = {MFA_ENROLL_CLAIM: True} if enroll else {}
    access = create_access_token(user["id"], {"email": user["email"], "name": user.get("full_name"), **claims, **extra})
    refresh, jti, exp = create_refresh_token(user["id"], claims)
    await get_db().refresh_tokens.insert_one({
        "id": str(uuid.uuid4()), "jti": jti, "family": sid, "parent_jti": parent_jti, "user_id": user["id"],
        "expires_at": exp,  # SEC-16: datetime so the TTL index applies
        "created_at": _now().isoformat(),
        "revoked_at": None,
    })
    return {"access_token": access, "refresh_token": refresh, "token_type": "bearer", "mfa_enroll_required": enroll}, jti


async def issue_session(user: dict) -> dict:
    """Sesi baru (keluarga refresh token baru) — dipakai `mfa_service` setelah enrol/nonaktif 2FA."""
    session, _jti = await _issue_session(user)
    return session


# S-27 / R3-16 (CWE-204): SATU jawaban untuk semua penolakan login — email tak dikenal, sandi salah, akun terkunci,
# akun nonaktif. Dulu `ACCOUNT_LOCKED`/`USER_DISABLED` dan waktu respons (tanpa bcrypt untuk email tak dikenal; akun
# terkunci ditolak sebelum bcrypt) membedakan email yang terdaftar. Alasan sebenarnya tetap tercatat di audit_log.
INVALID_LOGIN_MESSAGE = (f"Email atau password salah. Setelah {LOCK_THRESHOLD} kali gagal berturut-turut, "
                         f"login dikunci {LOCK_MINUTES} menit.")


def _invalid_login() -> UnauthorizedError:
    return UnauthorizedError(INVALID_LOGIN_MESSAGE, code="INVALID_CREDENTIALS")


async def login(email: str, password: str, *, ip: str | None = None) -> dict:
    db = get_db()
    email_lc = (email or "").lower().strip()
    user = await db.users.find_one({"email": email_lc, "deleted_at": None})
    # S-14: thread pool; S-27: bcrypt SELALU dijalankan (akun tak dikenal → hash dummy) sebelum keputusan apa pun
    stored_hash = (user or {}).get("password_hash") or await dummy_password_hash()
    hash_ok = bool(await run_hash(verify_password, password or "", stored_hash))   # jangan short-circuit
    password_ok = bool(user) and hash_ok
    if not user:
        await _audit_login_failed(email_lc, None, "unknown_email", ip)
        raise _invalid_login()
    locked, lock_expired = _lock_active(user)
    if locked:
        await _audit_login_failed(email_lc, user, "locked", ip)
        raise _invalid_login()
    if not password_ok:
        await _register_failed_attempt(user, lock_expired)
        await _audit_login_failed(email_lc, user, "bad_password", ip)
        raise _invalid_login()
    if not is_active_user(user):   # S-12: satu definisi pengguna aktif (core.security)
        await _audit_login_failed(email_lc, user, "disabled", ip)
        raise _invalid_login()

    if user.get("mfa_enabled"):
        # 2FA: sandi benar, faktor kedua belum — tanpa sesi/cookie dan TANPA reset hitungan gagal (penebak kode yang
        # tahu sandi tidak boleh "mengisi ulang" jatah percobaan dengan login ulang). Lanjut: POST /auth/mfa/verify.
        challenge = await mfa_service.start_challenge(user)
        return {"mfa_required": True, **challenge, "methods": ["totp", "recovery_code"]}
    return await _complete_login(user, email_lc, ip, method="password")


async def _complete_login(user: dict, email_lc: str, ip: str | None, *, method: str) -> dict:
    """Langkah akhir login (sandi saja, atau sandi + 2FA): reset hitungan gagal bersyarat, sesi baru, audit."""
    db = get_db()
    # Reset hitungan gagal — bersyarat: bila percobaan paralel lain sudah mengunci akun selama bcrypt berjalan,
    # sandi benar pun ditolak (S-13: penebakan paralel tidak boleh lolos lewat percobaan yang kebetulan benar).
    now_iso = _now().isoformat()
    res = await db.users.update_one(
        {"id": user["id"], "$or": [{"locked_until": None}, {"locked_until": {"$lte": now_iso}}]},
        {"$set": {"last_login_at": now_iso, "failed_login_count": 0, "locked_until": None}},
    )
    if not res.matched_count:
        await _audit_login_failed(email_lc, user, "locked", ip)
        raise _invalid_login()

    session, _jti = await _issue_session(user)
    after = {"ip": ip} if ip else {}
    if method != "password":
        after["mfa"] = method
    await audit_log(user_id=user["id"], entity_type="auth", entity_id=user["id"], action="login",
                    after=after or None)
    safe = await _user_to_safe_dict(user)
    safe["mfa_enroll_required"] = bool(session.get("mfa_enroll_required"))
    return {**session, "user": safe}


MFA_INVALID_MESSAGE = (f"Kode salah atau sudah dipakai. Setelah {LOCK_THRESHOLD} kali gagal berturut-turut, "
                       f"login dikunci {LOCK_MINUTES} menit.")


async def verify_mfa_login(mfa_token: str, *, code: str | None = None, recovery_code: str | None = None,
                           ip: str | None = None) -> dict:
    """Langkah 2 login: token sementara (sekali pakai, ±5 mnt) + kode TOTP / kode pemulihan → sesi seperti login biasa.

    Kode salah / dipakai ulang → percobaan gagal (lockout login yang sama) + audit `mfa_verify_failed`; kode pemulihan
    yang dipakai → audit `mfa_recovery_used` (sisa kode)."""
    if not (code or recovery_code):
        raise ValidationError("Isi kode 6 digit dari aplikasi autentikator atau kode pemulihan", field="code")
    payload = mfa_service.decode_challenge(mfa_token)
    db = get_db()
    user = await db.users.find_one({"id": payload["sub"], "deleted_at": None})
    if not is_active_user(user) or token_revoked(payload, user) or not user.get("mfa_enabled") \
            or payload["jti"] not in (user.get("mfa_challenges") or []):
        raise mfa_service.invalid_challenge()
    email_lc = str(user.get("email") or "").lower()
    locked, lock_expired = _lock_active(user)
    if locked:
        await _audit_login_failed(email_lc, user, "locked_mfa", ip)
        raise account_locked_error()
    method, reason = await mfa_service.consume_login_factor(user, payload["jti"], code=code,
                                                            recovery_code=recovery_code)
    if not method:
        if reason == "token":
            raise mfa_service.invalid_challenge()
        await _register_failed_attempt(user, lock_expired)
        try:
            await audit_log(user_id=user["id"], entity_type="auth", entity_id=user["id"], action="mfa_verify_failed",
                            after={"reason": reason, "ip": ip})
        except Exception:  # noqa: BLE001 — audit tidak boleh menggagalkan respons 401
            pass
        raise UnauthorizedError(MFA_INVALID_MESSAGE, code="MFA_INVALID_CODE")
    if method == "recovery_code":
        await audit_log(user_id=user["id"], entity_type="auth", entity_id=user["id"], action="mfa_recovery_used",
                        after={"context": "login", "remaining": await mfa_service.recovery_left(user["id"]), "ip": ip})
    try:
        return await _complete_login(user, email_lc, ip, method=method)
    except UnauthorizedError:
        raise account_locked_error()


async def refresh_session(refresh_token: str, *, race_grace: bool = False) -> dict:
    """A13 fix: SEC-011 — Refresh token rotation.
    Setiap /refresh menghasilkan refresh_token baru (JTI baru, keluarga/sesi sama), lama di-revoke.
    S-15: refresh token yang sudah dirotasi lalu dipakai lagi = indikasi pencurian → seluruh keluarga dicabut
    (termasuk penerusnya) dan token akses sesi itu ditolak. `race_grace` (mode cookie): pemakaian ulang dalam
    `REFRESH_RACE_GRACE_SEC` detik dianggap balapan antar-tab → `RefreshRotatedElsewhere`, tanpa pencabutan.
    """
    db = get_db()
    payload = decode_token(refresh_token)
    if payload.get("type") != "refresh":
        raise UnauthorizedError("Wrong token type")
    jti = payload.get("jti")
    user = await db.users.find_one({"id": payload.get("sub"), "deleted_at": None})
    if not is_active_user(user):
        raise UnauthorizedError("User not found or disabled")
    if token_revoked(payload, user):
        raise UnauthorizedError("Sesi sudah berakhir — silakan login ulang", code="TOKEN_REVOKED")
    # SEC-12: atomic claim-and-revoke (concurrent refresh with the same token → only one wins)
    now = _now()
    claimed = await db.refresh_tokens.find_one_and_update(
        {"jti": jti, "revoked_at": None},
        {"$set": {"revoked_at": now.isoformat(), "revoked_reason": "rotated"}},
        projection={"_id": 0},
    )
    if not claimed:
        old = await db.refresh_tokens.find_one({"jti": jti}, {"_id": 0})
        if old and old.get("revoked_reason") == "rotated":
            try:
                age = (now - datetime.fromisoformat(str(old.get("revoked_at")))).total_seconds()
            except (TypeError, ValueError):
                age = None
            if race_grace and age is not None and 0 <= age <= REFRESH_RACE_GRACE_SEC:
                raise RefreshRotatedElsewhere()
            await _revoke_family(user["id"], old.get("family") or jti, reason="reuse")
            try:
                await audit_log(user_id=user["id"], entity_type="auth", entity_id=user["id"], action="refresh_reuse",
                                after={"family": old.get("family") or jti})
            except Exception:  # noqa: BLE001
                pass
        raise UnauthorizedError("Refresh token revoked", code="REFRESH_REVOKED")

    family = claimed.get("family") or payload.get("sid") or jti
    session, new_jti = await _issue_session(user, family=family, parent_jti=jti)
    await db.refresh_tokens.update_one({"jti": jti}, {"$set": {"replaced_by": new_jti}})
    return session


async def _revoke_family(user_id: str, family: str, *, reason: str) -> None:
    """Cabut seluruh keluarga refresh token (satu sesi login) + tolak token akses sesi itu."""
    db = get_db()
    now_iso = _now().isoformat()
    await db.refresh_tokens.update_many(
        {"user_id": user_id, "revoked_at": None, "$or": [{"family": family}, {"jti": family}]},
        {"$set": {"revoked_at": now_iso, "revoked_reason": reason}},
    )
    await db.users.update_one({"id": user_id},
                              {"$push": {"revoked_sids": {"$each": [family], "$slice": -REVOKED_SIDS_KEEP}}})


async def logout(user_id: str, refresh_token: str | None = None, *, session_id: str | None = None) -> None:
    """Akhiri sesi ini: keluarga refresh token dicabut dan token akses sesi ini langsung ditolak (S-15)."""
    db = get_db()
    families: set[str] = set()
    if session_id:
        families.add(session_id)
    if refresh_token:
        try:
            payload = decode_token(refresh_token)
            jti = payload.get("jti")
            if jti and payload.get("sub") == user_id:
                doc = await db.refresh_tokens.find_one({"jti": jti, "user_id": user_id}, {"_id": 0, "family": 1})
                families.add((doc or {}).get("family") or payload.get("sid") or jti)
        except Exception:  # noqa: BLE001
            pass
    for fam in families:
        await _revoke_family(user_id, fam, reason="logout")
    await audit_log(user_id=user_id, entity_type="auth", entity_id=user_id, action="logout")


async def change_password(user_id: str, old_password: str, new_password: str) -> dict:
    """Ganti sandi sendiri. Sesi lain dicabut (token_version naik); sesi ini diganti token baru (dikembalikan)."""
    # A10 fix: SEC-006 — Gunakan password strength validator
    validate_password_strength(new_password, field="new_password")
    db = get_db()
    user = await db.users.find_one({"id": user_id, "deleted_at": None})
    if not user:
        raise NotFoundError("User")
    locked, lock_expired = _lock_active(user)
    if locked:
        raise UnauthorizedError("Akun terkunci sementara, coba lagi nanti", code="ACCOUNT_LOCKED")
    if not await run_hash(verify_password, old_password, user.get("password_hash", "")):
        # R3-08: menebak sandi lama lewat sesi curian ikut dibatasi lockout yang sama dengan login
        await _register_failed_attempt(user, lock_expired)
        raise UnauthorizedError("Password lama salah", code="INVALID_CREDENTIALS")
    new_hash = await run_hash(hash_password, new_password)
    await db.users.update_one(
        {"id": user_id},
        {"$set": {"password_hash": new_hash, "failed_login_count": 0, "locked_until": None,
                  "updated_at": _now().isoformat()}},
    )
    await audit_log(user_id=user_id, entity_type="user", entity_id=user_id,
                    action="change_password")
    await revoke_user_sessions(user_id)  # SEC-12 + S-15: semua sesi (termasuk token akses) lama berakhir
    fresh = await db.users.find_one({"id": user_id, "deleted_at": None})
    session, _jti = await _issue_session(fresh or user)
    return session


async def me(user: dict) -> dict:
    return await _user_to_safe_dict(user)


async def revoke_all_refresh_tokens(user_id: str) -> None:
    """SEC-12: invalidate every session of a user (password change/reset, disable)."""
    await get_db().refresh_tokens.update_many(
        {"user_id": user_id, "revoked_at": None},
        {"$set": {"revoked_at": _now().isoformat(), "revoked_reason": "revoked"}},
    )


async def revoke_user_sessions(user_id: str) -> None:
    """S-15: akhiri SEMUA sesi pengguna — refresh token dicabut & `token_version` naik (token akses lama 401)."""
    await get_db().users.update_one({"id": user_id}, {"$inc": {"token_version": 1}})
    await revoke_all_refresh_tokens(user_id)
