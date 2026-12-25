"""Keputusan pemilik 2026-12-25, paket C bagian 2 (tanpa jaringan): M-277 kasir menerima voucher member dan voucher terbitan
perusahaan, berlaku di semua toko dan sekali pakai lintas toko (jurnalnya memakai pemetaan akun instalasi produksi); M-309 pesan
dari formulir kontak situs.

Data lewat produsen asli: penerbitan voucher HR, hadiah & penukaran member, laporan penjualan harian.
"""
import asyncio
import json
from datetime import timedelta

import pytest

from core.clock import today_local
from tests.inprocess_api import client, make_user, run
from tests.race import yield_db_ops
from tests.test_uat_a import TOKO, _pesan, _tunai
from tests.test_uat_b import db  # noqa: F401
from tests.test_uat_j import _ok
from tests.test_uat_j_2 import _member, _redeem, _reward

KASIR = ["loyalty.redemption.create", "loyalty.transaction.create", "loyalty.read"]
KLAIM = "/api/outlet/vouchers/claim"


def _hari(selisih: int = 0) -> str:
    return (today_local() + timedelta(days=selisih)).isoformat()


async def _terbitkan(c, h, value: float = 50_000, **over) -> dict:
    """Voucher terbitan perusahaan lewat layar HR."""
    return _ok(await c.post("/api/hr/vouchers/issue", headers=h, json={
        "qty": 1, "value": value, "purpose": "marketing", "prefix": "PROMO", "post_journal": True, **over}))["vouchers"][0]


async def _periksa(c, h, code: str, **params) -> dict:
    return _ok(await c.get(f"/api/outlet/vouchers/verify/{code}", headers=h, params=params))


async def _jual(c, h, db, code: str, nominal: float = 200_000, *, potongan: float = 50_000, outlet="o-1", day=None):
    """Draf laporan penjualan dengan voucher — bentuk isian sama dengan formulir."""
    return await c.post("/api/outlet/daily-sales/draft", headers=h, json={
        "outlet_id": outlet, "sales_date": day or _hari(), "service_charge": 0, "tax_amount": 0, "transaction_count": 1,
        "voucher_code": code, "channels": [{"channel": "dine_in", "gross": nominal, "discount": 0, "net": nominal}],
        "revenue_buckets": [{"bucket": "food", "amount": nominal}],
        "payment_breakdown": [{"payment_method_id": await _tunai(db), "amount": nominal - potongan}]})


async def _ajukan(c, h, db, code: str, **kw) -> str:
    ds = _ok(await _jual(c, h, db, code, **kw))
    _ok(await c.post(f"/api/outlet/daily-sales/{ds['id']}/submit", headers=h, json={"grand_total": ds["grand_total"]}))
    return ds["id"]


async def _kewajiban(db) -> int:
    """Saldo kewajiban voucher (sen, kredit positif) dari buku besar."""
    from services import gl_mapping
    akun = await gl_mapping.resolve("voucher_liability")
    return sum((ln.get("cr_sen") or 0) - (ln.get("dr_sen") or 0)
               for je in await db.journal_entries.find({"deleted_at": None}).to_list(None)
               for ln in je["lines"] if ln["coa_id"] == akun)


# ───────────────────────────── M-277 ─────────────────────────────

def test_m277_voucher_perusahaan_berlaku_di_semua_toko_dan_sekali_pakai(db):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        satu, dua = await make_user(db, KASIR, outlet_ids=["o-1"]), await make_user(db, KASIR, outlet_ids=["o-2"])
        async with client() as c:
            v = await _terbitkan(c, adm, outlet_id="o-1", expire_date=_hari())                # terbitan o-1, dipakai di o-2
            assert await _kewajiban(db) == 5_000_000
            p = await _periksa(c, dua, v["code"].lower())
            assert (p["valid"], p["voucher_type"], p["discount_type"], p["discount_value"]) == (True, "company", "fixed", 50_000)
            r = _ok(await c.post(KLAIM, headers=dua, json={"code": v["code"], "voucher_type": "company"}))
            assert r["success"] is True and r["voucher_type"] == "company" and "50.000" in r["message"]
            doc = await db.vouchers.find_one({"id": v["id"]})
            assert (doc["status"], doc["redeemed_amount_sen"], doc["redeemed_outlet_id"]) == ("redeemed", 5_000_000, "o-2")
            assert doc["journal_entry_redeem_id"] and await _kewajiban(db) == 0
            # dipakai lagi di toko lain → ditolak dengan toko dan tanggal pemakaiannya
            p = await _periksa(c, satu, v["code"])
            assert p["valid"] is False and p["status"] == "used" and "Toko o-2" in p["message"]
            r = await c.post(KLAIM, headers=satu, json={"code": v["code"]})
            assert r.status_code == 409 and "Toko o-2" in _pesan(r)
            log = _ok(await c.get("/api/outlet/vouchers/today", headers=dua))
            assert [(x["voucher_code"], x["voucher_type"]) for x in log] == [(v["code"], "company")]
            assert _ok(await c.get("/api/outlet/vouchers/today", headers=satu)) == []
    run(go())


def test_m277_dua_kasir_di_dua_toko_bersamaan_satu_yang_berlaku(db, monkeypatch):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        satu, dua = await make_user(db, KASIR, outlet_ids=["o-1"]), await make_user(db, KASIR, outlet_ids=["o-2"])
        async with client() as c:
            v = await _terbitkan(c, adm)
            yield_db_ops(monkeypatch)
            rs = await asyncio.gather(*(c.post(KLAIM, headers=h, json={"code": v["code"]}) for h in (satu, dua, satu, dua)))
        berhasil = [r for r in rs if r.status_code == 200 and r.json()["data"]["success"]]
        assert len(berhasil) == 1 and all(r.status_code == 409 for r in rs if r not in berhasil)
        assert await db.journal_entries.count_documents({"source_type": "voucher_redeem"}) == 1
        assert await _kewajiban(db) == 0
    run(go())


@pytest.mark.parametrize("selisih, berlaku", [(-1, False), (0, True), (1, True)])
def test_m277_masa_berlaku_sampai_akhir_hari_terakhirnya(db, selisih, berlaku):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            v = await _terbitkan(c, adm, issue_date=_hari(-5), expire_date=_hari(selisih))
            p = await _periksa(c, adm, v["code"])
            assert p["valid"] is berlaku
            r = await c.post(KLAIM, headers=adm, json={"code": v["code"], "outlet_id": "o-1"})
            if berlaku:
                assert _ok(r)["success"] is True
            else:
                assert p["status"] == "expired" and r.status_code == 400 and "kedaluwarsa" in _pesan(r)
                assert (await db.vouchers.find_one({"id": v["id"]}))["status"] == "expired"
    run(go())


def test_m277_tanpa_izin_atau_di_luar_tokonya_ditolak(db):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        baca = await make_user(db, ["loyalty.read"], outlet_ids=["o-1"])
        satu = await make_user(db, KASIR, outlet_ids=["o-1"])
        async with client() as c:
            v = await _terbitkan(c, adm)
            assert (await c.post(KLAIM, headers=baca, json={"code": v["code"]})).status_code == 403
            assert (await c.post(KLAIM, headers=satu, json={"code": v["code"], "outlet_id": "o-2"})).status_code == 403
            r = _ok(await c.post(KLAIM, headers=satu, json={"code": "TIDAK-ADA"}))
            assert r["success"] is False and "tidak ditemukan" in r["message"]
        assert (await db.vouchers.find_one({"id": v["id"]}))["status"] == "issued"
    run(go())


def test_m277_potongan_di_laporan_penjualan_terpakai_saat_divalidasi(db):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        toko = await make_user(db, TOKO + KASIR, outlet_ids=["o-1"])
        fin = await make_user(db, ["finance.sales.validate"])
        async with client() as c:
            v = await _terbitkan(c, adm)
            ds = _ok(await _jual(c, toko, db, v["code"]))
            assert (ds["voucher_type"], ds["voucher_discount_amount"], ds["grand_total"]) == ("company", 50_000, 150_000)
            _ok(await c.post(f"/api/outlet/daily-sales/{ds['id']}/submit", headers=toko, json={"grand_total": 150_000}))
            # sejak diajukan tidak bisa dipakai lagi, di kasir maupun lewat layar HR
            assert "menunggu validasi" in (await _periksa(c, toko, v["code"]))["message"]
            for url, body in ((KLAIM, {"code": v["code"], "outlet_id": "o-2"}), (f"/api/hr/vouchers/{v['code']}/redeem", {})):
                r = await c.post(url, headers=adm, json=body)
                assert r.status_code == 409 and "menunggu validasi" in _pesan(r)
            _ok(await c.post(f"/api/outlet/daily-sales/{ds['id']}/validate", headers=fin))
            doc = await db.vouchers.find_one({"id": v["id"]})
            assert (doc["status"], doc["redeemed_ref"], doc["redeemed_outlet_id"]) == ("redeemed", ds["id"], "o-1")
            je = await db.journal_entries.find_one({"source_type": "voucher_redeem", "source_id": v["id"]})
            assert je["entry_date"] == ds["sales_date"] and await _kewajiban(db) == 0
            assert "Toko o-1" in (await _periksa(c, toko, v["code"]))["message"]
    run(go())


def test_m277_validasi_gagal_tidak_menghabiskan_voucher(db, monkeypatch):  # noqa: F811
    async def go():
        from services import journal_service
        adm = await make_user(db, ["*"])
        toko = await make_user(db, TOKO + KASIR, outlet_ids=["o-1"])
        fin = await make_user(db, ["finance.sales.validate"])
        async with client() as c:
            v = await _terbitkan(c, adm)
            url = f"/api/outlet/daily-sales/{await _ajukan(c, toko, db, v['code'])}/validate"
            asli = journal_service.post_for_daily_sales

            async def putus(*_a, **_k):
                raise RuntimeError("koneksi putus")
            monkeypatch.setattr(journal_service, "post_for_daily_sales", putus)
            assert (await c.post(url, headers=fin)).status_code == 500
            assert (await db.vouchers.find_one({"id": v["id"]}))["status"] == "issued"
            monkeypatch.setattr(journal_service, "post_for_daily_sales", asli)
            assert _ok(await c.post(url, headers=fin))["status"] == "validated"
            assert (await db.vouchers.find_one({"id": v["id"]}))["status"] == "redeemed"
            assert await db.journal_entries.count_documents({"source_type": {"$in": ["sales", "voucher_redeem"]}}) == 2
    run(go())


def test_m277_nilai_di_atas_belanja_dan_batas_hadiah_member(db, monkeypatch):  # noqa: F811
    """Potongan paling besar sebesar penjualannya; batas potongan hadiah member tidak memotong voucher perusahaan."""
    async def go():
        from services import voucher_service
        asli = voucher_service.get_value

        async def batas(key, *a, **k):
            return "20000" if key == "voucher.rules.max_discount_amount" else await asli(key, *a, **k)
        monkeypatch.setattr(voucher_service, "get_value", batas)
        adm = await make_user(db, ["*"])
        async with client() as c:
            kecil, besar = await _terbitkan(c, adm), await _terbitkan(c, adm, value=300_000)
            assert _ok(await _jual(c, adm, db, kecil["code"], day=_hari(-1)))["voucher_discount_amount"] == 50_000
            assert _ok(await _jual(c, adm, db, besar["code"], potongan=200_000))["voucher_discount_amount"] == 200_000
            m = await _member(c, adm)
            hadiah = await _reward(c, adm, discount_type="fixed", discount_value=50_000)
            code = (await _redeem(c, m, hadiah["id"]))["voucher_code"]
            assert _ok(await _jual(c, adm, db, code, outlet="o-2", potongan=20_000))["voucher_discount_amount"] == 20_000
    run(go())


def test_m277_voucher_member_tetap_jalan_dan_kode_kembar_dipilih_kasir(db):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        kasir = await make_user(db, KASIR, outlet_ids=["o-2"])
        async with client() as c:
            m = await _member(c, adm)
            hadiah = await _reward(c, adm, discount_type="fixed", discount_value=25_000)
            code = (await _redeem(c, m, hadiah["id"]))["voucher_code"]
            v = await _terbitkan(c, adm)
            await db.vouchers.update_one({"id": v["id"]}, {"$set": {"code": code}})        # kebetulan bernomor sama
            p = await _periksa(c, kasir, code)
            assert p["valid"] is False and p["status"] == "ambiguous"
            assert [x["voucher_type"] for x in p["choices"]] == ["member", "company"]
            r = _ok(await c.post(KLAIM, headers=kasir, json={"code": code}))
            assert r["success"] is False and r["status"] == "ambiguous"
            p = await _periksa(c, kasir, code, voucher_type="member")
            assert p["valid"] is True and p["customer"]["full_name"] == "Budi Contoh"
            assert _ok(await c.post(KLAIM, headers=kasir, json={"code": code, "voucher_type": "member"}))["success"] is True
            assert (await db.vouchers.find_one({"id": v["id"]}))["status"] == "issued"          # yang lain tidak ikut terpakai
            r = _ok(await c.post(KLAIM, headers=kasir, json={"code": code, "voucher_type": "member"}))
            assert r["success"] is False and "Toko o-2" in r["message"]
            assert _ok(await c.post(KLAIM, headers=kasir, json={"code": code}))["voucher_type"] == "company"
    run(go())


def test_m277_tanpa_jurnal_terbit_kewajiban_tidak_menjadi_minus(db):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            v = await _terbitkan(c, adm, post_journal=False)
            assert _ok(await c.post(KLAIM, headers=adm, json={"code": v["code"], "outlet_id": "o-1"}))["success"] is True
        assert (await db.vouchers.find_one({"id": v["id"]}))["status"] == "redeemed" and await _kewajiban(db) == 0
        assert await db.journal_entries.count_documents({"source_type": "voucher_redeem"}) == 0
    run(go())


def test_m277_laporan_dibuka_kembali_memegang_vouchernya_sampai_kodenya_dihapus(db):  # noqa: F811
    """M-462: disahkan lagi dengan kode yang sama tidak menjurnal voucher dua kali; kode yang dihapus kembali bisa dipakai."""
    async def go():
        adm = await make_user(db, ["*"])
        toko = await make_user(db, TOKO + KASIR, outlet_ids=["o-1"])
        fin = await make_user(db, ["finance.sales.validate", "finance.sales.reopen"])
        pakai = {"source_type": "voucher_redeem"}
        async with client() as c:
            v = await _terbitkan(c, adm, expire_date=_hari())
            url = f"/api/outlet/daily-sales/{await _ajukan(c, toko, db, v['code'])}"
            _ok(await c.post(f"{url}/validate", headers=fin))
            for potongan, code in ((50_000, v["code"]), (0, "")):
                _ok(await c.post(f"{url}/reopen", headers=fin, json={"reason": "Nominal salah ketik"}))
                assert (await _periksa(c, toko, v["code"]))["status"] == "used"             # masih milik laporan itu
                await _ajukan(c, toko, db, code, nominal=180_000, potongan=potongan)
                _ok(await c.post(f"{url}/validate", headers=fin))
                assert await db.journal_entries.count_documents(pakai) == 1
                assert await _kewajiban(db) == (0 if code else 5_000_000)
            doc = await db.vouchers.find_one({"id": v["id"]})
            assert (doc["status"], doc["redeemed_amount_sen"], doc["redeemed_ref"]) == ("issued", 0, None)
            assert _ok(await c.post(KLAIM, headers=adm, json={"code": v["code"], "outlet_id": "o-2"}))["success"] is True
            assert await db.journal_entries.count_documents(pakai) == 2 and await _kewajiban(db) == 0
    run(go())


# ── Masa berlaku dinilai pada tanggal penjualan; yang dipegang laporan tidak ditandai job harian ──

@pytest.fixture()
def maju(monkeypatch):
    """`maju(n)` = hari bisnis berjalan n hari sesudah hari ini."""
    from core import clock
    asli = clock.now_local
    return lambda hari: monkeypatch.setattr(clock, "now_local", lambda: asli() + timedelta(days=hari))


async def _voucher(c, adm, jenis: str, *, hari: int = 1) -> str:
    """Voucher Rp 50.000 yang hari terakhirnya `hari` hari lagi, lewat jalan terbitnya sendiri."""
    if jenis == "perusahaan":
        return (await _terbitkan(c, adm, expire_date=(today_local() + timedelta(days=hari)).isoformat()))["code"]
    m = await _member(c, adm)
    hadiah = await _reward(c, adm, discount_type="fixed", discount_value=50_000, validity_days=hari)
    return (await _redeem(c, m, hadiah["id"]))["voucher_code"]


async def _status(db, code: str) -> str:
    return (await db.vouchers.find_one({"code": code}) or await db.redemptions.find_one({"voucher_code": code}))["status"]


async def _job() -> None:
    from services._scheduler.jobs import job_voucher_expiry_check
    await job_voucher_expiry_check()


async def _tiga(db) -> tuple:
    return (await make_user(db, ["*"]), await make_user(db, TOKO + KASIR, outlet_ids=["o-1"]),
            await make_user(db, ["finance.sales.validate", "finance.sales.reopen"]))


JENIS = pytest.mark.parametrize("jenis, beredar, terpakai", [("member", "pending", "claimed"), ("perusahaan", "issued", "redeemed")])


@JENIS
def test_voucher_hari_terakhir_tetap_sah_walau_disahkan_besoknya(db, maju, jenis, beredar, terpakai):  # noqa: F811
    async def go():
        adm, toko, fin = await _tiga(db)
        async with client() as c:
            code = await _voucher(c, adm, jenis)
            maju(1)                                                                    # hari terakhir berlakunya
            jual = today_local().isoformat()
            id_ = await _ajukan(c, toko, db, code, day=jual)
            maju(2)
            await _job()
            assert await _status(db, code) == beredar                                  # dipegang laporan → tidak ditandai
            # dilihat dari kasir besoknya tetap tidak bisa dipakai, dan melihatnya tidak ikut mematikannya
            assert (await _periksa(c, toko, code))["valid"] is False and await _status(db, code) == beredar
            ds = _ok(await c.post(f"/api/outlet/daily-sales/{id_}/validate", headers=fin))
            assert ds["status"] == "validated" and await _status(db, code) == terpakai
            je = await db.journal_entries.find_one({"source_type": "sales", "source_id": id_})
            assert je["entry_date"] == jual
            assert sorted((ln["dr_sen"], ln["cr_sen"]) for ln in je["lines"]) == [(0, 20_000_000), (5_000_000, 0), (15_000_000, 0)]
            pakai = await db.journal_entries.find({"source_type": "voucher_redeem"}).to_list(None)
            assert [x["entry_date"] for x in pakai] == ([jual] if jenis == "perusahaan" else []) and await _kewajiban(db) == 0
    run(go())


@JENIS
def test_laporan_hari_terakhir_yang_baru_diisi_besoknya(db, maju, jenis, beredar, terpakai):  # noqa: F811
    """Job harian sudah menandai voucher itu kedaluwarsa sebelum toko mengisi laporannya: tetap dinilai pada tanggal jualnya."""
    async def go():
        adm, toko, fin = await _tiga(db)
        async with client() as c:
            code = await _voucher(c, adm, jenis)
            maju(2)
            await _job()
            assert await _status(db, code) == "expired"
            lewat = await _jual(c, toko, db, code, day=today_local().isoformat())
            assert lewat.status_code == 400 and "kedaluwarsa" in _pesan(lewat)
            id_ = await _ajukan(c, toko, db, code, day=(today_local() - timedelta(days=1)).isoformat())
            assert _ok(await c.post(f"/api/outlet/daily-sales/{id_}/validate", headers=fin))["status"] == "validated"
            assert await _status(db, code) == terpakai
    run(go())


@JENIS
@pytest.mark.parametrize("hari, akhir", [(1, None), (2, "expired")])
def test_kode_yang_dihapus_dari_draf_kembali_ke_keadaan_yang_benar(db, maju, jenis, beredar, terpakai, hari, akhir):  # noqa: F811
    async def go():
        adm, toko, _ = await _tiga(db)
        async with client() as c:
            code = await _voucher(c, adm, jenis)
            maju(1)
            jual = today_local().isoformat()
            _ok(await _jual(c, toko, db, code, day=jual))
            maju(hari)
            await _job()
            assert await _status(db, code) == beredar                                  # draf pun memegangnya
            _ok(await _jual(c, toko, db, "", potongan=0, day=jual))
            assert await _status(db, code) == (akhir or beredar)
            r = await c.post(KLAIM, headers=toko, json={"code": code})
            assert (r.status_code == 200 and r.json()["data"]["success"]) is (akhir is None)
    run(go())


@JENIS
@pytest.mark.parametrize("hari, akhir", [(1, None), (2, "expired")])
def test_kode_yang_dihapus_dari_laporan_yang_dibuka_kembali(db, maju, jenis, beredar, terpakai, hari, akhir):  # noqa: F811
    async def go():
        adm, toko, fin = await _tiga(db)
        async with client() as c:
            code = await _voucher(c, adm, jenis)
            maju(1)
            jual = today_local().isoformat()
            url = f"/api/outlet/daily-sales/{await _ajukan(c, toko, db, code, day=jual)}"
            _ok(await c.post(f"{url}/validate", headers=fin))
            _ok(await c.post(f"{url}/reopen", headers=fin, json={"reason": "Vouchernya salah ketik"}))
            maju(hari)
            await _job()
            assert await _status(db, code) == terpakai                                 # masih milik laporan itu
            await _ajukan(c, toko, db, "", potongan=0, day=jual)
            _ok(await c.post(f"{url}/validate", headers=fin))
            assert await _status(db, code) == (akhir or beredar)
            await _job()
            assert await _status(db, code) == (akhir or beredar)
            assert await _kewajiban(db) == (5_000_000 if jenis == "perusahaan" else 0)       # pemakaiannya dibalik
    run(go())


def test_voucher_yang_dimatikan_admin_tidak_hidup_lagi_lewat_laporan(db):  # noqa: F811
    async def go():
        adm, toko, fin = await _tiga(db)
        async with client() as c:
            code = await _voucher(c, adm, "member")
            id_ = await _ajukan(c, toko, db, code)
            r = await db.redemptions.find_one({"voucher_code": code})
            assert (await c.patch(f"/api/admin/loyalty/redemptions/{r['id']}/status", headers=adm,
                                  json={"status": "expired"})).status_code == 200
            tolak = await c.post(f"/api/outlet/daily-sales/{id_}/validate", headers=fin)
            assert tolak.status_code == 400 and "dimatikan admin" in _pesan(tolak) and "Tolak laporan ini" in _pesan(tolak)
            assert (await db.daily_sales.find_one({"id": id_}))["status"] == "submitted"
            assert "dimatikan admin" in (await _periksa(c, toko, code))["message"]
    run(go())


# ───────────────────────────── M-309 ─────────────────────────────

KIRIM, PESAN = "/api/public/contact", "/api/outlet/site-messages"
IZIN = ["crm.site_message.manage"]
ISI = {"name": "Budi", "phone": "0812 3456 7890", "subject": "Kopi dingin", "message": "Kopinya dingin.\nMohon dicek."}


async def _kirim(c, **over) -> None:
    assert _ok(await c.post(KIRIM, json={**ISI, **over})) == {"saved": True}


async def _daftar(c, h, **q) -> tuple[list[dict], dict]:
    r = await c.get(PESAN, headers=h, params=q)
    assert r.status_code == 200, r.text
    return r.json()["data"], r.json()["meta"]


def test_m309_pesan_sampai_ke_toko_yang_dipilih_dan_statusnya_tercatat(db):  # noqa: F811
    async def go():
        o1 = await make_user(db, IZIN, outlet_ids=["o-1"], uid="u-o1")
        o2 = await make_user(db, IZIN, outlet_ids=["o-2"], uid="u-o2")
        grup = await make_user(db, IZIN, outlet_ids=["*"], uid="u-grup")
        lain = await make_user(db, ["crm.view"], outlet_ids=["o-1"], uid="u-lain")
        async with client() as c:
            await _kirim(c, outlet_id="o-1")
            await _kirim(c, subject="Kerja sama", phone=None, email="Budi@Contoh.com")
            notif = {n["user_id"]: n async for n in db.notifications.find({"source_type": "site_message"})}
            assert set(notif) == {"u-o1", "u-grup"} and "Toko o-1" in notif["u-o1"]["title"]
            assert "umum" in notif["u-grup"]["title"] and "Budi" not in json.dumps(notif, default=str)      # tanpa data tamu
            assert (await c.get(PESAN, headers=lain)).status_code == 403
            [a], meta = await _daftar(c, o1)
            assert (a["subject"], a["phone"], a["status"], a["outlet_name"]) == ("Kopi dingin", "+6281234567890", "new", "Toko o-1")
            assert meta["counts"] == {"new": 1, "replied": 0, "done": 0} and "phone_key" not in a
            assert (await _daftar(c, o2))[0] == [] and len((await _daftar(c, grup))[0]) == 2
            assert [m["subject"] for m in (await _daftar(c, grup, q="0812"))[0]] == ["Kopi dingin"]
            url = f"{PESAN}/{a['id']}"
            assert (await c.get(url, headers=o2)).status_code == 404
            assert (await c.post(f"{url}/status", headers=o2, json={"status": "replied"})).status_code == 404
            tanpa = await c.post(f"{url}/status", headers=o1, json={"status": "done"})
            assert tanpa.status_code == 400 and "belum dibalas" in _pesan(tanpa)
            d = _ok(await c.post(f"{url}/status", headers=o1, json={"status": "replied", "note": "Lewat WhatsApp"}))
            assert d["status"] == "replied" and (d["history"][0]["by"], d["history"][0]["note"]) == ("u-o1", "Lewat WhatsApp")
            assert d["history"][0]["at"]
            assert _ok(await c.post(f"{url}/status", headers=o1, json={"status": "done"}))["status"] == "done"
            assert (await _daftar(c, o1, status="new"))[0] == []
            assert _ok(await c.post(f"{url}/status", headers=o1, json={"status": "new"}))["status"] == "new"
    run(go())


@pytest.mark.parametrize("ubah, kode", [
    ({"phone": None}, 400), ({"phone": "12"}, 400), ({"phone": None, "email": "salah"}, 422), ({"message": "x" * 3001}, 422),
    ({"message": "x" * 3000}, 200), ({"message": "  "}, 422), ({"message": "<b></b>"}, 422), ({"name": {"$ne": None}}, 422),
    ({"fax": "robot"}, 400)])
def test_m309_isian_diperiksa_dan_yang_ditolak_tidak_disebut_terkirim(db, ubah, kode):  # noqa: F811
    async def go():
        async with client() as c:
            r = await c.post(KIRIM, json={**ISI, **ubah})
            assert r.status_code == kode, r.text
            assert await db.site_messages.count_documents({}) == (1 if kode == 200 else 0)
            assert ("saved" in r.text) == (kode == 200)
    run(go())


def test_m309_tanpa_html_dan_toko_yang_belum_tertaut_menjadi_pesan_umum(db):  # noqa: F811
    async def go():
        grup = await make_user(db, ["*"])
        async with client() as c:
            await db.public_outlets.insert_one({"id": "s-9", "name": "Toko Situs", "status": "published", "deleted_at": None})
            await _kirim(c, outlet_id="s-9", message='<script src="x">alert(1)</script>harga < 50rb & <a href="y">klik</a>\nya')
            [m], _ = await _daftar(c, grup)
            assert m["message"] == "alert(1)harga < 50rb & klik\nya"
            assert (m["outlet_id"], m["outlet_name"]) == (None, "Toko Situs")
            assert await db.notifications.count_documents({"source_type": "site_message"}) == 2     # pemilik & uji: izin '*'
    run(go())


def test_m309_gagal_menyimpan_tidak_dilaporkan_terkirim(db, monkeypatch):  # noqa: F811
    from services import site_message_service

    async def gagal(_fn):
        raise RuntimeError("basis data mati")
    monkeypatch.setattr(site_message_service, "run_in_transaction", gagal)

    async def go():
        async with client() as c:
            r = await c.post(KIRIM, json=ISI)
            assert r.status_code == 500 and "saved" not in r.text
    run(go())


def test_m309_dua_orang_menandai_bersamaan_satu_berlaku(db, monkeypatch):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            await _kirim(c)
            [m], _ = await _daftar(c, adm)
            yield_db_ops(monkeypatch)
            rs = await asyncio.gather(*(c.post(f"{PESAN}/{m['id']}/status", headers=adm, json={"status": "replied"}) for _ in range(4)))
            assert sorted(r.status_code for r in rs) == [200, 409, 409, 409]
            assert len((await db.site_messages.find_one({}))["history"]) == 1
    run(go())


def test_m309_hapus_data_subjek_ikut_mengosongkan_pesannya(db):  # noqa: F811
    from services import consent_service, customer_service
    from services.site_message_service import ERASED

    async def go():
        async with client() as c:
            await _kirim(c)
            await _kirim(c, phone="081299999999")
            adm = await make_user(db, ["*"])
            [m], _ = await _daftar(c, adm, q="567890")
            _ok(await c.post(f"{PESAN}/{m['id']}/status", headers=adm, json={"status": "replied", "note": "Budi sudah ditelepon"}))
        cust = await customer_service.create_customer_from_phone(db, "081234567890", actor="uji")
        out = await consent_service.erase_subject({"subject_type": "customer", "subject_id": cust.id, "reason": "permintaan"},
                                                  user={"id": "u-1", "permissions": ["*"], "outlet_ids": ["*"]})
        assert out["site_messages"] == 1
        sisa = [m async for m in db.site_messages.find({}, {"_id": 0})]
        assert sorted(m["name"] for m in sisa) == ["Budi", ERASED]
        [kosong] = [m for m in sisa if m["name"] == ERASED]
        assert kosong["status"] == "done" and kosong["history"][0]["note"] is None and kosong["history"][0]["by"]
    run(go())


def test_m309_izin_baru_sampai_ke_instalasi_lama_dan_seed_produksi(db):  # noqa: F811
    from services.rbac_sync import ensure_rbac_grants

    async def go():
        await ensure_rbac_grants()
        punya = {r["code"] async for r in db.roles.find({"permissions": IZIN[0]})}
        assert {"OUTLET_MANAGER", "GM", "OWNER"} <= punya and "OUTLET_STAFF" not in punya
    run(go())


# ───────────────────────────── kuota formulir situs (S6) & pesan kembar (R10) ─────────────────────────────

LIHAT = ("/api/public/analytics/track", "/api/admin/cms/analytics/track")
LUPA, DAFTAR = "/api/loyalty/password/forgot", "/api/loyalty/register"


def _hp(i: int) -> str:
    return f"0812{i:08d}"


async def _status_kirim(c, url: str, isi) -> list[int]:
    return [(await c.post(url, json=b)).status_code for b in isi]


def test_kuota_formulir_tidak_dimakan_kunjungan_halaman_atau_formulir_lain(db):  # noqa: F811
    """Beberapa tamu di satu Wi-Fi toko: melihat halaman tidak memakan kuota formulir, dan tiap formulir berkuota sendiri."""
    async def go():
        async with client() as c:
            for url in LIHAT:
                assert set(await _status_kirim(c, url, [{"content_type": "page", "content_id": "beranda"}] * 30)) == {200}
            assert set(await _status_kirim(c, LUPA, [{"phone": _hp(i)} for i in range(6)])) == {200}
            pesan = [{**ISI, "phone": _hp(i), "message": f"Pesan {i}"} for i in range(12)]
            hasil = await _status_kirim(c, KIRIM, pesan)
            assert hasil[:8] == [200] * 8 and hasil[-1] == 429                       # tetap ada batas per jaringan
            assert (await c.post(LUPA, json={"phone": _hp(99)})).status_code == 200
    run(go())


def test_kuota_per_nomor_berlaku_dari_jaringan_mana_pun(db, monkeypatch):  # noqa: F811
    """Satu nomor tidak bisa dibanjiri dari banyak jaringan atau dengan menulis nomornya berbeda-beda."""
    from core import middleware
    ip = iter(range(10_000))
    monkeypatch.setattr(middleware, "client_ip", lambda _r: f"198.51.100.{next(ip)}")
    tulis = ["0812 3456 7890", "+62 812-3456-7890", "6281234567890", "81234567890", "+62 (0)812 3456 7890"]
    nomor = (tulis * 2)[:8]

    async def go():
        async with client() as c:
            for url, isi in ((LUPA, [{"phone": p} for p in nomor]),
                             (KIRIM, [{**ISI, "phone": p, "message": f"Pesan {i}"} for i, p in enumerate(nomor)]),
                             (DAFTAR, [{"email": f"uji{i}@example.com", "full_name": "Uji", "phone": p, "password": "lemah",
                                        "consent_membership": True} for i, p in enumerate(nomor)])):
                hasil = await _status_kirim(c, url, isi)
                assert hasil[-3:] == [429] * 3 and 429 not in hasil[:5], (url, hasil)
                r = await c.post(url, json=isi[-1])
                assert r.json()["errors"][0]["code"] == "RATE_LIMIT_EXCEEDED" and "menit" in r.json()["errors"][0]["message"]
            # tamu lain tidak ikut tertahan
            assert (await c.post(KIRIM, json={**ISI, "phone": _hp(5)})).status_code == 200
    run(go())


def test_kuota_reservasi_per_nomor_dan_per_jam(db, monkeypatch):  # noqa: F811
    from core import middleware
    from core.rate_limiter import limiter
    from tests.test_uat_j import FUTURE, _erp_outlet

    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid = await _erp_outlet(c, adm, "S6", "Toko Kuota")

            def isi(i, phone):
                return {"outlet_id": oid, "reservation_date": FUTURE, "reservation_time": f"{10 + i}:00", "pax": 2,
                        "customer_name": "Tamu", "customer_phone": phone}
            hasil = await _status_kirim(c, "/api/public/reservations", [isi(i, "081234567890") for i in range(7)])
            assert hasil == [200] * 5 + [429] * 2
            assert await db.reservations.count_documents({}) == 5
            # penebak nomor yang sabar: kuota per jam lebih ketat daripada kuota per menit yang diulang terus
            monkeypatch.setitem(limiter.buckets, "public_form", (10_000, 60))
            monkeypatch.setattr(middleware, "client_ip", lambda _r: "203.0.113.9")
            hasil = await _status_kirim(c, LUPA, [{"phone": _hp(i)} for i in range(70)])
            assert hasil[:50] == [200] * 50 and hasil[-1] == 429
    run(go())


def test_m309_pesan_yang_persis_sama_tersimpan_dan_dikabarkan_sekali(db, monkeypatch):  # noqa: F811
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            yield_db_ops(monkeypatch)
            await asyncio.gather(*(_kirim(c) for _ in range(5)))
            rows, _ = await _daftar(c, adm)
            kabar = [n["user_id"] for n in await db.notifications.find({"source_type": "site_message"}).to_list(None)]
            assert len(rows) == 1 and kabar and len(kabar) == len(set(kabar))
            await _kirim(c, message="Pertanyaan lain")
            # sesudah ditangani, pesan yang sama = tamu bertanya lagi
            _ok(await c.post(f"{PESAN}/{rows[0]['id']}/status", headers=adm, json={"status": "replied"}))
            await _kirim(c)
            assert (await _daftar(c, adm))[1]["total"] == 3
    run(go())
