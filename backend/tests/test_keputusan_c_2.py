"""Keputusan pemilik 2026-12-25, paket C bagian 2 (tanpa jaringan): M-277 kasir menerima voucher member dan voucher terbitan
perusahaan, berlaku di semua toko dan sekali pakai lintas toko (jurnalnya memakai pemetaan akun instalasi produksi).

Data lewat produsen asli: penerbitan voucher HR, hadiah & penukaran member, laporan penjualan harian.
"""
import asyncio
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
