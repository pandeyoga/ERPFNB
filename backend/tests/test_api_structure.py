"""Konvensi struktur API — tanpa jaringan (aplikasi FastAPI asli in-process di atas mongomock).

- Tidak ada route terdaftar yang berakhiran "/" (dulu hanya 8 endpoint contoh lewat server hidup; kini SEMUA route).
- `redirect_slashes=False`: permintaan berakhiran "/" → 400 TRAILING_SLASH (middleware `reject_trailing_slash`),
  bukan 404 atau 307 (307 memutus POST/PUT karena body dikirim ulang ke URL lain).
- Middleware tidak mengganggu path yang benar.
"""
import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute

from tests.inprocess_api import app, client, fresh_db, make_user, run

pytestmark = pytest.mark.structure


def test_no_registered_route_ends_with_slash():
    application = app()
    assert application.router.redirect_slashes is False
    paths = [r.path for r in application.routes if isinstance(r, (APIRoute, APIWebSocketRoute))]
    assert len(paths) > 300  # seluruh router ikut terdaftar
    bad = sorted(p for p in paths if p != "/" and p.endswith("/"))
    assert not bad, f"route berakhiran '/': {bad}"


def test_api_root_with_slash_is_rejected_not_dead_route(monkeypatch):
    """Route mati `GET /api/` (server.root) dihapus: middleware menolak "/" akhir sebelum routing, jadi route itu tidak
    pernah tercapai. Permintaan ke `/api/` tetap 400 TRAILING_SLASH; probe hidup = `/api/health`."""
    fresh_db(monkeypatch, "api_structure_root")
    application = app()
    assert "/api/" not in {r.path for r in application.routes if isinstance(r, APIRoute)}

    async def go():
        async with client() as c:
            r = await c.get("/api/")
            assert r.status_code == 400 and r.json()["code"] == "TRAILING_SLASH"
            h = await c.get("/api/health")
            assert h.status_code == 200, h.text[:200]

    run(go())


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/finance/journals/"),
    ("GET", "/api/procurement/prs/"),
    ("GET", "/api/hr/employees/"),
    ("GET", "/api/anomalies/"),
    ("GET", "/api/ar/invoices/"),
    ("POST", "/api/finance/bank-recon/sessions/fake-id/commit/"),
    ("PATCH", "/api/finance/payments/x/"),
])
def test_trailing_slash_is_400_not_404_or_307(monkeypatch, method, path):
    db = fresh_db(monkeypatch, "api_structure_slash")

    async def go():
        hdr = await make_user(db, ["*"])
        async with client() as c:
            r = await c.request(method, path, headers=hdr, json={} if method != "GET" else None, follow_redirects=False)
        assert r.status_code == 400, (r.status_code, r.text[:200])
        body = r.json()
        assert body["code"] == "TRAILING_SLASH" and body["success"] is False
        assert f"Gunakan: {path.rstrip('/')}" in body["message"]

    run(go())


def test_trailing_slash_rejected_before_auth(monkeypatch):
    """Tanpa token pun jawabannya 400 (bukan 401 lalu klien mengulang ke URL yang tetap salah)."""
    fresh_db(monkeypatch, "api_structure_noauth")

    async def go():
        async with client() as c:
            r = await c.get("/api/finance/journals/")
        assert r.status_code == 400 and r.json()["code"] == "TRAILING_SLASH"

    run(go())


def test_correct_paths_pass_through_middleware(monkeypatch):
    db = fresh_db(monkeypatch, "api_structure_ok")

    async def go():
        hdr = await make_user(db, ["*"])
        async with client() as c:
            for path in ("/api/finance/journals", "/api/master/bank-accounts", "/api/health"):
                r = await c.get(path, headers=hdr)
                assert r.status_code == 200, (path, r.status_code, r.text[:200])

    run(go())
