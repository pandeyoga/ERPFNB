"""P1-8 auth (audit data 2026-12-12): S-10, S-12..S-15, S-18. Tanpa jaringan (mongomock, aplikasi in-process).

Tiap tes gagal di kode lama (sebelum P1-8) dan lulus sesudahnya:
- S-10 / E-27 / E12: pemegang `admin.user.reset_password` bisa mereset sandi Super Admin (pengambilalihan akun).
- S-15 / R3-09 / E14: token akses 24 jam tetap berlaku setelah logout / reset sandi; refresh dipakai ulang tidak
  mencabut rantai.
- S-13 / R3-17 / E6: IP klien diambil dari X-Forwarded-For paling kiri tanpa memeriksa proxy tepercaya.
- S-14 / R3-08: bcrypt login pelanggan sinkron di event loop.
- S-18 / R3-12 / E-70 / A3-22: webhook Telegram tanpa rate limit & dedup `update_id`; `is_secret` dari pemanggil;
  kunci Fernet dibuat ulang diam-diam walau DB berisi ciphertext.
- S-12 / R3-02: nonaktif → tautan WA & otomasi AI tetap hidup.
"""
import secrets
import threading

import pytest

from tests.inprocess_api import client, fresh_db, make_user, run

PW = "Uji-" + secrets.token_urlsafe(12)      # dibuat saat tes berjalan (bukan kata sandi tetap)


def _new_pw() -> str:
    return "Baru-9x" + secrets.token_urlsafe(10)     # lolos validate_password_strength (huruf besar, angka, simbol)


@pytest.fixture()
def db(monkeypatch):
    mdb = fresh_db(monkeypatch, "p1auth")
    import server  # noqa: F401 — impor dulu: server.py mengonfigurasi ulang bucket rate limit saat diimpor
    from core.rate_limiter import limiter
    monkeypatch.setitem(limiter.buckets, "login", (10_000, 60))     # limiter login bukan yang diuji di sini
    return mdb


async def _account(db, perms, *, email, outlet_ids=None) -> tuple[str, dict]:
    """Pengguna aktif berkata sandi (bentuk sama dengan admin.create_user) → (id, header Bearer token bawaan uji)."""
    from core.security import hash_password
    hdr = await make_user(db, perms, email=email, outlet_ids=outlet_ids)
    uid = hdr["X-Test-User"]
    await db.users.update_one({"id": uid}, {"$set": {"password_hash": hash_password(PW)}})
    return uid, hdr


async def _login(c, email) -> tuple[dict, dict]:
    r = await c.post("/api/auth/login", json={"email": email, "password": PW})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    return d, {"Authorization": f"Bearer {d['access_token']}"}


# ---------------------------------------------------------------- S-10 guard peran sasaran

def test_s10_reset_password_only_for_strictly_lower_targets(db):
    """E12: aktor ber-izin admin.user.read + reset_password TIDAK boleh mereset Super Admin / akun sejawat / diri sendiri;
    akun dengan hak lebih sempit tetap boleh (kode lama: reset Super Admin → 200 lalu login sebagai dia)."""
    async def go():
        owner, _ = await _account(db, ["*"], email="owner@contoh.com")
        base = ["admin.user.read", "admin.user.reset_password", "admin.user.disable", "hr.leave.read"]
        actor, actor_hdr = await _account(db, base, email="admin-toko@contoh.com")
        peer, _ = await _account(db, base, email="sejawat@contoh.com")
        low, _ = await _account(db, ["hr.leave.read"], email="staf@contoh.com")
        out = {}
        async with client() as c:
            for name, uid in (("owner", owner), ("peer", peer), ("self", actor), ("low", low)):
                r = await c.post(f"/api/admin/users/{uid}/reset-password", headers=actor_hdr,
                                 json={"new_password": _new_pw()})
                out[name] = (r.status_code, (r.json().get("errors") or [{}])[0].get("code"))
            r = await c.delete(f"/api/admin/users/{owner}", headers=actor_hdr)
            out["disable_owner"] = r.status_code
            out["owner_doc"] = await db.users.find_one({"id": owner}, {"_id": 0, "status": 1, "deleted_at": 1})
        return out

    o = run(go())
    assert o["owner"] == (403, "PRIVILEGE_ESCALATION")            # kode lama: 200 (pengambilalihan Super Admin)
    assert o["peer"] == (403, "PRIVILEGE_ESCALATION")
    assert o["self"][0] == 403
    assert o["low"][0] == 200
    assert o["disable_owner"] == 403 and o["owner_doc"] == {"status": "active", "deleted_at": None}


def test_s10_scoped_actor_cannot_manage_accounts_outside_outlets(db):
    async def go():
        for oid in ("o1", "o2"):
            await db.outlets.insert_one({"id": oid, "code": oid, "name": oid, "deleted_at": None})
        perms = ["admin.user.read", "admin.user.reset_password", "hr.leave.read"]
        _, hdr = await _account(db, perms, email="mgr-o1@contoh.com", outlet_ids=["o1"])
        inside, _ = await _account(db, ["hr.leave.read"], email="staf-o1@contoh.com", outlet_ids=["o1"])
        outside, _ = await _account(db, ["hr.leave.read"], email="staf-o2@contoh.com", outlet_ids=["o2"])
        async with client() as c:
            body = {"new_password": _new_pw()}
            a = await c.post(f"/api/admin/users/{inside}/reset-password", headers=hdr, json=body)
            b = await c.post(f"/api/admin/users/{outside}/reset-password", headers=hdr, json=body)
        return a.status_code, b.status_code, b.json()["errors"][0]["code"]

    assert run(go()) == (200, 403, "OUTLET_OUT_OF_SCOPE")


# ---------------------------------------------------------------- S-15 sesi & token

def test_s15_access_token_is_short_lived(db):
    from core.config import settings
    from core.security import create_access_token, decode_token
    p = decode_token(create_access_token("u1", {}))
    assert settings.access_token_minutes <= 15 and p["exp"] - p["iat"] <= 15 * 60   # kode lama: 1440 menit


def test_s15_logout_and_admin_reset_revoke_existing_access_tokens(db):
    """E14: token akses yang sudah dikeluarkan mati setelah logout (sesi itu) dan setelah reset sandi oleh admin
    (semua sesi). Kode lama: /me tetap 200 sampai token kedaluwarsa (24 jam)."""
    async def go():
        _, admin = await _account(db, ["*"], email="owner@contoh.com")
        uid, _ = await _account(db, ["hr.leave.read"], email="kasir@contoh.com")
        out = {}
        async with client() as c:
            s1, h1 = await _login(c, "kasir@contoh.com")
            s2, h2 = await _login(c, "kasir@contoh.com")        # sesi kedua (perangkat lain)
            out["before"] = (await c.get("/api/auth/me", headers=h1)).status_code
            out["logout"] = (await c.post("/api/auth/logout", headers=h1,
                                          json={"refresh_token": s1["refresh_token"]})).status_code
            out["after_logout_same"] = (await c.get("/api/auth/me", headers=h1)).status_code
            out["after_logout_other"] = (await c.get("/api/auth/me", headers=h2)).status_code
            out["refresh_after_logout"] = (await c.post("/api/auth/refresh",
                                                        json={"refresh_token": s1["refresh_token"]})).status_code
            r = await c.post(f"/api/admin/users/{uid}/reset-password", headers=admin,
                             json={"new_password": _new_pw()})
            out["reset"] = r.status_code
            out["after_reset"] = (await c.get("/api/auth/me", headers=h2)).status_code
            out["refresh_after_reset"] = (await c.post("/api/auth/refresh",
                                                       json={"refresh_token": s2["refresh_token"]})).status_code
        return out

    o = run(go())
    assert o["before"] == 200 and o["logout"] == 200 and o["reset"] == 200
    assert o["after_logout_same"] == 401                               # kode lama: 200
    assert o["after_logout_other"] == 200                              # logout hanya mengakhiri sesi itu
    assert o["refresh_after_logout"] == 401
    assert o["after_reset"] == 401 and o["refresh_after_reset"] == 401


def test_s15_refresh_reuse_revokes_whole_family(db):
    """Refresh token yang sudah dirotasi dipakai lagi (dicuri) → seluruh rantai sesi dicabut, termasuk token akses
    hasil rotasi. Kode lama: hanya token itu yang ditolak, rantai pencuri/korban tetap hidup."""
    async def go():
        await _account(db, ["hr.leave.read"], email="kasir@contoh.com")
        async with client() as c:
            s1, _ = await _login(c, "kasir@contoh.com")
            r2 = await c.post("/api/auth/refresh", json={"refresh_token": s1["refresh_token"]})
            s2 = r2.json()["data"]
            h2 = {"Authorization": f"Bearer {s2['access_token']}"}
            ok_before = (await c.get("/api/auth/me", headers=h2)).status_code
            reuse = await c.post("/api/auth/refresh", json={"refresh_token": s1["refresh_token"]})
            me_after = (await c.get("/api/auth/me", headers=h2)).status_code
            r3 = await c.post("/api/auth/refresh", json={"refresh_token": s2["refresh_token"]})
        audit = await db.audit_log.count_documents({"action": "refresh_reuse"})
        return r2.status_code, ok_before, reuse.status_code, me_after, r3.status_code, audit

    assert run(go()) == (200, 200, 401, 401, 401, 1)


def test_s15_cookie_refresh_race_between_tabs_is_tolerated(db):
    """Dua tab me-refresh dengan cookie yang sama hampir bersamaan: tab kedua mendapat `rotated_elsewhere` (cookie
    baru sudah dipasang tab pertama), rantai TIDAK dicabut. Di luar jendela toleransi = pemakaian ulang."""
    from services import auth_service

    async def go():
        await _account(db, ["hr.leave.read"], email="kasir@contoh.com")
        s1 = await auth_service.login("kasir@contoh.com", PW)
        s2 = await auth_service.refresh_session(s1["refresh_token"], race_grace=True)
        with pytest.raises(auth_service.RefreshRotatedElsewhere):
            await auth_service.refresh_session(s1["refresh_token"], race_grace=True)
        s3 = await auth_service.refresh_session(s2["refresh_token"], race_grace=True)   # rantai tetap hidup
        return bool(s3.get("access_token"))

    assert run(go())


def test_s15_change_password_keeps_current_session_and_ends_others(db):
    async def go():
        await _account(db, ["hr.leave.read"], email="kasir@contoh.com")
        async with client() as c:
            _, h1 = await _login(c, "kasir@contoh.com")
            _, h2 = await _login(c, "kasir@contoh.com")
            r = await c.post("/api/auth/change-password", headers=h1,
                             json={"old_password": PW, "new_password": _new_pw()})
            fresh = {"Authorization": f"Bearer {r.json()['data']['access_token']}"}
            return (r.status_code, (await c.get("/api/auth/me", headers=h2)).status_code,
                    (await c.get("/api/auth/me", headers=fresh)).status_code)

    assert run(go()) == (200, 401, 200)


def test_s15_ai_agent_internal_calls_follow_token_version(db):
    """Token internal agen AI membawa versi token pengguna: setelah reset sandi (versi naik) agen tetap bisa
    memanggil endpoint atas nama pengguna yang masih aktif (tidak 401 permanen)."""
    from services.ai.agent import catalog, executor

    async def go():
        uid, _ = await _account(db, ["*"], email="owner@contoh.com")
        from services.auth_service import revoke_user_sessions
        await revoke_user_sessions(uid)
        user = await db.users.find_one({"id": uid}, {"_id": 0})
        op = catalog.Op(id="get_me", method="GET", path="/api/auth/me", summary="", description="", domain="auth",
                        kind="read", risk="rendah")
        return (await executor.call(op, user))["status"]

    assert run(go()) == 200


# ---------------------------------------------------------------- S-13 / S-14

def _req(peer: str, xff: str | None):
    from starlette.requests import Request
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    return Request({"type": "http", "method": "GET", "path": "/", "headers": headers, "client": (peer, 1234),
                    "query_string": b""})


def test_s13_forwarded_for_only_trusted_from_proxy():
    """E6: XFF palsu dari klien langsung tidak boleh mengganti IP (rate limit login per-IP tembus)."""
    from core.middleware import client_ip
    assert client_ip(_req("203.0.113.9", "1.2.3.4")) == "203.0.113.9"          # kode lama: 1.2.3.4
    assert client_ip(_req("127.0.0.1", "1.2.3.4")) == "127.0.0.1"
    # Caddy (jaringan docker) menambahkan IP klien yang dilihatnya di KANAN; entri kiri dari klien diabaikan
    assert client_ip(_req("172.18.0.2", "1.2.3.4, 198.51.100.7")) == "198.51.100.7"


def test_s14_customer_password_check_runs_off_event_loop(db, monkeypatch):
    from services import customer_service
    seen = {}

    def spy(plain, hashed):
        seen["tid"] = threading.get_ident()
        return False
    monkeypatch.setattr(customer_service, "verify_password", spy)

    async def fake_get(_db, _email):
        from types import SimpleNamespace
        return SimpleNamespace(hashed_password="x", is_active=True)
    monkeypatch.setattr(customer_service, "get_customer_by_email", fake_get)

    async def go():
        loop_tid = threading.get_ident()
        assert await customer_service.authenticate_customer(db, "m@contoh.com", "x") is None
        return loop_tid

    assert seen.get("tid") is None
    loop_tid = run(go())
    assert seen["tid"] != loop_tid                                     # kode lama: dijalankan di thread event loop


# ---------------------------------------------------------------- S-18

def test_s18_telegram_webhook_rate_limited_and_deduplicated(db):
    from core import db as core_db
    from core.rate_limiter import limiter
    from core.middleware import RateLimitMiddleware
    from services.owner_digest_service import claim_manual_digest_slot as _claim_digest_slot
    from services.telegram_service import first_delivery as _first_delivery

    async def go():
        await core_db._unique_or_warn(db.telegram_webhook_updates, [("update_id", 1)], "tg_update_id_unique")
        first, again, other = await _first_delivery(77), await _first_delivery(77), await _first_delivery(78)
        await db.digest_subscriptions.insert_one({"id": "s1", "user_id": "u1", "channel": "telegram",
                                                  "enabled": True, "deleted_at": None})
        slot1, slot2 = await _claim_digest_slot("s1"), await _claim_digest_slot("s1")
        return first, again, other, slot1, slot2

    assert run(go()) == (True, False, True, True, False)
    bucket, _key = RateLimitMiddleware(app=None, limiter=limiter)._classify(_req_path("/api/telegram/webhook"))
    assert bucket == "webhook" and "webhook" in limiter.buckets                   # kode lama: dikecualikan limiter


def _req_path(path: str):
    from starlette.requests import Request
    return Request({"type": "http", "method": "POST", "path": path, "headers": [], "client": ("203.0.113.5", 1),
                    "query_string": b""})


def test_s18_sensitive_settings_always_encrypted(db):
    from services._system_settings.crud import set_value

    async def go():
        await set_value("PAYMENT_GATEWAY_API_KEY", "sk-uji-" + secrets.token_hex(4), user={"id": "u1"}, is_secret=False)
        return await db.system_settings.find_one({"key": "PAYMENT_GATEWAY_API_KEY"}, {"_id": 0})

    doc = run(go())
    assert doc["is_secret"] is True and str(doc["value"]).startswith("enc_v1::")   # kode lama: teks polos


def test_s18_missing_key_with_encrypted_db_fails_startup(db, monkeypatch, tmp_path):
    """A3-22: DB berisi rahasia terenkripsi tetapi kunci hilang → gagal start, BUKAN membuat kunci baru diam-diam."""
    from core import secrets as sec
    monkeypatch.delenv("SECRETS_ENCRYPTION_KEY", raising=False)
    monkeypatch.setenv("SECRETS_KEY_FILE", str(tmp_path / "hilang.key"))
    monkeypatch.setattr(sec, "_fernet", None)

    async def go():
        await db.system_settings.insert_one({"key": "X_TOKEN", "value": "enc_v1::abc", "is_secret": True})
        with pytest.raises(sec.SecretsKeyError):
            await sec.check_key_on_startup()
    run(go())
    assert not (tmp_path / "hilang.key").exists()

    monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", "bukan-kunci-fernet")
    monkeypatch.setattr(sec, "_fernet", None)
    with pytest.raises(sec.SecretsKeyError):                                      # kode lama: jatuh ke berkas/baru
        sec._resolve_key_bytes()


# ---------------------------------------------------------------- S-12 / S-19 kanal

def test_s12_disable_revokes_wa_links_automations_and_sessions(db):
    from services.ai import automations as auto

    async def go():
        _, admin = await _account(db, ["*"], email="owner@contoh.com")
        uid, _ = await _account(db, ["*"], email="mgr@contoh.com")
        await db.wa_links.insert_one({"id": "wl1", "user_id": uid, "status": "active", "jid": "62811@s.whatsapp.net",
                                      "created_at": "2026-12-01T00:00:00+00:00", "deleted_at": None})
        user = await db.users.find_one({"id": uid}, {"_id": 0})
        user["permissions"] = ["*"]
        a = await auto.create({"name": "Cek", "kind": "kondisi", "schedule": {"freq": "daily", "time": "08:00"},
                               "channels": ["app"], "condition": {"template": "sales_low", "threshold": 1}}, user)
        async with client() as c:
            s, h = await _login(c, "mgr@contoh.com")
            r = await c.delete(f"/api/admin/users/{uid}", headers=admin)
            me = (await c.get("/api/auth/me", headers=h)).status_code
        link = await db.wa_links.find_one({"id": "wl1"}, {"_id": 0})
        a2 = await db.ai_automations.find_one({"id": a["id"]}, {"_id": 0})
        rts = await db.refresh_tokens.count_documents({"user_id": uid, "revoked_at": None})
        audit = await db.audit_log.count_documents({"entity_type": "wa_link", "action": "wa_revoke"})
        return r.status_code, me, link["status"], a2["enabled"], rts, audit

    assert run(go()) == (200, 401, "revoked", False, 0, 1)


def test_s12_wa_message_from_revoked_user_gets_clear_refusal(db, monkeypatch):
    from services.wa_bot import service as wa
    sent = []

    async def fake_send(link, jid, text, **kw):
        sent.append(text)
    monkeypatch.setattr(wa, "send_text", fake_send)

    async def go():
        await db.wa_links.insert_one({"id": "wl1", "user_id": "u-x", "status": "revoked", "jid": "62811@s.whatsapp.net",
                                      "revoked_reason": "user_disabled", "deleted_at": None})
        await wa._process(None, "62811@s.whatsapp.net", "62811", {}, "bantuan", None)
    run(go())
    assert sent and "tidak punya akses" in sent[-1]


def test_s13_lockout_resets_only_after_expiry(db):
    """Lockout atomik: setelah 5 gagal, login dengan sandi benar tetap ditolak sampai masa kunci lewat."""
    from core.exceptions import UnauthorizedError
    from services import auth_service

    async def go():
        uid, _ = await _account(db, ["hr.leave.read"], email="kasir@contoh.com")
        for _ in range(auth_service.LOCK_THRESHOLD):
            with pytest.raises(UnauthorizedError):
                await auth_service.login("kasir@contoh.com", "salah-" + secrets.token_hex(3))
        with pytest.raises(UnauthorizedError) as e:
            await auth_service.login("kasir@contoh.com", PW)
        locked_code = e.value.code
        await db.users.update_one({"id": uid}, {"$set": {"locked_until": "2000-01-01T00:00:00+00:00"}})
        ok = await auth_service.login("kasir@contoh.com", PW)
        u = await db.users.find_one({"id": uid})
        fails = await db.audit_log.count_documents({"action": "login_failed"})
        return locked_code, bool(ok.get("access_token")), u["failed_login_count"], u["locked_until"], fails

    code, ok, count, until, fails = run(go())
    # S-27 / R3-16 (P2): akun terkunci menjawab sama dengan sandi salah (dulu ACCOUNT_LOCKED = email terdaftar)
    assert code == "INVALID_CREDENTIALS" and ok and count == 0 and until is None and fails >= 6

