"""Model body route 2FA TOTP (`/api/auth/mfa/*`) & reset 2FA admin (`/api/admin/users/{id}/mfa/reset`).

Field asing ditolak (`extra="forbid"`), teks dipangkas, panjang dibatasi (kode 6 digit / kode pemulihan / token
sementara). Aturan isi (kode benar, salah satu faktor wajib) diperiksa di `services/mfa_service.py`.
"""
from __future__ import annotations

from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, StringConstraints

Code = Annotated[str, StringConstraints(strip_whitespace=True, max_length=16)]
Recovery = Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)]
Token = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]
# Sandi dipakai apa adanya (spasi di awal/akhir ikut di-hash saat dibuat) — jangan dipangkas seperti field lain.
Secret = Annotated[str, StringConstraints(strip_whitespace=False, max_length=256)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class MfaEnableIn(_In):
    """Aktifkan 2FA: password akun saat ini (sesi curian tidak cukup) + kode 6 digit dari aplikasi autentikator untuk
    rahasia yang baru dibuat (`POST /mfa/setup`)."""
    password: Secret
    code: Code


class MfaVerifyIn(_In):
    """Langkah 2 login: token sementara dari `POST /auth/login` + kode 6 digit ATAU kode pemulihan."""
    mfa_token: Token
    code: Optional[Code] = None
    recovery_code: Optional[Recovery] = None


class MfaFactorIn(_In):
    """Konfirmasi pemilik akun (nonaktifkan 2FA / buat ulang kode pemulihan): password ATAU kode 6 digit ATAU kode
    pemulihan."""
    password: Optional[Secret] = None
    code: Optional[Code] = None
    recovery_code: Optional[Recovery] = None


class MfaResetIn(_In):
    """Reset 2FA pengguna lain oleh admin (HP hilang) — alasan dicatat di audit log."""
    reason: Optional[Reason] = None
