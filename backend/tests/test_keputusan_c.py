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
            assert _ok(await c.get("/api/public/contact-channels")) == {"whatsapp_active": False}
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
            assert _ok(await c.get("/api/public/contact-channels")) == {"whatsapp_active": True}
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
