"""Paket J (uji layar): reservasi situs, notifikasi reservasi, voucher & hadiah loyalty — tanpa jaringan.

M-257 toko situs ditautkan ke outlet ERP dari CMS (atau otomatis bila kode/nama persis sama dan tunggal); toko yang belum
      tertaut tidak menawarkan reservasi online.
M-259 reservasi baru dari situs memberi tahu pengelola toko itu dan dihitung di Beranda, beranda toko & CRM.
M-284 voucher menampilkan jenis & nilai potongan dari rewardnya; voucher lama tanpa data itu ditandai, bukan Rp10.000.
M-285 semua hadiah punya kode dan bisa diserahkan kasir satu kali.

Data lewat produsen asli: route master, CMS, form publik, route reward & penukaran member.
"""
import uuid
from datetime import date, timedelta

import pytest

from tests.inprocess_api import app, client, fresh_db, make_user, run
from tests.race import race, yield_db_ops

PW = f"Uji-{uuid.uuid4().hex[:12]}9"          # acak per run
PHONE, PHONE2 = "0812 3456 7890", "0813 9876 5432"        # nomor fiktif
FUTURE = (date.today() + timedelta(days=30)).isoformat()
BRAND = {"tagline": "t", "short_desc": "s", "story": "x", "hero_image": "/h.jpg", "card_image": "/c.jpg",
         "established": "2020"}


@pytest.fixture()
def db(monkeypatch):
    mdb = fresh_db(monkeypatch, "uat_j")
    from core.rate_limiter import limiter
    app()                                                                # kuota diatur saat server diimpor
    for bucket in list(limiter.buckets):
        monkeypatch.setitem(limiter.buckets, bucket, (10_000, 60))       # kuota per menit bukan yang diuji di sini
    from services import email_service

    async def no_mail(*_a, **_k):
        return {"status": "mocked"}
    monkeypatch.setattr(email_service, "send_email", no_mail)
    return mdb


def _ok(r) -> dict:
    assert r.status_code in (200, 201), r.text
    body = r.json()
    return body["data"] if isinstance(body, dict) and "data" in body else body


def _err(r) -> dict:
    return (r.json().get("errors") or [{}])[0]


# ───────────────────────────── M-257 ─────────────────────────────

async def _erp_outlet(c, adm, code: str, name: str) -> str:
    brands = _ok(await c.get("/api/master/brands", headers=adm))
    bid = brands[0]["id"] if brands else _ok(await c.post("/api/master/brands", headers=adm, json={
        "code": "KOPI", "name": "Kopi"}))["id"]
    return _ok(await c.post("/api/master/outlets", headers=adm, json={"code": code, "name": name, "brand_id": bid}))["id"]


async def _site_outlet(c, adm, code: str, name: str, **over) -> str:
    brands = _ok(await c.get("/api/admin/cms/brands", headers=adm))
    bid = brands[0]["id"] if brands else _ok(await c.post("/api/admin/cms/brands", headers=adm, json={
        "code": "kopi", "name": "Kopi", **BRAND}))["id"]
    return _ok(await c.post("/api/admin/cms/outlets", headers=adm, json={
        "brand_id": bid, "code": code, "name": name, "address": "Jl", "area": "A", "phone": "022-111", "email": "t@contoh.com",
        "lat": 0, "lng": 0, **over}))["id"]


async def _public(c) -> dict:
    return {o["id"]: o for o in _ok(await c.get("/api/public/outlets"))}


def _booking(outlet_id: str, **over) -> dict:
    return {"outlet_id": outlet_id, "reservation_date": FUTURE, "reservation_time": "19:00", "pax": 2,
            "customer_name": "Tamu Satu", "customer_phone": PHONE, **over}


def test_m257_admin_links_site_outlet_and_guest_only_sees_bookable_outlets(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            erp = await _erp_outlet(c, adm, "BRG", "Bistro Braga (dapur utama)")
            site = await _site_outlet(c, adm, "the-bistro-braga", "The Bistro Braga")
            # belum tertaut: tamu tahu sejak daftar toko; kiriman langsung ditolak tanpa istilah teknis
            assert (await _public(c))[site]["accepts_reservations"] is False
            r = await c.post("/api/public/reservations", json=_booking(site))
            assert r.status_code == 400 and _err(r)["code"] == "OUTLET_NOT_LINKED"
            assert "erp" not in _err(r)["message"].lower() and "telepon" in _err(r)["message"].lower()
            # admin menautkan lewat CMS → daftar admin menyebut toko ERP-nya, tamu bisa memesan
            _ok(await c.put(f"/api/admin/cms/outlets/{site}", headers=adm, json={"erp_outlet_id": erp}))
            row = next(o for o in _ok(await c.get("/api/admin/cms/outlets", headers=adm)) if o["id"] == site)
            assert (row["erp_outlet_id"], row["erp_outlet_name"], row["accepts_reservations"]) == (
                erp, "Bistro Braga (dapur utama)", True)
            pub = (await _public(c))[site]
            assert pub["accepts_reservations"] is True and "erp_outlet_id" not in pub
            rid = _ok(await c.post("/api/public/reservations", json=_booking(site)))["reservation_id"]
            assert (await db.reservations.find_one({"id": rid}))["outlet_id"] == erp
            # dilepas lagi → tidak menerima reservasi, dan tidak ditautkan otomatis lagi
            _ok(await c.put(f"/api/admin/cms/outlets/{site}", headers=adm, json={"erp_outlet_id": ""}))
            assert (await _public(c))[site]["accepts_reservations"] is False
            # tautan ke outlet yang tidak ada ditolak, juga saat membuat outlet situs
            r = await c.put(f"/api/admin/cms/outlets/{site}", headers=adm, json={"erp_outlet_id": "tidak-ada"})
            assert r.status_code == 400
            body = {"brand_id": row["brand_id"], "code": "x", "name": "X", "address": "J", "area": "A", "phone": "1",
                    "email": "t@contoh.com", "lat": 0, "lng": 0, "erp_outlet_id": "tidak-ada"}
            assert (await c.post("/api/admin/cms/outlets", headers=adm, json=body)).status_code == 400
    run(go())


def test_m257_link_to_closed_store_stops_offering_reservations(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            erp = await _erp_outlet(c, adm, "BRG", "Bistro")
            site = await _site_outlet(c, adm, "bistro-braga", "The Bistro Braga", erp_outlet_id=erp)
            assert (await _public(c))[site]["accepts_reservations"] is True
            await db.outlets.update_one({"id": erp}, {"$set": {"active": False}})
            assert (await _public(c))[site]["accepts_reservations"] is False
            assert _err(await c.post("/api/public/reservations", json=_booking(site)))["code"] == "OUTLET_NOT_LINKED"
            # salinan outlet situs tidak membawa tautan toko aslinya
            await db.outlets.update_one({"id": erp}, {"$set": {"active": True}})
            copy = _ok(await c.post(f"/api/admin/cms/outlets/{site}/clone", headers=adm))["id"]
            assert not (await db.public_outlets.find_one({"id": copy})).get("erp_outlet_id")
    run(go())


def test_m257_auto_link_only_when_code_or_name_is_identical_and_single(db):
    from services.cms.outlet_link import auto_link_outlets

    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            # toko situs dibuat lebih dulu (belum ada pasangan ERP), seperti data lama
            by_code = await _site_outlet(c, adm, "DGO", "The Coffeeshop Dago")
            by_name = await _site_outlet(c, adm, "the-lounge", "The Lounge")
            similar = await _site_outlet(c, adm, "the-bakery-riau", "The Bakery Riau")
            twin_a = await _site_outlet(c, adm, "kembar-a", "Kembar")
            twin_b = await _site_outlet(c, adm, "kembar-b", "Kembar")
            two_hits = await _site_outlet(c, adm, "TWO", "Dua Cocok")
            released = await _site_outlet(c, adm, "LEPAS", "Sengaja Dilepas")
            _ok(await c.put(f"/api/admin/cms/outlets/{released}", headers=adm, json={"erp_outlet_id": ""}))
            dago = await _erp_outlet(c, adm, "DGO", "Coffeeshop Dago")
            lounge = await _erp_outlet(c, adm, "LNG", "the lounge")                # beda huruf besar saja
            await _erp_outlet(c, adm, "RIAU", "The Bakery")                        # mirip, bukan sama
            await _erp_outlet(c, adm, "KMB", "Kembar")                             # dua toko situs berebut satu toko ERP
            await _erp_outlet(c, adm, "TWO", "Lain")
            await _erp_outlet(c, adm, "DUA", "Dua Cocok")                          # kode → toko A, nama → toko B
            await _erp_outlet(c, adm, "LEPAS", "Sengaja Dilepas")
            assert (await auto_link_outlets())["changed"] == 2
            link = {o["id"]: o.get("erp_outlet_id") or None async for o in db.public_outlets.find({})}
            assert link == {by_code: dago, by_name: lounge, similar: None, twin_a: None, twin_b: None, two_hits: None,
                            released: None}
            assert (await auto_link_outlets())["changed"] == 0                      # diulang tiap boot: tidak berubah
            # toko situs baru yang namanya persis sama langsung tertaut
            erp = await _erp_outlet(c, adm, "STB", "Setiabudi")
            new = await _site_outlet(c, adm, "setiabudi-baru", "Setiabudi")
            assert (await db.public_outlets.find_one({"id": new}))["erp_outlet_id"] == erp
    run(go())


# ───────────────────────────── pesan jam penuh (lanjutan SEC-10) ─────────────────────────────

def test_public_full_slot_says_full_but_duplicate_stays_generic(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid = await _erp_outlet(c, adm, "T1", "Toko Satu")
            rid = _ok(await c.post("/api/reservations", headers=adm, json=_booking(oid)))["id"]
            full = await c.post("/api/public/reservations", json=_booking(oid, customer_phone=PHONE2, pax=99))
            assert full.status_code == 400
            assert _err(full)["message"] == "Jam ini sudah penuh. Pilih jam lain."       # tanpa jumlah tamu
            dup = await c.post("/api/public/reservations", json=_booking(oid, customer_name="Orang Lain"))
            text = dup.text.lower()
            assert dup.status_code == 400 and "penuh" not in text
            assert rid[:8] not in text and "sudah memiliki" not in text and "sudah ada" not in text
    run(go())
