"""Laporan galat klien (`POST /api/errors/client`, server.py) — ErrorBoundary & `logger.error` frontend.

Endpoint publik tanpa login (halaman publik & layar login juga bisa crash), jadi dijaga di sini:
- rate limit: bucket `public_form` (core/middleware.py, kuota sendiri per IP); frontend sendiri maks. 3/menit per tab;
- ukuran: body > `MAX_BODY_BYTES` tidak dibaca (dibaca bertahap, berhenti di batas) — tidak bisa membanjiri memori/log;
- tanpa data sensitif: hanya dicatat ke log aplikasi (tidak ada koleksi baru), field dipotong, karakter kontrol/baris baru
  (termasuk pemisah baris Unicode) dibuang (log injection), surrogate tunggal dibuang (UnicodeEncodeError di handler log
  = traceback panjang per laporan), email/telepon/NIK/NPWP disamarkan (`services.ai.privacy.mask_text`), token/JWT/kunci
  disamarkan (`_mask_tokens`), URL hanya path (query string & hash bisa memuat token/kode), user agent & isi stack penuh
  tidak dicatat (maks. 2 baris teratas stack).
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from starlette.requests import Request

logger = logging.getLogger("aurora.client_errors")

MAX_BODY_BYTES = 16 * 1024
# C0/C1 (termasuk NEL U+0085), LS/PS U+2028–2029, penanda arah teks (menyamarkan isi baris log), surrogate tunggal
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069\ud800-\udfff]+")
_TOKENS = (
    (re.compile(r"\beyJ[\w-]{6,}(?:\.[\w-]*){0,2}"), "[token]"),        # JWT, juga yang terpotong batas panjang
    (re.compile(r"\bbearer\s+[\w.~+/=-]{8,}", re.I), "Bearer [token]"),
    (re.compile(r"\bsk-[\w-]{16,}"), "[token]"),                          # kunci API (Anthropic dsb.)
    (re.compile(r"((?:password|sandi|secret|token|api[_-]?key|authorization|cookie)[\"']?\s*[:=]\s*[\"']?)"
                r"(?!\[token\])[^\s\"',;&}]{4,}", re.I), r"\1[token]"),
)


async def read_limited_json(request: Request, limit: int = MAX_BODY_BYTES) -> Optional[dict]:
    """Body JSON objek, atau None bila terlalu besar / bukan JSON objek. Tidak pernah melempar."""
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > limit:
        return None
    buf = bytearray()
    try:
        async for chunk in request.stream():
            buf.extend(chunk)
            if len(buf) > limit:
                return None
        data = json.loads(bytes(buf) or b"{}")
    except Exception:  # noqa: BLE001 — body rusak/putus = abaikan
        return None
    return data if isinstance(data, dict) else None


def _mask_tokens(text: str) -> str:
    for rx, repl in _TOKENS:
        text = rx.sub(repl, text)
    return text


def _clean(v: Any, n: int) -> Optional[str]:
    if v is None:
        return None
    from services.ai.privacy import mask_text
    text = _CTRL.sub(" ", str(v)[: n * 2]).strip()
    return mask_text(_mask_tokens(text))[:n] or None


def _path_only(v: Any) -> Optional[str]:
    if not v:
        return None
    s = str(v)
    s = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://[^/]*", "", s)   # buang skema + host (URL penuh versi lama)
    return _clean(s.split("?", 1)[0].split("#", 1)[0] or "/", 200)


def summarize(body: dict) -> dict:
    """Field yang boleh dicatat (sudah dipotong & disamarkan)."""
    stack = body.get("stack")
    stack_top = " | ".join(str(stack).strip().splitlines()[:2]) if stack else None
    return {
        "ref": _clean(body.get("error_ref"), 64),
        "scope": _clean(body.get("scope"), 64),
        "source": _clean(body.get("source"), 32) or "boundary",
        "path": _path_only(body.get("path") or body.get("url")),
        "msg": _clean(body.get("message"), 500),
        "stack_top": _clean(stack_top, 300),
    }


async def record(request: Request) -> bool:
    """Catat satu laporan ke log (level WARNING). False = diabaikan (terlalu besar/rusak)."""
    body = await read_limited_json(request)
    if body is None:
        return False
    s = summarize(body)
    logger.warning("client_error ref=%s scope=%s source=%s path=%s msg=%s stack=%s",
                   s["ref"], s["scope"], s["source"], s["path"], s["msg"], s["stack_top"])
    return True
