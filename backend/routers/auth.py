"""/api/auth router."""
from fastapi import APIRouter, Body, Depends, Request, Response
from pydantic import BaseModel, EmailStr

from core.config import settings
from core.exceptions import UnauthorizedError, ok_envelope
from core.security import ACCESS_COOKIE, REFRESH_COOKIE, current_user
from models.auth_in import MfaEnableIn, MfaFactorIn, MfaVerifyIn
from services import auth_service, mfa_service

REFRESH_COOKIE_PATH = "/api/auth"


def _set_session_cookies(response: Response, data: dict) -> None:
    """FE-06: tokens live in httpOnly cookies (not readable by JS)."""
    response.set_cookie(ACCESS_COOKIE, data["access_token"], httponly=True, secure=settings.cookie_secure, samesite="lax",
                        max_age=settings.access_token_minutes * 60, path="/")
    response.set_cookie(REFRESH_COOKIE, data["refresh_token"], httponly=True, secure=settings.cookie_secure, samesite="lax",
                        max_age=settings.refresh_token_days * 86400, path=REFRESH_COOKIE_PATH)


def _clear_session_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/", secure=settings.cookie_secure, httponly=True, samesite="lax")
    response.delete_cookie(REFRESH_COOKIE, path=REFRESH_COOKIE_PATH, secure=settings.cookie_secure, httponly=True, samesite="lax")

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class RefreshIn(BaseModel):
    refresh_token: str | None = None


class ChangePwdIn(BaseModel):
    old_password: str
    new_password: str


@router.get("/login-options")
async def login_options():
    """Publik: apakah halaman login boleh menampilkan panel "Akun demo" — hanya bila akun demo bawaan masih memakai
    password publik Demo@2026 (data demo lokal). Instalasi produksi (tanpa akun demo / password sudah diacak) → false."""
    return ok_envelope({"demo_accounts": await auth_service.demo_accounts_active()})


@router.post("/login")
async def login(payload: LoginIn, request: Request, response: Response):
    """Langkah 1. 2FA aktif → `{mfa_required: true, mfa_token}` TANPA cookie sesi; lanjut `POST /auth/mfa/verify`."""
    from core.middleware import client_ip
    data = await auth_service.login(payload.email, payload.password, ip=client_ip(request))
    if data.get("mfa_required"):
        return ok_envelope(data)
    _set_session_cookies(response, data)
    return ok_envelope(data)  # body tokens kept for API/script clients; the web app ignores them


# ---------------- 2FA TOTP (services/mfa_service.py) ----------------
@router.post("/mfa/verify")
async def mfa_verify(payload: MfaVerifyIn, request: Request, response: Response):
    """Langkah 2 login: token sementara + kode 6 digit / kode pemulihan → cookie sesi seperti login biasa."""
    from core.middleware import client_ip
    data = await auth_service.verify_mfa_login(payload.mfa_token, code=payload.code,
                                               recovery_code=payload.recovery_code, ip=client_ip(request))
    _set_session_cookies(response, data)
    return ok_envelope(data)


@router.get("/mfa/status")
async def mfa_status(request: Request, user: dict = Depends(current_user)):
    return ok_envelope(await mfa_service.status(user, enroll_session=_enroll_session(request)))


@router.post("/mfa/setup")
async def mfa_setup(user: dict = Depends(current_user)):
    """Rahasia TOTP baru (belum aktif) + URI otpauth untuk QR — aktif setelah `POST /mfa/enable` dengan kode benar."""
    return ok_envelope(await mfa_service.setup(user))


@router.post("/mfa/enable")
async def mfa_enable(payload: MfaEnableIn, response: Response, user: dict = Depends(current_user)):
    """Aktifkan 2FA (password + kode) → 10 kode pemulihan (sekali tampil). Sesi lain berakhir; sesi ini diganti baru."""
    out = await mfa_service.enable(user, payload.code, password=payload.password)
    _set_session_cookies(response, out["session"])
    return ok_envelope({"enabled": True, "recovery_codes": out["recovery_codes"], **out["session"]})


@router.post("/mfa/disable")
async def mfa_disable(payload: MfaFactorIn, response: Response, user: dict = Depends(current_user)):
    """Nonaktifkan 2FA — konfirmasi password atau kode. Sesi lain berakhir; sesi ini diganti baru."""
    out = await mfa_service.disable(user, password=payload.password, code=payload.code,
                                    recovery_code=payload.recovery_code)
    _set_session_cookies(response, out["session"])
    return ok_envelope({"enabled": False, "mfa_enroll_required": out["mfa_enroll_required"], **out["session"]})


@router.post("/mfa/recovery-codes")
async def mfa_recovery_codes(payload: MfaFactorIn, user: dict = Depends(current_user)):
    """Buat ulang 10 kode pemulihan (yang lama tidak berlaku) — konfirmasi password atau kode 6 digit."""
    codes = await mfa_service.regenerate_recovery_codes(user, password=payload.password, code=payload.code)
    return ok_envelope({"recovery_codes": codes})


def _enroll_session(request: Request) -> bool:
    return bool(getattr(request.state, "mfa_enroll", False))


@router.post("/refresh")
async def refresh(request: Request, response: Response, payload: RefreshIn | None = Body(default=None)):
    body_token = payload.refresh_token if payload else None
    token = body_token or request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise UnauthorizedError("Missing refresh token", code="NO_REFRESH")
    try:
        # S-15: toleransi balapan antar-tab hanya untuk refresh cookie (browser); klien API tanpa toleransi
        data = await auth_service.refresh_session(token, race_grace=not body_token)
    except auth_service.RefreshRotatedElsewhere:
        # Tab lain baru saja merotasi cookie ini; respons tab itu sudah memasang cookie baru → cukup ulangi request.
        return ok_envelope({"token_type": "cookie", "expires_in": settings.access_token_minutes * 60,
                            "rotated_elsewhere": True})
    _set_session_cookies(response, data)
    if body_token:
        return ok_envelope(data)
    return ok_envelope({"token_type": "cookie", "expires_in": settings.access_token_minutes * 60})


@router.post("/logout")
async def logout(request: Request, response: Response, payload: RefreshIn | None = Body(default=None),
                 user: dict = Depends(current_user)):
    rt = (payload.refresh_token if payload else None) or request.cookies.get(REFRESH_COOKIE)
    await auth_service.logout(user["id"], rt, session_id=getattr(request.state, "session_id", None))
    _clear_session_cookies(response)
    return ok_envelope({"message": "Logged out"})


@router.get("/me")
async def me(request: Request, user: dict = Depends(current_user)):
    data = await auth_service.me(user)
    data["mfa_enroll_required"] = _enroll_session(request)   # sesi dibatasi ke enrol 2FA (MFA_REQUIRED_ROLES)
    return ok_envelope(data)


@router.post("/change-password")
async def change_pwd(payload: ChangePwdIn, response: Response, user: dict = Depends(current_user)):
    """S-15: sesi lain berakhir; sesi ini menerima token baru (cookie diperbarui, body untuk klien API)."""
    session = await auth_service.change_password(user["id"], payload.old_password, payload.new_password)
    _set_session_cookies(response, session)
    return ok_envelope({"message": "Password changed", **session})


# --------------- Sprint A12: Removed Google OAuth & Email Verification Scaffolds ---------------
# Scaffold dihapus karena dapat menyebabkan kerentanan XSS via redirect_uri echo.
# Implementasi nyata memerlukan: GOOGLE_OAUTH_CLIENT_ID, CLIENT_SECRET, EMAIL_SERVICE.
# TODO (Sprint B): Implementasi lengkap OAuth jika diperlukan.
