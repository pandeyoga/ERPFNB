"""Paket L (uji layar): akun member loyalty & data pelamar kerja — tanpa jaringan.

SEC-5  identitas member (nama/HP/email) & status aktif butuh `admin.loyalty.edit_identity`; semua perubahan di audit_log.
SEC-6  poin reward minimal 1; reward lama yang nilainya di bawah itu tidak bisa ditukar.
SEC-7  penyesuaian poin: alasan wajib, batas per transaksi, tercatat di audit_log.
SEC-8  sandi member memakai aturan sandi staf.            SEC-9   ganti sandi mencabut sesi lain, sesi ini tetap.
SEC-10 pesan pendaftaran & reservasi publik umum; staf tetap mendapat pesan rinci.
SEC-11 token sesi member hanya di cookie httpOnly.        SEC-13  rekrutmen punya izin sendiri (lihat/kelola).

Data lewat produsen asli: seed produksi + izin bawaan (`rbac_sync`), route pendaftaran, form publik, route admin.
"""
import json
import uuid
from datetime import date, timedelta

import pytest

from tests.inprocess_api import app, client, fresh_db, make_user, run

PW = f"Uji-{uuid.uuid4().hex[:12]}9"          # acak per run
PW2 = f"Baru-{uuid.uuid4().hex[:12]}7"
PHONE, PHONE2 = "0812 3456 7890", "0813 9876 5432"        # nomor fiktif
FUTURE = (date.today() + timedelta(days=30)).isoformat()
COOKIE = "loyalty_at"


@pytest.fixture()
def db(monkeypatch):
    mdb = fresh_db(monkeypatch, "uat_l")
    from core.rate_limiter import limiter
    app()                                                                # kuota diatur saat server diimpor
    for bucket in list(limiter.buckets):
        monkeypatch.setitem(limiter.buckets, bucket, (10_000, 60))       # kuota per menit bukan yang diuji di sini
    from services import email_service

    async def no_mail(*_a, **_k):
        return {"status": "mocked"}
    monkeypatch.setattr(email_service, "send_email", no_mail)
    return mdb


def _err(r) -> dict:
    return (r.json().get("errors") or [{}])[0]


async def _register(c, **over):
    body = {"email": "budi@contoh.com", "full_name": "Budi Contoh", "phone": PHONE, "password": PW,
            "consent_membership": True, **over}
    r = await c.post("/api/loyalty/register", json=body)
    c.cookies.clear()                                     # tiap permintaan menyebut cookie-nya sendiri
    return r


def _session(r) -> dict:
    return {"Cookie": f"{COOKIE}={r.cookies.get(COOKIE)}"}


async def _login(c, password: str = PW):
    r = await c.post("/api/loyalty/login", json={"email": "budi@contoh.com", "password": password})
    c.cookies.clear()
    return r


async def _audits(db, **q) -> list[dict]:
    return await db.audit_log.find(q, {"_id": 0}).sort("timestamp", 1).to_list(None)


# ───────────────────────────── SEC-8 / SEC-9 / SEC-11 ─────────────────────────────

WEAK = ["pendek1", "12345678", "aaaaaaaa", "hurufkecil9-", "TanpaAngka-", "TanpaSimbol99"]


def test_sec8_member_password_follows_staff_rules(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            for bad in WEAK:
                r = await _register(c, password=bad)
                assert r.status_code == 400 and _err(r)["field"] == "password", (bad, r.text)
                assert _err(r)["message"].startswith("Password")
            r = await c.post("/api/admin/loyalty/customers", headers=adm,
                             json={"email": "x@contoh.com", "full_name": "X", "password": "12345678"})
            assert r.status_code == 400 and _err(r)["field"] == "password"
            assert await db.customers.count_documents({}) == 0
            reg = await _register(c)
            for bad in WEAK:
                r = await c.post("/api/loyalty/me/change-password", headers=_session(reg),
                                 json={"current_password": PW, "new_password": bad})
                assert r.status_code == 400 and _err(r)["field"] == "new_password", (bad, r.text)
            r = await c.post("/api/loyalty/me/change-password", headers=_session(reg),
                             json={"current_password": "Salah-123", "new_password": PW2})
            assert r.status_code == 400 and "Password saat ini salah" in _err(r)["message"]
            assert (await _login(c)).status_code == 200                                     # sandi lama tetap berlaku
    run(go())


def test_sec9_change_password_ends_other_sessions_only(db):
    async def go():
        async with client() as c:
            first = _session(await _register(c))
            second = _session(await _login(c))
            r = await c.post("/api/loyalty/me/change-password", headers=second,
                             json={"current_password": PW, "new_password": PW2})
            assert r.status_code == 200, r.text
            here = _session(r)                                                              # cookie sesi ini diganti
            c.cookies.clear()
            assert (await c.get("/api/loyalty/me", headers=first)).status_code == 401
            assert (await c.get("/api/loyalty/me", headers=second)).status_code == 401
            assert (await c.get("/api/loyalty/me", headers=here)).status_code == 200
            assert (await _login(c)).status_code == 401 and (await _login(c, PW2)).status_code == 200
        log = await _audits(db, entity_type="loyalty_customer", action="change_password")
        assert len(log) == 1 and log[0]["before"] is None and log[0]["after"] is None
    run(go())


def test_sec9_session_issued_before_this_release_stays_valid(db):
    """Sesi member yang sudah terbuka saat pemasangan (tanpa klaim versi) tidak diputus."""
    import jwt
    from datetime import datetime, timezone

    async def go():
        from routers.loyalty import ALGORITHM, SECRET_KEY
        async with client() as c:
            mid = (await _register(c)).json()["customer"]["id"]
            await db.customers.update_one({"id": mid}, {"$unset": {"token_version": ""}})
            old = jwt.encode({"sub": mid, "type": "customer", "exp": datetime.now(timezone.utc) + timedelta(days=1)},
                             SECRET_KEY, algorithm=ALGORITHM)
            assert (await c.get("/api/loyalty/me", headers={"Cookie": f"{COOKIE}={old}"})).status_code == 200
    run(go())


def test_sec11_session_token_only_in_httponly_cookie(db):
    async def go():
        async with client() as c:
            reg = await _register(c)
            login = await _login(c)
            phone = await c.post("/api/loyalty/login-phone", json={"phone": PHONE, "password": PW})
            for r in (reg, login, phone):
                assert r.status_code in (200, 201), r.text
                tok = r.cookies.get(COOKIE)
                assert tok and tok not in r.text and "access_token" not in r.json()
                assert "httponly" in r.headers["set-cookie"].lower()
                assert r.json()["customer"]["email"] == "budi@contoh.com"
    run(go())
