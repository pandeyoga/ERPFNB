"""Audit data 2026-12-12 — P2-7 keamanan (C6): S-21, S-26..S-32. Tanpa jaringan (mongomock).

Tiap tes gagal di kode sebelum perbaikan P2 dan lulus sesudahnya (kecuali yang ditandai "verifikasi": temuan yang sudah
beres di P1, dijaga agar tidak mundur).
"""
import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import mongomock_motor
import pytest

from core import db as core_db

REPO = Path(__file__).resolve().parents[2]
ADMIN = {"id": "u-adm", "email": "adm@contoh.com", "full_name": "Adm", "outlet_ids": ["*"], "role_ids": [],
         "permissions": ["*"], "status": "active"}


def run(c):
    return asyncio.run(c)


async def settle():
    for _ in range(50):
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p2_security"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


# ── S-21 / R6-03: mass assignment data master ────────────────────────────────────────────────────────────────────────
def _entity_keys():
    from routers.master import _ENTITIES
    return sorted(_ENTITIES)


@pytest.mark.parametrize("entity", _entity_keys())
def test_s21_verifikasi_semua_entitas_master_menolak_field_asing(db, entity):
    """S-21 (verifikasi; sudah beres oleh 725568e / P1): POST & PATCH setiap entitas master menolak field di luar daftar
    putih (`_FIELDS`) — field persetujuan/sistem tidak pernah tersimpan."""
    from core.exceptions import ValidationError
    from routers import master
    col = master._ENTITIES[entity]["col"]

    async def go():
        if entity != "employees":                         # karyawan wajib toko; dicek di tes PATCH di bawah
            with pytest.raises(ValidationError):
                await master.create_entity(entity, {"code": "X-1", "name": "X", "approved_by": "u-x",
                                                    "is_super": True}, user=ADMIN)
            assert await db[col].count_documents({"code": "X-1"}) == 0
        await db[col].insert_one({"id": "d1", "code": "D1", "name": "Lama", "deleted_at": None})
        with pytest.raises(ValidationError):
            await master.update_entity(entity, "d1", {"name": "Baru", "approved_by": "u-x", "role_ids": ["r-su"]},
                                       user=ADMIN)
        d = await db[col].find_one({"id": "d1"})
        assert d["name"] == "Lama" and "approved_by" not in d and "role_ids" not in d
    run(go())


def test_s21_rujukan_akun_gl_master_harus_coa_aktif_dan_rekening_aset(db):
    """S-21 / R6-03 (P2): `gl_account_id` rekening/metode bayar/kategori dulu menerima id apa pun lewat Master Data —
    rekening kas bisa menunjuk akun beban, melewati validasi `cash_bank_service.save_account`."""
    from core.exceptions import ValidationError
    from routers import master

    async def go():
        async def coa(code, typ, **kw):
            return (await master.create_entity("coa", {"code": code, "name": f"Akun {code}", "type": typ, **kw},
                                               user=ADMIN))["data"]["id"]
        kas, beban = await coa("1110", "asset"), await coa("6100", "expense")
        mati = await coa("1190", "asset", active=False)
        for bad in (beban, mati, "coa-tidak-ada"):
            with pytest.raises(ValidationError):
                await master.create_entity("bank-accounts", {"code": "BK1", "name": "Bank", "gl_account_id": bad},
                                           user=ADMIN)
        assert await db.bank_accounts.count_documents({}) == 0
        bk = (await master.create_entity("bank-accounts", {"code": "BK1", "name": "Bank", "gl_account_id": kas},
                                         user=ADMIN))["data"]
        with pytest.raises(ValidationError):
            await master.update_entity("bank-accounts", bk["id"], {"gl_account_id": beban}, user=ADMIN)
        assert (await db.bank_accounts.find_one({"id": bk["id"]}))["gl_account_id"] == kas
        pm = (await master.create_entity("payment-methods", {"code": "TRF", "name": "Transfer", "type": "transfer",
                                                             "gl_account_id": kas}, user=ADMIN))["data"]   # tipe wajib (L-41)
        with pytest.raises(ValidationError):
            await master.update_entity("payment-methods", pm["id"], {"gl_account_id": "coa-tidak-ada"}, user=ADMIN)
        # gema nilai lama (form mengirim ulang seluruh dokumen) tidak memblokir edit field lain
        await db.payment_methods.update_one({"id": pm["id"]}, {"$set": {"gl_account_id": "coa-lama-hilang"}})
        out = await master.update_entity("payment-methods", pm["id"], {"name": "Transfer BCA",
                                                                       "gl_account_id": "coa-lama-hilang"}, user=ADMIN)
        assert out["data"]["name"] == "Transfer BCA"
    run(go())


# ── S-26 / R3-15: CORS tanpa "*" ─────────────────────────────────────────────────────────────────────────────────────
def test_s26_cors_produksi_menolak_kosong_atau_bintang(monkeypatch):
    """S-26: dulu `CORS_ORIGINS` kosong → "*" + allow_credentials. Produksi (cookie Secure) kini menolak start."""
    from core import config
    monkeypatch.delenv("COOKIE_SECURE", raising=False)
    for val in ("", "*", "https://erp.contoh.com,*"):
        monkeypatch.setenv("CORS_ORIGINS", val)
        with pytest.raises(RuntimeError, match="CORS_ORIGINS"):
            config.cors_origins()
    monkeypatch.setenv("CORS_ORIGINS", " https://erp.contoh.com/ , https://admin.contoh.com")
    assert config.cors_origins() == ["https://erp.contoh.com", "https://admin.contoh.com"]
    # dev/uji http: origin lokal saja, tidak pernah "*"
    monkeypatch.setenv("COOKIE_SECURE", "false")
    monkeypatch.setenv("CORS_ORIGINS", "*")
    dev = config.cors_origins()
    assert "*" not in dev and dev == list(config.DEV_CORS_ORIGINS)


def test_s26_middleware_cors_server_tanpa_bintang():
    """S-26: aplikasi yang berjalan tidak pernah memantulkan origin sembarang dengan kredensial."""
    from starlette.middleware.cors import CORSMiddleware

    import server
    cors = [m for m in server.app.user_middleware if m.cls is CORSMiddleware]
    assert cors, "CORSMiddleware tidak terpasang"
    opts = cors[0].kwargs
    assert "*" not in opts["allow_origins"] and opts["allow_origins"]
    assert not opts.get("allow_origin_regex")


# ── S-27 / R3-16: enumerasi akun saat login ──────────────────────────────────────────────────────────────────────────
def test_s27_login_jawaban_sama_untuk_tak_dikenal_terkunci_nonaktif(db, monkeypatch):
    """S-27: dulu email tak dikenal dijawab tanpa bcrypt (lebih cepat), akun terkunci `ACCOUNT_LOCKED`, akun nonaktif
    `USER_DISABLED` → email terdaftar bisa ditebak. Kini satu kode & pesan, dan bcrypt selalu dijalankan."""
    from core.exceptions import UnauthorizedError
    from seed import seed_production as sp
    from services import auth_service

    calls = []
    real = auth_service.verify_password

    def spy(pw, h):
        calls.append(1)
        return real(pw, h)
    monkeypatch.setattr(auth_service, "verify_password", spy)

    async def answer(email, pw):
        with pytest.raises(UnauthorizedError) as e:
            await auth_service.login(email, pw)
        return e.value.code, e.value.message

    async def go():
        pw = sp.generate_password()
        await sp.init_production(email="owner@contoh.com", password=pw)
        unknown = await answer("tidak-ada@contoh.com", pw)
        assert len(calls) == 1                                   # bcrypt juga untuk email tak dikenal (waktu sama)
        wrong = await answer("owner@contoh.com", pw + "x")
        assert unknown == wrong and unknown[0] == "INVALID_CREDENTIALS"
        for _ in range(auth_service.LOCK_THRESHOLD):
            await answer("owner@contoh.com", pw + "y")
        assert await answer("owner@contoh.com", pw) == unknown   # terkunci: sandi benar pun dijawab sama
        await db.users.update_one({"email": "owner@contoh.com"}, {"$set": {"locked_until": None,
                                                                           "failed_login_count": 0,
                                                                           "status": "inactive"}})
        n = len(calls)
        assert await answer("owner@contoh.com", pw) == unknown   # nonaktif
        assert len(calls) == n + 1
        reasons = {str(r) async for r in db.audit_log.find({"action": "login_failed"}, {"_id": 0})}
        for why in ("unknown_email", "bad_password", "locked", "disabled"):   # alasan sebenarnya tetap tercatat
            assert any(why in r for r in reasons), why
    run(go())


def test_s27_login_pelanggan_akun_tak_dikenal_tetap_bcrypt(db, monkeypatch):
    """S-27: login portal pelanggan (email & telepon) dulu langsung `None` untuk akun tak dikenal (tanpa bcrypt)."""
    from services import customer_service as cs

    calls = []
    real = cs.verify_password

    def spy(pw, h):
        calls.append(1)
        return real(pw, h)
    monkeypatch.setattr(cs, "verify_password", spy)

    async def go():
        assert await cs.authenticate_customer(db, "siapa@contoh.com", "Rahasia#12345") is None
        assert await cs.authenticate_customer_by_phone(db, "081299990000", "Rahasia#12345") is None
        assert len(calls) == 2
    run(go())


# ── S-28 / R3-18: kode tautan WhatsApp ───────────────────────────────────────────────────────────────────────────────
WA_USER = {"id": "u-owner", "email": "o@x", "full_name": "Pak Hadi", "role_ids": ["r-own"],
           "permissions": ["ai.wa.use", "ai.agent.use"]}


def _wa_msg(jid, text, mid):
    return {"event": "MESSAGES_UPSERT", "instance": "erp-bot",
            "data": {"key": {"remoteJid": jid, "fromMe": False, "id": mid}, "pushName": "X",
                     "message": {"conversation": text}}}


@pytest.fixture()
def wa_env(db, monkeypatch):
    run(db.users.insert_one({"id": "u-owner", "full_name": "Pak Hadi", "email": "o@x", "role_ids": ["r-own"],
                             "status": "active", "deleted_at": None}))
    run(db.roles.insert_one({"id": "r-own", "permissions": ["ai.wa.use", "ai.agent.use"]}))
    sent = []
    from services import whatsapp_service

    async def fake_send(to, text, **kw):
        sent.append((to, text))
        return {"sent": True}

    async def fake_cfg():
        return True
    monkeypatch.setattr(whatsapp_service, "send_message", fake_send)
    monkeypatch.setattr(whatsapp_service, "is_configured", fake_cfg)
    return sent


def test_s28_s32_kode_tautan_8_karakter_csprng(wa_env, monkeypatch):
    """S-28 / S-32: kode tautan dulu 6 digit (10⁶). Kini 8 karakter dari `utils.codes.secure_code` (CSPRNG)."""
    from services.wa_bot import service as wa
    from utils import codes

    async def go():
        code = (await wa.start_link(WA_USER))["code"]
        assert len(code) == 8 and set(code) <= set(codes.CODE_ALPHABET)
        seen = []
        real = codes.secure_code

        def spy(n):
            seen.append(n)
            return real(n)
        monkeypatch.setattr(codes, "secure_code", spy)
        await wa.start_link(WA_USER)
        assert seen == [8]
    run(go())


def test_s28_kode_terikat_nomor_dan_dikunci_setelah_5_salah(db, wa_env):
    """S-28: kode yang diikat ke nomor ditolak dari nomor lain; 5 kode salah dari nomor itu mengunci kodenya."""
    from core.exceptions import ValidationError
    from services.wa_bot import service as wa

    async def go():
        with pytest.raises(ValidationError):
            await wa.start_link(WA_USER, phone="12")
        r = await wa.start_link(WA_USER, phone="0812-3456-7890")
        code = r["code"]
        assert r["bind_phone"] in r["instruction"] and "3456" not in r["bind_phone"]   # nomor disamarkan
        assert await wa._activate_link(code, "6289999999999@s.whatsapp.net", "6289999999999") is None   # nomor lain
        assert await wa._activate_link(code, "777@lid", None) is None                                 # nomor tak terbaca
        assert (await db.wa_links.find_one({"user_id": "u-owner", "status": "pending"}))["code_hash"]
        for _ in range(wa.LINK_MAX_TRIES):
            assert await wa._activate_link("ZZZZ2222", "6281234567890@s.whatsapp.net", "6281234567890") is None
        assert await wa._activate_link(code, "6281234567890@s.whatsapp.net", "6281234567890") is None   # terkunci
        link = await db.wa_links.find_one({"user_id": "u-owner"}, sort=[("created_at", -1)])
        assert link["status"] == "expired" and link["expired_reason"] == "too_many_attempts"
        code = (await wa.start_link(WA_USER, phone="+62 812 3456 7890"))["code"]
        ok = await wa._activate_link(code.lower(), "6281234567890@s.whatsapp.net", "6281234567890")
        assert ok and ok["user_id"] == "u-owner"
    run(go())


def test_s28_batas_percobaan_link_per_jid(db, wa_env):
    """S-28: dulu tanpa batas percobaan — penebak bisa mengirim LINK <kode> terus-menerus dari satu nomor/@lid."""
    from services.wa_bot import service as wa

    async def go():
        code = (await wa.start_link(WA_USER))["code"]          # tanpa nomor (@lid) → tidak terikat, batas per JID
        for i in range(wa.LINK_MAX_TRIES):
            await wa.handle_webhook(_wa_msg("555@lid", f"LINK AAAA{i}222", f"m{i}"))
            await settle()
        await wa.handle_webhook(_wa_msg("555@lid", f"LINK {code}", "m-ok"))
        await settle()
        assert "Terlalu banyak percobaan" in wa_env[-1][1]
        assert not await db.wa_links.find_one({"status": "active"})
        await wa.handle_webhook(_wa_msg("556@lid", f"LINK {code}", "m-other"))   # JID lain tidak ikut terblokir
        await settle()
        assert (await db.wa_links.find_one({"status": "active"}))["jid"] == "556@lid"
    run(go())


def test_s28_pin_wa_jatah_atomik_dari_db(db, wa_env):
    """S-28: `pin_fail` dulu dibaca dari dokumen tautan yang dimuat di awal webhook (bisa basi) lalu `$inc` setelah
    bcrypt — tebakan paralel melewati batas 5. Kini jatah diambil atomik dari DB sebelum verifikasi."""
    from services.wa_bot import service as wa

    async def go():
        code = (await wa.start_link(WA_USER))["code"]
        link = await wa._activate_link(code, "6281111111111@s.whatsapp.net", "6281111111111")
        await wa.set_pin(WA_USER, "135790")
        stale = await db.wa_links.find_one({"id": link["id"]}, {"_id": 0})
        await db.wa_links.update_one({"id": link["id"]}, {"$set": {"pin_fail": 5}})   # percobaan paralel lain
        await wa._verify_pin(stale, "6281111111111@s.whatsapp.net", "135790")
        assert "dikunci" in wa_env[-1][1]
        assert not (await db.wa_links.find_one({"id": link["id"]})).get("pin_verified_at")
    run(go())


# ── S-29 / R3-19: penyimpanan berkas hanya dari env ──────────────────────────────────────────────────────────────────
def test_s29_penyimpanan_berkas_tidak_bisa_diatur_lewat_pengaturan(db, monkeypatch):
    """S-29: dulu OWNER bisa memindah unggahan (STORAGE_BACKEND/UPLOAD_DIR/S3_*) lewat Admin → Integrations (DB > env)."""
    from core import object_storage, runtime_config
    from core.exceptions import ValidationError
    from services import system_settings_service as sss

    async def go():
        for key in ("STORAGE_BACKEND", "UPLOAD_DIR", "S3_BUCKET", "S3_ENDPOINT_URL", "S3_ACCESS_KEY_ID",
                    "S3_SECRET_ACCESS_KEY"):
            with pytest.raises(ValidationError):
                await sss.set_value(key, "x", user=ADMIN)
        assert await db.system_settings.count_documents({}) == 0
        # baris lama di DB (sebelum perbaikan) diabaikan
        await db.system_settings.insert_many([{"key": "UPLOAD_DIR", "value": "/mnt/lain"},
                                              {"key": "STORAGE_BACKEND", "value": "s3"}])
        runtime_config.invalidate()
        monkeypatch.delenv("UPLOAD_DIR", raising=False)
        monkeypatch.delenv("STORAGE_BACKEND", raising=False)
        assert await object_storage._setting("UPLOAD_DIR", "/bawaan") == "/bawaan"
        assert await object_storage._backend() == "local"
        assert await sss.get_value("UPLOAD_DIR") is None
        assert "UPLOAD_DIR" not in {r["key"] for r in await sss.list_settings()}
        monkeypatch.setenv("UPLOAD_DIR", "/srv/uploads")
        assert await object_storage._setting("UPLOAD_DIR") == "/srv/uploads"
    run(go())


# ── S-30 / R3-20: mode demo installer ────────────────────────────────────────────────────────────────────────────────
def test_s30_reset_demo_password_acak_berbeda_per_akun(db):
    """S-30: dulu `--reset-all-passwords` memberi SATU password untuk semua akun (termasuk Super Admin)."""
    from core.security import hash_password, verify_password
    from seed import seed_production as sp

    async def go():
        await sp.init_production(email=sp.DEMO_ADMIN_EMAIL, password=sp.generate_password())
        for e in ("finance@fnbgroup.id", "manager@fnbgroup.id", "hr.manager@fnbgroup.id"):
            await db.users.insert_one({"id": f"u-{e}", "email": e, "password_hash": hash_password(sp.generate_password()),
                                       "status": "active", "deleted_at": None, "token_version": 0})
        await db.refresh_tokens.insert_one({"jti": "t1", "user_id": "u-finance@fnbgroup.id"})
        chosen = sp.generate_password()
        rows = dict(await sp.reset_passwords_per_user(fixed={sp.DEMO_ADMIN_EMAIL: chosen}))
        assert rows[sp.DEMO_ADMIN_EMAIL] == chosen and len(rows) == 4
        assert len(set(rows.values())) == 4                          # berbeda per akun
        for email, pw in rows.items():
            u = await db.users.find_one({"email": email})
            assert verify_password(pw, u["password_hash"])
            assert not verify_password(chosen, u["password_hash"]) or email == sp.DEMO_ADMIN_EMAIL
        assert await db.refresh_tokens.count_documents({}) == 0       # sesi lama dicabut
    run(go())


def test_s30_penanda_demo_memeriksa_semua_akun_demo(db):
    """S-30: penanda "akun demo aktif" dulu hanya memeriksa admin — akun demo lain berpassword publik tidak terdeteksi."""
    from core.security import hash_password
    from services import auth_service as auth

    async def go():
        auth._demo_cache.update(at=0.0, value=False)
        await db.users.insert_one({"id": "u1", "email": auth.DEMO_EMAIL, "status": "active", "deleted_at": None,
                                   "password_hash": hash_password("Sudah#Diganti-123")})
        await db.users.insert_one({"id": "u2", "email": "finance@fnbgroup.id", "status": "active", "deleted_at": None,
                                   "password_hash": hash_password(auth.DEMO_PASSWORD)})
        assert await auth.demo_accounts_active() is True
        await db.users.update_one({"id": "u2"}, {"$set": {"password_hash": hash_password("Lain#Acak-98765")}})
        auth._demo_cache.update(at=0.0, value=False)
        assert await auth.demo_accounts_active() is False
    run(go())


# ── S-31 / R6-07: artefak tes berisi token ───────────────────────────────────────────────────────────────────────────
def test_s31_keluaran_tes_tidak_dilacak_git():
    """S-31: `test_reports/pytest/iter16_results.xml` (JWT uji) & keluaran junit lain dulu ter-commit."""
    if not shutil.which("git") or not (REPO / ".git").exists():
        pytest.skip("bukan checkout git")
    tracked = subprocess.run(["git", "ls-files", "test_reports"], cwd=REPO, capture_output=True, text=True).stdout.split()
    assert [p for p in tracked if not p.endswith(".gitkeep")] == []
    probe = "test_reports/pytest/hasil_baru.xml"
    r = subprocess.run(["git", "check-ignore", "-q", probe], cwd=REPO)
    assert r.returncode == 0, "keluaran tes baru harus diabaikan .gitignore"
    assert os.path.isdir(REPO / "test_reports")
