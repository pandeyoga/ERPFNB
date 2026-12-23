"""Phase 12B — Symmetric encryption helpers (Fernet) for at-rest secrets.

Resolves the encryption key from these sources, in order:
  1. `SECRETS_ENCRYPTION_KEY` env var (must be 32 url-safe base64 bytes)
  2. Persisted key file: `SECRETS_KEY_FILE`, else an existing `/app/.app_secret` (old
     deployments), else `<repo>/.app_secret` (auto-generated on first boot)
  3. Throws RuntimeError if neither available (should never happen due to step 2)

Design:
- Plaintext is encoded as: `enc_v1::<fernet_token>` so we can detect ciphertext
  vs legacy plaintext at decryption time. This lets us migrate old plaintext
  values lazily without a hard cutover.
- `decrypt(value)` is idempotent: passing plaintext returns plaintext; passing
  ciphertext returns the original.
- `encrypt(value)` is also idempotent: re-encrypting an already-encrypted value
  is a no-op (returns input as-is).
"""
from __future__ import annotations

import hmac
import logging
import os
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger("aurora.secrets")

PREFIX = "enc_v1::"
_REPO_KEY_FILE = Path(__file__).resolve().parents[2] / ".app_secret"
_LEGACY_KEY_FILE = Path("/app/.app_secret")  # lokasi di platform lama; tetap dipakai bila ada


def _default_key_file() -> Path:
    return _LEGACY_KEY_FILE if _LEGACY_KEY_FILE.exists() else _REPO_KEY_FILE

_fernet: Optional[Fernet] = None
_key_bytes: Optional[bytes] = None


class SecretsKeyError(RuntimeError):
    """Kunci enkripsi tidak valid/hilang — aplikasi harus berhenti, bukan diam-diam membuat kunci baru."""


def _key_file() -> Path:
    return Path(os.environ.get("SECRETS_KEY_FILE") or _default_key_file())


def has_configured_key() -> bool:
    """True bila ada sumber kunci (env atau berkas) — tanpa membuat kunci baru."""
    return bool((os.environ.get("SECRETS_ENCRYPTION_KEY") or "").strip()) or _key_file().exists()


def _resolve_key_bytes(*, allow_generate: bool = True) -> bytes:
    """Load or generate the encryption key. Returns 32-byte url-safe base64.

    S-18 / A3-22 (audit data 2026-12-12): kunci env yang tidak valid atau berkas kunci yang rusak = GAGAL KERAS
    (`SecretsKeyError`). Dulu diam-diam jatuh ke berkas / membuat kunci baru sehingga semua rahasia tersimpan
    (API key integrasi) tidak bisa dibuka lagi tanpa jejak. Kunci baru hanya dibuat bila memang belum ada sumber kunci
    sama sekali (instalasi baru) — `check_key_on_startup` mencegahnya bila DB sudah berisi ciphertext.
    """
    env_key = (os.environ.get("SECRETS_ENCRYPTION_KEY") or "").strip()
    if env_key:
        try:
            Fernet(env_key.encode())  # Validate format (Fernet will throw if not exact)
        except Exception as e:  # noqa: BLE001
            raise SecretsKeyError(f"SECRETS_ENCRYPTION_KEY tidak valid ({e}) — perbaiki .env (32 byte base64 url-safe)") from e
        return env_key.encode()
    key_file = _key_file()
    if key_file.exists():
        data = key_file.read_bytes().strip()
        try:
            Fernet(data)  # validate
        except Exception as e:  # noqa: BLE001
            raise SecretsKeyError(f"Berkas kunci enkripsi {key_file} rusak ({e}) — pulihkan dari cadangan") from e
        return data
    if not allow_generate:
        raise SecretsKeyError("Kunci enkripsi (SECRETS_ENCRYPTION_KEY / berkas .app_secret) tidak ditemukan")

    # Generate fresh key and persist (instalasi baru)
    new_key = Fernet.generate_key()
    try:
        key_file.parent.mkdir(parents=True, exist_ok=True)
        key_file.write_bytes(new_key)
        try:
            os.chmod(key_file, 0o600)
        except Exception:  # noqa: BLE001
            pass
        logger.warning("Generated new secrets encryption key at %s — simpan salinannya (tidak ikut backup DB)", key_file)
    except Exception:  # noqa: BLE001
        logger.exception(
            "Could not persist encryption key to %s; it will only live for this process and "
            "secrets saved now become unreadable after a restart. Set SECRETS_ENCRYPTION_KEY.",
            key_file,
        )
    return new_key


async def check_key_on_startup() -> None:
    """Gagal start bila DB sudah berisi rahasia terenkripsi tetapi sumber kunci hilang (S-18 / A3-22).

    Membuat kunci baru pada kondisi itu membuat seluruh rahasia lama tak terbaca secara permanen. Kunci ada tetapi
    tidak cocok (dirotasi tanpa migrasi) → galat log keras, aplikasi tetap jalan (rahasia diisi ulang di Admin).

    Dua sumber ciphertext: rahasia integrasi (`system_settings`) dan rahasia 2FA pengguna (`users.mfa_secret`). Yang
    kedua tidak bisa "diisi ulang" oleh pemiliknya — kunci salah berarti kode TOTP DAN kode pemulihan (hash berkunci
    turunan kunci yang sama) ditolak untuk semua akun 2FA; jalur darurat: `python -m scripts.mfa_reset`.
    """
    from core.db import get_db
    from utils.mongo_regex import prefix_match
    db = get_db()
    sample = await db.system_settings.find_one({"value": prefix_match(PREFIX)}, {"_id": 0, "value": 1})
    mfa = [u["mfa_secret"] async for u in db.users.find(
        {"mfa_enabled": True, "deleted_at": None, "mfa_secret": prefix_match(PREFIX)}, {"_id": 0, "mfa_secret": 1})]
    if (sample or mfa) and not has_configured_key():
        where = " dan ".join([*(["system_settings"] if sample else []), *([f"2FA {len(mfa)} akun"] if mfa else [])])
        raise SecretsKeyError(
            f"Database berisi rahasia terenkripsi ({where}) tetapi SECRETS_ENCRYPTION_KEY / berkas .app_secret tidak "
            "ada. Pulihkan kunci lama (lihat docs/DEPLOY.md) — kunci baru TIDAK dibuat otomatis.")
    fernet = _get_fernet()   # memvalidasi env/berkas (SecretsKeyError bila rusak); instalasi baru → kunci dibuat
    if sample:
        try:
            fernet.decrypt(sample["value"][len(PREFIX):].encode("ascii"))
        except InvalidToken:
            logger.error("SECRETS_ENCRYPTION_KEY tidak cocok dengan rahasia tersimpan — isi ulang rahasia di "
                         "Admin › Integrations atau pulihkan kunci lama")
    unreadable = 0
    for value in mfa:
        try:
            fernet.decrypt(value[len(PREFIX):].encode("ascii"))
        except InvalidToken:
            unreadable += 1
    if unreadable:
        logger.error("SECRETS_ENCRYPTION_KEY tidak cocok dengan rahasia 2FA: %d dari %d akun 2FA TIDAK BISA LOGIN (kode "
                     "autentikator maupun kode pemulihan ditolak). Pulihkan kunci lama, atau reset 2FA satu Super Admin "
                     "di server: python -m scripts.mfa_reset --email <email> (docs/RUNBOOK.md §3)", unreadable, len(mfa))


def _get_fernet() -> Fernet:
    global _fernet, _key_bytes
    if _fernet is None:
        _key_bytes = _resolve_key_bytes()
        _fernet = Fernet(_key_bytes)
    return _fernet


def derive_key(context: str) -> bytes:
    """Kunci turunan 32 byte (HMAC-SHA256 atas kunci enkripsi rahasia) untuk satu keperluan bernama `context`.

    Dipakai untuk hash berkunci (mis. kode pemulihan 2FA, `services/mfa_service.py`): bocornya DB saja tidak cukup untuk
    menebak kode secara offline. Kunci sumber sama dengan enkripsi rahasia — hilang/rotasi kunci = rahasia terenkripsi
    DAN hash turunan tidak terbaca lagi (prosedur sama: pulihkan `SECRETS_ENCRYPTION_KEY` / `.app_secret`)."""
    import hashlib
    import hmac
    global _key_bytes
    _get_fernet()
    if _key_bytes is None:   # Fernet dipasang dari luar (tes) tanpa melewati _get_fernet
        _key_bytes = _resolve_key_bytes()
    return hmac.new(_key_bytes, f"aurora-derive-v1:{context}".encode("utf-8"), hashlib.sha256).digest()


def is_ciphertext(value: str | None) -> bool:
    return bool(value) and isinstance(value, str) and value.startswith(PREFIX)


def encrypt(plaintext: str | None) -> str | None:
    """Encrypt a plaintext string. Idempotent on already-encrypted values."""
    if plaintext is None or plaintext == "":
        return plaintext
    if is_ciphertext(plaintext):
        return plaintext  # already encrypted
    try:
        token = _get_fernet().encrypt(str(plaintext).encode("utf-8")).decode("ascii")
        return f"{PREFIX}{token}"
    except Exception:  # noqa: BLE001
        logger.exception("encrypt failed")
        raise RuntimeError("Enkripsi secret gagal — periksa SECRETS_ENCRYPTION_KEY")  # SEC-18: never persist plaintext
        # If encryption fails, return plaintext (best-effort) so the caller
        # doesn't lose data. The migration step will re-try later.
        return plaintext


def decrypt(value: str | None) -> str | None:
    """Decrypt; if value isn't ciphertext, return as-is (legacy plaintext)."""
    if value is None or value == "":
        return value
    if not is_ciphertext(value):
        return value
    token = value[len(PREFIX):]
    try:
        return _get_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken:
        logger.error("decrypt failed: invalid Fernet token (key rotated?)")
        return None
    except Exception:  # noqa: BLE001
        logger.exception("decrypt failed")
        return None


def rotate_key(new_key: bytes) -> None:
    """Helper to swap in a new Fernet key for tests / rotation procedure.

    Note: existing ciphertext encrypted with the old key will become
    undecryptable after rotation. Use `MultiFernet` if you need rotation
    without re-encrypting all rows.
    """
    global _fernet, _key_bytes
    _fernet = Fernet(new_key)
    _key_bytes = new_key


def secret_equal(a: str, b: str) -> bool:
    """Perbandingan waktu-konstan yang aman untuk teks apa pun — `hmac.compare_digest(str, str)` melempar TypeError bila ada
    huruf non-ASCII, sehingga token/tanda tangan ngawur menjawab 500, bukan 403."""
    return hmac.compare_digest(str(a).encode("utf-8", "surrogatepass"), str(b).encode("utf-8", "surrogatepass"))
