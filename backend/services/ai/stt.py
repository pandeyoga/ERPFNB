"""Speech-to-text (opsional) untuk voice note WhatsApp dan dikte/Mode suara Asisten AI.

Claude tidak menerima audio, jadi suara ditranskripsi dulu oleh server STT yang kompatibel dengan OpenAI
`POST /v1/audio/transcriptions` (mis. faster-whisper-server / whisper.cpp server self-host, atau layanan lain).
Setting: STT_API_URL (wajib; URL penuh endpoint transcriptions), STT_API_KEY (opsional), STT_MODEL (opsional).
Tidak dikonfigurasi → bot WA membalas bahwa pesan suara belum didukung; Asisten AI web memakai pengenal suara browser.

Audio tidak disimpan & tidak di-log (log hanya status/ukuran byte).
- `transcribe` (bot WA): teks atau None (tidak dikonfigurasi / gagal / tidak ada ucapan).
- `transcribe_strict` (Asisten AI): teks ("" = tidak ada ucapan); `STTNotConfigured` / `STTFailed` untuk 409 / 502.
"""
from __future__ import annotations

import json
import logging
from typing import Optional

import aiohttp

from core.runtime_config import get_setting

logger = logging.getLogger("aurora.ai.stt")

# Tipe dasar (tanpa parameter `;codecs=...`) → ekstensi nama berkas yang dikirim ke server STT (server menebak format
# dari ekstensi). Chrome MediaRecorder: audio/webm;codecs=opus · Firefox: audio/ogg;codecs=opus · Safari: audio/mp4.
EXTENSIONS = {
    "audio/ogg": "ogg", "audio/opus": "ogg",
    "audio/webm": "webm",
    "audio/mpeg": "mp3", "audio/mp3": "mp3",
    "audio/mp4": "m4a", "audio/x-m4a": "m4a", "audio/m4a": "m4a",
    "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav",
    "audio/aac": "aac",
}
_MAX_RESPONSE = 2 * 1024 * 1024   # transkrip JSON; lebih besar = respons rusak


class STTNotConfigured(Exception):
    """STT_API_URL kosong."""


class STTFailed(Exception):
    """Server STT gagal (status ≥ 300, timeout/koneksi, respons bukan JSON transkrip)."""


def base_mimetype(mimetype: Optional[str]) -> str:
    """`audio/webm;codecs=opus` / `audio/ogg; codecs=opus` → `audio/webm` / `audio/ogg` (huruf kecil)."""
    return (mimetype or "").split(";", 1)[0].strip().lower()


async def configured() -> bool:
    return bool(await get_setting("STT_API_URL"))


async def transcribe_strict(data: bytes, mimetype: str = "audio/ogg", *, language: str = "id",
                            timeout: float = 120) -> str:
    url = await get_setting("STT_API_URL")
    if not url:
        raise STTNotConfigured()
    key = await get_setting("STT_API_KEY")
    model = await get_setting("STT_MODEL", default="") or "whisper-1"
    ctype = base_mimetype(mimetype) or "audio/ogg"
    ext = EXTENSIONS.get(ctype, "ogg")
    form = aiohttp.FormData()
    form.add_field("file", data, filename=f"voice.{ext}", content_type=ctype)
    form.add_field("model", model)
    form.add_field("language", language)
    form.add_field("response_format", "json")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
            async with s.post(url, data=form, headers=headers) as r:
                if r.status >= 300:
                    logger.warning("STT %s: %s", r.status, (await r.content.read(200)).decode("utf-8", "replace"))
                    raise STTFailed(f"status {r.status}")
                raw = await _read_capped(r, _MAX_RESPONSE)
    except STTFailed:
        raise
    except Exception as e:  # noqa: BLE001 — timeout/koneksi/SSL
        logger.warning("STT gagal (%d byte %s)", len(data or b""), ctype, exc_info=True)
        raise STTFailed(type(e).__name__) from e
    try:
        body = json.loads(raw.decode("utf-8"))
    except ValueError as e:   # termasuk body kosong / bukan UTF-8
        logger.warning("STT: respons bukan JSON (%d byte)", len(raw))
        raise STTFailed("respons bukan JSON") from e
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str):
        logger.warning("STT: respons tanpa field text")
        raise STTFailed("respons bukan objek transkrip")
    return text.strip()


async def _read_capped(r, cap: int) -> bytes:
    """Baca body respons sampai habis; lebih dari `cap` byte → STTFailed (respons tidak wajar)."""
    buf = bytearray()
    while True:
        chunk = await r.content.read(64 * 1024)
        if not chunk:
            return bytes(buf)
        buf.extend(chunk)
        if len(buf) > cap:
            logger.warning("STT: respons terlalu besar (> %d byte)", cap)
            raise STTFailed("respons terlalu besar")


async def transcribe(data: bytes, mimetype: str = "audio/ogg", *, language: str = "id") -> Optional[str]:
    """Bot WA: transkrip, atau None bila tidak dikonfigurasi / gagal / tidak ada ucapan (perilaku lama)."""
    try:
        return (await transcribe_strict(data, mimetype, language=language)) or None
    except (STTNotConfigured, STTFailed):
        return None
