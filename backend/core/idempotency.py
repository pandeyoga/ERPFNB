"""Idempotensi permintaan uang — POST identik yang diulang menghasilkan SATU efek (audit data 2026-12-12, P0-15 & P1-15).

Masalah (L-09 / R4-18 / R1-04): retry setelah timeout (jaringan outlet seluler), klik ganda, atau agen AI yang mengulang
membuat voucher/receipt/kas kecil/urgent purchase ganda. Agen AI sudah mengirim header `Idempotency-Key`
(`services/ai/agent/executor.py`) tetapi server tidak membacanya.

Dua lapis:

1. **Middleware umum (P1-15)** — `IdempotencyMiddleware`, dipasang terpusat di `server.py`. Untuk SETIAP
   POST/PUT/PATCH/DELETE `/api/*` yang membawa header `Idempotency-Key` dari pengguna login (IETF
   draft-ietf-httpapi-idempotency-key-header; pola Stripe):
   - klaim atomik catatan `idempotency_keys` ber-`_id` deterministik sha256("http", pengguna, kunci) berisi metode, path,
     sidik isi (query + body; JSON dikanonikkan, boundary multipart dinormalkan);
   - ulangan dengan isi sama setelah sukses → respons pertama diputar ulang apa adanya (status + body, header
     `Idempotent-Replayed: true`) TANPA menjalankan handler lagi;
   - kunci sama dengan metode/path/isi berbeda → 422 `IDEMPOTENCY_KEY_REUSED`;
   - percobaan pertama masih berjalan → 409 `IDEMPOTENCY_IN_PROGRESS` (klaim yang macet > `IDEMPOTENCY_LEASE_SECONDS`,
     bawaan 600 dtk, boleh diambil alih secara atomik);
   - hanya respons 2xx/3xx yang dikunci. 4xx (validasi, izin, konflik) dan 5xx melepas kunci → kirim ulang dengan kunci
     sama dijalankan normal (form yang diperbaiki tidak tertolak; galat server bisa diulang);
   - respons yang tidak aman/tidak bisa disimpan (Set-Cookie, bukan JSON/teks, > 512 KB) tetap mengunci kunci, ulangan
     dijawab 409 `IDEMPOTENCY_REPLAY_UNAVAILABLE` (tidak pernah dijalankan dua kali);
   - umur catatan: retensi registri `idempotency_keys` (`core/collections.py`, ≥ 24 jam), bukan TTL sendiri.
   Route uang (`core/money_routes.py`) tanpa kunci: dicatat (log `IDEMPOTENCY_KEY_MISSING`); ditolak 400
   `IDEMPOTENCY_KEY_REQUIRED` untuk agen AI (`IDEMPOTENCY_REQUIRED=ai`, bawaan) atau semua klien (`=all`); `off` = log saja.

2. **`run_once` di service (P0-15)** — 4 alur uang (voucher kas termasuk `post_now`, receipt AR, kas kecil, urgent
   purchase) juga menerima kunci di body (`idempotency_key` / `client_request_id`) dan memutar ulang dokumen hasil
   (`idempotent_replay: true`). Tetap berlaku di belakang middleware (pemanggil service langsung, kunci di body).

Kontrak klien: kunci unik PER AKSI PENGGUNA (bukan per percobaan) — frontend `lib/api.js` otomatis untuk path uang,
dialog uang memakai `lib/idempotency.js`; agen AI memakai kunci tetap per usulan aksi.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from pymongo.errors import DuplicateKeyError

from core.db import get_db
from core.exceptions import ConflictError, ValidationError
from core.clock import now_iso as _now

HEADER = "Idempotency-Key"
BODY_FIELDS = ("idempotency_key", "client_request_id")
COLLECTION = "idempotency_keys"
MAX_LEN = 200


def key_from(payload: Optional[dict] = None, request: Any = None) -> Optional[str]:
    """Kunci dari header (prioritas) atau body. String kosong = tidak ada kunci."""
    raw = None
    if request is not None:
        raw = request.headers.get(HEADER)
    if not raw and isinstance(payload, dict):
        raw = next((payload.get(f) for f in BODY_FIELDS if payload.get(f)), None)
    if raw is None:
        return None
    key = str(raw).strip()
    if not key:
        return None
    if len(key) > MAX_LEN:
        raise ValidationError(f"{HEADER} maksimal {MAX_LEN} karakter", field="idempotency_key")
    return key


def with_request_key(payload: Optional[dict], request: Any) -> dict:
    """Router: salin header `Idempotency-Key` ke payload (`idempotency_key`) agar service memakai satu jalur."""
    out = dict(payload or {})
    key = key_from(None, request)
    if key and not out.get("idempotency_key"):
        out["idempotency_key"] = key
    return out


def fingerprint(payload: Any) -> str:
    """Sidik isi permintaan (tanpa field kunci) — kunci sama dengan isi berbeda ditolak."""
    body = {k: v for k, v in payload.items() if k not in BODY_FIELDS} if isinstance(payload, dict) else payload
    raw = json.dumps(body, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _record_id(user_id: str, scope: str, key: str) -> str:
    return hashlib.sha256(f"{user_id}\x1f{scope}\x1f{key}".encode()).hexdigest()


async def run_once(scope: str, key: Optional[str], *, user_id: str, payload: Any,
                   run: Callable[[], Awaitable[dict]], load: Callable[[str], Awaitable[dict]]) -> dict:
    """Jalankan `run()` paling banyak sekali per (pengguna, `scope`, kunci).

    `run` mengembalikan dokumen hasil (wajib ber-`id`); `load(id)` memuat dokumen itu untuk diputar ulang.
    """
    if not key:
        return await run()
    db = get_db()
    rid = _record_id(user_id, scope, key)
    fp = fingerprint(payload)
    try:
        await db[COLLECTION].insert_one({"_id": rid, "id": rid, "user_id": user_id, "scope": scope,
                                         "key_hash": hashlib.sha256(key.encode()).hexdigest(), "fingerprint": fp,
                                         "status": "processing", "result_id": None, "created_at": _now(),
                                         "updated_at": _now()})
    except DuplicateKeyError:
        rec = await db[COLLECTION].find_one({"_id": rid}) or {}
        if rec.get("fingerprint") != fp:
            raise ValidationError(f"{HEADER} sudah dipakai untuk permintaan lain dengan isi berbeda — buat kunci baru",
                                  code="IDEMPOTENCY_KEY_REUSED", status_code=422)
        if rec.get("status") == "done" and rec.get("result_id"):
            doc = await load(rec["result_id"])
            return {**doc, "idempotent_replay": True}
        raise ConflictError("Permintaan yang sama sedang diproses — tunggu sebentar lalu muat ulang daftar",
                            code="IDEMPOTENCY_IN_PROGRESS")
    try:
        result = await run()
    except BaseException:
        await db[COLLECTION].delete_one({"_id": rid, "status": "processing"})
        raise
    await db[COLLECTION].update_one({"_id": rid}, {"$set": {"status": "done", "result_id": (result or {}).get("id"),
                                                            "updated_at": _now()}})
    return result


# ═══════════════════════════════ P1-15: middleware umum `Idempotency-Key` ═══════════════════════════════
import logging  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import uuid  # noqa: E402
from datetime import timedelta  # noqa: E402
from urllib.parse import parse_qsl  # noqa: E402

logger = logging.getLogger("aurora.idempotency")

MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# Tidak pernah ditangani: login/token & sesi (respons berisi token), pelanggan loyalty (token pelanggan), endpoint publik
# & webhook (tanpa sesi staf), backup/restore Data Management (stream besar).
SKIP_PREFIXES = ("/api/auth/", "/api/loyalty/", "/api/public/", "/api/telegram/", "/api/wa/webhook", "/api/admin/data/",
                 "/api/health")
MAX_BODY = 25 * 1024 * 1024          # body lebih besar → diteruskan tanpa idempotensi (dicatat)
MAX_STORED_RESPONSE = 512 * 1024      # respons lebih besar → tidak diputar ulang (409 REPLAY_UNAVAILABLE)
REPLAY_HEADER = "Idempotent-Replayed"
_KEY_RE = re.compile(r"^[\x20-\x7e]{1,%d}$" % MAX_LEN)
REQUIRED_MODES = ("ai", "all", "off")


def _lease_seconds() -> int:
    try:
        return max(30, int(os.environ.get("IDEMPOTENCY_LEASE_SECONDS", "600")))
    except ValueError:
        return 600


def required_mode() -> str:
    """`IDEMPOTENCY_REQUIRED`: ai (bawaan) = route uang wajib berkunci untuk agen AI · all = semua klien · off."""
    mode = (os.environ.get("IDEMPOTENCY_REQUIRED") or "ai").strip().lower()
    return mode if mode in REQUIRED_MODES else "ai"


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _json_response(status: int, code: str, message: str, headers: Optional[dict] = None):
    from starlette.responses import JSONResponse

    from core.exceptions import error_envelope
    return JSONResponse(status_code=status, content=error_envelope(code, message), headers=headers)


def parse_key(raw: Optional[str]) -> Optional[str]:
    """Nilai header → kunci (sf-string IETF `"..."` atau token polos). None = tidak ada; ValueError = tidak valid."""
    if raw is None:
        return None
    key = raw.strip()
    if len(key) >= 2 and key[0] == key[-1] == '"':
        key = key[1:-1].strip()
    if not key:
        return None
    if not _KEY_RE.match(key):
        raise ValueError(f"{HEADER} harus 1–{MAX_LEN} karakter ASCII yang bisa dicetak (mis. UUID)")
    return key


def _identity(request) -> Optional[dict]:
    """Pengguna dari token akses (Bearer atau cookie, sama dengan `core.security.current_user`); None = anonim/tidak
    valid (route sendiri yang menolak). Hanya untuk namespace kunci — otorisasi tetap di route."""
    import jwt

    from core.config import settings
    from core.security import ACCESS_COOKIE
    auth = request.headers.get("authorization") or ""
    via_cookie = not auth.lower().startswith("bearer ")
    token = request.cookies.get(ACCESS_COOKIE) if via_cookie else auth.split(" ", 1)[1].strip()
    if not token:
        return None
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
    except Exception:  # noqa: BLE001 — token kedaluwarsa/rusak → route menjawab 401
        return None
    if payload.get("type") != "access" or not payload.get("sub"):
        return None
    agent = payload.get("via") == "ai_agent"
    return {"user_id": str(payload["sub"]), "payload": payload, "via_cookie": via_cookie, "agent": agent,
            "via": "ai_agent" if agent else ("web" if via_cookie else "api")}


def _canonical_body(content_type: str, body: bytes) -> bytes:
    ct = (content_type or "").lower()
    if body and "json" in ct:
        try:
            return json.dumps(json.loads(body), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                              default=str).encode()
        except ValueError:
            return body
    if body and "multipart/form-data" in ct:
        m = re.search(r'boundary="?([^";]+)"?', content_type or "", re.I)
        if m:  # boundary acak per percobaan (browser) → dinormalkan agar retry tidak dianggap isi berbeda
            return body.replace(m.group(1).encode("latin-1", "ignore"), b"BOUNDARY")
    return body


def http_fingerprint(method: str, path: str, query_string: bytes, content_type: str, body: bytes) -> str:
    """Sidik permintaan HTTP: metode + path + query (urut) + body kanonik."""
    q = sorted(parse_qsl((query_string or b"").decode("latin-1"), keep_blank_values=True))
    h = hashlib.sha256(f"{method}\n{path}\n{json.dumps(q)}\n".encode())
    h.update(_canonical_body(content_type, body))
    return h.hexdigest()


def http_record_id(user_id: str, key: str) -> str:
    return _record_id(user_id, "http", key)


async def http_status(user_id: str, key: Optional[str]) -> Optional[str]:
    """Keadaan permintaan HTTP berkunci: "done" | "running" (klaimnya masih berlaku) | "stopped" (klaim habis tanpa hasil:
    prosesnya mati) | None (tidak tercatat: belum sampai ke route, atau dijawab 4xx/5xx sehingga kuncinya dilepas)."""
    if not key:
        return None
    rec = await get_db()[COLLECTION].find_one({"_id": http_record_id(user_id, key)}, {"status": 1, "lease_until": 1})
    if not rec or rec.get("status") == "done":
        return (rec or {}).get("status")
    return "running" if (rec.get("lease_until") or "") >= _iso(datetime.now(timezone.utc)) else "stopped"


async def _read_body(receive) -> tuple[list, bytes, bool]:
    """Baca body permintaan (pesan asli disimpan untuk diputar ke aplikasi). complete=False bila terlalu besar/putus."""
    msgs, size = [], 0
    while True:
        msg = await receive()
        msgs.append(msg)
        if msg["type"] != "http.request":
            return msgs, b"", False
        size += len(msg.get("body", b""))
        if not msg.get("more_body", False):
            return msgs, b"".join(m.get("body", b"") for m in msgs), True
        if size > MAX_BODY:
            return msgs, b"", False


def _replaying(msgs: list, receive):
    queue = list(msgs)

    async def _receive():
        if queue:
            return queue.pop(0)
        return await receive()
    return _receive


async def _release(rid: str, attempt: str) -> None:
    try:
        await get_db()[COLLECTION].delete_one({"_id": rid, "attempt": attempt, "status": "processing"})
    except Exception:  # noqa: BLE001 — klaim tertinggal diambil alih setelah lease habis
        logger.exception("idempotency_release_failed")


class IdempotencyMiddleware:
    """ASGI murni (bukan BaseHTTPMiddleware: body & respons dialirkan apa adanya). Pasang PALING DALAM di antara
    middleware pengguna (di dalam rate limit & request-id) agar 429 tidak mengklaim dan galat tetap dibungkus 500."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") not in MUTATING:
            return await self.app(scope, receive, send)
        path = scope.get("path") or ""
        if not path.startswith("/api/") or path.startswith(SKIP_PREFIXES):
            return await self.app(scope, receive, send)
        from starlette.requests import Request

        from core import money_routes
        request = Request(scope)
        method = scope["method"]
        try:
            key = parse_key(request.headers.get(HEADER))
        except ValueError as e:
            return await _json_response(400, "IDEMPOTENCY_KEY_INVALID", str(e))(scope, receive, send)
        if not key:
            hit = money_routes.match(method, path)
            if hit:
                ident = _identity(request)
                mode = required_mode()
                if ident and (mode == "all" or (mode == "ai" and ident["agent"])):
                    return await _json_response(
                        400, "IDEMPOTENCY_KEY_REQUIRED",
                        f"{method} {hit[0]} adalah mutasi uang — kirim header {HEADER} (unik per aksi pengguna)",
                    )(scope, receive, send)
                logger.warning(f"idempotency_key_missing {method} {hit[0]}",
                               extra={"route": hit[0], "method": method, "error_code": "IDEMPOTENCY_KEY_MISSING",
                                      "user_id": (ident or {}).get("user_id")})
            return await self.app(scope, receive, send)
        ident = _identity(request)
        if not ident:
            return await self.app(scope, receive, send)
        return await self._handle(scope, receive, send, request, key, ident)

    async def _handle(self, scope, receive, send, request, key: str, ident: dict):
        method, path = scope["method"], scope["path"]
        msgs, body, complete = await _read_body(receive)
        receive2 = _replaying(msgs, receive)
        if not complete:
            logger.warning(f"idempotency_skipped_body {method} {path}", extra={"route": path, "method": method})
            return await self.app(scope, receive2, send)
        fp = http_fingerprint(method, path, scope.get("query_string", b""), request.headers.get("content-type", ""),
                              body)
        rid = http_record_id(ident["user_id"], key)
        attempt = uuid.uuid4().hex
        try:
            outcome, rec = await self._claim(rid, attempt, fp, key, ident, method, path)
        except Exception:  # noqa: BLE001 — penyimpanan kunci gagal (DB) → jangan blokir; handler tetap atomik sendiri
            logger.exception("idempotency_store_unavailable")
            return await self.app(scope, receive2, send)
        if outcome == "mismatch":
            resp = _json_response(422, "IDEMPOTENCY_KEY_REUSED",
                                  f"{HEADER} sudah dipakai untuk permintaan lain (metode/path/isi berbeda) — "
                                  "buat kunci baru")
        elif outcome == "busy":
            resp = _json_response(409, "IDEMPOTENCY_IN_PROGRESS",
                                  "Permintaan yang sama sedang diproses — tunggu sebentar lalu muat ulang data")
        elif outcome == "done":
            scope.setdefault("state", {})["user_id"] = ident["user_id"]   # log akses (RequestIDMiddleware)
            resp = await self._replay_or_deny(rec, ident, request)
        else:   # claimed / taken_over
            return await self._run(scope, receive2, send, rid, attempt)
        return await resp(scope, receive2, send)

    async def _claim(self, rid: str, attempt: str, fp: str, key: str, ident: dict, method: str, path: str):
        """Klaim atomik → ("claimed"|"taken_over"|"done"|"busy"|"mismatch", catatan)."""
        db = get_db()
        now = datetime.now(timezone.utc)
        lease = _iso(now + timedelta(seconds=_lease_seconds()))
        doc = {"_id": rid, "id": rid, "kind": "http", "user_id": ident["user_id"], "via": ident["via"],
               "key_hash": hashlib.sha256(key.encode()).hexdigest(), "method": method, "path": path, "fingerprint": fp,
               "status": "processing", "attempt": attempt, "lease_until": lease, "response": None,
               "created_at": _iso(now), "updated_at": _iso(now)}
        for _ in range(3):
            try:
                await db[COLLECTION].insert_one(dict(doc))
                return "claimed", None
            except DuplicateKeyError:
                rec = await db[COLLECTION].find_one({"_id": rid})
            if rec is None:
                continue    # baru dilepas percobaan lain (4xx/5xx) → klaim lagi
            if rec.get("fingerprint") != fp:
                return "mismatch", rec
            if rec.get("status") == "done":
                return "done", rec
            if (rec.get("lease_until") or "") >= _iso(now):
                return "busy", rec
            # klaim macet (proses mati di tengah) → ambil alih atomik; yang kalah = busy
            taken = await db[COLLECTION].find_one_and_update(
                {"_id": rid, "status": "processing", "attempt": rec.get("attempt"), "fingerprint": fp},
                {"$set": {"attempt": attempt, "lease_until": lease, "updated_at": _iso(now), "taken_over": True}})
            if taken:
                logger.warning(f"idempotency_lease_takeover {method} {path}", extra={"route": path, "method": method})
                return "taken_over", taken
            return "busy", rec
        return "busy", None

    @staticmethod
    async def _replay_or_deny(rec: dict, ident: dict, request):
        """Putar ulang hanya untuk sesi yang masih sah (syarat sama dengan `current_user`)."""
        from core.security import MFA_ENROLL_CLAIM, _same_origin, is_active_user, mfa_enroll_error, token_revoked
        if ident["via_cookie"] and not _same_origin(request):
            return _json_response(403, "CSRF_ORIGIN_MISMATCH", "Cross-origin request ditolak")
        user = await get_db().users.find_one({"id": ident["user_id"], "deleted_at": None}, {"password_hash": 0})
        if not is_active_user(user) or token_revoked(ident["payload"], user):
            return _json_response(401, "TOKEN_REVOKED", "Sesi sudah berakhir — silakan login ulang")
        if ident["payload"].get(MFA_ENROLL_CLAIM):   # sesi wajib-enrol 2FA: hanya /api/auth/* (tidak lewat sini)
            err = mfa_enroll_error()
            return _json_response(err.status_code, err.code, err.message)
        return IdempotencyMiddleware._replay(rec)

    async def _run(self, scope, receive, send, rid: str, attempt: str) -> None:
        cap = {"status": None, "headers": [], "chunks": [], "size": 0, "overflow": False}

        async def _send(message):
            if message["type"] == "http.response.start":
                cap["status"], cap["headers"] = message["status"], list(message.get("headers") or [])
            elif message["type"] == "http.response.body" and not cap["overflow"]:
                chunk = message.get("body", b"")
                cap["size"] += len(chunk)
                if cap["size"] > MAX_STORED_RESPONSE:
                    cap["overflow"], cap["chunks"] = True, []
                else:
                    cap["chunks"].append(chunk)
            await send(message)

        try:
            await self.app(scope, receive, _send)
        except BaseException:
            await _release(rid, attempt)   # galat tak tertangani (→ 500) / dibatalkan: boleh diulang
            raise
        status = cap["status"]
        if status is None or status >= 400:
            await _release(rid, attempt)   # 4xx tidak mengunci kunci; 5xx bisa diulang
            return
        hdrs = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in cap["headers"]}
        ct = hdrs.get("content-type", "")
        storable = not cap["overflow"] and "set-cookie" not in hdrs and (
            ct.startswith("application/json") or ct.startswith("text/"))
        body = b"".join(cap["chunks"]) if storable else b""
        try:
            text = body.decode("utf-8") if storable else None
        except UnicodeDecodeError:
            storable, text = False, None
        response = {"status": status, "content_type": ct, "stored": storable, "body": text}
        try:
            await get_db()[COLLECTION].update_one(
                {"_id": rid, "attempt": attempt},
                {"$set": {"status": "done", "response": response, "updated_at": _now()}})
        except Exception:  # noqa: BLE001 — catatan tetap "processing" → ulangan 409 sampai lease habis (tidak ganda)
            logger.exception("idempotency_finalize_failed")

    @staticmethod
    def _replay(rec: dict):
        from starlette.responses import Response
        resp = rec.get("response") or {}
        if not resp.get("stored"):
            return _json_response(409, "IDEMPOTENCY_REPLAY_UNAVAILABLE",
                                  "Permintaan dengan kunci ini sudah berhasil diproses, tetapi responsnya tidak bisa "
                                  "diputar ulang — muat ulang data untuk melihat hasilnya", {REPLAY_HEADER: "true"})
        headers = {REPLAY_HEADER: "true"}
        if resp.get("content_type"):
            headers["content-type"] = resp["content_type"]
        logger.info("idempotent_replay", extra={"route": rec.get("path"), "method": rec.get("method"),
                                                "user_id": rec.get("user_id")})
        return Response(content=(resp.get("body") or "").encode("utf-8"), status_code=int(resp.get("status") or 200),
                        headers=headers)
