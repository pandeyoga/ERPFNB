"""Phase 10 ASGI middlewares: request_id + access logging + rate limiting + security headers."""
import logging
import time
import uuid
from typing import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .rate_limiter import RateLimiter, RateLimitDecision

import os as _os

_LOOPBACK_BYPASS = _os.environ.get("RATE_LIMIT_BYPASS_LOOPBACK", "false").lower() == "true"
_TRUSTED_PROXY_HOPS = int(_os.environ.get("TRUSTED_PROXY_HOPS", "1"))
# S-13 / R3-07 + R3-17 (audit data 2026-12-12): X-Forwarded-For hanya dipercaya bila koneksi langsung datang dari proxy
# kita (Caddy/nginx di jaringan Docker privat). Klien yang menjangkau backend langsung (LAN, VPS bersama, port terbuka)
# tidak bisa lagi memalsukan IP untuk mendapat kuota rate limit baru. Loopback TIDAK dipercaya bawaan (di Docker proxy
# datang dari IP jaringan bridge); proxy di host yang sama tanpa Docker → TRUSTED_PROXY_CIDRS=127.0.0.1/32,::1/128.
_DEFAULT_TRUSTED_PROXIES = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7"


def _parse_cidrs(raw: str) -> tuple:
    import ipaddress
    nets = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            logging.getLogger("aurora.access").warning("TRUSTED_PROXY_CIDRS: entri tidak valid diabaikan: %s", part)
    return tuple(nets)


_TRUSTED_PROXIES = _parse_cidrs(_os.environ.get("TRUSTED_PROXY_CIDRS", _DEFAULT_TRUSTED_PROXIES))


def _is_trusted_proxy(host: str | None) -> bool:
    import ipaddress
    try:
        ip = ipaddress.ip_address((host or "").strip())
    except ValueError:
        return False
    return any(ip in net for net in _TRUSTED_PROXIES if ip.version == net.version)


def client_ip(request: Request) -> str:
    """SEC-17: take the IP appended by our trusted proxy chain (right side of XFF), not the client-controlled left side.

    XFF hanya dibaca bila peer langsung adalah proxy tepercaya (`TRUSTED_PROXY_CIDRS`); selain itu IP soket."""
    peer = request.client.host if request.client else None
    xff = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    if xff and _TRUSTED_PROXY_HOPS > 0 and _is_trusted_proxy(peer):
        return xff[-min(_TRUSTED_PROXY_HOPS, len(xff))]
    return peer or "unknown"

logger = logging.getLogger("aurora.access")

_X_REQ_ID = "X-Request-ID"

# CSP baseline untuk React SPA (unsafe-inline dibutuhkan untuk styled-components/TailwindCSS)
_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: blob: https:; "
    "media-src 'self' blob:; "  # audio jawaban TTS server (objectURL)
    "connect-src 'self' wss:; "
    "frame-ancestors 'none'; "
    "base-uri 'self'; "
    "form-action 'self';"
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Tambah security headers ke semua response (A8 fix: SEC-003)."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        resp = await call_next(request)
        # Skip security headers untuk preflight CORS (browser menangani sendiri)
        if request.method == "OPTIONS":
            return resp
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        # microphone=(self): dikte & Mode suara Asisten AI (components/ai/voice) di origin sendiri saja
        resp.headers["Permissions-Policy"] = "camera=(), microphone=(self), geolocation=()"
        # Response berkas (core/file_safety.py) membawa CSP sandbox sendiri — jangan ditimpa CSP SPA (S-05 / R3-03).
        resp.headers.setdefault("Content-Security-Policy", _CSP)
        return resp


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Generate atau propagate X-Request-ID dan time request.
    Attaches request_id ke request.state dan ke setiap log record via contextvars.
    """

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        rid = request.headers.get(_X_REQ_ID) or str(uuid.uuid4())
        request.state.request_id = rid
        request.state.start_ns = time.perf_counter_ns()
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = (time.perf_counter_ns() - request.state.start_ns) / 1e6
            logger.exception(
                "unhandled_exception",
                extra={
                    "request_id": rid,
                    "route": request.url.path,
                    "method": request.method,
                    "duration_ms": round(duration_ms, 2),
                    "status_code": 500,
                },
            )
            # Answer with the standard envelope instead of re-raising: a re-raise inside
            # BaseHTTPMiddleware surfaces as a plain-text 500 or a dropped connection.
            return JSONResponse(
                status_code=500,
                headers={_X_REQ_ID: rid},
                content={"success": False, "data": None, "meta": {"request_id": rid},
                         "errors": [{"code": "INTERNAL_ERROR",
                                     "message": f"Terjadi kesalahan server (ref {rid[:8]})"}]},
            )
        duration_ms = (time.perf_counter_ns() - request.state.start_ns) / 1e6
        response.headers[_X_REQ_ID] = rid
        # Access log line
        try:
            ip = client_ip(request)   # R3-17: bukan XFF paling kiri (dikendalikan klien)
            user_id = getattr(request.state, "user_id", None)
            level = logging.INFO if response.status_code < 500 else logging.ERROR
            logger.log(
                level,
                f"{request.method} {request.url.path} -> {response.status_code} ({duration_ms:.1f}ms)",
                extra={
                    "request_id": rid,
                    "route": request.url.path,
                    "method": request.method,
                    "status_code": response.status_code,
                    "duration_ms": round(duration_ms, 2),
                    "client_ip": ip,
                    "user_id": user_id,
                },
            )
            # Track in metrics (lightweight, in-memory)
            from services import metrics_service
            metrics_service.record_request(
                route=request.url.path,
                method=request.method,
                status_code=response.status_code,
                duration_ms=duration_ms,
            )
        except Exception:  # noqa: BLE001
            pass
        await _audit_file_download(request, response)
        return response


# S-19 / R3-13 (audit data 2026-12-12): unduhan berkas (ekspor Excel/CSV/PDF/ZIP) oleh pengguna login = akses data
# massal → satu entri audit_log per unduhan (siapa, route, parameter, tipe berkas). Dulu hanya ekspor Data Management
# yang tercatat; ekspor laporan/dataset AI/PR tidak meninggalkan jejak. Pratinjau lampiran (inline) tidak dicatat.
_EXPORT_TYPES = ("text/csv", "spreadsheetml", "ms-excel", "application/pdf", "application/zip", "application/json")
_AUDIT_SKIP_PREFIXES = ("/api/uploads/", "/api/files/", "/api/health")


async def _audit_file_download(request: Request, response: Response) -> None:
    try:
        user_id = getattr(request.state, "user_id", None)
        if not user_id or response.status_code >= 400 or request.url.path.startswith(_AUDIT_SKIP_PREFIXES):
            return
        cd = (response.headers.get("content-disposition") or "").lower()
        ct = (response.headers.get("content-type") or "").lower()
        if "attachment" not in cd or not any(t in ct for t in _EXPORT_TYPES):
            return
        from core.audit import log as audit_log
        params = {k: (v if len(v) <= 100 else v[:100]) for k, v in list(request.query_params.items())[:20]}
        await audit_log(user_id=user_id, entity_type="data_access", entity_id=request.url.path, action="export_download",
                        after={"method": request.method, "path": request.url.path, "params": params,
                               "content_type": ct.split(";")[0], "via_ai_agent": request.headers.get("x-ai-agent") == "1",
                               "ip": client_ip(request)})
    except Exception:  # noqa: BLE001 — audit tidak boleh menggagalkan unduhan
        logger.exception("export_audit_failed")


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Token-bucket rate limiter untuk /api/* routes.

    Buckets:
      - login:       10 req/min per (email-or-ip)
      - ai:          30 req/min per user_id       (heavy LLM calls)
      - public_form: 10 req/min dan 60 req/jam per FORMULIR per ip (anti-spam form publik); batas per nomor HP ada di
                     services/public_form_limits.py
      - page_view:  120 req/min per ip             (pencatat kunjungan halaman situs)
      - api:       1000 req/min per user_id        (general)
    Excluded routes: /api/health, /api/, OPTIONS preflight.
    """

    EXCLUDED = ("/api/health", "/api/")

    # Route prefix yang termasuk bucket public_form (anti-spam). S6: tiap prefix = satu formulir dengan kuotanya sendiri.
    PUBLIC_FORM_PATHS = (
        "/api/public/reservations",
        "/api/public/jobs/apply",
        "/api/public/contact",              # M-309: formulir kontak situs
        "/api/loyalty/register",
        "/api/loyalty/password/forgot",     # M-289
        "/api/loyalty/password/set",
        "/api/errors/client",               # S-17: laporan galat klien tanpa login
    )
    # S6: dulu berbagi kuota dengan formulir, jadi tamu yang membuka beberapa halaman tidak bisa mengirim formulir
    PAGE_VIEW_PATHS = ("/api/public/analytics/track", "/api/admin/cms/analytics/track")     # S-17 / R3-11: keduanya tanpa login
    # S-18 / R3-12: webhook tanpa login (Telegram) tidak lagi dikecualikan dari limiter — bucket sendiri per IP.
    WEBHOOK_PATHS = ("/api/telegram/webhook",)

    def __init__(self, app, limiter: RateLimiter):
        super().__init__(app)
        self.limiter = limiter

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        path = request.url.path
        if request.method == "OPTIONS" or not path.startswith("/api/") or path in self.EXCLUDED:
            return await call_next(request)
        # SEC-17: bypass only for a real loopback socket (never from a client header), opt-in via env
        peer = request.client.host if request.client else ""
        if _LOOPBACK_BYPASS and peer in ("127.0.0.1", "::1") and not request.headers.get("x-forwarded-for"):
            return await call_next(request)

        bucket, key = self._classify(request)
        decision: RateLimitDecision = await self.limiter.check(bucket, key)
        if bucket == "public_form" and decision.allowed:
            hourly = await self.limiter.check("public_form_hour", key)
            decision = decision if hourly.allowed else hourly
        if not decision.allowed:
            from core.exceptions import error_envelope, wait_label
            what = "kiriman dari jaringan ini" if bucket == "public_form" else "request"
            resp = JSONResponse(
                status_code=429,
                content=error_envelope(
                    "RATE_LIMIT_EXCEEDED",
                    f"Terlalu banyak {what}. Coba lagi dalam {wait_label(decision.retry_after_sec)}.",
                ),
            )
            self._apply_headers(resp, decision)
            return resp
        response = await call_next(request)
        self._apply_headers(response, decision)
        return response

    def _classify(self, request: Request) -> tuple[str, str]:
        path = request.url.path
        method = request.method
        if path.startswith("/api/auth/login") or path.startswith("/api/auth/mfa/verify"):   # 2FA: kuota login per IP
            return "login", client_ip(request)
        if any(path.startswith(p) for p in ("/api/loyalty/login", "/api/loyalty/auth/login", "/api/public/loyalty/login")):
            return "login", client_ip(request)
        # Bucket "ai" hanya untuk request yang memanggil model (POST/PUT/…); GET (status, polling run agen,
        # riwayat, file, pemakaian) dan Dashboard AI (pins: tanpa model) memakai bucket umum — polling run tiap
        # ~1–2 detik tidak boleh menghabiskan kuota 30/menit.
        # Suara (STT/TTS, tanpa model Claude): Mode suara membacakan per kalimat → beberapa /voice/speak per jawaban.
        if path.startswith("/api/ai/agent/voice/") and method != "GET":
            return "voice", self._user_key(request)
        if (path.startswith("/api/ai/") or path.startswith("/api/executive/qa")) and method != "GET" \
                and not path.startswith("/api/ai/agent/pins"):
            uid = self._user_key(request)
            return "ai", uid
        if any(path.startswith(p) for p in self.WEBHOOK_PATHS):
            return "webhook", client_ip(request)
        # Anti-spam untuk public form endpoints (POST only)
        if method == "POST":
            if path.startswith(self.PAGE_VIEW_PATHS):
                return "page_view", client_ip(request)
            form = next((p for p in self.PUBLIC_FORM_PATHS if path.startswith(p)), None)
            if form:
                return "public_form", f"{form}:{client_ip(request)}"
        return "api", self._user_key(request)

    @staticmethod
    def _user_key(request: Request) -> str:
        # SEC-17: key by verified JWT subject; random/forged tokens fall back to the client IP.
        # Browser memakai cookie httpOnly (bukan header Bearer) — tanpa ini semua staf di balik satu IP kantor
        # berbagi satu kuota.
        from core.security import ACCESS_COOKIE
        auth = request.headers.get("authorization", "")
        token = auth.split(" ", 1)[1].strip() if auth.lower().startswith("bearer ") else request.cookies.get(ACCESS_COOKIE)
        if token:
            try:
                import jwt as _jwt
                from core.config import settings as _s
                sub = _jwt.decode(token, _s.jwt_secret, algorithms=[_s.jwt_algorithm]).get("sub")
                if sub:
                    return f"user:{sub}"
            except Exception:  # noqa: BLE001
                pass
        return f"ip:{client_ip(request)}"

    @staticmethod
    def _apply_headers(response: Response, decision: RateLimitDecision) -> None:
        response.headers["X-RateLimit-Limit"] = str(decision.limit)
        response.headers["X-RateLimit-Remaining"] = str(max(0, decision.remaining))
        response.headers["X-RateLimit-Reset"] = str(decision.reset_unix)
        if not decision.allowed:
            response.headers["Retry-After"] = str(decision.retry_after_sec)


# ── GZip kecuali unduhan yang sudah terkompresi ─────────────────────────────────────────────────────────────────
from starlette.middleware.gzip import GZipMiddleware  # noqa: E402

# Backup .tar.gz (Admin › Data Management) sudah gzip: dikompres ulang (level 9) hanya membakar CPU untuk file besar
# dan menghilangkan Content-Length (progres unduhan).
NO_GZIP_PREFIXES = ("/api/admin/data/backup",)  # /backup & /backups/{name}
# SSE chat agen (GET /api/ai/agent/runs/{id}/stream): tidak pernah dikompres — juga respons galatnya (401/404), agar
# jalur itu seragam "tanpa encoding" di proxy & uji deploy (Starlette sudah melewati text/event-stream, galat JSON tidak).
_SSE_PREFIX, _SSE_SUFFIX = "/api/ai/agent/runs/", "/stream"


class SelectiveGZipMiddleware(GZipMiddleware):
    def __init__(self, app, minimum_size: int = 500, compresslevel: int = 9, skip_prefixes=NO_GZIP_PREFIXES):
        super().__init__(app, minimum_size=minimum_size, compresslevel=compresslevel)
        self.skip_prefixes = tuple(skip_prefixes)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("type") == "http" and (path.startswith(self.skip_prefixes)
                                            or (path.startswith(_SSE_PREFIX) and path.endswith(_SSE_SUFFIX))):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)
