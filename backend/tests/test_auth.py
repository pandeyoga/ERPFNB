"""Autentikasi dasar lewat HTTP — tanpa jaringan (aplikasi FastAPI asli in-process di atas mongomock).

Dulu tes integrasi terhadap server hidup + akun demo. Kini pengguna dibuat seperti `routers/admin.create_user`
(`tests/inprocess_api.make_user`) dengan hash sandi asli (`core.security.hash_password`):
  login (berhasil · sandi salah · pengguna tak dikenal · email tidak valid) → /me (Bearer & cookie) → logout →
  refresh (token palsu / tanpa token) → RBAC /admin/users → ganti sandi (sandi lama tidak berlaku lagi) →
  CSRF: sesi cookie + Origin asing ditolak, Bearer tidak (dulu di test_audit_iteration16 yang butuh server hidup).
Login semua akun demo dicek ujung-ke-ujung di `.github/scripts/deploy-e2e.sh` (stack Docker asli + data demo);
pengerasan sesi (token pendek, rotasi refresh, kunci akun, cabut sesi) di `test_p1_auth_hardening.py`.
"""
import httpx
import pytest

from core.security import hash_password
from tests.inprocess_api import app, client, fresh_db, make_user, run

pytestmark = pytest.mark.auth

PW = "Sandi#Uji-2026x"          # sandi uji acak (bukan sandi demo)
ADMIN = "admin.uji@contoh.com"
MANAGER = "manager.uji@contoh.com"


@pytest.fixture()
def db(monkeypatch):
    mdb = fresh_db(monkeypatch, "auth_basic")
    import server  # noqa: F401 — server.py mengonfigurasi ulang bucket rate limit saat diimpor
    from core.rate_limiter import limiter
    # limiter login (in-memory, satu instance per proses) bukan yang diuji di sini: tes lain di sesi pytest yang sama
    # (mis. test_mfa_totp, test_p1_auth_hardening) bisa sudah menghabiskan kuota 10/menit per IP "testclient".
    monkeypatch.setitem(limiter.buckets, "login", (10_000, 60))

    async def users():
        await make_user(mdb, ["*"], email=ADMIN, uid="u-admin")
        await make_user(mdb, ["outlet.daily_sales.read", "outlet.daily_sales.create"], email=MANAGER, uid="u-mgr",
                        outlet_ids=["o-1"])
        await mdb.users.update_many({}, {"$set": {"password_hash": hash_password(PW)}})

    run(users())
    return mdb


async def _login(c, email=ADMIN, password=PW):
    return await c.post("/api/auth/login", json={"email": email, "password": password})


def test_login_success_returns_token_user_and_cookies(db):
    async def go():
        async with client() as c:
            r = await _login(c)
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["success"] is True
            data = body["data"]
            assert data["access_token"] and data["refresh_token"]
            assert data["user"]["email"] == ADMIN and data["user"]["permissions"] == ["*"]
            assert "password_hash" not in data["user"]
            assert {"aurora_at", "aurora_rt"} <= set(r.cookies.keys())   # FE-06: sesi web di cookie httpOnly

    run(go())


@pytest.mark.parametrize("email,password,status", [
    (ADMIN, "SALAH-sekali-1", (400, 401)),
    ("tidak.ada@contoh.com", PW, (400, 401)),
    ("bukan-email", "x", (400, 422)),
])
def test_login_rejected_with_error_envelope(db, email, password, status):
    async def go():
        async with client() as c:
            r = await _login(c, email, password)
        assert r.status_code in status, (r.status_code, r.text)
        body = r.json()
        assert body["success"] is False and body["errors"]
        if r.status_code == 401:   # pengguna tak dikenal & sandi salah → pesan sama (tanpa enumerasi akun)
            assert body["errors"][0]["code"] == "INVALID_CREDENTIALS" or "invalid" in body["errors"][0]["message"].lower()

    run(go())


def https_client() -> httpx.AsyncClient:
    """Cookie sesi bertanda Secure (COOKIE_SECURE bawaan) → hanya dikirim lewat https."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app()), base_url="https://erp.internal", timeout=60)


def test_me_with_bearer_and_cookie_and_unauthorized(db):
    async def go():
        async with https_client() as c:
            tok = (await _login(c)).json()["data"]["access_token"]
            r = await c.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"})
            assert r.status_code == 200 and r.json()["data"]["email"] == ADMIN
            assert r.json()["data"]["permissions"]
            r = await c.get("/api/auth/me")                      # cookie dari login
            assert r.status_code == 200 and r.json()["data"]["email"] == ADMIN
        async with client() as anon:
            assert (await anon.get("/api/auth/me")).status_code == 401
            r = await anon.get("/api/auth/me", headers={"Authorization": "Bearer bukan-token-asli"})
            assert r.status_code == 401

    run(go())


def test_logout_then_refresh_invalid(db):
    async def go():
        async with client() as c:
            tok = (await _login(c)).json()["data"]["access_token"]
            out = await c.post("/api/auth/logout", headers={"Authorization": f"Bearer {tok}"})
            assert out.status_code == 200 and out.json()["success"] is True
        async with client() as c:
            r = await c.post("/api/auth/refresh", json={"refresh_token": "palsu"})
            assert r.status_code in (400, 401, 403) and r.json()["success"] is False
            r = await c.post("/api/auth/refresh")
            assert r.status_code == 401 and r.json()["success"] is False

    run(go())


def test_admin_users_rbac(db):
    async def go():
        async with client() as c:
            tok = (await _login(c)).json()["data"]["access_token"]
            r = await c.get("/api/admin/users", headers={"Authorization": f"Bearer {tok}"})
            assert r.status_code == 200 and r.json()["success"] is True
            assert {u["email"] for u in r.json()["data"]} >= {ADMIN, MANAGER}
        async with client() as c:
            tok = (await _login(c, MANAGER)).json()["data"]["access_token"]
            r = await c.get("/api/admin/users", headers={"Authorization": f"Bearer {tok}"})
            assert r.status_code in (401, 403), r.text

    run(go())


def test_change_password_chain(db):
    new_pw = "Baru#Uji-2026yz"

    async def go():
        async with client() as c:
            tok = (await _login(c, MANAGER)).json()["data"]["access_token"]
            r = await c.post("/api/auth/change-password", headers={"Authorization": f"Bearer {tok}"},
                             json={"old_password": PW, "new_password": new_pw})
            assert r.status_code == 200, r.text
        async with client() as c:
            assert (await _login(c, MANAGER, new_pw)).status_code == 200
            assert (await _login(c, MANAGER, PW)).status_code in (400, 401)

    run(go())


def test_cookie_session_rejects_foreign_origin_but_bearer_does_not(db):
    """FE-06 CSRF: mutasi dengan sesi cookie + Origin asing → 403 CSRF_ORIGIN_MISMATCH; klien Bearer tidak terkena."""
    body = {"entry_date": "2026-01-01", "description": "uji csrf", "lines": []}
    evil = {"Origin": "https://evil.example"}

    async def go():
        async with https_client() as c:
            tok = (await _login(c)).json()["data"]["access_token"]
            r = await c.post("/api/finance/journals/manual", json=body, headers=evil)
            assert r.status_code == 403, r.text
            assert "CSRF_ORIGIN_MISMATCH" in r.text
        async with client() as c:   # tanpa cookie, hanya Bearer
            r = await c.post("/api/finance/journals/manual", json=body,
                             headers={**evil, "Authorization": f"Bearer {tok}"})
            assert not (r.status_code == 403 and "CSRF" in r.text), r.text

    run(go())
