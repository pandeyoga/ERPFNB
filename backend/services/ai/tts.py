"""Text-to-speech (opsional) untuk membacakan jawaban Asisten AI (Mode suara).

Claude tidak menghasilkan suara. Bawaan: suara browser (`speechSynthesis`, id-ID) di frontend. Bila admin mengisi
TTS_API_URL — server yang kompatibel dengan OpenAI `POST /v1/audio/speech` (self-host atau layanan lain) — audio
dibuat di server ini. Setting: TTS_API_URL (URL penuh endpoint speech), TTS_API_KEY (opsional, Bearer), TTS_MODEL
(default tts-1), TTS_VOICE (default alloy).

Teks input & audio tidak disimpan dan tidak di-log (log hanya status/ukuran).
"""
from __future__ import annotations

import logging
from typing import Optional

import aiohttp

from core.runtime_config import get_setting

logger = logging.getLogger("aurora.ai.tts")

MAX_AUDIO_BYTES = 15 * 1024 * 1024    # ±15 menit mp3 — lebih besar = respons rusak/tidak wajar
TIMEOUT_SEC = 60
_CHUNK = 64 * 1024


async def configured() -> bool:
    return bool(await get_setting("TTS_API_URL"))


def _audio_type(content_type: str) -> Optional[str]:
    """Tipe media respons server → tipe untuk klien; None bila bukan audio (mis. halaman galat HTML/JSON)."""
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if ct.startswith("audio/"):
        return ct
    if ct in ("", "application/octet-stream", "binary/octet-stream"):
        return "audio/mpeg"   # diminta response_format mp3
    return None


async def synthesize(text: str) -> Optional[tuple[bytes, str]]:
    """(audio, content_type), atau None bila tidak dikonfigurasi / server gagal / respons bukan audio."""
    url = await get_setting("TTS_API_URL")
    if not url or not (text or "").strip():
        return None
    key = await get_setting("TTS_API_KEY")
    payload = {"model": await get_setting("TTS_MODEL", default="") or "tts-1", "input": text,
               "voice": await get_setting("TTS_VOICE", default="") or "alloy", "response_format": "mp3"}
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SEC)) as s:
            async with s.post(url, json=payload, headers=headers) as r:
                if r.status >= 300:
                    logger.warning("TTS %s (%d karakter)", r.status, len(text))
                    return None
                ctype = _audio_type(r.headers.get("Content-Type", ""))
                if not ctype:
                    logger.warning("TTS: respons bukan audio (%s)", r.headers.get("Content-Type", "")[:60])
                    return None
                declared = r.headers.get("Content-Length")
                if declared and declared.isdigit() and int(declared) > MAX_AUDIO_BYTES:
                    logger.warning("TTS: respons terlalu besar (%s byte)", declared)
                    return None
                buf = bytearray()
                while True:
                    chunk = await r.content.read(_CHUNK)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > MAX_AUDIO_BYTES:
                        logger.warning("TTS: respons terlalu besar (> %d byte)", MAX_AUDIO_BYTES)
                        return None
    except Exception:  # noqa: BLE001 — timeout/koneksi/SSL
        logger.warning("TTS gagal (%d karakter)", len(text), exc_info=True)
        return None
    if not buf:
        logger.warning("TTS: respons kosong")
        return None
    return bytes(buf), ctype
