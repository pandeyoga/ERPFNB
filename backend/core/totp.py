"""TOTP (RFC 6238) di atas HOTP (RFC 4226) — hanya stdlib (`hmac`/`hashlib`/`base64`/`struct`/`secrets`).

Dipakai 2FA login staf (`services/mfa_service.py`). Parameter baku aplikasi autentikator (Google Authenticator,
Microsoft Authenticator, Aegis, 1Password): SHA1, 6 digit, langkah 30 detik, rahasia 160 bit (base32 tanpa padding).

- `verify_step` mengembalikan NOMOR LANGKAH yang cocok (bukan sekadar True) agar pemanggil bisa menolak pemakaian ulang
  kode yang sama (replay): simpan langkah terakhir yang diterima, terima hanya langkah yang lebih besar.
- Toleransi jam ±`window` langkah (bawaan 1 = ±30 detik). Perbandingan kode `hmac.compare_digest` (waktu konstan).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

DIGITS = 6
PERIOD = 30
ALGORITHM = "sha1"
SECRET_BYTES = 20   # 160 bit — panjang yang disarankan RFC 4226 §4 (R6)


def generate_secret(nbytes: int = SECRET_BYTES) -> str:
    """Rahasia acak CSPRNG dalam base32 (huruf besar, tanpa '=')."""
    return base64.b32encode(secrets.token_bytes(nbytes)).decode("ascii").rstrip("=")


def normalize_secret(secret_b32: str) -> str:
    return "".join(str(secret_b32 or "").split()).replace("-", "").upper().rstrip("=")


def decode_secret(secret_b32: str) -> bytes:
    s = normalize_secret(secret_b32)
    if not s:
        raise ValueError("secret kosong")
    return base64.b32decode(s + "=" * (-len(s) % 8), casefold=True)


def format_secret(secret_b32: str, group: int = 4) -> str:
    """Kunci manual mudah dibaca: 'ABCD EFGH …' (aplikasi autentikator mengabaikan spasi)."""
    s = normalize_secret(secret_b32)
    return " ".join(s[i:i + group] for i in range(0, len(s), group))


def hotp(key: bytes, counter: int, *, digits: int = DIGITS, algorithm: str = ALGORITHM) -> str:
    """RFC 4226 §5.3: HMAC → dynamic truncation → modulo 10^digits (nol di depan dipertahankan)."""
    mac = hmac.new(key, struct.pack(">Q", int(counter)), getattr(hashlib, algorithm)).digest()
    offset = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def time_step(at: float | None = None, *, period: int = PERIOD, t0: int = 0) -> int:
    return int(((time.time() if at is None else at) - t0) // period)


def totp(key: bytes, at: float | None = None, *, digits: int = DIGITS, period: int = PERIOD,
         algorithm: str = ALGORITHM) -> str:
    """RFC 6238 §4: HOTP dengan counter T = floor((waktu − T0) / periode)."""
    return hotp(key, time_step(at, period=period), digits=digits, algorithm=algorithm)


def normalize_code(code: str | None) -> str:
    return "".join(ch for ch in str(code or "") if not ch.isspace() and ch != "-")


def verify_step(secret_b32: str, code: str | None, *, at: float | None = None, window: int = 1,
                digits: int = DIGITS, period: int = PERIOD) -> int | None:
    """Nomor langkah yang cocok dengan `code` dalam jendela ±`window`, atau None (kode salah/format salah)."""
    c = normalize_code(code)
    if len(c) != digits or not (c.isascii() and c.isdigit()):   # digit Unicode ('١٢٣') membuat compare_digest melempar
        return None
    try:
        key = decode_secret(secret_b32)
    except (ValueError, TypeError):
        return None
    now = time_step(at, period=period)
    matched = None
    for step in range(now - window, now + window + 1):   # semua langkah dicek (tanpa keluar awal: waktu konstan)
        if hmac.compare_digest(hotp(key, step, digits=digits), c) and matched is None:
            matched = step
    return matched


def provisioning_uri(secret_b32: str, account: str, issuer: str) -> str:
    """URI `otpauth://totp/…` (format Key Uri Google Authenticator) untuk kode QR."""
    label = quote(f"{issuer}:{account}", safe="@:")
    params = urlencode({"secret": normalize_secret(secret_b32), "issuer": issuer, "algorithm": ALGORITHM.upper(),
                        "digits": DIGITS, "period": PERIOD}, quote_via=quote)
    return f"otpauth://totp/{label}?{params}"
