"""Verifikasi 2 langkah (2FA) TOTP untuk login staf — RFC 6238 (`core/totp.py`), tanpa dependensi baru.

Alur:
- Enrol: `setup` membuat rahasia baru (disimpan TERENKRIPSI `core.secrets.encrypt` sebagai `mfa_pending_secret`, umur
  `PENDING_MINUTES`) + URI `otpauth://` untuk QR → `enable(code, password)` memverifikasi SANDI akun (token akses curian
  tidak boleh cukup untuk memasang autentikator penyerang) lalu kode dari aplikasi autentikator, memindah
  rahasia ke `mfa_secret`, membuat `RECOVERY_CODE_COUNT` kode pemulihan sekali pakai (ditampilkan SEKALI; yang disimpan
  hanya HMAC berkunci turunan kunci enkripsi, `core.secrets.derive_key`), lalu mencabut sesi lain (sesi ini diganti baru).
- Login: sandi benar + 2FA aktif → `auth_service.login` TIDAK membuat sesi/cookie; ia memanggil `start_challenge` →
  token sementara bertanda tangan (JWT `type=mfa`, `MFA_TOKEN_MINUTES` menit, `jti` dicatat di `users.mfa_challenges`)
  → `auth_service.verify_mfa_login` + `consume_login_factor`: kode TOTP (±1 langkah 30 dtk) atau kode pemulihan.
  Pemakaian token & kode ATOMIK dalam satu `update_one` bersyarat: token sekali pakai (`$pull` jti), kode TOTP hanya
  diterima bila langkahnya > `mfa_last_step` (replay ditolak), kode pemulihan `$pull` dari daftar hash (sekali pakai).
  Kode salah = percobaan gagal pada penghitung lockout login yang sama (`failed_login_count` → kunci 15 menit); hitungan
  TIDAK direset saat sandi benar selama faktor kedua belum lolos (penebak tidak bisa "mengisi ulang" jatah lewat sandi).
- Kebijakan: setting `MFA_REQUIRED_ROLES` (kode/nama peran dipisah koma, `*` = semua staf; bawaan KOSONG = tidak memaksa).
  Pengguna peran itu yang belum enrol tetap bisa login, tetapi token aksesnya membawa klaim `mfa_enroll`
  (`core.security.MFA_ENROLL_CLAIM`): hanya /api/auth/* yang dilayani sampai enrol.
- Admin: `user_admin_service.reset_mfa` (izin `admin.user.mfa_reset`, bukan akun sendiri, sasaran berhak lebih sempit)
  → `clear` + semua sesi sasaran dicabut.

Bot WA/Telegram dan agen AI tidak login lewat sandi (tautan + PIN / token internal) → tidak terdampak.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import datetime, timedelta

import jwt

from core import totp
from core.audit import log as audit_log
from core.config import settings
from core.db import get_db
from core.exceptions import ConflictError, UnauthorizedError, ValidationError
from core.secrets import decrypt, derive_key, encrypt
from core.security import MFA_PRIVATE_FIELDS, token_version
from core.clock import now_utc as _now

logger = logging.getLogger("aurora.mfa")

SETTING_KEY = "MFA_REQUIRED_ROLES"
MFA_TOKEN_MINUTES = 5
PENDING_MINUTES = 30
RECOVERY_CODE_COUNT = 10
MAX_PENDING_CHALLENGES = 5
DEFAULT_ISSUER = "FnB Group ERP"
# Tanpa huruf/angka mirip (I/1, O/0) — 10 karakter × 5 bit = 50 bit per kode, ditampilkan "XXXXX-XXXXX".
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_RECOVERY_LEN = 10


# ───────────────────────────── kebijakan ─────────────────────────────

async def required_roles() -> set[str]:
    """Kode/nama peran (huruf besar) yang wajib 2FA dari setting `MFA_REQUIRED_ROLES` (DB > env). Kosong = tidak ada."""
    from core.runtime_config import get_setting
    raw = await get_setting(SETTING_KEY) or ""
    return {r.strip().upper() for r in raw.replace(";", ",").split(",") if r.strip()}


async def _role_index() -> dict[str, str]:
    """Kode & nama peran aktif (huruf besar) → kode peran (nama bila peran lama tanpa kode)."""
    out: dict[str, str] = {}
    async for r in get_db().roles.find({"deleted_at": None}, {"_id": 0, "code": 1, "name": 1}):
        ref = str(r.get("code") or r.get("name") or "").strip().upper()
        out.update({str(v).strip().upper(): ref for v in (r.get("name"), r.get("code")) if v})
    return out


async def normalize_required_roles(value: str) -> str:
    """Nilai `MFA_REQUIRED_ROLES` dari layar pengaturan → daftar KODE peran dipisah koma; peran tak dikenal ditolak.

    Dulu salah ketik (`SUPERADMIN`, pemisah `|`) tersimpan tanpa galat dan 2FA diam-diam tidak pernah dipaksakan. Nama
    peran diubah menjadi kodenya: nama bisa diganti di layar Peran, kode tidak."""
    wanted = [r.strip().upper() for r in str(value or "").replace(";", ",").split(",") if r.strip()]
    if not wanted or "*" in wanted:
        return "*" if wanted else ""
    known = await _role_index()
    unknown = [r for r in wanted if r not in known]
    if unknown:
        raise ValidationError(f"Peran tidak dikenal: {', '.join(unknown[:5])}. Pisahkan dengan koma; kode yang ada: "
                              f"{', '.join(sorted(set(known.values())))}", code="MFA_ROLE_UNKNOWN", field="value")
    return ",".join(dict.fromkeys(known[r] for r in wanted))


async def check_policy_on_startup() -> list[str]:
    """Peran di `MFA_REQUIRED_ROLES` (DB > env) yang tidak ada → log error (kebijakan untuk peran itu TIDAK berlaku).

    Nilai env tidak melewati `normalize_required_roles`. Database tanpa peran (instalasi baru) dilewati."""
    wanted = await required_roles() - {"*"}
    known = await _role_index() if wanted else {}
    unknown = sorted(r for r in wanted if r not in known) if known else []
    if unknown:
        logger.error("MFA_REQUIRED_ROLES memuat peran tak dikenal: %s — 2FA TIDAK dipaksakan untuk peran itu. "
                     "Perbaiki di Admin › Integrations atau .env (kode yang ada: %s)",
                     ", ".join(unknown), ", ".join(sorted(set(known.values()))))
    return unknown


async def required_by_policy(user: dict) -> bool:
    roles = await required_roles()
    if not roles:
        return False
    if "*" in roles:
        return True
    ids = [r for r in (user.get("role_ids") or []) if r]
    if not ids:
        return False
    names: set[str] = set()
    async for r in get_db().roles.find({"id": {"$in": ids}, "deleted_at": None}, {"_id": 0, "code": 1, "name": 1}):
        names.update(str(v).strip().upper() for v in (r.get("code"), r.get("name")) if v)
    return bool(names & roles)


async def enroll_required(user: dict) -> bool:
    """True = pengguna wajib 2FA (kebijakan) tetapi belum mengaktifkannya → sesi dibatasi ke enrol."""
    if not user or user.get("mfa_enabled"):
        return False
    return await required_by_policy(user)


# ───────────────────────────── kode pemulihan ─────────────────────────────

def _normalize_recovery(code: str | None) -> str:
    return "".join(ch for ch in str(code or "").upper() if ch.isalnum())


def recovery_hash(user_id: str, code: str | None) -> str:
    """HMAC-SHA256 berkunci (turunan kunci enkripsi server) atas id pengguna + kode ternormalisasi."""
    msg = f"{user_id}:{_normalize_recovery(code)}".encode("utf-8")
    return hmac.new(derive_key("mfa-recovery"), msg, hashlib.sha256).hexdigest()


def new_recovery_codes(n: int = RECOVERY_CODE_COUNT) -> list[str]:
    out = []
    for _ in range(n):
        raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(_RECOVERY_LEN))
        out.append(f"{raw[:5]}-{raw[5:]}")
    return out


# ───────────────────────────── token sementara (langkah 2 login) ─────────────────────────────

async def start_challenge(user: dict) -> dict:
    """Token sementara bertanda tangan untuk langkah kode; `jti` dicatat (maks. `MAX_PENDING_CHALLENGES` terakhir)."""
    now = _now()
    jti = uuid.uuid4().hex
    payload = {"sub": user["id"], "type": "mfa", "jti": jti, "tv": token_version(user),
               "iat": int(now.timestamp()), "exp": int((now + timedelta(minutes=MFA_TOKEN_MINUTES)).timestamp())}
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    await get_db().users.update_one(
        {"id": user["id"]}, {"$push": {"mfa_challenges": {"$each": [jti], "$slice": -MAX_PENDING_CHALLENGES}}})
    return {"mfa_token": token, "expires_in": MFA_TOKEN_MINUTES * 60}


def decode_challenge(token: str) -> dict:
    try:
        payload = jwt.decode(token or "", settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except jwt.ExpiredSignatureError as e:
        raise UnauthorizedError("Waktu verifikasi 2FA habis — silakan login ulang", code="MFA_TOKEN_EXPIRED") from e
    except jwt.InvalidTokenError as e:
        raise invalid_challenge() from e
    if payload.get("type") != "mfa" or not payload.get("sub") or not payload.get("jti"):
        raise invalid_challenge()
    return payload


def invalid_challenge() -> UnauthorizedError:
    return UnauthorizedError("Sesi verifikasi 2FA tidak berlaku (sudah dipakai atau diganti) — silakan login ulang",
                             code="MFA_TOKEN_INVALID")


async def _challenge_alive(user_id: str, jti: str) -> bool:
    return bool(await get_db().users.count_documents({"id": user_id, "mfa_challenges": jti}))


async def consume_login_factor(user: dict, jti: str, *, code: str | None = None,
                               recovery_code: str | None = None) -> tuple[str | None, str | None]:
    """Pakai token sementara + faktor kedua secara ATOMIK. → (metode, None) bila lolos; (None, alasan) bila gagal:
    `token` (token sudah dipakai/diganti — bukan percobaan kode), `bad_code`, `replay`, `bad_recovery`."""
    db = get_db()
    uid = user["id"]
    if recovery_code:
        h = recovery_hash(uid, recovery_code)
        res = await db.users.update_one({"id": uid, "mfa_challenges": jti, "mfa_recovery_hashes": h},
                                        {"$pull": {"mfa_challenges": jti, "mfa_recovery_hashes": h}})
        if res.modified_count:
            return "recovery_code", None
        return None, ("bad_recovery" if await _challenge_alive(uid, jti) else "token")
    secret = decrypt(user.get("mfa_secret") or "") or ""
    step = totp.verify_step(secret, code) if secret else None
    if step is None:
        return None, "bad_code"
    res = await db.users.update_one(
        {"id": uid, "mfa_challenges": jti, "$or": [{"mfa_last_step": None}, {"mfa_last_step": {"$lt": step}}]},
        {"$pull": {"mfa_challenges": jti}, "$set": {"mfa_last_step": step}})
    if res.modified_count:
        return "totp", None
    return None, ("replay" if await _challenge_alive(uid, jti) else "token")


async def recovery_left(user_id: str) -> int:
    doc = await get_db().users.find_one({"id": user_id}, {"_id": 0, "mfa_recovery_hashes": 1})
    return len((doc or {}).get("mfa_recovery_hashes") or [])


# ───────────────────────────── enrol / status / nonaktif (pengguna sendiri) ─────────────────────────────

async def _issuer() -> str:
    from core.runtime_config import get_setting
    name = (await get_setting("APP_NAME") or "").strip()
    return (name or DEFAULT_ISSUER).replace(":", " ")[:60]


async def _load(user_id: str) -> dict:
    u = await get_db().users.find_one({"id": user_id, "deleted_at": None})
    if not u:
        raise UnauthorizedError("Pengguna tidak ditemukan")
    return u


def _pending_expired(at: str | None) -> bool:
    try:
        return _now() - datetime.fromisoformat(str(at)) > timedelta(minutes=PENDING_MINUTES)
    except (TypeError, ValueError):
        return True


async def status(user: dict, *, enroll_session: bool = False) -> dict:
    u = await _load(user["id"])
    return {
        "enabled": bool(u.get("mfa_enabled")),
        "enabled_at": u.get("mfa_enabled_at"),
        "recovery_codes_left": len(u.get("mfa_recovery_hashes") or []) if u.get("mfa_enabled") else 0,
        "pending_setup": bool(u.get("mfa_pending_secret")) and not _pending_expired(u.get("mfa_pending_at")),
        "required_by_policy": await required_by_policy(u),
        "enroll_required": bool(enroll_session),
        "digits": totp.DIGITS, "period": totp.PERIOD,
    }


async def setup(user: dict) -> dict:
    """Rahasia TOTP baru (pending) + URI otpauth untuk QR. Mengganti rahasia pending sebelumnya."""
    u = await _load(user["id"])
    if u.get("mfa_enabled"):
        raise ConflictError("2FA sudah aktif. Untuk mengganti perangkat, nonaktifkan dulu lalu aktifkan lagi.",
                            code="MFA_ALREADY_ENABLED")
    secret = totp.generate_secret()
    res = await get_db().users.update_one(
        {"id": u["id"], "mfa_enabled": {"$ne": True}},
        {"$set": {"mfa_pending_secret": encrypt(secret), "mfa_pending_at": _now().isoformat()}})
    if not res.matched_count:
        raise ConflictError("2FA sudah aktif", code="MFA_ALREADY_ENABLED")
    issuer = await _issuer()
    account = u.get("email") or u["id"]
    await audit_log(user_id=u["id"], entity_type="auth", entity_id=u["id"], action="mfa_setup")
    return {"secret": secret, "secret_display": totp.format_secret(secret),
            "otpauth_uri": totp.provisioning_uri(secret, account, issuer), "issuer": issuer, "account": account,
            "algorithm": totp.ALGORITHM.upper(), "digits": totp.DIGITS, "period": totp.PERIOD,
            "expires_in": PENDING_MINUTES * 60}


async def enable(user: dict, code: str, *, password: str | None) -> dict:
    """Aktifkan 2FA bila sandi benar dan `code` cocok dengan rahasia pending → kode pemulihan (sekali tampil) + sesi baru.

    Sandi wajib (juga di alur wajib-enrol): tanpa itu token akses curian (±15 menit) bisa memasang autentikator milik
    penyerang, mendapat refresh token, dan mengunci pemilik akun. Sandi salah = percobaan gagal lockout login.
    Sesi lain pengguna (dibuat hanya dengan sandi) dicabut; sesi ini diganti token baru tanpa klaim `mfa_enroll`."""
    from services.auth_service import issue_session, revoke_user_sessions
    db = get_db()
    u = await _load(user["id"])
    if u.get("mfa_enabled"):
        raise ConflictError("2FA sudah aktif", code="MFA_ALREADY_ENABLED")
    stored = u.get("mfa_pending_secret")
    pending = decrypt(stored) if stored else None
    if not pending or _pending_expired(u.get("mfa_pending_at")):
        raise ValidationError("Aktivasi 2FA belum dimulai atau sudah kedaluwarsa — mulai ulang dan pindai QR baru",
                              code="MFA_SETUP_EXPIRED")
    if not password:
        raise ValidationError("Isi password akun Anda untuk mengaktifkan 2FA", field="password")
    await _verify_owner_factor(u, password=password, code=None, recovery_code=None, action="enable")
    step = totp.verify_step(pending, code)
    if step is None:
        raise ValidationError("Kode salah. Pastikan jam HP otomatis dan masukkan kode 6 digit yang sedang tampil.",
                              code="MFA_INVALID_CODE", field="code")
    codes = new_recovery_codes()
    now = _now().isoformat()
    res = await db.users.update_one(
        {"id": u["id"], "mfa_enabled": {"$ne": True}, "mfa_pending_secret": stored},
        {"$set": {"mfa_enabled": True, "mfa_secret": stored, "mfa_enabled_at": now, "mfa_last_step": step,
                  "mfa_recovery_hashes": [recovery_hash(u["id"], c) for c in codes], "mfa_recovery_generated_at": now,
                  "mfa_challenges": [], "updated_at": now},
         "$unset": {"mfa_pending_secret": "", "mfa_pending_at": ""}})
    if not res.modified_count:
        raise ConflictError("Aktivasi 2FA sedang diproses di tab/perangkat lain — muat ulang halaman",
                            code="MFA_ALREADY_ENABLED")
    await audit_log(user_id=u["id"], entity_type="auth", entity_id=u["id"], action="mfa_enable",
                    after={"recovery_code_count": RECOVERY_CODE_COUNT})
    await revoke_user_sessions(u["id"])
    session = await issue_session(await _load(u["id"]))
    return {"recovery_codes": codes, "session": session}


async def _verify_owner_factor(u: dict, *, password: str | None, code: str | None,
                               recovery_code: str | None, action: str) -> str:
    """Pemilik akun membuktikan diri (sandi / kode TOTP / kode pemulihan). Gagal = percobaan gagal lockout login."""
    from core.security import run_hash, verify_password
    from services.auth_service import account_locked_error, lock_state, register_failed_attempt
    locked, lock_expired = lock_state(u)
    if locked:
        raise account_locked_error()
    uid = u["id"]
    db = get_db()
    method, ok = None, False
    if password:
        method = "password"
        ok = bool(await run_hash(verify_password, password, u.get("password_hash") or ""))
        # S-13: tebakan paralel yang kebetulan benar setelah akun terkunci tetap ditolak (sama dengan login)
        if ok and not await db.users.count_documents({"id": uid, "$or": [
                {"locked_until": None}, {"locked_until": {"$lte": _now().isoformat()}}]}):
            raise account_locked_error()
    elif recovery_code:
        method = "recovery_code"
        h = recovery_hash(uid, recovery_code)
        ok = bool((await db.users.update_one({"id": uid, "mfa_recovery_hashes": h},
                                             {"$pull": {"mfa_recovery_hashes": h}})).modified_count)
    elif code:
        method = "totp"
        secret = decrypt(u.get("mfa_secret") or "") or ""
        step = totp.verify_step(secret, code) if secret else None
        if step is not None:
            ok = bool((await db.users.update_one(
                {"id": uid, "$or": [{"mfa_last_step": None}, {"mfa_last_step": {"$lt": step}}]},
                {"$set": {"mfa_last_step": step}})).modified_count)
    else:
        raise ValidationError("Isi password, kode 6 digit, atau kode pemulihan", field="code")
    if not ok:
        await register_failed_attempt(u, lock_expired)
        await audit_log(user_id=uid, entity_type="auth", entity_id=uid, action="mfa_verify_failed",
                        after={"reason": f"bad_{method}", "context": action})
        if method == "password":
            raise UnauthorizedError("Password salah", code="INVALID_CREDENTIALS")
        raise UnauthorizedError("Kode salah atau sudah dipakai", code="MFA_INVALID_CODE")
    if method == "recovery_code":
        await audit_log(user_id=uid, entity_type="auth", entity_id=uid, action="mfa_recovery_used",
                        after={"context": action, "remaining": await recovery_left(uid)})
    return method


async def disable(user: dict, *, password: str | None = None, code: str | None = None,
                  recovery_code: str | None = None) -> dict:
    """Nonaktifkan 2FA sendiri (konfirmasi sandi/kode). Sesi lain dicabut; sesi ini diganti baru — bila peran wajib 2FA,
    sesi baru langsung dibatasi ke enrol (`mfa_enroll_required`)."""
    from services.auth_service import issue_session, revoke_user_sessions
    u = await _load(user["id"])
    if not u.get("mfa_enabled"):
        raise ConflictError("2FA belum aktif", code="MFA_NOT_ENABLED")
    method = await _verify_owner_factor(u, password=password, code=code, recovery_code=recovery_code,
                                        action="disable")
    await clear(u["id"])
    await audit_log(user_id=u["id"], entity_type="auth", entity_id=u["id"], action="mfa_disable",
                    after={"method": method})
    await revoke_user_sessions(u["id"])
    session = await issue_session(await _load(u["id"]))
    return {"session": session, "mfa_enroll_required": bool(session.get("mfa_enroll_required"))}


async def regenerate_recovery_codes(user: dict, *, password: str | None = None, code: str | None = None) -> list[str]:
    """Kode pemulihan baru (yang lama tidak berlaku lagi) — konfirmasi sandi atau kode 6 digit."""
    u = await _load(user["id"])
    if not u.get("mfa_enabled"):
        raise ConflictError("2FA belum aktif", code="MFA_NOT_ENABLED")
    await _verify_owner_factor(u, password=password, code=code, recovery_code=None, action="regenerate_recovery")
    codes = new_recovery_codes()
    now = _now().isoformat()
    await get_db().users.update_one(
        {"id": u["id"], "mfa_enabled": True},
        {"$set": {"mfa_recovery_hashes": [recovery_hash(u["id"], c) for c in codes],
                  "mfa_recovery_generated_at": now, "updated_at": now}})
    await audit_log(user_id=u["id"], entity_type="auth", entity_id=u["id"], action="mfa_recovery_regenerated",
                    after={"recovery_code_count": RECOVERY_CODE_COUNT})
    return codes


async def clear(user_id: str) -> bool:
    """Hapus semua data 2FA pengguna (nonaktif sendiri / reset admin). Return: apakah sebelumnya aktif."""
    db = get_db()
    before = await db.users.find_one({"id": user_id}, {"_id": 0, "mfa_enabled": 1})
    now = _now().isoformat()
    await db.users.update_one(
        {"id": user_id},
        {"$set": {"mfa_enabled": False, "mfa_disabled_at": now, "updated_at": now},
         "$unset": {**{f: "" for f in MFA_PRIVATE_FIELDS}, "mfa_enabled_at": "", "mfa_recovery_generated_at": ""}})
    return bool((before or {}).get("mfa_enabled"))


async def emergency_reset(email: str, *, reason: str) -> dict | None:
    """Reset 2FA dari server (`python -m scripts.mfa_reset`): pelakunya pemegang akses server, bukan pengguna ERP, jadi
    tanpa `guard_target`. None = akun tidak ada; akun tanpa 2FA tidak diubah (sesinya tidak diputus)."""
    from services.auth_service import lock_state, revoke_user_sessions
    u = await get_db().users.find_one({"email": (email or "").strip().lower(), "deleted_at": None})
    if not u:
        return None
    enabled = bool(u.get("mfa_enabled"))
    if enabled:
        await clear(u["id"])
        await revoke_user_sessions(u["id"])
        await audit_log(user_id=None, entity_type="user", entity_id=u["id"], action="mfa_reset",
                        after={"was_enabled": True, "via": "server_cli"}, reason=(reason or "").strip()[:500] or None)
    return {"email": u.get("email"), "was_enabled": enabled,
            "locked_until": u.get("locked_until") if lock_state(u)[0] else None}
