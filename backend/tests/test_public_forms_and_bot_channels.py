"""P0-14 & S-12 (audit data 2026-12-12). Tanpa jaringan (mongomock, aplikasi in-process, gateway WA/Telegram tiruan).

- P0-14 / S-06 / R3-04 / E-26: form reservasi publik menerima body bebas (mass assignment: DP "paid" + nominal,
  `member_id`, `brand_id`, `source`) dan operator Mongo (`outlet_id={"$ne": null}` tersimpan sebagai dict). Juga form
  publik sejenis: lamaran kerja (R3-14: `cv_url` javascript:, `job_id` operator) & analytics CMS (R3-11: operator).
- S-12 / R3-02: pengguna yang dinonaktifkan lewat dialog Edit (PATCH status) tetap dilayani bot WA, otomasi, dan
  `/digest` Telegram. Webhook Telegram tanpa rahasia diterima (R3-12 / E18).
"""
import asyncio

import pytest

from tests.inprocess_api import client, fresh_db, make_user, run


@pytest.fixture()
def db(monkeypatch):
    mdb = fresh_db(monkeypatch, "pubforms")
    import server  # noqa: F401 — impor dulu: server.py mengonfigurasi ulang bucket rate limit saat diimpor
    from core.rate_limiter import limiter
    monkeypatch.setitem(limiter.buckets, "public_form", (10_000, 60))   # anti-spam bukan yang diuji di sini
    return mdb


async def _outlet(c, admin) -> tuple[str, str]:
    b = await c.post("/api/master/brands", headers=admin, json={"code": "CFS", "name": "Cafe"})
    assert b.status_code == 200, b.text
    bid = b.json()["data"]["id"]
    o = await c.post("/api/master/outlets", headers=admin, json={"code": "CFS-1", "name": "Cafe Satu", "brand_id": bid})
    assert o.status_code == 200, o.text
    return o.json()["data"]["id"], bid


BASE = {"reservation_date": "2027-01-15", "reservation_time": "19:00", "pax": 2, "customer_name": "Tamu Uji",
        "customer_phone": "081277770001"}


def test_public_reservation_ignores_internal_fields_and_rejects_operators(db):
    """P0-14 / S-06 / R3-04: field DP/member/brand/source dari publik diabaikan; operator Mongo → 422, tidak tersimpan."""
    async def go():
        admin = await make_user(db, ["*"])
        out = {}
        async with client() as c:
            oid, bid = await _outlet(c, admin)
            r1 = await c.post("/api/public/reservations", json={
                **BASE, "outlet_id": oid, "deposit_status": "paid", "deposit_amount": 5_000_000,
                "dp_reference": "TRF-PALSU", "dp_payment_method": "transfer", "dp_deadline": "2027-01-10",
                "member_id": "m-orang-lain", "brand_id": "brand-lain", "source": "pos", "status": "confirmed",
                "created_by": "u-admin", "id": "id-pilihan"})
            out["r1"] = r1.status_code
            rid = (r1.json().get("data") or {}).get("reservation_id")
            out["d1"] = await db.reservations.find_one({"id": rid}, {"_id": 0}) if rid else None
            n_before = await db.reservations.count_documents({})
            for bad in ({"outlet_id": {"$ne": None}}, {"outlet_id": oid, "customer_name": {"$gt": ""}},
                        {"outlet_id": oid, "customer_phone": {"$regex": ".*"}}, {"outlet_id": oid, "pax": {"$gt": 0}},
                        {"outlet_id": oid, "reservation_date": "besok"}, {"outlet_id": oid, "reservation_time": "7 malam"},
                        {"outlet_id": oid, "pax": 0}, {"outlet_id": oid, "special_requests": {"type": {"$ne": 1}}}):
                r = await c.post("/api/public/reservations", json={**BASE, "customer_phone": "081277779999", **bad})
                out.setdefault("bad", []).append(r.status_code)
            out["n_added_by_bad"] = await db.reservations.count_documents({}) - n_before
            # bentuk yang dikirim halaman publik (frontend/src/pages/public/Reservation.jsx) tetap diterima
            r3 = await c.post("/api/public/reservations", json={
                **BASE, "outlet_id": oid, "reservation_time": "12:00", "customer_phone": "081277770003",
                "customer_email": "tamu@contoh.com", "area_preference": "Indoor", "table_preference": "",
                "special_requests": {"type": "birthday", "notes": "kue"}, "notes": "datang 10 menit lebih awal",
                "source": "website", "deposit_amount": 0, "deposit_status": "none"})
            out["r3"] = r3.status_code
            rid3 = (r3.json().get("data") or {}).get("reservation_id")
            out["d3"] = await db.reservations.find_one({"id": rid3}, {"_id": 0}) if rid3 else None
        out["bid"] = bid
        out["oid"] = oid
        return out

    o = run(go())
    assert o["r1"] == 200
    d1 = o["d1"]
    assert d1["deposit_status"] == "none" and float(d1["deposit_amount"]) == 0       # kode lama: paid / 5.000.000
    assert not d1.get("dp_reference") and not d1.get("dp_payment_method") and not d1.get("dp_deadline")
    assert d1.get("member_id") is None and d1["brand_id"] == o["bid"] and d1["source"] == "website"
    assert d1["status"] == "pending" and d1["id"] != "id-pilihan" and d1.get("created_by") is None
    assert all(code == 422 for code in o["bad"]), o["bad"]                           # kode lama: 200 untuk operator
    assert o["n_added_by_bad"] == 0
    assert o["r3"] == 200 and o["d3"]["special_requests"] == {"type": "birthday", "notes": "kue"}
    assert o["d3"]["area_preference"] == "Indoor" and o["d3"]["customer_email"] == "tamu@contoh.com"


def test_public_reservation_via_cms_public_outlet_still_works(db):
    """POS-08 tetap jalan: outlet CMS publik yang tertaut ke outlet ERP diterima, outlet_id dipetakan."""
    async def go():
        admin = await make_user(db, ["*"])
        async with client() as c:
            oid, _ = await _outlet(c, admin)
            await db.public_outlets.insert_one({"id": "po-1", "name": "Cafe Web", "erp_outlet_id": oid})
            r = await c.post("/api/public/reservations", json={**BASE, "outlet_id": "po-1"})
            d = await db.reservations.find_one({"id": r.json()["data"]["reservation_id"]}, {"_id": 0})
        return r.status_code, d, oid

    code, d, oid = run(go())
    assert code == 200 and d["outlet_id"] == oid


def test_public_job_apply_and_analytics_reject_operators(db):
    """R3-14 / R3-11: lamaran & analytics publik pakai skema daftar-putih — operator/tipe salah → 422, cv_url bebas
    diabaikan; bentuk dari halaman Karier/halaman publik tetap diterima."""
    async def go():
        out = {}
        async with client() as c:
            r = await c.post("/api/public/jobs/apply", json={"name": "Pelamar", "email": "bukan-email",
                                                             "job_id": {"$ne": None}})
            out["bad_apply"] = r.status_code
            r = await c.post("/api/public/jobs/apply", json={"name": "Pelamar", "email": "p@contoh.com",
                                                             "phone": "x" * 5000})
            out["long_phone"] = r.status_code
            r = await c.post("/api/public/jobs/apply", json={"name": "Pelamar", "email": "p@contoh.com", "phone": "0812",
                                                             "message": "Halo", "job_id": None,
                                                             "cv_url": "javascript:alert(document.domain)",
                                                             "status": "hired"})
            out["ok_apply"] = r.status_code
            out["app"] = await db.job_applications.find_one({"email": "p@contoh.com"}, {"_id": 0})
            for path in ("/api/public/analytics/track", "/api/admin/cms/analytics/track"):
                bad = await c.post(path, json={"content_type": {"$ne": None}, "content_id": "x"})
                good = await c.post(path, json={"content_type": "news", "content_id": "n-1"})
                out[path] = (bad.status_code, good.status_code)
            out["analytics_docs"] = await db.content_analytics_daily.find({}, {"_id": 0}).to_list(10)
        return out

    o = run(go())
    assert o["bad_apply"] == 422 and o["long_phone"] == 422 and o["ok_apply"] == 200
    assert o["app"]["cv_url"] is None and o["app"]["status"] == "new"
    assert o["/api/public/analytics/track"] == (422, 200) and o["/api/admin/cms/analytics/track"] == (422, 200)
    assert all(isinstance(d["content_type"], str) for d in o["analytics_docs"])


# ------------------------------------------------------------------------------------------------ S-12 / R3-02
@pytest.fixture()
def gateways(monkeypatch):
    sent = {"wa": [], "tg": []}
    from services import telegram_service, whatsapp_service

    async def fake_wa(to, text, **kw):
        sent["wa"].append((to, text))
        return {"sent": True}

    async def yes():
        return True

    async def fake_tg(chat_id, text, **kw):
        sent["tg"].append((str(chat_id), text))
        return {"sent": True}
    monkeypatch.setattr(whatsapp_service, "send_message", fake_wa)
    monkeypatch.setattr(whatsapp_service, "is_configured", yes)
    monkeypatch.setattr(telegram_service, "send_message", fake_tg)
    return sent


async def _settle():
    for _ in range(50):
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)


def _wa_msg(jid, text, mid):
    return {"event": "MESSAGES_UPSERT", "instance": "erp-bot",
            "data": {"key": {"remoteJid": jid, "fromMe": False, "id": mid}, "message": {"conversation": text}}}


def test_user_disabled_via_patch_loses_wa_bot_and_automation(db, gateways):
    """S-12 / R3-02: setelah PATCH status=disabled → /auth/me 401, bot WA menolak, otomasi tidak jalan/terkirim."""
    async def go():
        from core.security import load_active_user
        from services.ai import automations as auto
        from services.wa_bot import service as wa
        admin = await make_user(db, ["*"])
        hdr = await make_user(db, ["ai.wa.use", "ai.agent.use", "ai.agent.automate", "outlet.daily_sales.read"])
        uid = hdr["X-Test-User"]
        user = await load_active_user(uid)
        assert user and "ai.wa.use" in user["permissions"]
        code = (await wa.start_link(user))["code"]
        jid = "628111222333@s.whatsapp.net"
        await wa.handle_webhook(_wa_msg(jid, f"LINK {code}", "m1"))
        await _settle()
        a = await auto.create({"name": "Sales rendah", "kind": "kondisi", "schedule": {"freq": "daily", "time": "08:00"},
                               "channels": ["app", "whatsapp"], "condition": {"template": "sales_low", "threshold": 1}},
                              user)
        async with client() as c:
            p = await c.patch(f"/api/admin/users/{uid}", headers=admin, json={"status": "disabled"})
            me = await c.get("/api/auth/me", headers=hdr)
        n_wa = len(gateways["wa"])
        await wa.handle_webhook(_wa_msg(jid, "bantuan", "m2"))
        await _settle()
        reply = gateways["wa"][-1][1] if len(gateways["wa"]) > n_wa else ""
        doc = await db.ai_automations.find_one({"id": a["id"]}, {"_id": 0})
        n_wa2 = len(gateways["wa"])
        res = await auto.run_one(doc)
        return p.status_code, me.status_code, reply, res, len(gateways["wa"]) - n_wa2, await load_active_user(uid)

    patch, me, reply, res, wa_after, loaded = run(go())
    assert patch == 200 and me == 401
    assert "tidak punya akses" in reply, reply             # kode lama: menu BANTUAN tetap dikirim
    assert res["status"] == "error" and wa_after == 0      # kode lama: otomasi "terpenuhi" + terkirim ke WA
    assert loaded is None


def test_active_user_rule_is_shared(db):
    """S-12: satu definisi 'pengguna aktif' (deleted_at kosong + status active) dipakai login, current_user & bot."""
    from core.security import is_active_user
    assert is_active_user({"id": "a", "status": "active", "deleted_at": None})
    assert not is_active_user({"id": "a", "status": "disabled", "deleted_at": None})
    assert not is_active_user({"id": "a", "status": "active", "deleted_at": "2026-12-01"})
    assert not is_active_user({"id": "a", "deleted_at": None})                    # tanpa status = tidak aktif
    assert not is_active_user({"id": "a", "status": "active", "deleted_at": None, "is_active": False})
    assert not is_active_user(None)


def test_telegram_webhook_requires_secret_and_active_user(db, gateways, monkeypatch):
    """S-12 / R3-02 / R3-12: webhook Telegram ditolak bila rahasia belum diatur atau salah; /digest hanya untuk
    pelanggan yang penggunanya masih aktif."""
    from services import owner_digest_service as od
    calls = []

    async def fake_digest(user, *a, **k):
        calls.append(user["id"])
        return {"sent": 1}
    monkeypatch.setattr(od, "send_digest_to_user", fake_digest)
    monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)

    def upd(i, chat="424242"):
        return {"update_id": i, "message": {"message_id": i, "chat": {"id": int(chat)}, "text": "/digest", "from": {"id": 1}}}

    async def go():
        from core import runtime_config
        owner = await make_user(db, ["owner.digest.manage"])
        oid = owner["X-Test-User"]
        await od.upsert_subscription(oid, channel="telegram", target="424242")
        out = {}
        async with client() as c:
            out["no_secret"] = (await c.post("/api/telegram/webhook", json=upd(1))).status_code
            out["calls_no_secret"] = len(calls)
            monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "rahasia-uji-telegram")
            runtime_config.invalidate()
            out["no_header"] = (await c.post("/api/telegram/webhook", json=upd(2))).status_code
            out["bad_header"] = (await c.post("/api/telegram/webhook", json=upd(3),
                                              headers={"X-Telegram-Bot-Api-Secret-Token": "salah"})).status_code
            out["non_ascii"] = (await c.post("/api/telegram/webhook", json=upd(3),       # dulu TypeError → 500
                                             headers={"X-Telegram-Bot-Api-Secret-Token": b"sal\xe9h"})).status_code
            good = {"X-Telegram-Bot-Api-Secret-Token": "rahasia-uji-telegram"}
            out["ok"] = (await c.post("/api/telegram/webhook", json=upd(4), headers=good)).status_code
            out["calls_ok"] = list(calls)
            await db.users.update_one({"id": oid}, {"$set": {"status": "disabled"}})
            out["disabled"] = (await c.post("/api/telegram/webhook", json=upd(5), headers=good)).status_code
            out["calls_after_disable"] = list(calls)
        out["oid"] = oid
        return out

    o = run(go())
    assert o["no_secret"] == 403 and o["calls_no_secret"] == 0           # kode lama: 200 + digest dipicu
    assert o["no_header"] == 403 and o["bad_header"] == 403 and o["non_ascii"] == 403
    assert o["ok"] == 200 and o["calls_ok"] == [o["oid"]]
    assert o["disabled"] == 200 and o["calls_after_disable"] == [o["oid"]]  # pengguna nonaktif: digest tidak dipicu


def test_send_digest_skips_inactive_user(db, gateways):
    """S-12: `send_digest_to_user` sendiri menolak pengguna nonaktif (jalur Telegram, tombol, & job harian)."""
    async def go():
        from services import owner_digest_service as od
        hdr = await make_user(db, ["owner.digest.manage"], status="disabled")
        u = await db.users.find_one({"id": hdr["X-Test-User"]})
        await od.upsert_subscription(u["id"], channel="telegram", target="777")
        res = await od.send_digest_to_user(u)
        return res, await db.notifications.count_documents({"user_id": u["id"]})

    res, n_notif = run(go())
    assert res["sent"] == 0 and n_notif == 0


def test_telegram_set_webhook_sends_secret_token(db, monkeypatch):
    """R3-12: setWebhook mendaftarkan `secret_token` agar Telegram mengirim header rahasia; tanpa rahasia → ditolak."""
    from services import telegram_service as tg
    captured = {}

    class _Resp:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def json(self):
            return {"ok": True}

    class _Sess:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def post(self, url, json=None):
            captured["json"] = json
            return _Resp()

    monkeypatch.setattr(tg.aiohttp, "ClientSession", _Sess)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)

    async def go():
        from core import runtime_config
        runtime_config.invalidate()
        r0 = await tg.set_webhook("https://erp.contoh.com/api/telegram/webhook")
        monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "rahasia-uji-telegram")
        runtime_config.invalidate()
        r1 = await tg.set_webhook("https://erp.contoh.com/api/telegram/webhook")
        return r0, r1

    r0, r1 = run(go())
    assert r0["ok"] is False and r0.get("reason") == "webhook_secret_missing"
    assert r1["ok"] is True and captured["json"]["secret_token"] == "rahasia-uji-telegram"
