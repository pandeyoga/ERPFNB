"""2FA TOTP login staf (RFC 6238) — tanpa jaringan (mongomock, aplikasi in-process, waktu TOTP dikendalikan tes).

Cakupan: vektor uji RFC 4226/6238, enrol/aktif/nonaktif (rahasia terenkripsi, kode pemulihan hanya hash), login 2
langkah (tanpa cookie sebelum kode), token sementara kedaluwarsa & sekali pakai, replay kode ditolak, kode pemulihan
sekali pakai, lockout bersama login, audit log, kebijakan MFA_REQUIRED_ROLES (sesi dibatasi ke enrol), reset admin & SoD,
kuota rate limit, balapan verifikasi paralel.

Pengguna & peran dibuat lewat produsen asli: `seed_production.init_production` (peran bawaan + Super Admin) dan
`POST /api/admin/users`; kebijakan lewat `POST /api/system-settings/set`.
"""
import secrets
import types

import pytest

from tests.inprocess_api import client, fresh_db, run

T0 = 1_900_000_000.0          # waktu dasar tes (detik epoch) — semua kode TOTP dihitung relatif terhadap ini
OWNER_EMAIL = "owner@contoh.com"


def _pw() -> str:
    return "Uji-9x" + secrets.token_urlsafe(12)       # lolos validate_password_strength; dibuat saat tes berjalan


class Clock:
    """Jam TOTP yang dikendalikan tes (core.totp memakai `time.time()` modulnya)."""

    def __init__(self, monkeypatch, t: float = T0):
        from core import totp
        self.t = t
        monkeypatch.setattr(totp, "time", types.SimpleNamespace(time=lambda: self.t))

    def step(self, n: int = 1) -> None:
        self.t += 30 * n


def _code(secret: str, at: float) -> str:
    from core import totp
    return totp.totp(totp.decode_secret(secret), at)


@pytest.fixture()
def db(monkeypatch):
    mdb = fresh_db(monkeypatch, "mfa_totp")
    import server  # noqa: F401 — server.py mengonfigurasi ulang bucket rate limit saat diimpor
    from core.config import settings
    from core.rate_limiter import limiter
    monkeypatch.setitem(limiter.buckets, "login", (10_000, 60))     # limiter bukan yang diuji (kecuali tes kuota)
    monkeypatch.setattr(settings, "bcrypt_cost", 4)                   # hash cepat untuk tes
    monkeypatch.delenv("MFA_REQUIRED_ROLES", raising=False)
    return mdb


@pytest.fixture()
def clock(monkeypatch):
    return Clock(monkeypatch)


def _err(r) -> str | None:
    return ((r.json().get("errors") or [{}])[0]).get("code")


def _bearer(data: dict) -> dict:
    return {"Authorization": f"Bearer {data['access_token']}"}


async def _owner(db) -> tuple[str, str]:
    """Super Admin lewat seed produksi (peran bawaan ikut dibuat) → (password, id)."""
    from seed import seed_production as sp
    pw = _pw()
    await sp.init_production(email=OWNER_EMAIL, password=pw)
    u = await db.users.find_one({"email": OWNER_EMAIL}, {"_id": 0, "id": 1})
    return pw, u["id"]


async def _login(c, email, pw) -> dict:
    r = await c.post("/api/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _create_user(c, admin_hdr, db, *, email, role_codes, perms_role=None) -> tuple[str, str]:
    """Pengguna baru lewat POST /api/admin/users (produsen asli) dengan peran bawaan `role_codes`."""
    roles = [r["id"] async for r in db.roles.find({"code": {"$in": list(role_codes)}}, {"_id": 0, "id": 1})]
    if perms_role:
        rid = f"r-{secrets.token_hex(4)}"
        await db.roles.insert_one({"id": rid, "code": rid.upper(), "name": rid, "permissions": perms_role,
                                   "deleted_at": None})
        roles.append(rid)
    pw = _pw()
    r = await c.post("/api/admin/users", headers=admin_hdr,
                     json={"email": email, "full_name": email.split("@")[0], "password": pw, "role_ids": roles,
                           "outlet_ids": ["*"]})
    assert r.status_code == 200, r.text
    return pw, r.json()["data"]["id"]


async def _enrol(c, hdr, clock, pw) -> tuple[str, list[str], dict]:
    """setup → enable dengan sandi & kode benar → (secret, kode pemulihan, header sesi baru)."""
    r = await c.post("/api/auth/mfa/setup", headers=hdr)
    assert r.status_code == 200, r.text
    secret = r.json()["data"]["secret"]
    r = await c.post("/api/auth/mfa/enable", headers=hdr, json={"password": pw, "code": _code(secret, clock.t)})
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    return secret, d["recovery_codes"], _bearer(d)


# ---------------------------------------------------------------- algoritme (RFC)

RFC6238 = [  # RFC 6238 Lampiran B — (T, SHA1, SHA256, SHA512), 8 digit
    (59, "94287082", "46119246", "90693936"),
    (1111111109, "07081804", "68084774", "25091201"),
    (1111111111, "14050471", "67062674", "99943326"),
    (1234567890, "89005924", "91819424", "93441116"),
    (2000000000, "69279037", "90698825", "38618901"),
    (20000000000, "65353130", "77737706", "47863826"),
]


@pytest.mark.parametrize("t,sha1,sha256,sha512", RFC6238)
def test_rfc6238_vektor_uji(t, sha1, sha256, sha512):
    from core import totp
    assert totp.totp(b"12345678901234567890", t, digits=8) == sha1
    assert totp.totp(b"12345678901234567890123456789012", t, digits=8, algorithm="sha256") == sha256
    assert totp.totp(b"1234567890" * 6 + b"1234", t, digits=8, algorithm="sha512") == sha512


def test_rfc4226_hotp_vektor_uji():
    from core import totp
    expected = ["755224", "287082", "359152", "969429", "338314", "254676", "287922", "162583", "399871", "520489"]
    assert [totp.hotp(b"12345678901234567890", i) for i in range(10)] == expected


def test_verify_step_toleransi_satu_langkah_dan_format():
    from core import totp
    secret = totp.generate_secret()
    assert len(totp.decode_secret(secret)) == 20 and "=" not in secret
    now = totp.time_step(T0)
    for delta in (-1, 0, 1):
        assert totp.verify_step(secret, _code(secret, T0 + 30 * delta), at=T0) == now + delta
    for delta in (-2, 2):
        assert totp.verify_step(secret, _code(secret, T0 + 30 * delta), at=T0) is None
    c = _code(secret, T0)
    assert totp.verify_step(secret, f"{c[:3]} {c[3:]}", at=T0) == now           # spasi diabaikan
    assert totp.verify_step(secret, "12345", at=T0) is None
    assert totp.verify_step(secret, "abcdef", at=T0) is None
    assert totp.verify_step(secret, None, at=T0) is None
    uri = totp.provisioning_uri(secret, "kasir@contoh.com", "FnB Group ERP")
    assert uri.startswith("otpauth://totp/FnB%20Group%20ERP:kasir@contoh.com?")
    assert f"secret={secret}" in uri and "issuer=FnB%20Group%20ERP" in uri and "digits=6" in uri and "period=30" in uri


# ---------------------------------------------------------------- enrol / aktif / nonaktif

def test_enrol_rahasia_terenkripsi_kode_pemulihan_hanya_hash_dan_sesi_lain_dicabut(db, clock):
    async def go():
        pw, uid = await _owner(db)
        out = {}
        async with client() as c:
            s1 = await _login(c, OWNER_EMAIL, pw)
            s2 = await _login(c, OWNER_EMAIL, pw)                        # perangkat lain (hanya sandi)
            h1 = _bearer(s1)
            r = await c.post("/api/auth/mfa/setup", headers=h1)
            d = r.json()["data"]
            secret = d["secret"]
            out["setup"] = (r.status_code, d["otpauth_uri"].startswith("otpauth://totp/"), d["digits"], d["period"])
            raw = await db.users.find_one({"id": uid}, {"_id": 0})
            out["pending_enc"] = str(raw.get("mfa_pending_secret", "")).startswith("enc_v1::")
            out["pending_plain"] = secret in str(raw)
            good = _code(secret, clock.t)
            r = await c.post("/api/auth/mfa/enable", headers=h1,
                             json={"password": pw, "code": "000000" if good != "000000" else "111111"})
            out["wrong"] = (r.status_code, _err(r))
            r = await c.post("/api/auth/mfa/enable", headers=h1, json={"password": pw, "code": good})
            d = r.json()["data"]
            out["enable"] = r.status_code
            codes = d["recovery_codes"]
            h_new = _bearer(d)
            raw = await db.users.find_one({"id": uid}, {"_id": 0})
            out["raw"] = raw
            out["codes"] = codes
            out["secret"] = secret
            out["me_old"] = (await c.get("/api/auth/me", headers=h1)).status_code
            out["me_other"] = (await c.get("/api/auth/me", headers=_bearer(s2))).status_code
            me = await c.get("/api/auth/me", headers=h_new)
            out["me_new"] = me.status_code
            out["me_body"] = me.json()["data"]
            st = (await c.get("/api/auth/mfa/status", headers=h_new)).json()["data"]
            out["status"] = st
            r = await c.post("/api/auth/mfa/setup", headers=h_new)
            out["setup_again"] = (r.status_code, _err(r))
            lst = await c.get("/api/admin/users", headers=h_new)
            out["admin_list"] = lst.json()["data"]
        out["audit"] = [a["action"] async for a in db.audit_log.find({"entity_id": uid}, {"_id": 0, "action": 1})]
        return out

    o = run(go())
    assert o["setup"] == (200, True, 6, 30)
    assert o["pending_enc"] is True and o["pending_plain"] is False
    assert o["wrong"] == (400, "MFA_INVALID_CODE")
    assert o["enable"] == 200 and len(o["codes"]) == 10 and len(set(o["codes"])) == 10
    raw = o["raw"]
    assert raw["mfa_enabled"] is True and str(raw["mfa_secret"]).startswith("enc_v1::")
    assert o["secret"] not in str(raw)                                      # rahasia TIDAK tersimpan polos
    assert not any(c in str(raw) or c.replace("-", "") in str(raw) for c in o["codes"])   # hanya hash
    assert len(raw["mfa_recovery_hashes"]) == 10 and "mfa_pending_secret" not in raw
    assert o["me_old"] == 401 and o["me_other"] == 401 and o["me_new"] == 200   # sesi lama (hanya sandi) dicabut
    leaked = {"mfa_secret", "mfa_recovery_hashes", "mfa_last_step", "mfa_challenges", "mfa_pending_secret"}
    assert not leaked & set(o["me_body"]) and o["me_body"]["mfa_enabled"] is True
    assert all(not leaked & set(u) for u in o["admin_list"])
    assert o["status"]["enabled"] is True and o["status"]["recovery_codes_left"] == 10
    assert o["setup_again"] == (409, "MFA_ALREADY_ENABLED")
    assert {"mfa_setup", "mfa_enable"} <= set(o["audit"])


def test_disable_butuh_konfirmasi_dan_menghapus_data_2fa(db, clock):
    async def go():
        pw, uid = await _owner(db)
        out = {}
        async with client() as c:
            s = await _login(c, OWNER_EMAIL, pw)
            secret, _codes, hdr = await _enrol(c, _bearer(s), clock, pw)
            r = await c.post("/api/auth/mfa/disable", headers=hdr, json={"password": pw + "salah"})
            out["bad_pw"] = (r.status_code, _err(r))
            r = await c.post("/api/auth/mfa/disable", headers=hdr, json={})
            out["empty"] = r.status_code
            clock.step()
            r = await c.post("/api/auth/mfa/disable", headers=hdr, json={"code": _code(secret, clock.t)})
            out["ok"] = r.status_code
            hdr2 = _bearer(r.json()["data"])
            out["hdr_old"] = (await c.get("/api/auth/me", headers=hdr)).status_code
            out["hdr_new"] = (await c.get("/api/auth/me", headers=hdr2)).status_code
            raw = await db.users.find_one({"id": uid}, {"_id": 0})
            out["raw_keys"] = set(raw)
            out["enabled"] = raw["mfa_enabled"]
            d = await _login(c, OWNER_EMAIL, pw)                         # login lagi tanpa langkah kode
            out["login_plain"] = ("access_token" in d, d.get("mfa_required"))
        out["audit"] = [a["action"] async for a in db.audit_log.find({"entity_id": uid}, {"_id": 0, "action": 1})]
        return out

    o = run(go())
    assert o["bad_pw"] == (401, "INVALID_CREDENTIALS")
    assert o["empty"] == 400
    assert o["ok"] == 200 and o["enabled"] is False
    assert o["hdr_old"] == 401 and o["hdr_new"] == 200
    assert not {"mfa_secret", "mfa_recovery_hashes", "mfa_last_step"} & o["raw_keys"]
    assert o["login_plain"] == (True, None)
    assert "mfa_disable" in o["audit"] and "mfa_verify_failed" in o["audit"]


# ---------------------------------------------------------------- login 2 langkah

def test_login_dua_langkah_tanpa_cookie_sebelum_kode(db, clock):
    async def go():
        pw, uid = await _owner(db)
        out = {}
        async with client() as c:
            s = await _login(c, OWNER_EMAIL, pw)
            secret, _codes, _hdr = await _enrol(c, _bearer(s), clock, pw)
            r = await c.post("/api/auth/login", json={"email": OWNER_EMAIL, "password": pw})
            d = r.json()["data"]
            out["step1"] = (r.status_code, d.get("mfa_required"), "access_token" in d, "refresh_token" in d,
                            r.headers.get_list("set-cookie"), d.get("expires_in"))
            clock.step()
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d["mfa_token"],
                                                           "code": _code(secret, clock.t)})
            v = r.json()["data"]
            cookies = " ".join(r.headers.get_list("set-cookie"))
            out["step2"] = (r.status_code, "aurora_at=" in cookies, "aurora_rt=" in cookies, "HttpOnly" in cookies)
            out["me"] = (await c.get("/api/auth/me", headers=_bearer(v))).status_code
            out["user"] = v["user"]["email"]
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": "bukan.token.jwt", "code": "123456"})
            out["garbage"] = (r.status_code, _err(r))
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d["mfa_token"], "kode": "1"})
            out["extra_field"] = r.status_code
            # token akses biasa TIDAK bisa dipakai sebagai token 2FA, dan token 2FA bukan token akses
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": v["access_token"], "code": "123456"})
            out["access_as_mfa"] = (r.status_code, _err(r))
            out["mfa_as_access"] = (await c.get("/api/auth/me",
                                                headers={"Authorization": f"Bearer {d['mfa_token']}"})).status_code
        login = [a async for a in db.audit_log.find({"entity_id": uid, "action": "login"}, {"_id": 0})]
        out["login_audit_mfa"] = [(a.get("after") or {}).get("mfa") for a in login]
        return out

    o = run(go())
    assert o["step1"][:4] == (200, True, False, False) and o["step1"][4] == [] and o["step1"][5] == 300
    assert o["step2"] == (200, True, True, True)
    assert o["me"] == 200 and o["user"] == OWNER_EMAIL
    assert o["garbage"] == (401, "MFA_TOKEN_INVALID")
    assert o["extra_field"] == 422
    assert o["access_as_mfa"] == (401, "MFA_TOKEN_INVALID") and o["mfa_as_access"] == 401
    assert "totp" in o["login_audit_mfa"]


def test_token_sementara_kedaluwarsa_dan_sekali_pakai(db, clock, monkeypatch):
    from services import mfa_service

    async def go():
        pw, _uid = await _owner(db)
        out = {}
        async with client() as c:
            s = await _login(c, OWNER_EMAIL, pw)
            secret, _codes, _hdr = await _enrol(c, _bearer(s), clock, pw)
            monkeypatch.setattr(mfa_service, "MFA_TOKEN_MINUTES", -1)          # token langsung kedaluwarsa
            d = await _login(c, OWNER_EMAIL, pw)
            clock.step()
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d["mfa_token"],
                                                           "code": _code(secret, clock.t)})
            out["expired"] = (r.status_code, _err(r))
            monkeypatch.setattr(mfa_service, "MFA_TOKEN_MINUTES", 5)
            d = await _login(c, OWNER_EMAIL, pw)
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d["mfa_token"],
                                                           "code": _code(secret, clock.t)})
            out["first"] = r.status_code
            clock.step()
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d["mfa_token"],
                                                           "code": _code(secret, clock.t)})
            out["reuse"] = (r.status_code, _err(r))
            # password direset setelah token dibuat → token 2FA lama mati (versi token pengguna berubah)
            d = await _login(c, OWNER_EMAIL, pw)
            from services.auth_service import revoke_user_sessions
            await revoke_user_sessions(_uid)
            clock.step()
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d["mfa_token"],
                                                           "code": _code(secret, clock.t)})
            out["revoked"] = (r.status_code, _err(r))
        return out

    o = run(go())
    assert o["expired"] == (401, "MFA_TOKEN_EXPIRED")
    assert o["first"] == 200
    assert o["reuse"] == (401, "MFA_TOKEN_INVALID")
    assert o["revoked"] == (401, "MFA_TOKEN_INVALID")


def test_replay_kode_yang_sama_ditolak(db, clock):
    async def go():
        pw, uid = await _owner(db)
        out = {}
        async with client() as c:
            s = await _login(c, OWNER_EMAIL, pw)
            secret, _codes, _hdr = await _enrol(c, _bearer(s), clock, pw)
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": (await _login(c, OWNER_EMAIL, pw))["mfa_token"],
                                                           "code": _code(secret, clock.t)})
            out["same_step_as_enable"] = (r.status_code, _err(r))     # kode yang dipakai saat aktivasi
            clock.step()
            code = _code(secret, clock.t)
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": (await _login(c, OWNER_EMAIL, pw))["mfa_token"],
                                                           "code": code})
            out["fresh"] = r.status_code
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": (await _login(c, OWNER_EMAIL, pw))["mfa_token"],
                                                           "code": code})
            out["replay"] = (r.status_code, _err(r))
            prev = _code(secret, clock.t - 30)                           # langkah sebelumnya (masih dalam jendela ±1)
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": (await _login(c, OWNER_EMAIL, pw))["mfa_token"],
                                                           "code": prev})
            out["older_step"] = (r.status_code, _err(r))
            clock.step()
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": (await _login(c, OWNER_EMAIL, pw))["mfa_token"],
                                                           "code": _code(secret, clock.t)})
            out["next"] = r.status_code
        out["failed"] = [(a.get("after") or {}).get("reason")
                         async for a in db.audit_log.find({"entity_id": uid, "action": "mfa_verify_failed"}, {"_id": 0})]
        return out

    o = run(go())
    assert o["same_step_as_enable"] == (401, "MFA_INVALID_CODE")
    assert o["fresh"] == 200
    assert o["replay"] == (401, "MFA_INVALID_CODE")
    assert o["older_step"] == (401, "MFA_INVALID_CODE")
    assert o["next"] == 200
    assert o["failed"].count("replay") == 3


def test_kode_pemulihan_sekali_pakai_dan_tercatat(db, clock):
    async def go():
        pw, uid = await _owner(db)
        out = {}
        async with client() as c:
            s = await _login(c, OWNER_EMAIL, pw)
            _secret, codes, hdr = await _enrol(c, _bearer(s), clock, pw)
            d = await _login(c, OWNER_EMAIL, pw)
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d["mfa_token"],
                                                           "recovery_code": codes[0].lower().replace("-", " ")})
            out["first"] = r.status_code
            h = _bearer(r.json()["data"])
            out["left"] = (await c.get("/api/auth/mfa/status", headers=h)).json()["data"]["recovery_codes_left"]
            d = await _login(c, OWNER_EMAIL, pw)
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d["mfa_token"], "recovery_code": codes[0]})
            out["again"] = (r.status_code, _err(r))
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d["mfa_token"], "recovery_code": "AAAAA-BBBBB"})
            out["unknown"] = (r.status_code, _err(r))
            # buat ulang kode pemulihan: yang lama tidak berlaku
            r = await c.post("/api/auth/mfa/recovery-codes", headers=h, json={"password": pw})
            new_codes = r.json()["data"]["recovery_codes"]
            out["regen"] = (r.status_code, len(new_codes))
            d = await _login(c, OWNER_EMAIL, pw)
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d["mfa_token"], "recovery_code": codes[1]})
            out["old_after_regen"] = r.status_code
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d["mfa_token"], "recovery_code": new_codes[1]})
            out["new_after_regen"] = r.status_code
        used = [a async for a in db.audit_log.find({"entity_id": uid, "action": "mfa_recovery_used"}, {"_id": 0})]
        out["used"] = [(a.get("after") or {}).get("remaining") for a in used]
        out["regen_audit"] = await db.audit_log.count_documents({"entity_id": uid, "action": "mfa_recovery_regenerated"})
        return out

    o = run(go())
    assert o["first"] == 200 and o["left"] == 9
    assert o["again"] == (401, "MFA_INVALID_CODE") and o["unknown"] == (401, "MFA_INVALID_CODE")
    assert o["regen"] == (200, 10)
    assert o["old_after_regen"] == 401 and o["new_after_regen"] == 200
    assert o["used"] == [9, 9] and o["regen_audit"] == 1


def test_lockout_kode_salah_memakai_penghitung_login(db, clock):
    """5 kode salah berturut-turut → akun terkunci (sandi benar & kode benar pun ditolak). Login ulang dengan sandi benar
    TIDAK mereset hitungan (penebak kode tidak bisa mengisi ulang jatah)."""
    from services import auth_service

    async def go():
        pw, uid = await _owner(db)
        out = {}
        async with client() as c:
            s = await _login(c, OWNER_EMAIL, pw)
            secret, _codes, _hdr = await _enrol(c, _bearer(s), clock, pw)
            clock.step()
            good = _code(secret, clock.t)
            bad = "000000" if good != "000000" else "111111"
            codes = []
            for i in range(auth_service.LOCK_THRESHOLD):
                if i in (0, 3):                                          # login ulang di tengah percobaan
                    tok = (await _login(c, OWNER_EMAIL, pw))["mfa_token"]
                r = await c.post("/api/auth/mfa/verify", json={"mfa_token": tok, "code": bad})
                codes.append(_err(r))
            out["codes"] = codes
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": tok, "code": good})
            out["good_while_locked"] = (r.status_code, _err(r))
            r = await c.post("/api/auth/login", json={"email": OWNER_EMAIL, "password": pw})
            out["login_while_locked"] = (r.status_code, _err(r))
            raw = await db.users.find_one({"id": uid}, {"_id": 0, "failed_login_count": 1, "locked_until": 1})
            out["locked"] = bool(raw.get("locked_until"))
        out["failed_audit"] = await db.audit_log.count_documents({"entity_id": uid, "action": "mfa_verify_failed"})
        return out

    o = run(go())
    assert o["codes"] == ["MFA_INVALID_CODE"] * 5
    assert o["good_while_locked"] == (401, "ACCOUNT_LOCKED")
    assert o["login_while_locked"] == (401, "INVALID_CREDENTIALS")              # S-27: jawaban login tetap seragam
    assert o["locked"] is True and o["failed_audit"] == 5


def test_verifikasi_paralel_token_dan_kode_sama_hanya_satu_sesi(db, clock, monkeypatch):
    from services import auth_service
    from tests.race import race, yield_db_ops

    async def go():
        pw, uid = await _owner(db)
        async with client() as c:
            s = await _login(c, OWNER_EMAIL, pw)
            secret, _codes, _hdr = await _enrol(c, _bearer(s), clock, pw)
            d = await _login(c, OWNER_EMAIL, pw)
        clock.step()
        code = _code(secret, clock.t)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(auth_service.verify_mfa_login(d["mfa_token"], code=code) for _ in range(3)))
        return len(ok), sorted(e.code for e in errs)

    n_ok, errs = run(go())
    assert n_ok == 1 and len(errs) == 2 and set(errs) <= {"MFA_TOKEN_INVALID", "MFA_INVALID_CODE"}


def test_verify_masuk_kuota_rate_limit_login(db):
    from core.middleware import RateLimitMiddleware
    from starlette.requests import Request

    def bucket(path):
        scope = {"type": "http", "method": "POST", "path": path, "headers": [], "client": ("10.0.0.9", 1234),
                 "query_string": b""}
        return RateLimitMiddleware(None, limiter=None)._classify(Request(scope))[0]

    assert bucket("/api/auth/mfa/verify") == "login" and bucket("/api/auth/login") == "login"
    assert bucket("/api/auth/mfa/setup") == "api"


# ---------------------------------------------------------------- kebijakan MFA_REQUIRED_ROLES

def test_kebijakan_wajib_2fa_membatasi_sesi_sampai_enrol(db, clock):
    async def go():
        pw, _owner_id = await _owner(db)
        out = {}
        async with client() as c:
            admin = _bearer(await _login(c, OWNER_EMAIL, pw))
            fpw, fid = await _create_user(c, admin, db, email="keuangan@contoh.com", role_codes=["FINANCE_MANAGER"])
            spw, _sid = await _create_user(c, admin, db, email="gudang@contoh.com", role_codes=["INVENTORY_STAFF"])
            # bawaan: tidak memaksa
            d = await _login(c, "keuangan@contoh.com", fpw)
            out["default"] = (d["user"]["mfa_enroll_required"],
                              (await c.get("/api/finance/journal-entries", headers=_bearer(d))).status_code)
            r = await c.post("/api/system-settings/set", headers=admin,
                             json={"key": "MFA_REQUIRED_ROLES", "value": "finance_manager, Executive / Owner"})
            out["set"] = (r.status_code, (await db.system_settings.find_one({"key": "MFA_REQUIRED_ROLES"}))["value"])
            d = await _login(c, "keuangan@contoh.com", fpw)
            h = _bearer(d)
            out["login"] = (d["user"]["mfa_enroll_required"], d["mfa_enroll_required"])
            r = await c.get("/api/finance/journal-entries", headers=h)
            out["blocked"] = (r.status_code, _err(r))
            me = await c.get("/api/auth/me", headers=h)
            out["me"] = (me.status_code, me.json()["data"]["mfa_enroll_required"])
            st = await c.get("/api/auth/mfa/status", headers=h)
            out["status"] = (st.status_code, st.json()["data"]["required_by_policy"], st.json()["data"]["enroll_required"])
            r = await c.post("/api/auth/refresh", json={"refresh_token": d["refresh_token"]})
            hr = _bearer(r.json()["data"])
            out["after_refresh"] = (await c.get("/api/finance/journal-entries", headers=hr)).status_code
            # pengguna peran lain tidak terdampak
            d2 = await _login(c, "gudang@contoh.com", spw)
            out["other_role"] = d2["user"]["mfa_enroll_required"]
            # token internal (agen AI / bot: tanpa klaim mfa_enroll) tidak terdampak
            from core.security import create_access_token
            internal = {"Authorization": f"Bearer {create_access_token(fid, {'via': 'ai_agent', 'tv': 0})}"}
            out["internal"] = (await c.get("/api/finance/journal-entries", headers=internal)).status_code
            # enrol dari sesi terbatas → sesi baru tanpa batas; sesi terbatas lama dicabut
            secret, _codes, h_new = await _enrol(c, hr, clock, fpw)
            out["enrolled"] = (await c.get("/api/finance/journal-entries", headers=h_new)).status_code
            out["old_restricted"] = (await c.get("/api/auth/me", headers=hr)).status_code
            # login berikutnya: langkah kode, lalu sesi penuh
            d3 = await _login(c, "keuangan@contoh.com", fpw)
            clock.step()
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": d3["mfa_token"], "code": _code(secret, clock.t)})
            v = r.json()["data"]
            out["after_mfa"] = (v["user"]["mfa_enroll_required"],
                                (await c.get("/api/finance/journal-entries", headers=_bearer(v))).status_code)
            # nonaktifkan sendiri saat peran wajib 2FA → sesi baru langsung dibatasi ke enrol lagi
            clock.step()
            r = await c.post("/api/auth/mfa/disable", headers=_bearer(v), json={"code": _code(secret, clock.t)})
            dd = r.json()["data"]
            out["disable"] = (r.status_code, dd["mfa_enroll_required"],
                              (await c.get("/api/finance/journal-entries", headers=_bearer(dd))).status_code)
        return out

    o = run(go())
    assert o["default"] == (False, 200)
    assert o["set"] == (200, "FINANCE_MANAGER,EXECUTIVE")              # nama peran disimpan sebagai kodenya
    assert o["login"] == (True, True)
    assert o["blocked"] == (403, "MFA_ENROLL_REQUIRED")
    assert o["me"] == (200, True)
    assert o["status"] == (200, True, True)
    assert o["after_refresh"] == 403
    assert o["other_role"] is False
    assert o["internal"] == 200
    assert o["enrolled"] == 200 and o["old_restricted"] == 401
    assert o["after_mfa"] == (False, 200)
    assert o["disable"] == (200, True, 403)


# ---------------------------------------------------------------- reset admin & SoD

def test_reset_admin_bukan_diri_sendiri_dan_hanya_sasaran_lebih_rendah(db, clock):
    async def go():
        pw, owner_id = await _owner(db)
        out = {}
        async with client() as c:
            admin = _bearer(await _login(c, OWNER_EMAIL, pw))
            secret_o, _c, admin = await _enrol(c, admin, clock, pw)        # Super Admin sendiri ber-2FA
            base = ["admin.user.read", "admin.user.mfa_reset", "hr.leave.read", "hr.leave.create"]
            apw, aid = await _create_user(c, admin, db, email="admin-toko@contoh.com", role_codes=[], perms_role=base)
            ppw, pid = await _create_user(c, admin, db, email="sejawat@contoh.com", role_codes=[], perms_role=base)
            lpw, lid = await _create_user(c, admin, db, email="staf@contoh.com", role_codes=[],
                                          perms_role=["hr.leave.read"])
            npw, _nid = await _create_user(c, admin, db, email="tanpa-izin@contoh.com", role_codes=[],
                                           perms_role=["admin.user.read", "hr.leave.read", "hr.leave.create"])
            # staf rendah mengaktifkan 2FA
            ls = await _login(c, "staf@contoh.com", lpw)
            clock.step()
            _sec_l, _cl, low_hdr = await _enrol(c, _bearer(ls), clock, lpw)
            actor = _bearer(await _login(c, "admin-toko@contoh.com", apw))
            none = _bearer(await _login(c, "tanpa-izin@contoh.com", npw))
            for name, uid in (("owner", owner_id), ("peer", pid), ("self", aid)):
                r = await c.post(f"/api/admin/users/{uid}/mfa/reset", headers=actor, json={"reason": "uji"})
                out[name] = (r.status_code, _err(r))
            r = await c.post(f"/api/admin/users/{lid}/mfa/reset", headers=none)
            out["no_perm"] = (r.status_code, _err(r))
            r = await c.post("/api/admin/users/tidak-ada/mfa/reset", headers=actor)
            out["unknown"] = r.status_code
            r = await c.post(f"/api/admin/users/{lid}/mfa/reset", headers=actor, json={"reason": "HP hilang"})
            out["low"] = (r.status_code, r.json()["data"].get("was_enabled"))
            out["low_session"] = (await c.get("/api/auth/me", headers=low_hdr)).status_code
            d = await _login(c, "staf@contoh.com", lpw)
            out["low_login"] = ("access_token" in d, d.get("mfa_required"))
            # Super Admin ('*') boleh mereset akun lain, tetapi tidak akunnya sendiri lewat jalur admin
            r = await c.post(f"/api/admin/users/{owner_id}/mfa/reset", headers=admin)
            out["super_self"] = (r.status_code, _err(r))
            r = await c.post(f"/api/admin/users/{aid}/mfa/reset", headers=admin)
            out["super_other"] = r.status_code
            raw = await db.users.find_one({"id": owner_id}, {"_id": 0, "mfa_enabled": 1})
            out["owner_still"] = raw["mfa_enabled"]
        a = await db.audit_log.find_one({"action": "mfa_reset", "entity_id": lid}, {"_id": 0})
        out["audit"] = (a or {}).get("user_id"), (a or {}).get("reason")
        return out, aid

    o, aid = run(go())
    assert o["owner"] == (403, "PRIVILEGE_ESCALATION")
    assert o["peer"] == (403, "PRIVILEGE_ESCALATION")
    assert o["self"] == (403, "PRIVILEGE_ESCALATION")
    assert o["no_perm"] == (403, "INSUFFICIENT_PERMISSION")
    assert o["unknown"] == 404
    assert o["low"] == (200, True)
    assert o["low_session"] == 401                                  # semua sesi sasaran berakhir
    assert o["low_login"] == (True, None)                           # login berikutnya tanpa langkah kode
    assert o["super_self"] == (403, "PRIVILEGE_ESCALATION") and o["owner_still"] is True
    assert o["super_other"] == 200
    assert o["audit"][0] == aid and o["audit"][1] == "HP hilang"


def test_izin_reset_2fa_di_katalog_dan_grant_super_admin():
    from core.perms_catalog import PERMISSIONS_CATALOG
    from core.perms_registry import SENSITIVE
    from services.rbac_sync import GRANTS
    assert any(p["code"] == "admin.user.mfa_reset" for p in PERMISSIONS_CATALOG)
    assert "admin.user.mfa_reset" in SENSITIVE
    assert [r for r, perms in GRANTS.items() if "admin.user.mfa_reset" in perms] == ["SUPER_ADMIN"]


def test_endpoint_2fa_tidak_masuk_katalog_aksi_agen():
    from services.ai.agent.catalog import catalog
    paths = {op.path for op in catalog()}
    assert not any(p.startswith("/api/auth") for p in paths)
    assert "/api/admin/users/{user_id}/mfa/reset" not in paths       # tulis akun pengguna = hanya baca untuk agen


def test_kode_pemulihan_hash_berkunci_dan_unik_per_pengguna():
    from services import mfa_service
    codes = mfa_service.new_recovery_codes()
    assert len(codes) == 10 and all(len(c) == 11 and c[5] == "-" for c in codes)
    h = mfa_service.recovery_hash("u1", codes[0])
    assert h == mfa_service.recovery_hash("u1", codes[0].lower().replace("-", ""))
    assert h != mfa_service.recovery_hash("u2", codes[0])                # kode sama, pengguna lain → hash lain
    assert codes[0] not in h and len(h) == 64


def test_audit_meredaksi_kode_pemulihan():
    from core.audit import redact
    out = redact({"recovery_codes": ["ABCDE-FGHJK"], "recovery_code": "ABCDE-FGHJK", "mfa_secret": "X",
                  "mfa_token": "t", "ok": 1})
    assert out == {"recovery_codes": "[REDACTED]", "recovery_code": "[REDACTED]", "mfa_secret": "[REDACTED]",
                   "mfa_token": "[REDACTED]", "ok": 1}


def test_parallel_enable_hanya_sekali(db, clock, monkeypatch):
    """Dua klik "Aktifkan" bersamaan → tepat satu set kode pemulihan berlaku."""
    from services import mfa_service
    from tests.race import race, yield_db_ops

    async def go():
        pw, uid = await _owner(db)
        user = await db.users.find_one({"id": uid}, {"_id": 0})
        st = await mfa_service.setup(user)
        code = _code(st["secret"], clock.t)
        yield_db_ops(monkeypatch)
        ok, errs = await race(mfa_service.enable(user, code, password=pw),
                              mfa_service.enable(user, code, password=pw))
        raw = await db.users.find_one({"id": uid}, {"_id": 0, "mfa_recovery_hashes": 1})
        return len(ok), [e.code for e in errs], ok[0]["recovery_codes"] if ok else [], raw, uid

    n_ok, errs, codes, raw, uid = run(go())
    from services import mfa_service as ms
    assert n_ok == 1 and errs == ["MFA_ALREADY_ENABLED"]
    assert sorted(raw["mfa_recovery_hashes"]) == sorted(ms.recovery_hash(uid, c) for c in codes)


def test_waktu_login_tanpa_2fa_tidak_berubah(db):
    """Regresi: pengguna tanpa 2FA tetap login satu langkah (cookie langsung)."""
    async def go():
        pw, _uid = await _owner(db)
        async with client() as c:
            r = await c.post("/api/auth/login", json={"email": OWNER_EMAIL, "password": pw})
            return r.status_code, "aurora_at=" in " ".join(r.headers.get_list("set-cookie")), \
                r.json()["data"].get("mfa_required"), r.json()["data"]["user"]["mfa_enroll_required"]

    assert run(go()) == (200, True, None, False)


# ---------------------------------------------------------------- regresi tinjauan keamanan 2026-12-23

def test_enrol_wajib_sandi_token_akses_curian_tidak_cukup(db, clock):
    """Token akses (±15 menit) tanpa sandi dulu cukup untuk memasang autentikator penyerang: ia mendapat refresh token dan
    pemilik terkunci di langkah kode. Sekarang sandi wajib, dan sandi salah dihitung sebagai percobaan login gagal."""
    from services import auth_service

    async def go():
        pw, uid = await _owner(db)
        out = {}
        async with client() as c:
            s = await _login(c, OWNER_EMAIL, pw)
            c.cookies.clear()
            h = _bearer(s)
            secret = (await c.post("/api/auth/mfa/setup", headers=h)).json()["data"]["secret"]

            async def enable(**body):
                r = await c.post("/api/auth/mfa/enable", headers=h, json={"code": _code(secret, clock.t), **body})
                return r.status_code, _err(r)
            out["tanpa"] = (await enable())[0]
            out["kosong"] = (await enable(password=""))[0]
            out["salah"] = [await enable(password=pw + "x") for _ in range(auth_service.LOCK_THRESHOLD)]
            out["terkunci"] = await enable(password=pw)
            raw = await db.users.find_one({"id": uid}, {"_id": 0})
            out["raw"] = (bool(raw.get("mfa_enabled")), raw["failed_login_count"], bool(raw.get("locked_until")))
            out["pemilik_refresh"] = (await c.post("/api/auth/refresh",
                                                   json={"refresh_token": s["refresh_token"]})).status_code
        return out

    o = run(go())
    assert o["tanpa"] in (400, 422) and o["kosong"] in (400, 422)                  # kode lama: 200 (2FA penyerang aktif)
    assert o["salah"] == [(401, "INVALID_CREDENTIALS")] * 5
    assert o["terkunci"][0] == 401 and o["terkunci"][1] == "ACCOUNT_LOCKED"
    assert o["raw"] == (False, 5, True)
    assert o["pemilik_refresh"] == 200                                             # sesi pemilik tidak tercabut


def test_sandi_enrol_tidak_dipangkas(db, clock):
    """Sandi berspasi di ujung sah (login tidak memangkasnya) → konfirmasi 2FA membandingkan nilai yang sama persis."""
    from models.auth_in import MfaEnableIn, MfaFactorIn
    assert MfaEnableIn(password=" a b ", code="123456").password == " a b "
    assert MfaFactorIn(password=" a b ").password == " a b "                       # kode lama: "a b"


@pytest.mark.parametrize("digits", ["\u0661\u0662\u0663\u0664\u0665\u0666", "\uff11\uff12\uff13\uff14\uff15\uff16",
                                    "\u00b9\u00b2\u00b3\u00b9\u00b2\u00b3"])
def test_digit_non_ascii_ditolak_dan_dihitung(db, clock, digits):
    """`str.isdigit()` meloloskan digit Arab/lebar penuh/superskrip → `compare_digest` melempar TypeError: 500 dan tidak
    dihitung lockout."""
    async def go():
        pw, uid = await _owner(db)
        async with client() as c:
            s = await _login(c, OWNER_EMAIL, pw)
            _secret, _codes, hdr = await _enrol(c, _bearer(s), clock, pw)
            tok = (await _login(c, OWNER_EMAIL, pw))["mfa_token"]
            r1 = await c.post("/api/auth/mfa/verify", json={"mfa_token": tok, "code": digits})
            r2 = await c.post("/api/auth/mfa/disable", headers=hdr, json={"code": digits})
            u = await db.users.find_one({"id": uid}, {"_id": 0, "failed_login_count": 1})
            return (r1.status_code, _err(r1)), (r2.status_code, _err(r2)), u["failed_login_count"]

    verify, disable, n = run(go())
    assert verify == (401, "MFA_INVALID_CODE")
    assert disable[0] in (400, 401) and disable[1] == "MFA_INVALID_CODE"
    assert n == 2


def test_kebijakan_peran_tak_dikenal_ditolak_saat_disimpan(db):
    """Salah ketik dulu tersimpan 200 padahal 2FA tidak pernah dipaksakan untuk siapa pun."""
    async def go():
        pw, _uid = await _owner(db)
        out = []
        async with client() as c:
            h = _bearer(await _login(c, OWNER_EMAIL, pw))
            for v in ("SUPERADMIN", "SUPER_ADMIN|FINANCE_MANAGER", "SUPER_ADMIN, FINANCE_MANAGR",
                      "super_admin; Finance Manager, SUPER_ADMIN", "*", ""):
                r = await c.post("/api/system-settings/set", headers=h, json={"key": "MFA_REQUIRED_ROLES", "value": v})
                saved = await db.system_settings.find_one({"key": "MFA_REQUIRED_ROLES"}, {"_id": 0, "value": 1}) or {}
                out.append((r.status_code, _err(r) if r.status_code != 200 else None, saved.get("value")))
            r = await c.post("/api/system-settings/set", headers=h, json={"key": "MFA_REQUIRED_ROLES", "value": "SALAH"})
        return out, r.text

    out, msg = run(go())
    assert [x[:2] for x in out[:3]] == [(400, "MFA_ROLE_UNKNOWN")] * 3 and all(x[2] is None for x in out[:3])
    assert out[3] == (200, None, "SUPER_ADMIN,FINANCE_MANAGER")
    assert out[4][::2] == (200, "*") and out[5][0] == 200 and not out[5][2]
    assert "SALAH" in msg and "SUPER_ADMIN" in msg                                  # pesan menyebut kode yang tersedia


def test_kebijakan_env_tak_dikenal_dicatat_error(db, monkeypatch, caplog):
    """Nilai env tidak melewati layar pengaturan → `check_policy_on_startup` (dipanggil lifespan) mencatat error."""
    from core import runtime_config
    from services import mfa_service
    from tests.test_client_errors import _Capture
    import logging
    cap = _Capture()
    logging.getLogger("aurora.mfa").addHandler(cap)

    async def go(value):
        monkeypatch.setenv("MFA_REQUIRED_ROLES", value)
        runtime_config.invalidate()
        return await mfa_service.check_policy_on_startup()

    try:
        assert run(go("SUPERADMIN")) == []                                          # belum ada peran (instalasi baru)
        run(_owner(db))
        assert run(go("super_admin, Finance Manager")) == [] and run(go("*")) == [] and cap.lines == []
        assert run(go("SUPERADMIN,FINANCE_MANAGER")) == ["SUPERADMIN"]
        assert len(cap.lines) == 1 and "SUPERADMIN" in cap.lines[0] and "TIDAK dipaksakan" in cap.lines[0]
    finally:
        logging.getLogger("aurora.mfa").removeHandler(cap)
        runtime_config.invalidate()


def test_putar_ulang_idempotensi_menghormati_wajib_enrol(db, clock):
    """Sesi wajib-enrol + `Idempotency-Key` lama dulu mendapat respons tersimpan (200) di route yang dilarang baginya."""
    async def go():
        pw, _uid = await _owner(db)
        async with client() as c:
            h = _bearer(await _login(c, OWNER_EMAIL, pw))
            body = {"code": "UJI_PERAN", "name": "Uji", "permissions": ["hr.leave.read"]}
            key = {"Idempotency-Key": "k-" + secrets.token_hex(8)}
            first = await c.post("/api/admin/roles", headers={**h, **key}, json=body)
            again = await c.post("/api/admin/roles", headers={**h, **key}, json=body)
            r = await c.post("/api/system-settings/set", headers=h, json={"key": "MFA_REQUIRED_ROLES", "value": "*"})
            assert r.status_code == 200, r.text
            d = await _login(c, OWNER_EMAIL, pw)
            replay = await c.post("/api/admin/roles", headers={**_bearer(d), **key}, json=body)
            return first.status_code, again.headers.get("idempotent-replayed"), replay.status_code, _err(replay)

    first, replayed, status, code = run(go())
    assert first == 200 and replayed == "true"
    assert (status, code) == (403, "MFA_ENROLL_REQUIRED")


# ---------------------------------------------------------------- kunci enkripsi hilang & jalur darurat

def _lose_key(monkeypatch, tmp_path, *, env: str | None = None):
    """Seperti restore di server baru: proses mulai tanpa kunci lama (`env` = kunci baru buatan install.sh)."""
    from core import secrets as sec
    monkeypatch.setenv("SECRETS_KEY_FILE", str(tmp_path / "baru.key"))
    if env:
        monkeypatch.setenv("SECRETS_ENCRYPTION_KEY", env)
    else:
        monkeypatch.delenv("SECRETS_ENCRYPTION_KEY", raising=False)
    monkeypatch.setattr(sec, "_fernet", None)
    monkeypatch.setattr(sec, "_key_bytes", None)
    return sec


def test_kunci_hilang_dengan_akun_2fa_gagal_start_tanpa_kunci_baru(db, clock, monkeypatch, tmp_path):
    """Dulu hanya `system_settings` yang diperiksa: DB dengan akun 2FA (tanpa rahasia integrasi) start normal dengan kunci
    baru yang dibuat diam-diam — semua akun 2FA terkunci tanpa peringatan."""
    import logging

    from cryptography.fernet import Fernet

    from tests.test_client_errors import _Capture

    async def go():
        pw, _uid = await _owner(db)
        async with client() as c:
            await _enrol(c, _bearer(await _login(c, OWNER_EMAIL, pw)), clock, pw)
        assert await db.system_settings.count_documents({"value": {"$regex": "^enc_v1"}}) == 0
        sec = _lose_key(monkeypatch, tmp_path)
        with pytest.raises(sec.SecretsKeyError, match="2FA 1 akun"):
            await sec.check_key_on_startup()
        assert not (tmp_path / "baru.key").exists()                                 # kunci baru TIDAK dibuat
        cap = _Capture()
        logging.getLogger(sec.logger.name).addHandler(cap)
        try:
            sec = _lose_key(monkeypatch, tmp_path, env=Fernet.generate_key().decode())   # kunci salah → log error, tetap jalan
            await sec.check_key_on_startup()
        finally:
            logging.getLogger(sec.logger.name).removeHandler(cap)
        return cap.lines

    lines = run(go())
    # frasa "2FA TIDAK BISA LOGIN" juga dicari deploy/install.sh (mode restore)
    assert any("1 dari 1 akun 2FA TIDAK BISA LOGIN" in ln and "scripts.mfa_reset" in ln for ln in lines), lines


def test_reset_darurat_dari_server(db, clock, monkeypatch, tmp_path, capsys):
    """`python -m scripts.mfa_reset`: pemilik masuk lagi dengan sandi walau kunci enkripsi hilang; berjejak audit; tanpa
    rahasia di keluaran; akun lain & akun tanpa 2FA tidak tersentuh."""
    from cryptography.fernet import Fernet

    from scripts import mfa_reset

    async def go():
        pw, uid = await _owner(db)
        out = {}
        async with client() as c:
            secret, codes, hdr = await _enrol(c, _bearer(await _login(c, OWNER_EMAIL, pw)), clock, pw)
            upw, uid2 = await _create_user(c, hdr, db, email="gudang@contoh.com", role_codes=["INVENTORY_STAFF"])
            h2 = _bearer(await _login(c, "gudang@contoh.com", upw))
            _lose_key(monkeypatch, tmp_path, env=Fernet.generate_key().decode())
            clock.step()
            tok = (await _login(c, OWNER_EMAIL, pw))["mfa_token"]
            r = await c.post("/api/auth/mfa/verify", json={"mfa_token": tok, "code": _code(secret, clock.t)})
            out["terkunci"] = r.status_code                                         # kode benar pun ditolak
            capsys.readouterr()
            out["exit"] = (await mfa_reset.reset(" Owner@Contoh.com ", "kunci hilang"),
                           await mfa_reset.reset("tidak-ada@contoh.com", "x"),
                           await mfa_reset.reset("gudang@contoh.com", "x"))
            cap = capsys.readouterr()
            out["text"] = cap.out + cap.err
            out["sesi_lama"] = (await c.get("/api/auth/me", headers=hdr)).status_code
            out["sesi_lain"] = (await c.get("/api/auth/me", headers=h2)).status_code
            d = await _login(c, OWNER_EMAIL, pw)
            out["login"] = (d.get("mfa_required"), "access_token" in d)
            raw = await db.users.find_one({"id": uid}, {"_id": 0})
        audit = await db.audit_log.find({"action": "mfa_reset"}, {"_id": 0}).to_list(None)
        return out, raw, audit, uid, [secret, pw, raw["password_hash"], *codes]

    o, raw, audit, uid, hidden = run(go())
    assert o["terkunci"] == 401 and o["exit"] == (0, 1, 1)
    assert o["sesi_lama"] == 401 and o["sesi_lain"] == 200 and o["login"] == (None, True)
    assert raw["mfa_enabled"] is False and "mfa_secret" not in raw and "mfa_recovery_hashes" not in raw
    [a] = audit
    assert a["entity_id"] == uid and a["user_id"] is None and a["reason"] == "kunci hilang"
    assert a["after"] == {"was_enabled": True, "via": "server_cli"}
    assert not any(h in o["text"] for h in hidden)
    assert mfa_reset._main.__name__ and pytest.raises(SystemExit, mfa_reset.main, []).value.code == 2


# ---------------------------------------------------------------- kenaikan hak lewat pengurasan peran

IT_PERMS = ["admin.user.read", "admin.user.mfa_reset", "admin.user.reset_password", "admin.role.manage", "hr.leave.read"]


def test_peran_melebihi_hak_pelaku_tidak_bisa_dikuras(db, clock):
    """Pemegang `admin.role.manage` + reset dulu bisa mengosongkan peran FINANCE_MANAGER → pemegangnya jadi "lebih sempit"
    → reset sandi + 2FA → peran dipulihkan → pelaku memegang akun keuangan."""
    async def go():
        from services.rbac_sync import ensure_role_defaults
        pw, _oid = await _owner(db)
        await ensure_role_defaults()                                                # = startup produksi
        out = {}
        async with client() as c:
            admin = _bearer(await _login(c, OWNER_EMAIL, pw))
            ipw, _iid = await _create_user(c, admin, db, email="it@contoh.com", role_codes=[], perms_role=IT_PERMS)
            fpw, fid = await _create_user(c, admin, db, email="fin@contoh.com", role_codes=["FINANCE_MANAGER"])
            it = _bearer(await _login(c, "it@contoh.com", ipw))
            await _enrol(c, _bearer(await _login(c, "fin@contoh.com", fpw)), clock, fpw)
            role = await db.roles.find_one({"code": "FINANCE_MANAGER"}, {"_id": 0})
            # Super Admin menyimpan peran kustom yang berisi izin di luar hak pelaku
            r = await c.post("/api/admin/roles", headers=admin,
                             json={"code": "UJI_BESAR", "name": "Uji besar", "permissions": ["finance.ap.read"]})
            big = r.json()["data"]["id"]

            async def it_call(method, path, body=None):
                r = await c.request(method, path, headers=it, json=body)
                return r.status_code, _err(r)
            out["kuras"] = await it_call("PATCH", f"/api/admin/roles/{role['id']}", {"permissions": ["hr.leave.read"]})
            out["ganti_nama"] = await it_call("PATCH", f"/api/admin/roles/{role['id']}", {"name": "Lain"})
            out["reset_peran"] = await it_call("POST", f"/api/admin/roles/{role['id']}/reset")
            out["hapus"] = await it_call("DELETE", f"/api/admin/roles/{big}")
            out["reset_2fa"] = await it_call("POST", f"/api/admin/users/{fid}/mfa/reset", {})
            out["reset_sandi"] = await it_call("POST", f"/api/admin/users/{fid}/reset-password", {"new_password": _pw()})
            after = await db.roles.find_one({"code": "FINANCE_MANAGER"}, {"_id": 0})
            out["utuh"] = after["permissions"] == role["permissions"] and after["name"] == role["name"]
            # yang sah tetap jalan: peran di dalam hak pelaku, dan Super Admin bebas
            r = await c.post("/api/admin/roles", headers=it,
                             json={"code": "UJI_KECIL", "name": "Uji kecil", "permissions": ["hr.leave.read"]})
            small = r.json()["data"]["id"]
            out["tambah_tak_dimiliki"] = await it_call("PATCH", f"/api/admin/roles/{small}",
                                                       {"permissions": ["hr.leave.read", "finance.ap.read"]})
            out["ubah_kecil"] = await it_call("PATCH", f"/api/admin/roles/{small}", {"name": "Uji kecil 2"})
            out["hapus_kecil"] = await it_call("DELETE", f"/api/admin/roles/{small}")
            r = await c.patch(f"/api/admin/roles/{role['id']}", headers=admin, json={"permissions": ["finance.ap.read"]})
            out["super"] = r.status_code
        return out

    o = run(go())
    denied = (403, "PRIVILEGE_ESCALATION")
    assert o["kuras"] == denied and o["utuh"] is True                               # kode lama: 200
    for k in ("ganti_nama", "reset_peran", "hapus", "reset_2fa", "reset_sandi", "tambah_tak_dimiliki"):
        assert o[k] == denied, k
    assert o["ubah_kecil"][0] == 200 and o["hapus_kecil"][0] == 200 and o["super"] == 200


def test_izin_peran_sejawat_tidak_bisa_dikurangi_untuk_mengambil_alih(db):
    """Hak SETARA: pelaku memegang semua izin peran sejawat, jadi bisa menguranginya lalu mengembalikannya sendiri. Di
    antaranya sejawat "lebih sempit" dan sandinya bisa direset (S-10 melarang sejawat diambil alih)."""
    async def go():
        pw, _oid = await _owner(db)
        out = {}
        async with client() as c:
            admin = _bearer(await _login(c, OWNER_EMAIL, pw))
            ipw, _iid = await _create_user(c, admin, db, email="it@contoh.com", role_codes=[], perms_role=IT_PERMS)
            _ppw, pid = await _create_user(c, admin, db, email="peer@contoh.com", role_codes=[], perms_role=IT_PERMS)
            _lpw, lid = await _create_user(c, admin, db, email="staf@contoh.com", role_codes=[],
                                           perms_role=["hr.leave.read", "admin.user.read"])
            it = _bearer(await _login(c, "it@contoh.com", ipw))
            peer, low = [(await db.users.find_one({"id": i}, {"_id": 0}))["role_ids"][0] for i in (pid, lid)]
            r = await c.patch(f"/api/admin/roles/{peer}", headers=it, json={"permissions": ["hr.leave.read"]})
            out["peer"] = (r.status_code, _err(r))
            r = await c.post(f"/api/admin/users/{pid}/reset-password", headers=it, json={"new_password": _pw()})
            out["reset_peer"] = (r.status_code, _err(r))
            r = await c.patch(f"/api/admin/roles/{low}", headers=it, json={"permissions": ["hr.leave.read"]})
            out["low"] = r.status_code                                              # peran staf yang memang lebih rendah
        return out

    o = run(go())
    assert o["peer"] == (403, "PRIVILEGE_ESCALATION")                               # kode lama: 200
    assert o["reset_peer"] == (403, "PRIVILEGE_ESCALATION")
    assert o["low"] == 200
