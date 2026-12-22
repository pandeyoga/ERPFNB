"""Laporan galat klien (`POST /api/errors/client`, server.py) — ErrorBoundary & `logger.error` frontend.

Endpoint publik tanpa login (halaman publik & layar login juga bisa crash), jadi dijaga di sini:
- rate limit: bucket `public_form` (core/middleware.py, 5/menit per IP); frontend sendiri maks. 3/menit per tab;
- ukuran: body > `MAX_BODY_BYTES` tidak dibaca (dibaca bertahap, berhenti di batas) — tidak bisa membanjiri memori/log;
- tanpa data sensitif: hanya dicatat ke log aplikasi (tidak ada koleksi baru), field dipotong, karakter kontrol/baris baru
  dibuang (log injection), email/telepon/NIK/NPWP disamarkan (`services.ai.privacy.mask_text`), URL hanya path (query
  string & hash bisa memuat token/kode), user agent & isi stack penuh tidak dicatat (maks. 2 baris teratas stack).
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

from starlette.requests import Request

logger = logging.getLogger("aurora.client_errors")

MAX_BODY_BYTES = 16 * 1024
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")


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


def _clean(v: Any, n: int) -> Optional[str]:
    if v is None:
        return None
    from services.ai.privacy import mask_text
    text = _CTRL.sub(" ", str(v)[: n * 2]).strip()
    return mask_text(text)[:n] or None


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
