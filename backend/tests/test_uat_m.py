"""UAT paket M — temuan penguji layar sesudah paket A dan L — tanpa jaringan.

- Dua perangkat mengisi laporan penjualan hari yang sama: simpan kedua ditolak dengan pesan, isian pertama tidak hilang.
- Jam di layar member dan admin: jawaban API menyebut zona, dulu tampil 7 jam lebih awal.
- Nomor HP member harus masuk akal; pencarian member menerima 0812… maupun +62812….
- Toko yang menyatakan tutup tidak memicu "penjualan turun 100%" dan tidak ikut menjadi patokan.
- Lamaran: departemen diambil dari lowongannya, penerima notifikasi mengikuti izin.
"""
import asyncio
from datetime import datetime

import pytest

from core.clock import date_label
from tests.inprocess_api import client, fresh_db, make_user, run
from tests.test_uat_a import DAY, TOKO, _draf, _pesan, _tunai
from tests.test_uat_l import _session

PHONE = "0812 3456 7890"
PW = "Uji#Acak-2026x"


@pytest.fixture()
def db(monkeypatch, tmp_path):
    from services import gl_mapping
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    mdb = fresh_db(monkeypatch, "uat_m")
    gl_mapping.invalidate_cache()

    async def seed():
        from seed import seed_production as sp
        await sp.init_production(email="pemilik@contoh.com", password=PW)
        await mdb.brands.insert_one({"id": "b-1", "code": "B1", "name": "Brand 1", "deleted_at": None})
        await mdb.outlets.insert_one({"id": "o-1", "code": "O-1", "name": "Toko o-1", "brand_id": "b-1", "status": "active",
                                      "deleted_at": None})
    run(seed())
    return mdb


# ───────────────────────────── dua perangkat, satu laporan ─────────────────────────────

async def _simpan(c, h, db, nominal, *, ref, version=None):
    return await c.post("/api/outlet/daily-sales/draft", headers=h, json={
        "outlet_id": "o-1", "sales_date": DAY, "channels": [{"channel": "dine_in", "gross": nominal, "discount": 0, "net": nominal}],
        "revenue_buckets": [{"bucket": "food", "amount": nominal}],
        "payment_breakdown": [{"payment_method_id": await _tunai(db), "amount": nominal}],
        "draft_ref": ref, "base_version": version})


def test_simpan_dari_perangkat_kedua_tidak_menimpa_isian_pertama(db):
    async def go():
        toko = await make_user(db, TOKO)
        async with client() as c:
            komputer = (await _simpan(c, toko, db, 1_500_000, ref="form-komputer")).json()["data"]
            r = await _simpan(c, toko, db, 700_000, ref="form-hp")
            assert r.status_code == 409 and r.json()["errors"][0]["code"] == "DRAFT_CHANGED"
            assert "perangkat lain" in _pesan(r)
            assert (await db.daily_sales.find_one({"id": komputer["id"]}))["grand_total"] == 1_500_000

            # perangkat pertama tetap bisa menyimpan berulang, juga saat jawaban sebelumnya tidak sampai (versi lama)
            for nominal in (1_600_000, 1_650_000):
                r = await _simpan(c, toko, db, nominal, ref="form-komputer", version=komputer["updated_at"])
                assert r.status_code == 200, r.text
            terbaru = r.json()["data"]

            # pengguna sadar memilih "pakai isian layar ini" = menyebut versi terbaru
            r = await _simpan(c, toko, db, 700_000, ref="form-hp", version=terbaru["updated_at"])
            assert r.status_code == 200 and r.json()["data"]["grand_total"] == 700_000
            assert (await _simpan(c, toko, db, 1, ref="form-komputer", version=terbaru["updated_at"])).status_code == 409
        assert await db.daily_sales.count_documents({}) == 1
    run(go())


def test_dua_perangkat_menyimpan_bersamaan_hanya_satu_yang_masuk(db, monkeypatch):
    from tests.race import yield_db_ops

    async def go():
        toko = await make_user(db, TOKO)
        async with client() as c:
            awal = (await _simpan(c, toko, db, 100_000, ref="form-awal")).json()["data"]
            yield_db_ops(monkeypatch)
            rs = await asyncio.gather(*(_simpan(c, toko, db, n, ref=f"form-{n}", version=awal["updated_at"])
                                        for n in (200_000, 300_000)))
            assert sorted(r.status_code for r in rs) == [200, 409], [r.text for r in rs]
            menang = next(r.json()["data"] for r in rs if r.status_code == 200)
        assert (await db.daily_sales.find_one({"id": awal["id"]}))["grand_total"] == menang["grand_total"]
    run(go())


def test_pemanggil_tanpa_tanda_formulir_tetap_seperti_dulu(db):
    """Asisten AI dan impor tidak mengirim `draft_ref`: laporan hari itu digantikan, bukan ditolak."""
    async def go():
        toko = await make_user(db, TOKO)
        async with client() as c:
            a = await _draf(c, toko, db, 100_000)
            b = await _draf(c, toko, db, 250_000)
        assert a["id"] == b["id"] and b["grand_total"] == 250_000
    run(go())


# ───────────────────────────── jam menyebut zona ─────────────────────────────

def test_waktu_member_menyebut_zona(db):
    """BSON Date keluar tanpa zona. Tanpa offset, peramban membacanya sebagai waktu setempat: tampil 7 jam lebih awal."""
    from services import loyalty_service

    def offset(teks):
        return datetime.fromisoformat(teks.replace("Z", "+00:00")).utcoffset()

    async def go():
        admin = await make_user(db, ["*"])
        async with client() as c:
            r = await c.post("/api/loyalty/register", json={"email": "budi@contoh.com", "full_name": "Budi Contoh", "phone": PHONE,
                                                            "password": PW, "consent_membership": True})
            assert r.status_code in (200, 201), r.text
            c.cookies.clear()                       # cookie sesi ber-Secure: dikirim sendiri karena alamat uji http
            sesi = _session(r)
            me = (await c.get("/api/loyalty/me", headers=sesi)).json()
            assert offset(me["created_at"]) is not None
            await loyalty_service.create_transaction(db, me["id"], "earn", 100, description="uji")
            tx = (await c.get("/api/loyalty/transactions", headers=sesi)).json()
            tx = (tx if isinstance(tx, list) else tx.get("data") or tx.get("transactions"))[0]
            assert offset(tx["created_at"]) is not None
            detail = (await c.get(f"/api/admin/loyalty/customers/{me['id']}/transactions", headers=admin)).json()
            assert offset(detail[0]["created_at"]) is not None
    run(go())


def test_dict_mentah_bertanggal_dari_mongo_menyebut_zona():
    from fastapi.encoders import jsonable_encoder
    import server  # noqa: F401 — memasang penulis waktu
    assert jsonable_encoder({"t": datetime(2026, 12, 24, 3, 0)}) == {"t": "2026-12-24T03:00:00+00:00"}


# ───────────────────────────── member ─────────────────────────────

def test_nomor_hp_member_harus_masuk_akal_dan_bisa_dicari_dalam_dua_bentuk(db):
    async def go():
        admin = await make_user(db, ["*"])
        body = {"email": "budi@contoh.com", "full_name": "Budi Contoh", "password": PW, "consent_membership": True}
        async with client() as c:
            for nomor in ("12", "0812", "0" * 20):
                r = await c.post("/api/loyalty/register", json={**body, "phone": nomor})
                assert r.status_code in (400, 422), (nomor, r.text)
            assert await db.customers.count_documents({}) == 0
            assert (await c.post("/api/loyalty/register", json={**body, "phone": PHONE})).status_code in (200, 201)
            c.cookies.clear()
            for cari in ("081234567890", "0812 3456 7890", "+6281234567890", "6281234567890", "Budi"):
                r = await c.get("/api/admin/loyalty/customers", headers=admin, params={"search": cari})
                assert r.status_code == 200 and "budi@contoh.com" in r.text, (cari, r.text)
    run(go())


# ───────────────────────────── toko tutup ─────────────────────────────

def test_hari_tutup_bukan_penjualan_anjlok_dan_bukan_patokan(db):
    from core.money import dual
    from services._anomaly.detectors import detect_sales_deviation
    from services._anomaly.live import check_sales_live

    async def go():
        for i in range(1, 14):
            tutup = i in (4, 9)
            await db.daily_sales.insert_one({
                "id": f"s-{i}", "outlet_id": "o-1", "brand_id": "b-1", "sales_date": f"2026-12-{i:02d}", "status": "validated",
                "no_sales": tutup, **dual("grand_total", 0 if tutup else 100_000_000 + i * 100_000), "deleted_at": None})
        tutup = {"id": "s-14", "outlet_id": "o-1", "brand_id": "b-1", "sales_date": DAY, **dual("grand_total", 0)}
        assert await check_sales_live({**tutup, "no_sales": True}) is None
        assert await db.anomaly_events.count_documents({}) == 0
        patokan = await detect_sales_deviation(outlet_id="o-1", sales_date=DAY, amount=1_007_000)
        assert patokan["baseline_count"] == 11 and patokan["baseline_mean"] > 1_000_000 and patokan["severity"] == "none"
        assert await check_sales_live({**tutup, "no_sales": False}) is not None      # Rp 0 tanpa pernyataan tetap dilaporkan
    run(go())


def test_tanggal_dalam_kalimat():
    assert date_label("2026-12-04") == "4 Des 2026"
    assert date_label("2026-12-24T03:00:00+00:00") == "24 Des 2026"
    assert date_label("belum diisi") == "belum diisi"


# ───────────────────────────── kategori → akun ─────────────────────────────

def test_akun_kategori_bisa_diisi_dan_dikosongkan_dari_master_data(db):
    async def go():
        admin = await make_user(db, ["*"])
        akun = (await db.chart_of_accounts.find_one({"is_postable": True, "type": "expense", "deleted_at": None}))["id"]
        async with client() as c:
            r = await c.post("/api/master/categories", headers=admin, json={
                "code": "BUMBU", "name": "Bumbu", "type": "item", "gl_account_id": akun, "active": True})
            assert r.status_code == 200, r.text
            id_ = r.json()["data"]["id"]
            assert (await db.categories.find_one({"id": id_}))["gl_account_id"] == akun
            r = await c.patch(f"/api/master/categories/{id_}", headers=admin, json={"gl_account_id": None})
            assert r.status_code == 200, r.text
            assert (await db.categories.find_one({"id": id_}))["gl_account_id"] is None
    run(go())


# ───────────────────────────── lamaran ─────────────────────────────

def test_lamaran_memakai_departemen_lowongan_termasuk_data_lama(db):
    from services import job_application_service as jas, job_listing_service as jls

    async def go():
        hr = await make_user(db, ["hr.recruitment.read"])
        user = await db.users.find_one({"id": hr["X-Test-User"]})
        await db.job_listings.insert_one({"id": "j-1", "title": "Barista", "department": "Beverage", "is_active": True, "deleted_at": None})
        assert await jls.departments_of(["j-1"]) == {"j-1": "Beverage"}
        baru = await jas.create_application({"job_id": "j-1", "name": "Pelamar", "email": "p@contoh.com", "phone": PHONE,
                                             "message": "-", "consent": True})
        assert (await db.job_applications.find_one({"id": baru["id"]}))["job_dept"] == "Beverage"
        await db.job_applications.update_one({"id": baru["id"]}, {"$unset": {"job_dept": ""}})       # lamaran sebelum perbaikan
        async with client() as c:
            r = await c.get("/api/hr/job-applications", headers=hr, params={"department": "Beverage"})
            assert [a["job_dept"] for a in r.json()["data"]["items"]] == ["Beverage"], r.text
            r = await c.get("/api/hr/job-applications", headers=hr, params={"department": "Finance"})
            assert r.json()["data"]["items"] == []
        assert (await jas.get_application(user, baru["id"]))["job_dept"] == "Beverage"
    run(go())
