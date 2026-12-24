"""UAT paket N — temuan penguji layar pesanan harian, persediaan, dan persetujuan — tanpa jaringan.

- Harga pembanding vendor dan harga beli terakhir selalu per satuan yang sama (dulu Rp/karung dibandingkan dengan Rp/kg).
- Pesanan dapur tanpa harga acuan memakai harga beli terakhir, sehingga nominalnya terlihat di pemeriksaan anggaran.
- Tahap barang pesanan mengikuti PO-nya, bukan "sudah dipesankan" sejak PO masih draf.
- Barang baru ketikan dapur tidak menambah baris stok habis; sesi opname yang salah bisa dibatalkan.
- Pencarian dan data vendor tidak membuka data di luar izin.
"""
import pytest

from tests.inprocess_api import client, make_user, run
from tests.test_uat_a import _pesan
from tests.test_uat_b import DAPUR, KDO, PEMBELI, PESANAN, _pesan_barang, db  # noqa: F401 — db = fixture

GROUP = {"id": "u-beli", "email": "beli@contoh.com", "outlet_ids": ["*"], "role_ids": [], "permissions": ["*"]}


async def _beli(vendor: str, *, unit: str, price: float, inv: str, item="i-bawang", qty=2, hari_lalu=1) -> dict:
    from core.clock import days_ago_str
    from services import procurement_service as ps
    return await ps.post_gr({"vendor_id": vendor, "outlet_id": "o-1", "receive_date": days_ago_str(hari_lalu), "invoice_no": inv,
                             "lines": [{"item_id": item, "item_name": "Bawang Putih", "qty_received": qty, "unit": unit,
                                        "unit_cost": price}]}, user=GROUP)


async def _vendor(mdb) -> None:
    await mdb.items.update_one({"id": "i-bawang"}, {"$set": {"conversion_units": [{"unit": "karung", "factor": 20}]}})
    for v in ("v-1", "v-2"):
        await mdb.vendors.insert_one({"id": v, "code": v.upper(), "name": f"Supplier {v}", "active": True, "pkp": "non_pkp",
                                      "bank_account": "1234567890", "npwp": "01.234.567.8-901.000", "deleted_at": None})


def test_perbandingan_vendor_memakai_satuan_yang_sama(db):  # noqa: F811
    """Rp600.000 per karung isi 20 kg = Rp30.000/kg: lebih murah daripada Rp35.000/kg, bukan 17 kali lebih mahal."""
    from services import vendor_comparison_service as vcs

    async def go():
        await _vendor(db)
        await _beli("v-1", unit="karung", price=600_000, inv="A-1")
        await _beli("v-2", unit="kg", price=35_000, inv="B-1")
        row = (await vcs.compare(["i-bawang"]))["items"][0]
        assert row["unit"] == "kg" and row["best_price_vendor_id"] == "v-1"
        assert {v["vendor_id"]: v["last_unit_cost"] for v in row["vendors"]} == {"v-1": 30_000, "v-2": 35_000}
        assert next(v for v in row["vendors"] if v["vendor_id"] == "v-1")["history"][0]["qty"] == 40
    run(go())


def test_harga_antar_satuan_tak_sebanding_tidak_dipakai():
    from services._inventory.units import convert_price
    item = {"unit_default": "kg", "conversion_units": [{"unit": "karung", "factor": 25}]}
    assert convert_price(item, 250_000, "karung", "kg") == 10_000
    assert convert_price(item, 10_000, "kg", "g") == 10
    assert convert_price(item, 50_000, "dus", "kg") is None and convert_price({}, 50_000, "dus", "kg") is None
    assert convert_price({}, 50_000, "dus", "Dus") == 50_000


def test_pesanan_dapur_memakai_harga_beli_terakhir(db):  # noqa: F811
    """Tanpa acuan & penawaran, dulu nominalnya Rp 0: berapa pun jumlahnya lolos anggaran."""
    async def go():
        await _vendor(db)
        await _beli("v-1", unit="karung", price=600_000, inv="A-1")
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        async with client() as c:
            kecil = await _pesan_barang(c, dapur, lines=[{"item_id": "i-bawang", "name": "Bawang Putih", "qty": 5000, "unit": "g"}])
            assert kecil["lines"][0]["unit_cost"] == pytest.approx(30)              # Rp30/g = Rp30.000/kg
            detail = (await c.get(f"{PESANAN}/{kecil['id']}", headers=dapur)).json()["data"]
            assert detail["est_total"] == 150_000 and detail["supply_stage"] is None
            r = await c.post(KDO, headers=dapur, json={"outlet_id": "o-1", "status": "submitted", "lines": [
                {"item_id": "i-bawang", "name": "Bawang Putih", "qty": 5000, "unit": "kg"}]})
            assert r.status_code in (400, 409, 422), r.text                          # Rp150 jt > anggaran Rp9 jt
            assert "Rp 150.000.000" in r.text
    run(go())


def test_antrean_persetujuan_menyebut_isi_dan_barang_tanpa_harga(db):  # noqa: F811
    from services._approval.queue import _pr_summary

    async def go():
        await _vendor(db)
        await _beli("v-1", unit="kg", price=30_000, inv="A-1")
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        async with client() as c:
            a = await _pesan_barang(c, dapur, lines=[
                {"item_id": "i-bawang", "name": "Bawang Putih", "qty": 5, "unit": "kg"},
                {"item_id": "i-susu", "name": "Susu Segar", "qty": 2.5, "unit": "liter"}])
        teks = _pr_summary(await db.purchase_requests.find_one({"id": a["id"]}))
        assert "Bawang Putih 5 kg" in teks and "Susu Segar 2,5 liter" in teks
        assert "Harga belum diketahui: Susu Segar" in teks
    run(go())


@pytest.mark.parametrize("status_po,tahap", [
    ([], None), (["cancelled"], None), (["draft"], "preparing"), (["approved"], "preparing"), (["sent"], "ordered"),
    (["sent", "draft"], "preparing"), (["partial"], "partly_received"), (["received", "sent"], "partly_received"),
    (["received"], "received"), (["received", "closed"], "received"), ([None, "sent"], "ordered")])
def test_tahap_barang_mengikuti_po(status_po, tahap):
    from services.kdo_bdo_service import supply_stage
    assert supply_stage(status_po) == tahap


def test_pesanan_dibatalkan_menyebut_siapa_dan_tidak_jadi_favorit(db):  # noqa: F811
    async def go():
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        async with client() as c:
            a = await _pesan_barang(c, dapur)
            assert (await c.post(f"{PESANAN}/{a['id']}/cancel", headers=dapur, json={"reason": "salah"})).status_code == 200
            detail = (await c.get(f"{PESANAN}/{a['id']}", headers=dapur)).json()["data"]
            assert detail["status"] == "cancelled" and detail["cancelled_by_name"]
            fav = (await c.get(f"{KDO}/favorites", headers=dapur, params={"outlet_id": "o-1"})).json()["data"]
            assert not fav
    run(go())


def test_keputusan_ganda_dijelaskan_dalam_bahasa_biasa(db):  # noqa: F811
    async def go():
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        beli = await make_user(db, PEMBELI)
        async with client() as c:
            a = await _pesan_barang(c, dapur)
            await c.post(f"{PESANAN}/{a['id']}/cancel", headers=dapur, json={})
            r = await c.post(f"/api/procurement/prs/{a['id']}/approve", headers=beli, json={})
            assert r.status_code == 409 and "sudah diputuskan atau dibatalkan" in _pesan(r)
    run(go())


# ───────────────────────────── persediaan ─────────────────────────────

def test_ketikan_dapur_tidak_menjadi_baris_stok_habis(db):  # noqa: F811
    from services import inventory_matrix_service as ims

    async def go():
        await db.outlets.update_many({}, {"$set": {"active": True}})
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        async with client() as c:
            await _pesan_barang(c, dapur, lines=[{"name": "Bwang ptih kupas", "qty": 1, "unit": "kg"}])
        baru = await db.items.find_one({"name": "Bwang ptih kupas"})
        assert baru["ml_status"] == "pending_review"
        _, _, pos = await ims.stock_positions(outlet_ids=["o-1"])
        assert baru["id"] not in {i for i, _ in pos} and ("i-bawang", "o-1") in pos
    run(go())


def test_opname_salah_toko_bisa_dibatalkan(db):  # noqa: F811
    async def go():
        await _vendor(db)
        await _beli("v-1", unit="kg", price=30_000, inv="A-1", qty=10)
        hitung = await make_user(db, ["outlet.opname.execute", "inventory.view", "inventory.opname.read"], outlet_ids=["o-1"])
        lain = await make_user(db, ["outlet.opname.execute", "inventory.view", "inventory.opname.read"], outlet_ids=["o-2"])
        async with client() as c:
            s = (await c.post("/api/inventory/opname/start", headers=hitung, json={"outlet_id": "o-1"})).json()["data"]
            url = f"/api/inventory/opname/{s['id']}/cancel"
            assert (await c.post(url, headers=lain, json={})).status_code == 404          # toko lain
            r = await c.post(url, headers=hitung, json={"reason": "salah pilih toko"})
            assert r.status_code == 200 and r.json()["data"]["status"] == "cancelled", r.text
            assert (await c.post(url, headers=hitung, json={})).status_code == 409
            r = await c.patch(f"/api/inventory/opname/{s['id']}/lines", headers=hitung,
                              json={"lines": [{"item_id": "i-bawang", "counted_qty": 1}]})
            assert r.status_code == 409
            # toko itu bisa memulai sesi baru, stok tidak berubah
            assert (await c.post("/api/inventory/opname/start", headers=hitung, json={"outlet_id": "o-1"})).status_code == 200
        assert await db.inventory_movements.count_documents({"movement_type": "opname_diff"}) == 0
    run(go())


# ───────────────────────────── data di luar izin ─────────────────────────────

def test_pencarian_dan_rekening_vendor_mengikuti_izin(db):  # noqa: F811
    async def go():
        await _vendor(db)
        dapur = await make_user(db, [*DAPUR, "search.global.use"], outlet_ids=["o-1"])
        beli = await make_user(db, [*PEMBELI, "procurement.vendor.read", "search.global.use"])
        async with client() as c:
            for h, ada in ((dapur, False), (beli, True)):
                d = (await c.get("/api/search", headers=h, params={"q": "Supplier"})).json()["data"]
                assert bool(d["vendors"]) is ada
                r = await c.get("/api/master/vendors", headers=h)
                for v in r.json()["data"]:
                    assert ("bank_account" in v, "npwp" in v) == (ada, ada), v
            assert (await c.get("/api/search", headers=dapur, params={"q": "Kas"})).json()["data"]["coa"] == []
    run(go())


def test_nominal_ditulis_dengan_format_rupiah():
    from utils.rupiah import rp
    assert (rp(1_250_000), rp(None), rp(-2_500), rp(1234.5, decimals=2)) == ("Rp 1.250.000", "Rp 0", "-Rp 2.500", "Rp 1.234,50")


def test_catatan_kasir_lama_dan_baru_terbaca_nominalnya():
    from services.loyalty_service import _CASHIER_NOTE
    for teks in ("Kasir – Rp 10,440,000", "Kasir – Rp 10.440.000"):
        assert _CASHIER_NOTE.match(teks).group(1)[:2] == "10"
