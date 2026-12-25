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


async def _roles(db) -> None:
    """Instalasi baru: peran dari seed produksi + izin bawaan `GRANTS`."""
    from seed import seed_production as sp
    from services import rbac_sync
    await sp.init_production(email="pemilik@contoh.com", password=PW)
    await rbac_sync.ensure_owner_role()
    await rbac_sync.ensure_rbac_grants()


async def _as_role(db, code: str) -> dict:
    role = await db.roles.find_one({"code": code, "deleted_at": None})
    return await make_user(db, role["permissions"])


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


# ───────────────────────────── SEC-5 ─────────────────────────────

def test_sec5_store_manager_reads_members_but_cannot_change_identity(db):
    async def go():
        await _roles(db)
        mgr = await _as_role(db, "OUTLET_MANAGER")
        async with client() as c:
            mid = (await _register(c)).json()["customer"]["id"]
            before = await db.customers.find_one({"id": mid})
            assert (await c.get("/api/admin/loyalty/customers", headers=mgr)).json()["total"] == 1     # lihat: boleh
            url = f"/api/admin/loyalty/customers/{mid}"
            for body in ({"phone": PHONE2}, {"full_name": "Nama Lain"}):
                r = await c.put(url, headers=mgr, json=body)
                assert r.status_code == 403 and _err(r)["code"] == "INSUFFICIENT_PERMISSION", r.text
                assert "izin" in _err(r)["message"].lower()
            for act in ("disable", "enable"):
                assert (await c.post(f"{url}/{act}", headers=mgr)).status_code == 403
            assert await db.customers.find_one({"id": mid}) == before
            assert await _audits(db, entity_type="loyalty_customer", user_id=mgr["X-Test-User"]) == []
            # data non-identitas tetap boleh, walau formulir ikut mengirim nama & nomor yang sama
            r = await c.put(url, headers=mgr, json={"full_name": "Budi Contoh", "phone": "+6281234567890",
                                                    "date_of_birth": "1990-05-01"})
            assert r.status_code == 200 and r.json()["date_of_birth"] == "1990-05-01", r.text
            log = await _audits(db, entity_type="loyalty_customer", action="update")
            assert len(log) == 1 and set(log[0]["after"]) == {"date_of_birth"}
    run(go())


def test_sec5_identity_change_and_status_are_audited_without_plain_contact(db):
    async def go():
        adm = await make_user(db, ["admin.loyalty.read", "admin.loyalty.edit_identity"])
        async with client() as c:
            reg = await _register(c)
            mid, sess = reg.json()["customer"]["id"], _session(reg)
            url = f"/api/admin/loyalty/customers/{mid}"
            r = await c.put(url, headers=adm, json={"phone": PHONE2, "full_name": "Budi Baru"})
            assert r.status_code == 200 and r.json()["phone"] == "+6281398765432", r.text
            log = (await _audits(db, entity_type="loyalty_customer", entity_id=mid, action="update"))[-1]
            assert log["user_id"] == adm["X-Test-User"]
            assert set(log["before"]) == set(log["after"]) == {"phone", "full_name"}
            assert all(log["before"][k] != log["after"][k] for k in log["after"])        # ringkasan menyebut field-nya
            assert "Budi" not in json.dumps(log) and "81398765432" not in json.dumps(log)
            # uji C S4: nomor dibetulkan → sesi lama berakhir; sandi buatan member sendiri tetap berlaku
            assert (await c.get("/api/loyalty/me", headers=sess)).status_code == 401
            sess = _session(await _login(c))
            # nonaktif → sesi berakhir; diaktifkan lagi → sesi lama tetap tidak berlaku
            assert (await c.get("/api/loyalty/me", headers=sess)).status_code == 200
            assert (await c.post(f"{url}/disable", headers=adm)).status_code == 200
            assert (await c.post(f"{url}/disable", headers=adm)).status_code == 200      # ulang: tanpa jejak ganda
            assert (await c.get("/api/loyalty/me", headers=sess)).status_code == 401
            assert (await c.post(f"{url}/enable", headers=adm)).status_code == 200
            assert (await c.get("/api/loyalty/me", headers=sess)).status_code == 401
            assert (await _login(c)).status_code == 200
        acts = [a["action"] for a in await _audits(db, entity_type="loyalty_customer", entity_id=mid)]
        assert acts == ["create", "update", "disable", "enable"]
    run(go())


def test_sec5_phone_of_another_member_rejected_with_clear_message_for_staff(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            await _register(c)
            mid = (await _register(c, email="sari@contoh.com", phone=PHONE2)).json()["customer"]["id"]
            r = await c.put(f"/api/admin/loyalty/customers/{mid}", headers=adm, json={"phone": PHONE})
            assert r.status_code == 400 and "sudah dipakai member lain" in _err(r)["message"]
            # member tanpa nomor: menyimpan formulir dengan nomor kosong tidak menggagalkan perubahan lain
            nop = (await _register(c, email="tanpa@contoh.com", phone=None)).json()["customer"]["id"]
            r = await c.put(f"/api/admin/loyalty/customers/{nop}", headers=adm,
                            json={"phone": "", "full_name": "Tanpa Nomor"})
            assert r.status_code == 200 and r.json()["full_name"] == "Tanpa Nomor", r.text
    run(go())


def test_sec5_permission_registered_and_not_granted_to_store_manager():
    from core.perms_catalog import PERMISSIONS_CATALOG
    from core.perms_registry import LABEL_OVERRIDES, SENSITIVE
    from seed.seed_demo import ROLES
    from services.rbac_sync import GRANTS
    code = "admin.loyalty.edit_identity"
    assert code in {p["code"] for p in PERMISSIONS_CATALOG} and code in LABEL_OVERRIDES and code in SENSITIVE
    assert [r for r, ps in GRANTS.items() if code in ps] == []
    assert [r["code"] for r in ROLES if code in r["permissions"]] == []


# ───────────────────────────── SEC-6 ─────────────────────────────

REWARD = {"name": "Kopi gratis", "description": "Satu cangkir", "category": "voucher", "discount_type": "item"}


def test_sec6_reward_points_at_least_one_on_every_route_and_audited(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            for bad in (0, -50):
                for method, url in (("POST", "/api/admin/loyalty/rewards"), ("POST", "/api/loyalty/rewards/admin/create")):
                    r = await c.request(method, url, headers=adm, json={**REWARD, "points_required": bad})
                    assert r.status_code == 422 and _err(r)["field"] == "points_required", r.text
                    assert "Minimal 1" in _err(r)["message"]
            assert await db.rewards.count_documents({}) == 0
            r = await c.post("/api/admin/loyalty/rewards", headers=adm, json={**REWARD, "points_required": 1})
            assert r.status_code == 201, r.text
            rid = r.json()["id"]
            for url in (f"/api/admin/loyalty/rewards/{rid}", f"/api/loyalty/rewards/admin/{rid}"):
                assert (await c.put(url, headers=adm, json={"points_required": 0})).status_code == 422
            assert (await c.put(f"/api/admin/loyalty/rewards/{rid}", headers=adm,
                                json={"points_required": 40, "stock": 5})).status_code == 200
            assert (await c.post(f"/api/admin/loyalty/rewards/{rid}/restock", headers=adm,
                                 json={"add_stock": 2})).status_code == 200
            assert (await c.delete(f"/api/admin/loyalty/rewards/{rid}", headers=adm)).status_code == 200
        log = await _audits(db, entity_type="loyalty_reward", entity_id=rid)
        assert [a["action"] for a in log] == ["create", "update", "restock", "update"]
        assert (log[1]["before"]["points_required"], log[1]["after"]["points_required"]) == (1, 40)
        assert (log[2]["before"], log[2]["after"]) == ({"stock": 5}, {"stock": 7})
        assert log[3]["after"] == {"is_active": False}
        assert {a["user_id"] for a in log} == {adm["X-Test-User"]}
    run(go())


def test_sec6_old_reward_below_one_point_cannot_be_redeemed(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            rid = (await c.post("/api/admin/loyalty/rewards", headers=adm,
                                json={**REWARD, "points_required": 10})).json()["id"]
            await db.rewards.update_one({"id": rid}, {"$set": {"points_required": -50}})     # keadaan data lama
            reg = await _register(c)
            mid, sess = reg.json()["customer"]["id"], _session(reg)
            r = await c.post("/api/loyalty/rewards/redeem", headers=sess, json={"reward_id": rid})
            assert r.status_code == 400 and "belum bisa ditukar" in _err(r)["message"], r.text
            assert (await db.customers.find_one({"id": mid}))["total_points"] == 0
            assert await db.redemptions.count_documents({}) == 0
            assert await db.loyalty_transactions.count_documents({}) == 0
            assert (await c.get("/api/loyalty/rewards")).json() == []                       # tidak di katalog member
            assert (await c.get("/api/loyalty/me/stats", headers=sess)).json()["available_rewards"] == 0
            rows = (await c.get("/api/admin/loyalty/rewards", headers=adm)).json()
            assert [x["points_required"] for x in rows] == [-50]                              # admin tetap melihatnya
            # diaktifkan lagi hanya sesudah poinnya diperbaiki
            url = f"/api/admin/loyalty/rewards/{rid}"
            assert (await c.delete(url, headers=adm)).status_code == 200
            r = await c.put(url, headers=adm, json={"is_active": True})
            assert r.status_code == 400 and "poin" in _err(r)["message"].lower()
            assert (await c.put(url, headers=adm, json={"is_active": True, "points_required": 5})).status_code == 200
    run(go())


# ───────────────────────────── SEC-7 ─────────────────────────────

def test_sec7_point_adjustment_needs_reason_has_limit_and_is_audited(db):
    from services.admin_loyalty_service import MAX_POINTS_PER_ADJUSTMENT as MAX

    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            mid = (await _register(c)).json()["customer"]["id"]
            url = f"/api/admin/loyalty/customers/{mid}/adjust-points"

            async def old_route(points, reason):
                return await c.post("/api/loyalty/admin/adjust-points", headers=adm,
                                    params={"customer_id": mid, "points": points, "description": reason})

            async def new_route(points, reason):
                return await c.post(url, headers=adm, json={"points": points, "description": reason})
            for send in (new_route, old_route):
                for points, reason in ((MAX + 1, "Koreksi"), (-MAX - 1, "Koreksi"), (0, "Koreksi"), (10, "   ")):
                    r = await send(points, reason)
                    assert r.status_code in (400, 422) and _err(r)["message"], (points, reason, r.text)
            assert await db.loyalty_transactions.count_documents({}) == 0
            assert await _audits(db, action="adjust_points") == []
            r = await new_route(MAX, "Kompensasi promo")
            assert r.status_code == 200 and r.json()["customer"]["total_points"] == MAX, r.text
            assert (await old_route(-100, "Salah input")).status_code == 200
        log = await _audits(db, entity_type="loyalty_customer", entity_id=mid, action="adjust_points")
        assert [(a["before"]["total_points"], a["after"]["total_points"], a["after"]["points"], a["reason"], a["user_id"])
                for a in log] == [(0, MAX, MAX, "Kompensasi promo", adm["X-Test-User"]),
                                  (MAX, MAX - 100, -100, "Salah input", adm["X-Test-User"])]
        assert {t["created_by"] async for t in db.loyalty_transactions.find()} == {adm["X-Test-User"]}
    run(go())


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


# ───────────────────────────── SEC-10 ─────────────────────────────

def test_sec10_registration_failure_does_not_tell_which_identity_exists(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            await _register(c)
            by_phone = await _register(c, email="lain@contoh.com")
            by_email = await _register(c, phone=PHONE2)
            assert by_phone.status_code == by_email.status_code == 400
            assert by_phone.json() == by_email.json()
            msg = _err(by_phone)["message"]
            assert "sudah terdaftar" not in msg.lower() and "already" not in msg.lower() and "masuk" in msg.lower()
            # profil sendiri: nomor milik orang lain ditolak tanpa menyebut pemiliknya
            sari = _session(await _register(c, email="sari@contoh.com", phone=PHONE2))
            r = await c.put("/api/loyalty/me", headers=sari, json={"phone": PHONE})
            assert r.status_code == 400 and "member lain" not in _err(r)["message"]
            # staf tetap mendapat sebab yang jelas
            body = {"full_name": "Budi", "password": PW}
            r = await c.post("/api/admin/loyalty/customers", headers=adm, json={**body, "email": "budi@contoh.com"})
            assert r.status_code == 400 and "Email sudah terdaftar" in _err(r)["message"]
            r = await c.post("/api/admin/loyalty/customers", headers=adm,
                             json={**body, "email": "baru@contoh.com", "phone": PHONE})
            assert r.status_code == 400 and "Nomor HP sudah terdaftar" in _err(r)["message"]
    run(go())


def test_sec5_member_own_change_is_audited(db):
    async def go():
        async with client() as c:
            reg = await _register(c)
            mid = reg.json()["customer"]["id"]
            r = await c.put("/api/loyalty/me", headers=_session(reg), json={"phone": PHONE2, "gender": ""})
            assert r.status_code == 200 and r.json()["phone"] == "+6281398765432", r.text
        log = await _audits(db, entity_type="loyalty_customer", action="update")
        assert [(a["user_id"], a["entity_id"], set(a["after"])) for a in log] == [(f"customer:{mid}", mid, {"phone"})]
    run(go())


async def _outlet(db) -> None:
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "status": "active", "deleted_at": None})
    await db.public_outlets.insert_one({"id": "po-1", "name": "Toko Satu", "erp_outlet_id": "o-1", "outlet_id": "o-1",
                                        "is_active": True, "deleted_at": None})


def test_sec5_member_created_by_staff_is_audited(db):
    """Member yang dibuat otomatis dari kasir dan dari reservasi staf ikut tercatat, atas nama stafnya."""
    async def go():
        await _outlet(db)
        staff = await make_user(db, ["*"])
        async with client() as c:
            r = await c.post("/api/reservations", headers=staff, json={
                "outlet_id": "o-1", "reservation_date": FUTURE, "reservation_time": "19:00", "pax": 2,
                "customer_name": "Tamu Reservasi", "customer_phone": PHONE})
            assert r.status_code == 200 and r.json()["data"]["member_created"], r.text
            r = await c.post("/api/outlet/loyalty/cashier/add-points", headers=staff, json={
                "outlet_id": "o-1", "phone": PHONE2, "amount_idr": 50_000, "order_ref": "STRUK-1",
                "consent_membership": True})
            assert r.status_code == 200, r.text
        log = await _audits(db, entity_type="loyalty_customer", action="create")
        assert {a["entity_id"] for a in log} == {m["id"] async for m in db.customers.find()} and len(log) == 2
        assert {a["user_id"] for a in log} == {staff["X-Test-User"]}
        assert "Tamu Reservasi" not in json.dumps(log) and "81234567890" not in json.dumps(log)
    run(go())


def test_sec10_public_reservation_message_is_generic_staff_gets_detail(db):
    async def go():
        await _outlet(db)
        staff = await make_user(db, ["*"])
        body = {"outlet_id": "o-1", "reservation_date": FUTURE, "reservation_time": "19:00", "pax": 2,
                "customer_name": "Tamu Satu", "customer_phone": PHONE}
        async with client() as c:
            made = await c.post("/api/reservations", headers=staff, json=body)
            assert made.status_code == 200, made.text
            rid = made.json()["data"]["id"]
            dup = await c.post("/api/public/reservations", json={**body, "customer_name": "Orang Lain"})
            full = await c.post("/api/public/reservations", json={**body, "customer_phone": PHONE2, "pax": 99})
            assert dup.status_code == 400 and full.status_code == 400, (dup.text, full.text)
            # jam penuh dikatakan apa adanya (tanpa jumlah tamu); dobel dijawab umum: tidak memastikan ada reservasi
            assert full.json()["errors"][0]["message"] == "Jam ini sudah penuh. Pilih jam lain."
            text = dup.text.lower()
            assert rid[:8] not in text and "sudah memiliki" not in text and "duplicate" not in text
            assert "jam lain" in text and "outlet" in text
            staff_dup = await c.post("/api/reservations", headers=staff, json=body)
            assert staff_dup.status_code == 400 and rid[:8] in staff_dup.text
            staff_full = await c.post("/api/reservations", headers=staff, json={**body, "customer_phone": PHONE2, "pax": 99})
            assert staff_full.status_code == 400 and "Kapasitas penuh" in staff_full.text
    run(go())


# ───────────────────────────── SEC-13 ─────────────────────────────

APPLY = {"name": "Pelamar Contoh", "email": "pelamar@contoh.com", "phone": PHONE2, "message": "Surat lamaran"}


def test_sec13_recruitment_has_its_own_permission(db):
    async def go():
        await _roles(db)
        async with client() as c:
            r = await c.post("/api/public/jobs/apply", json=APPLY)
            assert r.status_code == 200, r.text
            aid = (await db.job_applications.find_one({}))["id"]
            reads = ["/api/hr/job-applications", f"/api/hr/job-applications/{aid}", "/api/hr/applications",
                     "/api/hr/applications/stats", f"/api/hr/applications/{aid}", "/api/hr/job-listings"]
            writes = [("PATCH", f"/api/hr/job-applications/{aid}", {"status": "reviewed"}),
                      ("PATCH", f"/api/hr/applications/{aid}", {"status": "shortlisted"}),
                      ("POST", "/api/hr/job-listings", {"title": "Barista"})]
            # izin kasbon (dan peran pimpinan yang memegangnya) tidak membuka data pelamar
            for hdr in (await make_user(db, ["hr.advance.read", "hr.advance.create", "hr.advance.approve"]),
                        await _as_role(db, "EXECUTIVE")):
                for url in reads:
                    r = await c.get(url, headers=hdr)
                    assert r.status_code == 403 and "Pelamar" not in r.text, (url, r.text)
                for method, url, body in writes:
                    assert (await c.request(method, url, headers=hdr, json=body)).status_code == 403, url
            assert (await db.job_applications.find_one({"id": aid}))["status"] == "new"
            # lihat saja: baca boleh, ubah tidak
            viewer = await make_user(db, ["hr.recruitment.read"])
            for url in reads:
                assert (await c.get(url, headers=viewer)).status_code == 200, url
            for method, url, body in writes:
                assert (await c.request(method, url, headers=viewer, json=body)).status_code == 403, url
            # staf & manajer HR bawaan memproses lamaran (M-378)
            for code in ("HR_OFFICER", "HR_MANAGER"):
                hr = await _as_role(db, code)
                for url in reads:
                    assert (await c.get(url, headers=hr)).status_code == 200, (code, url)
                for method, url, body in writes:
                    r = await c.request(method, url, headers=hr, json=body)
                    assert r.status_code == 200, (code, url, r.text)
                jid = r.json()["data"]["id"]
                assert (await c.patch(f"/api/hr/job-listings/{jid}", headers=hr, json={"is_active": False})).status_code == 200
    run(go())


def test_sec13_new_application_notifies_only_hr_users_with_recruitment_permission(db):
    async def go():
        from services import job_application_service as jas
        for rid, code, perms in (("r-1", "HR_MANAGER", ["hr.recruitment.manage"]), ("r-2", "HR", ["hr.advance.read"])):
            await db.roles.insert_one({"id": rid, "code": code, "permissions": perms, "deleted_at": None})
            await db.users.insert_one({"id": f"u-{rid}", "email": f"{rid}@contoh.com", "role_ids": [rid],
                                       "outlet_ids": ["*"], "status": "active", "deleted_at": None})
        await jas.create_application(APPLY)
        assert {n["user_id"] async for n in db.notifications.find({"type": "job_application"})} == {"u-r-1"}
    run(go())
