"""W1-SEC: laporan galat klien `POST /api/errors/client` (publik, tanpa login) — aman dibanjiri & tanpa data sensitif.

Dulu: body dibaca utuh tanpa batas ukuran, pesan dicatat apa adanya (email/telepon pelanggan di pesan galat ikut ke log,
baris baru bisa memalsukan baris log), dan frontend produksi tidak pernah mengirim (hanya bila REACT_APP_BACKEND_URL
terisi — di produksi kosong). Tanpa jaringan: aplikasi in-process di atas mongomock.
"""
from __future__ import annotations

import json
import logging

import pytest

from tests.inprocess_api import client, fresh_db, run


def _post(body: bytes | str | dict, headers: dict | None = None):
    async def go():
        async with client() as c:
            data = body if isinstance(body, (bytes, str)) else json.dumps(body)
            return await c.post("/api/errors/client", content=data,
                                headers={"Content-Type": "application/json", **(headers or {})})
    return run(go())


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@pytest.fixture()
def caplines():
    """Handler langsung di logger modul (server.py mengganti handler root saat diimpor — caplog tidak andal)."""
    log = logging.getLogger("aurora.client_errors")
    h = _Capture()
    log.addHandler(h)
    yield h.lines
    log.removeHandler(h)


def test_report_is_logged_masked_and_without_query_string(monkeypatch, caplines):
    fresh_db(monkeypatch, "t_client_errors")
    r = _post({"error_ref": "ERR-ABC123", "scope": "Finance Portal", "source": "boundary",
               "message": "Gagal simpan pelanggan budi@contoh.com 081234567890\nFAKE LOG LINE level=critical",
               "stack": "TypeError: x is undefined\n    at Foo (main.js:1:2)\n    at Bar (main.js:3:4)\n    at Baz",
               "url": "https://erp.contoh.com/erp/finance/ar?token=rahasia#x", "user_agent": "Mozilla/5.0"})
    assert r.status_code == 200 and r.json()["data"]["logged"] is True
    [line] = caplines
    assert "ref=ERR-ABC123" in line and "scope=Finance Portal" in line and "path=/erp/finance/ar " in line
    assert "budi@contoh.com" not in line and "081234567890" not in line          # PII disamarkan
    assert "\n" not in line and "FAKE LOG LINE" in line                            # tidak bisa memecah baris log
    assert "token=rahasia" not in line and "Mozilla" not in line                   # tanpa query string & user agent
    assert "at Foo" in line and "at Bar" not in line                               # hanya 2 baris teratas stack


def test_oversized_or_invalid_body_is_ignored(monkeypatch, caplines):
    fresh_db(monkeypatch, "t_client_errors2")
    big = json.dumps({"message": "x" * 40_000})
    r = _post(big)
    assert r.status_code == 200 and r.json()["data"]["logged"] is False
    r = _post("bukan json")
    assert r.status_code == 200 and r.json()["data"]["logged"] is False
    r = _post("[1, 2]")
    assert r.status_code == 200 and r.json()["data"]["logged"] is False
    assert caplines == []


def test_oversized_body_without_content_length_stops_at_limit(monkeypatch):
    """Body bertahap (tanpa Content-Length) dibaca hanya sampai batas."""
    from starlette.requests import Request

    from services.client_errors import MAX_BODY_BYTES, read_limited_json
    chunks = [b'{"message": "', b"x" * MAX_BODY_BYTES, b'"}']
    sent = []

    async def receive():
        body = chunks.pop(0)
        sent.append(len(body))
        return {"type": "http.request", "body": body, "more_body": bool(chunks)}

    req = Request({"type": "http", "method": "POST", "headers": [], "path": "/api/errors/client"}, receive)
    assert run(read_limited_json(req)) is None
    assert len(sent) == 2                                                          # potongan ketiga tidak dibaca


def test_endpoint_is_in_public_form_rate_limit_bucket():
    from starlette.requests import Request

    from core.middleware import RateLimitMiddleware
    req = Request({"type": "http", "method": "POST", "path": "/api/errors/client", "headers": [],
                   "client": ("203.0.113.5", 1234)})
    mw = RateLimitMiddleware.__new__(RateLimitMiddleware)       # _classify tidak memakai state instance
    assert mw._classify(req)[0] == "public_form"


def test_frontend_reports_with_relative_url_and_rate_limit():
    """ErrorBoundary & logger.error memakai errorReporter: URL relatif bila REACT_APP_BACKEND_URL kosong (produksi)."""
    import pathlib
    fe = pathlib.Path(__file__).resolve().parents[2] / "frontend" / "src"
    rep = (fe / "lib" / "errorReporter.js").read_text()
    assert '(process.env.REACT_APP_BACKEND_URL || "").replace' in rep and "`${base}/api/errors/client`" in rep
    assert "MAX_PER_WINDOW = 3" in rep and "user_agent" not in rep
    eb = (fe / "components" / "shared" / "ErrorBoundary.jsx").read_text()
    assert "reportClientError(" in eb and "if (backendUrl)" not in eb
    assert "reportClientError(" in (fe / "lib" / "logger.js").read_text()


def test_unicode_separators_surrogates_and_tokens_are_neutralised(monkeypatch, caplines):
    """U+2028/U+0085 dianggap baris baru oleh sebagian penampil log; surrogate sendirian membuat handler UTF-8 gagal menulis
    (galat hilang + traceback logging); token di pesan galat tidak boleh masuk log."""
    fresh_db(monkeypatch, "t_client_errors")
    jwt = "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiJ1LTEifQ" + "." + "c2lnbmF0dXJlLXVqaQ"
    raw = json.dumps({"message": f"a\u2028FAKE\u0085b\u202ec {jwt} Bearer {'q' * 30} token={'z' * 12}",
                      "stack": f"Error: {jwt[:40]}\n at x", "path": "/erp/x"})
    raw = raw.replace("a\\u2028", "a\\ud800\\u2028")                                  # surrogate sendirian, sah di JSON
    r = _post(raw)
    assert r.status_code == 200 and r.json()["data"]["logged"] is True
    [line] = caplines
    line.encode("utf-8")                                                               # kode lama: UnicodeEncodeError
    assert len(line.splitlines()) == 1 and "\u202e" not in line                       # kode lama: 3 baris
    assert "FAKE" in line and "[token]" in line
    assert "eyJ" not in line and "q" * 30 not in line and "z" * 12 not in line


def test_ordinary_error_messages_are_not_masked():
    """Penyamaran tidak merusak pesan galat biasa yang dibutuhkan untuk diagnosa."""
    from services.client_errors import summarize
    for msg in ("Unexpected token '<', \"<!DOCTYPE \"... is not valid JSON", "Cannot read properties of undefined (reading 'token')",
                "Loading chunk 4821 failed.", "Request failed with status code 401"):
        assert summarize({"message": msg})["msg"] == msg
