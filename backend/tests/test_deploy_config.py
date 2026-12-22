"""W1-SEC: konfigurasi deploy — header keamanan halaman SPA (Caddy), jalur SSE chat agen, batas log container.

Dulu `deploy/Caddyfile` hanya mengirim nosniff/Referrer/XFO untuk halaman SPA: CSP & Permissions-Policy hanya ada di
respons API (backend/core/middleware.py), sehingga dokumen HTML — yang menjalankan skrip — tanpa CSP; `encode` gzip
berlaku juga untuk SSE (event tertahan di buffer encoder); log container json-file tanpa batas memenuhi disk.
Pemeriksaan statis (tanpa Caddy/Docker); uji nyata: `.github/scripts/deploy-e2e.sh` (CI docker).
"""
from __future__ import annotations

import pathlib
import re

import yaml

REPO = pathlib.Path(__file__).resolve().parents[2]
CADDY = (REPO / "deploy" / "Caddyfile").read_text()
SSE_PATH = "/api/ai/agent/runs/*/stream"


def _directives(csp: str) -> dict[str, str]:
    out = {}
    for part in csp.split(";"):
        part = part.strip()
        if part:
            name, _, value = part.partition(" ")
            out[name] = value.strip()
    return out


def _caddy_header(name: str) -> str:
    m = re.search(rf'^\s*{re.escape(name)} "([^"]+)"', CADDY, re.M)
    assert m, f"header {name} tidak ada di Caddyfile"
    return m.group(1)


def test_spa_csp_matches_backend_csp():
    from core.middleware import _CSP
    spa, api = _directives(_caddy_header("Content-Security-Policy")), _directives(_CSP)
    for name, value in api.items():                        # setiap direktif backend ada dengan nilai sama
        assert spa.get(name) == value, (name, spa.get(name), value)
    assert spa["media-src"] == "'self' blob:" and spa["connect-src"] == "'self' wss:"
    extra = set(spa) - set(api)
    assert extra <= {"frame-src", "object-src"}, extra      # tambahan khusus SPA beralasan (video YouTube, plugin)
    assert spa["object-src"] == "'none'" and "https://www.youtube.com" in spa["frame-src"]


def test_spa_permissions_policy_matches_backend():
    import inspect

    from core import middleware
    src = inspect.getsource(middleware.SecurityHeadersMiddleware)
    value = _caddy_header("Permissions-Policy")
    assert value == "camera=(), microphone=(self), geolocation=()"
    assert f'"{value}"' in src


def test_hsts_only_over_https():
    assert re.search(r"@https protocol https\s*\n\s*header @https Strict-Transport-Security", CADDY)
    assert len(re.findall(r"Strict-Transport-Security", CADDY)) == 1


def test_sse_route_unbuffered_uncompressed_and_before_backend():
    sse = CADDY.index("handle @sse {")
    assert sse < CADDY.index("handle @backend {")
    block = CADDY[sse:CADDY.index("\n\t}\n", sse)]
    assert "reverse_proxy backend:8001" in block and "flush_interval -1" in block
    assert "header_down X-Accel-Buffering no" in block        # nginx host di depan (mode VPS bersama) juga tidak buffer
    assert f"@sse path {SSE_PATH}" in CADDY
    assert f"@compress not path {SSE_PATH}" in CADDY and re.search(r"^\tencode @compress ", CADDY, re.M)
    assert not re.search(r"^\tencode (zstd|gzip)", CADDY, re.M)   # tidak ada encode tanpa matcher


def test_csp_header_only_on_spa_handler():
    """Respons /api & berkas publik membawa header backend (berkas: CSP sandbox) — CSP Caddy tidak boleh menimpanya."""
    spa = CADDY.index("\thandle {\n")
    assert CADDY.index("Content-Security-Policy") > spa


def test_every_compose_service_has_bounded_json_logs():
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())
    for name, svc in compose["services"].items():
        log = svc.get("logging") or {}
        assert log.get("driver") == "json-file", name
        assert log.get("options", {}).get("max-size") and log["options"].get("max-file"), name


def test_deploy_e2e_checks_spa_headers():
    e2e = (REPO / ".github" / "scripts" / "deploy-e2e.sh").read_text()
    assert "content-security-policy: default-src 'self';" in e2e and "permissions-policy:" in e2e
    assert "x-accel-buffering: no" in e2e and "backup GAGAL" in e2e
