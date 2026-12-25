"""Keputusan pemilik 2026-12-25, paket C (tanpa jaringan): M-258 kabar WhatsApp ke tamu reservasi lewat Fonnte.

Layanan Fonnte dipalsukan di lapisan HTTP (`aiohttp.ClientSession`), jadi bentuk permintaan, pembacaan jawaban, outbox, dan
statusnya adalah kode yang asli. Tidak ada pesan yang benar-benar dikirim.
"""
import asyncio
import json
import logging
import uuid

import pytest

from services import whatsapp_service
from tests.inprocess_api import client, make_user, run
from tests.race import yield_db_ops
from tests.test_uat_j import FUTURE, PHONE, PHONE2, _booking, _erp_outlet, _err, _ok, _site_outlet, db  # noqa: F401

OK = {"status": True, "id": ["80367170"], "process": "pending"}


class Fonnte:
    """Layanan palsu: mencatat kiriman; `reply` = jawaban JSON atau galat jaringan."""

    def __init__(self):
        self.token, self.sent, self.reply = f"tok-{uuid.uuid4().hex}", [], OK

    def texts(self) -> list[str]:
        return [m["message"] for m in self.sent]


@pytest.fixture()
def wa(monkeypatch):
    fake = Fonnte()

    class Resp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def json(self, content_type=None):
            return fake.reply

    class Session:
        def __init__(self, timeout=None, **_k):
            assert timeout and timeout.total <= 15                      # selalu ada batas waktu

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        def post(self, url, data=None, headers=None):
            assert url == "https://api.fonnte.com/send" and headers == {"Authorization": fake.token}
            if isinstance(fake.reply, Exception):
                raise fake.reply
            fake.sent.append(data)
            return Resp()

    monkeypatch.setenv("WHATSAPP_PROVIDER", "fonnte")
    monkeypatch.setenv("FONNTE_API_TOKEN", fake.token)
    monkeypatch.setattr(whatsapp_service.aiohttp, "ClientSession", Session)
    return fake


async def _toko(c, adm) -> tuple[str, str]:
    """→ (toko situs, toko ERP) yang saling tertaut."""
    erp = await _erp_outlet(c, adm, "BRG", "Bistro Braga")
    return await _site_outlet(c, adm, "the-bistro-braga", "Bistro Braga", erp_outlet_id=erp), erp


async def _pesan_meja(c, site: str, **over) -> dict:
    return _ok(await c.post("/api/public/reservations", json=_booking(site, **over)))


async def _isi(c, h, rid: str) -> dict:
    return _ok(await c.get(f"/api/reservations/{rid}", headers=h))


async def _ulang(db) -> None:
    """Percobaan ulang outbox berikutnya, tanpa menunggu jedanya."""
    from core import outbox
    await db.outbox.update_many({"status": "pending"}, {"$set": {"next_attempt_at": "2000-01-01T00:00:00+00:00"}})
    await outbox.dispatch_due()


# ───────────────────────────── M-258 ─────────────────────────────

def test_m258_tamu_dikabari_di_setiap_perubahan(db, wa):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, _ = await _toko(c, adm)
            r = await _pesan_meja(c, site)
            assert r["whatsapp_sent"] is True
            url = f"/api/reservations/{r['reservation_id']}"
            assert wa.sent[0]["target"] == "6281234567890" and wa.sent[0]["countryCode"] == "62"
            assert "sudah kami terima" in wa.texts()[0] and "SUDAH DIKONFIRMASI" not in wa.texts()[0]
            assert r["reservation_id"][-8:].upper() in wa.texts()[0] and "Halo Tamu" in wa.texts()[0]
            d = _ok(await c.post(f"{url}/status", headers=adm, json={"status": "confirmed"}))
            assert (d["guest_message"]["event"], d["guest_message"]["status"]) == ("confirmed", "sent")
            _ok(await c.put(url, headers=adm, json={"outlet_notes": "dekat jendela"}))           # bukan urusan tamu
            assert len(wa.sent) == 2
            _ok(await c.put(url, headers=adm, json={"pax": 4}))
            _ok(await c.post(f"{url}/reschedule", headers=adm, json={"new_date": FUTURE, "new_time": "20:00"}))
            r = await c.post(f"{url}/status", headers=adm, json={"status": "cancelled"})
            assert r.status_code == 400 and "alasan" in _err(r)["message"]
            _ok(await c.post(f"{url}/status", headers=adm, json={"status": "cancelled", "reason": "Toko tutup rahasia"}))
            t = wa.texts()
            assert "SUDAH DIKONFIRMASI" in t[1] and "4 orang" in t[2] and "20:00" in t[3] and "DIBATALKAN" in t[4]
            assert len(t) == 5 and all("Bistro Braga" in x and "rahasia" not in x for x in t)
    run(go())


def test_m258_belum_aktif_dikatakan_apa_adanya_dan_tidak_dikirim_belakangan(db, monkeypatch):  # noqa: F811
    async def go():
        from core import runtime_config
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, _ = await _toko(c, adm)
            assert _ok(await c.get("/api/public/contact-channels")) == {"whatsapp_active": False, "password_link_active": False}
            r = await _pesan_meja(c, site)
            assert r["whatsapp_sent"] is False
            url = f"/api/reservations/{r['reservation_id']}"
            assert (await _isi(c, adm, r["reservation_id"]))["guest_message"]["status"] == "not_configured"
            assert _ok(await c.get("/api/reservations", headers=adm))["meta"]["whatsapp_active"] is False
            n = _ok(await c.post(f"{url}/notify", headers=adm))
            assert n["success"] is False and "belum aktif" in n["message"]
            assert await db.outbox.count_documents({"kind": "whatsapp.reservation_guest"}) == 0
            monkeypatch.setenv("WHATSAPP_PROVIDER", "fonnte")
            monkeypatch.setenv("FONNTE_API_TOKEN", "x")
            runtime_config.invalidate()
            assert _ok(await c.get("/api/public/contact-channels"))["whatsapp_active"] is True
    run(go())


@pytest.mark.parametrize("jawaban, sebab", [
    ({"Status": False, "reason": "invalid token"}, "Token WhatsApp salah"),
    ({"status": False, "reason": "request invalid on disconnected device"}, "tidak tersambung"),
    ({"status": False, "reason": "insufficient quota"}, "Kuota pesan WhatsApp habis"),
    ({"status": False, "reason": "target invalid"}, "Nomor tujuan"),
    ("bukan json", "HTTP 200")])
def test_m258_ditolak_layanan_terlihat_sebabnya_dan_bisa_dikirim_ulang(db, wa, jawaban, sebab):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, _ = await _toko(c, adm)
            wa.reply = jawaban
            r = await _pesan_meja(c, site)
            assert r["whatsapp_sent"] is False
            m = (await _isi(c, adm, r["reservation_id"]))["guest_message"]
            assert m["status"] == "failed" and sebab in m["error"]
            url = f"/api/reservations/{r['reservation_id']}/notify"
            n = _ok(await c.post(url, headers=adm))
            assert n["success"] is False and sebab in n["message"]
            wa.reply = OK
            n = _ok(await c.post(url, headers=adm))
            assert n["success"] is True and n["guest_message"]["status"] == "sent"
            assert (await _isi(c, adm, r["reservation_id"]))["guest_message"]["id"] == n["guest_message"]["id"]
    run(go())


def test_m258_layanan_tidak_menjawab_dicoba_lagi_sampai_empat_kali(db, wa):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, _ = await _toko(c, adm)
            wa.reply = TimeoutError("lama")
            a = (await _pesan_meja(c, site))["reservation_id"]
            assert (await _isi(c, adm, a))["guest_message"]["status"] == "queued"
            await _ulang(db)
            wa.reply = OK
            await _ulang(db)
            assert (await _isi(c, adm, a))["guest_message"]["status"] == "sent" and len(wa.sent) == 1
            wa.reply = TimeoutError("lama")
            b = (await _pesan_meja(c, site, customer_phone=PHONE2))["reservation_id"]
            for _ in range(3):
                await _ulang(db)
            m = (await _isi(c, adm, b))["guest_message"]
            assert (m["status"], m["tries"]) == ("failed", 4) and "tidak menjawab" in m["error"]
            assert await db.outbox.count_documents({"status": {"$in": ["pending", "dead"]}}) == 0
    run(go())


def test_m258_pesan_yang_sudah_digantikan_tidak_dikirim(db, wa):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, _ = await _toko(c, adm)
            wa.reply = TimeoutError("lama")
            rid = (await _pesan_meja(c, site))["reservation_id"]
            wa.reply = OK
            _ok(await c.post(f"/api/reservations/{rid}/status", headers=adm, json={"status": "confirmed"}))
            await _ulang(db)
            assert len(wa.sent) == 1 and "SUDAH DIKONFIRMASI" in wa.texts()[0]
    run(go())


def test_m258_form_situs_tidak_bisa_membanjiri_satu_nomor_atau_menitip_tautan(db, wa):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, _ = await _toko(c, adm)
            hasil = [(await _pesan_meja(c, site, reservation_time=f"{jam}:00", customer_phone=hp,
                                        customer_name="www.iklan.test/promo klik"))["whatsapp_sent"]
                     for jam, hp in ((10, PHONE), (12, "+62 812-3456-7890"), (14, "6281234567890"), (16, PHONE))]
            assert hasil == [True, True, True, False]                        # tepat 3 per nomor per jam
            assert (await _pesan_meja(c, site, reservation_time="18:00", customer_phone=PHONE2))["whatsapp_sent"] is True
            assert all("iklan" not in t and t.startswith("Halo, ") for t in wa.texts()[:3])
    run(go())


def test_m258_token_dan_data_tamu_tidak_masuk_log_outbox_atau_jawaban(db, wa, caplog):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, _ = await _toko(c, adm)
            wa.reply = RuntimeError(f"gagal {wa.token} 6281234567890")
            rid = (await _pesan_meja(c, site))["reservation_id"]
            wa.reply = {"status": False, "reason": f"unknown {wa.token}"}
            await _ulang(db)
            return json.dumps([await _isi(c, adm, rid), await db.outbox.find({}, {"_id": 0}).to_list(None)], default=str), \
                json.dumps(await db.outbox.find({"kind": "whatsapp.reservation_guest"}, {"_id": 0}).to_list(None), default=str)
    with caplog.at_level(logging.DEBUG):
        semua, antrean = run(go())
    assert wa.token not in semua and wa.token not in caplog.text
    assert "Tamu Satu" not in antrean and "1234567890" not in antrean and "1234567890" not in caplog.text


def test_m258_kirim_ulang_hanya_pengelola_toko_itu(db, wa):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, erp = await _toko(c, adm)
            url = f"/api/reservations/{(await _pesan_meja(c, site))['reservation_id']}/notify"
            lain = await make_user(db, ["reservations.manage"], outlet_ids=["toko-lain"])
            baca = await make_user(db, ["reservations.read"], outlet_ids=[erp])
            kelola = await make_user(db, ["reservations.manage"], outlet_ids=[erp])
            assert (await c.post(url, headers=baca)).status_code == 403
            assert (await c.post(url, headers=lain)).status_code in (403, 404)
            assert (await c.post(url, headers=kelola, json={"channel": "email"})).status_code in (400, 422)
            assert _ok(await c.post(url, headers=kelola))["success"] is True and len(wa.sent) == 2
    run(go())


def test_m258_dua_klik_kirim_ulang_satu_pesan(db, wa, monkeypatch):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, _ = await _toko(c, adm)
            rid = (await _pesan_meja(c, site))["reservation_id"]
            yield_db_ops(monkeypatch)
            rs = await asyncio.gather(*(c.post(f"/api/reservations/{rid}/notify", headers=adm) for _ in range(4)))
            assert sorted(r.status_code for r in rs) == [200, 409, 409, 409] and len(wa.sent) == 2
            rs = await asyncio.gather(*(c.post(f"/api/reservations/{rid}/status", headers=adm, json={"status": "confirmed"})
                                        for _ in range(3)))
            assert [r.status_code for r in rs].count(200) == 1 and len(wa.sent) == 3
    run(go())


@pytest.mark.parametrize("nomor, tujuan, kode", [
    ("0812 3456 7890", "6281234567890", "62"), ("+62 (0)812-3456-7890", "6281234567890", "62"),
    ("81234567890", "6281234567890", "62"), ("+65 8123 4567", "6581234567", "0")])
def test_m258_format_nomor_fonnte(wa, nomor, tujuan, kode):
    from core import runtime_config
    runtime_config.invalidate()
    res = run(whatsapp_service.send_message(nomor, "uji"))
    assert res["sent"] and res["provider_message_id"] == "80367170"
    assert (wa.sent[0]["target"], wa.sent[0]["countryCode"]) == (tujuan, kode)


# ───────────────────────────── M-289 ─────────────────────────────

PW1, PW2 = (f"Uji-{uuid.uuid4().hex[:12]}9" for _ in range(2))          # acak per run


async def _daftar(c, h, oid: str, phone: str = PHONE, struk: str = "S-1") -> dict:
    """Kasir mendaftarkan member lewat Tambah Poin."""
    return _ok(await c.post("/api/outlet/loyalty/cashier/add-points", headers=h, json={
        "phone": phone, "amount_idr": 100000, "order_ref": struk, "outlet_id": oid, "consent_membership": True}))


def _tautan(teks: str) -> str:
    assert "https://situs.contoh.test/loyalty/password#" in teks
    return teks.split("/loyalty/password#")[1].split()[0]


async def _buat_sandi(c, link: str, pw: str):
    return await c.post("/api/loyalty/password/set", json={"link": link, "new_password": pw})


async def _masuk(c, pw: str) -> int:
    return (await c.post("/api/loyalty/login-phone", json={"phone": PHONE, "password": pw})).status_code


async def _lupa(c, phone: str = PHONE) -> dict:
    return _ok(await c.post("/api/loyalty/password/forgot", json={"phone": phone}))


@pytest.fixture()
def situs(monkeypatch):
    monkeypatch.setenv("PUBLIC_SITE_URL", "https://situs.contoh.test/")


def test_m289_member_dari_kasir_membuat_sandi_lewat_tautan_sekali_pakai(db, wa, situs):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid = await _erp_outlet(c, adm, "T1", "Toko Satu")
            r = await _daftar(c, adm, oid)
            assert r["password_link"]["status"] == "sent" and r["notification_sent"] is True and len(wa.sent) == 2
            assert wa.sent[0]["target"] == "6281234567890" and "24 jam" in wa.texts()[0]
            link = _tautan(wa.texts()[0])
            assert (await _daftar(c, adm, oid, struk="S-2"))["password_link"] is None       # member lama tidak dikirimi lagi
            # sandi lemah ditolak tanpa menghabiskan tautan; rahasia yang salah selalu ditolak
            assert (await _buat_sandi(c, link, "lemah")).status_code in (400, 422)
            assert (await _buat_sandi(c, link[:-1] + ("a" if link[-1] != "a" else "b"), PW1)).status_code == 400
            assert (await _buat_sandi(c, link, PW1)).status_code == 200 and await _masuk(c, PW1) == 200
            r = await _buat_sandi(c, link, PW2)
            assert r.status_code == 400 and _err(r)["code"] == "PASSWORD_LINK_INVALID" and await _masuk(c, PW2) == 401
    run(go())


def test_m289_rahasia_tidak_bocor_ke_kasir_outbox_jejak_atau_log(db, wa, situs, caplog):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid = await _erp_outlet(c, adm, "T1", "Toko Satu")
            jawaban = await _daftar(c, adm, oid)
            secret = _tautan(wa.texts()[0]).rpartition(".")[2]
            isi = [jawaban, await _ulang_tautan(c, adm, jawaban["customer"]["id"])]
            for coll in ("outbox", "audit_log", "customers"):
                isi += await db[coll].find({}, {"_id": 0}).to_list(None)
            return secret, json.dumps(isi, default=str)
    with caplog.at_level(logging.DEBUG):
        secret, semua = run(go())
    assert len(secret) >= 40 and secret not in semua and secret not in caplog.text


async def _ulang_tautan(c, h, customer_id: str) -> dict:
    return _ok(await c.post("/api/outlet/loyalty/cashier/password-link", headers=h, json={"customer_id": customer_id}))


def test_m289_lupa_sandi_sama_untuk_nomor_asing_dan_mengakhiri_sesi_lama(db, wa, situs):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid = await _erp_outlet(c, adm, "T1", "Toko Satu")
            await _daftar(c, adm, oid)
            r = await _buat_sandi(c, _tautan(wa.texts()[0]), PW1)
            lama = {"Cookie": f"loyalty_at={r.cookies['loyalty_at']}"}
            c.cookies.clear()
            assert (await c.get("/api/loyalty/me", headers=lama)).status_code == 200
            n = len(wa.sent)
            assert await _lupa(c, PHONE2) == await _lupa(c) and len(wa.sent) == n + 1
            assert "1 jam" in wa.texts()[-1]
            pertama = _tautan(wa.texts()[-1])
            await _lupa(c)
            assert (await _buat_sandi(c, pertama, PW2)).status_code == 400                  # tautan baru mematikan yang lama
            assert (await _buat_sandi(c, _tautan(wa.texts()[-1]), PW2)).status_code == 200
            c.cookies.clear()
            assert (await c.get("/api/loyalty/me", headers=lama)).status_code == 401
            assert await _masuk(c, PW1) == 401 and await _masuk(c, PW2) == 200
    run(go())


def test_m289_batas_tiga_tautan_per_jam_dan_masa_berlaku(db, wa, situs):  # noqa: F811
    async def go():
        from datetime import datetime, timedelta, timezone
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid = await _erp_outlet(c, adm, "T1", "Toko Satu")
            cid = (await _daftar(c, adm, oid))["customer"]["id"]
            assert [(await _ulang_tautan(c, adm, cid))["status"] for _ in range(3)] == ["sent", "sent", "limited"]
            n = len(wa.sent)
            await _lupa(c)                                                                  # jatah yang sama, jawaban biasa
            assert len(wa.sent) == n
            link = _tautan(wa.texts()[-1])
            lewat = datetime.now(timezone.utc) - timedelta(seconds=1)
            await db.customers.update_one({"id": cid}, {"$set": {"password_link.expires_at": lewat}})
            assert (await _buat_sandi(c, link, PW1)).status_code == 400
            await db.customers.update_one({"id": cid}, {"$set": {"password_link_quota.since": lewat - timedelta(hours=1)}})
            assert (await _ulang_tautan(c, adm, cid))["status"] == "sent"
            # nomor HP diganti → tautan yang terkirim ke nomor lama tidak berlaku
            link = _tautan(wa.texts()[-1])
            _ok(await c.put(f"/api/admin/loyalty/customers/{cid}", headers=adm, json={"phone": PHONE2}))
            assert (await _buat_sandi(c, link, PW1)).status_code == 400
    run(go())


def test_m289_kasir_tanpa_izin_ditolak_dan_belum_aktif_dikatakan(db, monkeypatch, situs):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid = await _erp_outlet(c, adm, "T1", "Toko Satu")
            r = await _daftar(c, adm, oid)
            assert r["password_link"]["status"] == "not_configured" and r["notification_sent"] is False
            lain = await make_user(db, ["loyalty.read"])
            url, body = "/api/outlet/loyalty/cashier/password-link", {"customer_id": r["customer"]["id"]}
            assert (await c.post(url, headers=lain, json=body)).status_code == 403
            assert (await c.post(url, headers=adm, json={"customer_id": "tidak-ada"})).status_code == 404
            d = await _lupa(c)
            assert d["whatsapp_active"] is False and "Hubungi toko" in d["message"]
            assert (await c.post("/api/loyalty/password/forgot", json={"phone": "12"})).status_code == 400
    run(go())


def test_m289_dua_kali_pakai_bersamaan_satu_yang_berlaku(db, wa, situs, monkeypatch):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid = await _erp_outlet(c, adm, "T1", "Toko Satu")
            cid = (await _daftar(c, adm, oid))["customer"]["id"]
            link = _tautan(wa.texts()[0])
            yield_db_ops(monkeypatch)
            rs = await asyncio.gather(_buat_sandi(c, link, PW1), _buat_sandi(c, link, PW2))
            assert sorted(r.status_code for r in rs) == [200, 400]
            rs = await asyncio.gather(*(_ulang_tautan(c, adm, cid) for _ in range(5)))
            assert [r["status"] for r in rs].count("limited") == 3                          # 1 dari pendaftaran + 2 = 3 per jam
    run(go())


async def _salah_nomor(c, db, wa, adm) -> tuple[str, dict]:  # noqa: F811
    """Kasir salah ketik nomor (PHONE); penerimanya membuat sandi dan masuk. → (id member, cookie penerima)."""
    oid = await _erp_outlet(c, adm, "T1", "Toko Satu")
    cid = (await _daftar(c, adm, oid))["customer"]["id"]
    r = await _buat_sandi(c, _tautan(wa.texts()[0]), PW1)
    c.cookies.clear()
    return cid, {"Cookie": f"loyalty_at={r.cookies['loyalty_at']}"}


async def _masuk_nomor(c, phone: str, pw: str) -> int:
    r = await c.post("/api/loyalty/login-phone", json={"phone": phone, "password": pw})
    c.cookies.clear()
    return r.status_code


def test_m289_nomor_dibetulkan_mengeluarkan_penerima_yang_salah(db, wa, situs):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            cid, penerima = await _salah_nomor(c, db, wa, adm)
            assert (await c.get("/api/loyalty/me", headers=penerima)).status_code == 200
            for _ in range(2):                                      # jatah kirim nomor lama tidak menahan nomor yang benar
                await _ulang_tautan(c, adm, cid)
            lama, n = _tautan(wa.texts()[-1]), len(wa.sent)
            r = _ok(await c.put(f"/api/admin/loyalty/customers/{cid}", headers=adm, json={"phone": PHONE2}))
            assert r["phone"] == "+6281398765432" and r["password_link"]["status"] == "sent"
            assert (await c.get("/api/loyalty/me", headers=penerima)).status_code == 401
            assert await _masuk_nomor(c, PHONE2, PW1) == 401 and await _masuk_nomor(c, PHONE, PW1) == 401
            assert (await _buat_sandi(c, lama, PW1)).status_code == 400
            assert len(wa.sent) == n + 1 and wa.sent[-1]["target"] == "6281398765432"
            assert (await _buat_sandi(c, _tautan(wa.texts()[-1]), PW2)).status_code == 200
            c.cookies.clear()
            assert await _masuk_nomor(c, PHONE2, PW2) == 200
            assert _ok(await c.get("/api/public/contact-channels")) == {"whatsapp_active": True, "password_link_active": True}
            # simpan ulang tanpa mengganti nomor tidak mengeluarkan member
            r = _ok(await c.put(f"/api/admin/loyalty/customers/{cid}", headers=adm, json={"phone": PHONE2, "gender": "other"}))
            assert r["password_link"] is None and await _masuk_nomor(c, PHONE2, PW2) == 200
    run(go())


def test_m289_nomor_diganti_sandi_buatan_member_sendiri_tetap(db, wa, situs):  # noqa: F811
    """Member yang mendaftar di web dengan sandinya sendiri: sesi berakhir, sandinya tetap; member ganti nomor sendiri tidak
    keluar."""
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            r = await c.post("/api/loyalty/register", json={"email": f"{uuid.uuid4().hex[:8]}@example.com", "full_name": "Member Web",
                                                            "phone": PHONE, "password": PW1, "consent_membership": True})
            assert r.status_code == 201, r.text
            cid, sesi = r.json()["customer"]["id"], {"Cookie": f"loyalty_at={r.cookies['loyalty_at']}"}
            c.cookies.clear()
            assert (await c.put("/api/loyalty/me", headers=sesi, json={"phone": "081355550001"})).status_code == 200
            assert (await c.get("/api/loyalty/me", headers=sesi)).status_code == 200
            r = _ok(await c.put(f"/api/admin/loyalty/customers/{cid}", headers=adm, json={"phone": PHONE2}))
            assert r["password_link"] is None and not wa.sent
            assert (await c.get("/api/loyalty/me", headers=sesi)).status_code == 401
            assert await _masuk_nomor(c, PHONE2, PW1) == 200
    run(go())


@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_m289_nomor_diganti_lewat_impor_data(db, wa, situs, mode):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        await db.users.update_many({}, {"$set": {"role_codes": ["SUPER_ADMIN"]}})
        async with client() as c:
            cid, penerima = await _salah_nomor(c, db, wa, adm)
            r = await c.post("/api/admin/data/export", headers=adm, json={"collections": ["customers"], "format": "json"})
            doc = next(d for d in r.json()["customers"] if d["id"] == cid)
            isi = json.dumps([{**doc, "phone": "0813 5555 0002"}])
            _ok(await c.post("/api/admin/data/import", headers=adm, data={"collection": "customers", "mode": mode},
                             files={"file": ("member.json", isi, "application/json")}))
            assert (await c.get("/api/loyalty/me", headers=penerima)).status_code == 401
            assert await _masuk_nomor(c, "081355550002", PW1) == 401 and await _masuk_nomor(c, PHONE, PW1) == 401
            await _lupa(c, "081355550002")
            assert wa.sent[-1]["target"] == "6281355550002"
            assert (await _buat_sandi(c, _tautan(wa.texts()[-1]), PW2)).status_code == 200
    run(go())


# ───────────────────────────── perbaikan sesudah uji layar ─────────────────────────────

def test_s1_pesan_memakai_nama_dan_nomor_toko_yang_dilihat_tamu(db, wa):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            erp = await _erp_outlet(c, adm, "TCS", "The Coffeeshop")
            _ok(await c.patch(f"/api/master/outlets/{erp}", headers=adm, json={"phone": "+62-21-555-0000"}))
            site = await _site_outlet(c, adm, "tcs-dago", "The Coffeeshop Dago", erp_outlet_id=erp, phone="0811-2222-333")
            rid = (await _pesan_meja(c, site))["reservation_id"]
            t = wa.texts()[-1]
            assert "di The Coffeeshop Dago sudah" in t and "Hubungi toko: 0811-2222-333" in t and "555-0000" not in t
            assert "pukul 19:00 WIB" in t                                                    # R1
            # CMS tanpa nomor → nomor toko ERP; keduanya kosong → kalimatnya tidak ditulis
            _ok(await c.put(f"/api/admin/cms/outlets/{site}", headers=adm, json={"phone": ""}))
            _ok(await c.post(f"/api/reservations/{rid}/notify", headers=adm))
            assert "Hubungi toko: +62-21-555-0000" in wa.texts()[-1]
            _ok(await c.patch(f"/api/master/outlets/{erp}", headers=adm, json={"phone": ""}))
            _ok(await c.post(f"/api/reservations/{rid}/notify", headers=adm))
            assert "Hubungi" not in wa.texts()[-1] and "The Coffeeshop Dago" in wa.texts()[-1]
            # tanpa toko di CMS → data toko ERP
            _ok(await c.delete(f"/api/admin/cms/outlets/{site}", headers=adm))
            _ok(await c.post(f"/api/reservations/{rid}/notify", headers=adm))
            assert "di The Coffeeshop sudah" in wa.texts()[-1]
    run(go())


def test_r2_nomor_tamu_diganti_nomor_baru_langsung_dikabari(db, wa):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, _ = await _toko(c, adm)
            url = f"/api/reservations/{(await _pesan_meja(c, site))['reservation_id']}"
            _ok(await c.post(f"{url}/status", headers=adm, json={"status": "confirmed"}))
            _ok(await c.put(url, headers=adm, json={"customer_phone": "+62 812-3456-7890"}))         # nomor sama, lain cara tulis
            assert len(wa.sent) == 2
            d = _ok(await c.put(url, headers=adm, json={"customer_phone": PHONE2}))
            assert d["guest_message"]["status"] == "sent" and len(wa.sent) == 3
            assert wa.sent[-1]["target"] == "6281398765432" and "SUDAH DIKONFIRMASI" in wa.texts()[-1]
    run(go())


def test_r3_reservasi_dihapus_tamu_dikabari_dan_hasilnya_dikatakan(db, wa):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, _ = await _toko(c, adm)
            a, b, d = [(await _pesan_meja(c, site, reservation_time=f"{jam}:00"))["reservation_id"] for jam in (10, 13, 16)]
            r = _ok(await c.delete(f"/api/reservations/{a}", headers=adm))
            assert r["guest_message"]["status"] == "sent" and "DIBATALKAN" in wa.texts()[-1] and a[-8:].upper() in wa.texts()[-1]
            wa.reply = {"status": False, "reason": "insufficient quota"}
            r = _ok(await c.delete(f"/api/reservations/{b}", headers=adm))
            assert r["guest_message"]["status"] == "failed" and "Kuota" in r["guest_message"]["error"]
            wa.reply, n = OK, len(wa.sent)
            _ok(await c.post(f"/api/reservations/{d}/status", headers=adm, json={"status": "cancelled", "reason": "x y z"}))
            r = _ok(await c.delete(f"/api/reservations/{d}", headers=adm))                       # sudah dikabari batal
            assert r["guest_message"] is None and len(wa.sent) == n + 1
            assert (await c.get(f"/api/reservations/{a}", headers=adm)).status_code != 200
    run(go())


def test_r9_situs_membaca_jam_area_dan_batas_tamu_toko_yang_dipilih(db):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            site, erp = await _toko(c, adm)
            url = "/api/public/reservation-settings"
            assert _ok(await c.get(url, params={"outlet_id": site})) == {"time_slots": [], "area_options": [], "max_pax": None}
            _ok(await c.put(f"/api/reservations/settings/{erp}", headers=adm, json={
                "time_slots": ["17:00", "19:30", "malam"], "area_options": ["Teras"], "max_pax": 8, "deposit_amount": 50000,
                "notes_template": "catatan internal"}))
            assert _ok(await c.get(url, params={"outlet_id": site})) == {
                "time_slots": ["17:00", "19:30"], "area_options": ["Teras"], "max_pax": 8}
            assert _ok(await c.get(url, params={"outlet_id": "tidak-ada"}))["max_pax"] is None
    run(go())


def test_r5_layar_integrations_menyebut_setelan_whatsapp_yang_kurang(db, monkeypatch):  # noqa: F811
    async def go():
        from core import runtime_config
        adm = await make_user(db, ["*"])
        async with client() as c:
            async def info(**env) -> dict:
                for k in ("WHATSAPP_PROVIDER", "FONNTE_API_TOKEN"):
                    monkeypatch.setenv(k, env.get(k, ""))
                runtime_config.invalidate()
                return _ok(await c.get("/api/system-settings/whatsapp/info", headers=adm))
            r = await info(FONNTE_API_TOKEN="rahasia-uji")
            assert r["configured"] is False and "rahasia-uji" not in json.dumps(r)
            assert r["hint"] == "Data fonnte sudah lengkap, tetapi WhatsApp Provider masih kosong. Isi WhatsApp Provider dengan fonnte."
            assert (await info(WHATSAPP_PROVIDER="fonnte"))["hint"] == "Belum lengkap untuk fonnte. Isi: Fonnte API Token."
            assert "tidak dikenal" in (await info(WHATSAPP_PROVIDER="fonte", FONNTE_API_TOKEN="x"))["hint"]
            assert "salah satu: fonnte" in (await info())["hint"]
            assert await info(WHATSAPP_PROVIDER="Fonnte ", FONNTE_API_TOKEN="x") == {"provider": "fonnte", "configured": True, "hint": None}
    run(go())
