"""Suara Asisten AI (web): konfigurasi, ucapan → teks (STT) & teks → suara (TTS).

Claude hanya menerima teks: ucapan ditranskripsi server STT (`stt.py`, setting STT_API_URL — sama dengan voice note
WA) atau pengenal suara bawaan browser; jawaban dibacakan suara browser atau server TTS (`tts.py`, TTS_API_URL).
Engine "server" dipakai bila URL setting-nya terisi, selain itu "browser" (diputuskan di frontend dari `config()`).

- Audio TIDAK disimpan (tidak ke DB/uploads) dan tidak di-log — log hanya ukuran byte, tipe, durasi & panjang teks.
  Teks hasil transkripsi dikembalikan ke klien lalu dikirim seperti pesan ketikan biasa (`POST /chat`, `voice: true`).
- Persetujuan usulan aksi TIDAK lewat suara: tetap tombol Setujui/Tolak (lihat `runtime.VOICE_MODE_NOTE`).
- AI dimatikan (tombol darurat `/ai/policy` atau FEATURE_AI_ENABLED=false), peran dinonaktifkan, atau batas biaya habis →
  galat yang sama dengan chat agen (gerbang yang sama: `client.check_allowed`).
- Batas laju: POST /api/ai/agent/* masuk bucket "ai" `RateLimitMiddleware` (30/menit per pengguna, bersama chat).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

from core.exceptions import AuroraException
from models.ai_in import VOICE_SPEAK_MAX_CHARS

from . import stt, tts

logger = logging.getLogger("aurora.ai.voice")

LANG = "id-ID"
MAX_SECONDS = 60
MAX_BYTES = 10 * 1024 * 1024
ACCEPTED_TYPES = frozenset({"audio/webm", "audio/ogg", "audio/mp4", "audio/mpeg", "audio/wav", "audio/x-wav",
                            "audio/aac"})
STT_TIMEOUT_SEC = 90


class VoiceError(AuroraException):
    """Galat suara dengan kode kontrak (format galat standar `{code, message, field?}`)."""

    def __init__(self, status: int, code: str, message: str, field: Optional[str] = None):
        super().__init__(message, code=code, status_code=status, field=field)


def _invalid(message: str) -> VoiceError:
    return VoiceError(422, "VOICE_AUDIO_INVALID", message, field="file")


async def _kill_switch_reason() -> Optional[str]:
    """Alasan AI dimatikan (env / kebijakan), None bila aktif. Kunci Claude kosong tidak mematikan suara."""
    from . import client as ai_client
    st = await ai_client.status()
    return st["reason"] if st["reason"] in ("ai_disabled_env", "ai_disabled_policy") else None


async def ensure_enabled(user: dict) -> None:
    """Gerbang yang sama dengan chat agen: tombol darurat, override peran, batas biaya (AIPolicyDenied 403)."""
    from . import client as ai_client
    reason = await _kill_switch_reason()
    if reason:
        from .agent.runtime import unavailable_error
        raise unavailable_error(reason)
    await ai_client.check_allowed(feature="agent", user=user)


async def _allowed(user: dict) -> bool:
    try:
        await ensure_enabled(user)
    except AuroraException:
        return False
    return True


async def config(user: dict) -> dict:
    return {
        "enabled": await _allowed(user),
        "lang": LANG,
        "stt": {"engine": "server" if await stt.configured() else "browser"},
        "tts": {"engine": "server" if await tts.configured() else "browser"},
        "max_seconds": MAX_SECONDS,
        "max_bytes": MAX_BYTES,
        "speak_max_chars": VOICE_SPEAK_MAX_CHARS,
    }


async def transcribe(upload: Any, user: dict) -> dict:
    """`upload` = berkas multipart (UploadFile: `.content_type`, `.read(n)`, `.size`) → {"text": transkrip}."""
    await ensure_enabled(user)
    if not await stt.configured():
        raise VoiceError(409, "VOICE_STT_NOT_CONFIGURED",
                         "Pengenal suara server belum diatur (STT_API_URL) — pakai pengenal suara browser.")
    if upload is None or not hasattr(upload, "read"):
        raise _invalid("Berkas audio wajib dikirim (field multipart `file`).")
    ctype = stt.base_mimetype(getattr(upload, "content_type", None))
    if ctype not in ACCEPTED_TYPES:
        raise _invalid(f"Format audio tidak didukung ({ctype or 'tanpa tipe'}). Gunakan: "
                       + ", ".join(sorted(ACCEPTED_TYPES)) + ".")
    size = getattr(upload, "size", None)
    if isinstance(size, int) and size > MAX_BYTES:
        raise _too_large()
    data = await upload.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise _too_large()
    if not data:
        raise _invalid("Berkas audio kosong.")
    t0 = time.monotonic()
    try:
        text = await stt.transcribe_strict(data, ctype, language=LANG.split("-")[0], timeout=STT_TIMEOUT_SEC)
    except stt.STTNotConfigured as e:
        raise VoiceError(409, "VOICE_STT_NOT_CONFIGURED", "Pengenal suara server belum diatur (STT_API_URL).") from e
    except stt.STTFailed as e:
        logger.warning("voice.transcribe gagal: %d byte %s, %d ms (user %s)", len(data), ctype,
                       int((time.monotonic() - t0) * 1000), user.get("id"))
        raise VoiceError(502, "VOICE_STT_FAILED",
                         "Server pengenal suara gagal memproses audio. Coba lagi atau ketik pesannya.") from e
    logger.info("voice.transcribe: %d byte %s → %d karakter, %d ms (user %s)", len(data), ctype, len(text),
                int((time.monotonic() - t0) * 1000), user.get("id"))
    return {"text": text}


def _too_large() -> VoiceError:
    return VoiceError(413, "VOICE_AUDIO_TOO_LARGE",
                      f"Rekaman terlalu besar (maks. {MAX_BYTES // (1024 * 1024)} MB ≈ {MAX_SECONDS} detik).",
                      field="file")


async def speak(text: str, user: dict) -> tuple[bytes, str]:
    """Teks (sudah divalidasi `VoiceSpeakIn`) → (audio, media_type) dari server TTS."""
    await ensure_enabled(user)
    if not await tts.configured():
        raise VoiceError(409, "VOICE_TTS_NOT_CONFIGURED",
                         "Suara server belum diatur (TTS_API_URL) — pakai suara browser.")
    text = (text or "").strip()
    if not text or len(text) > VOICE_SPEAK_MAX_CHARS:
        raise VoiceError(422, "VALIDATION_ERROR", f"Teks wajib diisi, maks. {VOICE_SPEAK_MAX_CHARS} karakter.",
                         field="text")
    t0 = time.monotonic()
    out = await tts.synthesize(text)
    ms = int((time.monotonic() - t0) * 1000)
    if not out:
        logger.warning("voice.speak gagal: %d karakter, %d ms (user %s)", len(text), ms, user.get("id"))
        raise VoiceError(502, "VOICE_TTS_FAILED", "Server suara gagal membuat audio — jawaban dibacakan suara browser.")
    audio, media_type = out
    logger.info("voice.speak: %d karakter → %d byte %s, %d ms (user %s)", len(text), len(audio), media_type, ms,
                user.get("id"))
    return audio, media_type or "audio/mpeg"
