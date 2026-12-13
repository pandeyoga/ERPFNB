"""Centralized settings (loaded from env)."""
import os
from dataclasses import dataclass

# Load backend/.env at config import so ANY process that imports `core` resolves the
# correct DB/secrets — including standalone seed/audit scripts that import core before
# calling their own load_dotenv. override=False → never clobbers env already provided
# by the running app/supervisor. Prevents the "wrong-DB (aurora_fnb)" seed bug class.
try:
    from dotenv import load_dotenv
    load_dotenv(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"),
        override=False,
    )
except Exception:
    pass


@dataclass
class Settings:
    mongo_url: str = os.environ.get("MONGO_URL", "mongodb://localhost:27017")
    db_name: str = os.environ.get("DB_NAME", "aurora_fnb")
    jwt_secret: str = os.environ["JWT_SECRET"]  # SEC-13: fail fast, no hard-coded default
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = int(os.environ.get("JWT_ACCESS_MINUTES", str(__import__("core.constants", fromlist=["x"]).ACCESS_TOKEN_DEFAULT_MINUTES)))
    refresh_token_days: int = int(os.environ.get("JWT_REFRESH_DAYS", "7"))
    bcrypt_cost: int = 12
    timezone: str = os.environ.get("TIMEZONE", "Asia/Jakarta")
    # B6/SSOT-09: single root (== /uploads static mount). Default = <backend>/uploads; di produksi
    # arahkan ke volume persisten (docker-compose: UPLOAD_DIR=/data/uploads).
    upload_dir: str = os.environ.get(
        "UPLOAD_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "uploads"))
    max_upload_mb: int = int(os.environ.get("MAX_UPLOAD_SIZE_MB", "10"))
    feature_ai_enabled: bool = os.environ.get("FEATURE_AI_ENABLED", "true").lower() == "true"
    # Session cookies are Secure by default (HTTPS). Only a local http:// dev/test stack may set
    # COOKIE_SECURE=false — browsers/clients drop Secure cookies on plain http.
    cookie_secure: bool = os.environ.get("COOKIE_SECURE", "true").lower() != "false"


settings = Settings()


# S-26 / R3-15 (audit data 2026-12-12): dulu bawaan `CORS_ORIGINS="*"` + `allow_credentials=True` — Starlette memantulkan
# Origin peminta mana pun (situs lain bisa membaca respons API ber-cookie). Kini TANPA bawaan "*":
# - produksi (cookie Secure/HTTPS = bawaan; `COOKIE_SECURE=false` hanya untuk stack http lokal/uji, lihat atas) →
#   backend MENOLAK start bila `CORS_ORIGINS` kosong atau berisi "*";
# - dev/uji http (`COOKIE_SECURE=false`) → origin dev lokal saja, dengan peringatan. Tidak pernah "*".
DEV_CORS_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:3000")


def cors_origins() -> list[str]:
    """Daftar origin CORS dari env `CORS_ORIGINS` (dipisah koma; garis miring akhir dibuang). Lihat S-26 di atas."""
    raw = [o.strip().rstrip("/") for o in (os.environ.get("CORS_ORIGINS") or "").split(",") if o.strip()]
    if raw and "*" not in raw:
        return raw
    why = "berisi '*'" if raw else "kosong"
    if os.environ.get("COOKIE_SECURE", "true").lower() != "false":   # = settings.cookie_secure, dibaca saat dipanggil
        raise RuntimeError(
            f"CORS_ORIGINS {why}: isi daftar origin aplikasi (mis. CORS_ORIGINS=https://erp.contoh.com) di .env — "
            "'*' dengan cookie login membuat situs mana pun bisa membaca API (audit S-26). "
            "Untuk stack http lokal/uji set COOKIE_SECURE=false.")
    import logging
    logging.getLogger("aurora.config").warning(
        "CORS_ORIGINS %s — mode dev/uji (COOKIE_SECURE=false): hanya origin %s yang diizinkan", why,
        ", ".join(DEV_CORS_ORIGINS))
    return list(DEV_CORS_ORIGINS)
