"""UAT paket A — hari kerja toko (penutupan harian, laporan penjualan, belanja mendadak, foto struk) — tanpa jaringan.

- M-460: "Ajukan" mengirim nominal yang tampil; server menolak bila berbeda dengan yang tersimpan, atau bila draf berubah
  saat sedang diajukan.
- M-461: laporan Rp 0 ditolak kecuali dinyatakan "tidak ada penjualan" beserta alasannya; validasi Rp 0 tanpa pernyataan ditolak.
- M-236: penolakan memberi tahu toko (notifikasi + Beranda) dengan alasannya.
- M-223: slip setoran yang diunggah dari layar Penutupan Harian diterima.
- M-235: pemeriksa penjualan boleh membuka rincian toko dalam lingkupnya.
"""
import pytest

from tests.inprocess_api import client, fresh_db, make_user, run

DAY = "2026-12-14"
TOKO = ["outlet.daily_sales.read", "outlet.daily_sales.create", "outlet.daily_sales.update", "outlet.daily_sales.submit"]


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


@pytest.fixture()
def db(monkeypatch, tmp_path):
    from services import gl_mapping
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    mdb = fresh_db(monkeypatch, "uat_a")
    gl_mapping.invalidate_cache()

    async def seed():
        from seed import seed_production as sp
        await sp.init_production(email="pemilik@contoh.com", password="Uji#Acak-2026x")
        await mdb.brands.insert_one({"id": "b-1", "code": "B1", "name": "Brand 1", "deleted_at": None})
        for oid in ("o-1", "o-2"):
            await mdb.outlets.insert_one({"id": oid, "code": oid.upper(), "name": f"Toko {oid}", "brand_id": "b-1",
                                          "status": "active", "deleted_at": None})
    run(seed())
    return mdb


async def _tunai(db) -> str:
    return (await db.payment_methods.find_one({"code": "CASH"}))["id"]


async def _draf(c, h, db, nominal=100_000, *, bayar=None, channel=None, outlet="o-1", day=DAY) -> dict:
    """Draf penjualan lewat route asli — bentuk isian sama dengan formulir."""
    body = {"outlet_id": outlet, "sales_date": day, "service_charge": 0, "tax_amount": 0, "transaction_count": 1,
            "channels": [{"channel": "dine_in", "gross": nominal if channel is None else channel, "discount": 0,
                          "net": nominal if channel is None else channel}],
            "revenue_buckets": [{"bucket": "food", "amount": nominal}, {"bucket": "beverage", "amount": 0}],
            "payment_breakdown": [{"payment_method_id": await _tunai(db), "amount": nominal if bayar is None else bayar}]
            if (nominal or bayar) else []}
    r = await c.post("/api/outlet/daily-sales/draft", headers=h, json=body)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _pesan(r) -> str:
    return r.json()["errors"][0]["message"]


async def _hitung(c, h, nominal, *, day, alasan=None, outlet="o-1", **baris):
    """Hitungan uang laci lewat route asli (M-228) — syarat menutup hari."""
    return await c.post("/api/outlet/daily-close/cash-count", headers=h, json={
        "outlet_id": outlet, "date": day, "cash_counts": [{"counted_cash": nominal, **baris}], "reason": alasan})


# ───────────────────────────── M-460 ─────────────────────────────

def test_m460_ajukan_menolak_nominal_yang_berbeda_dengan_layar(db):
    async def go():
        h = await make_user(db, TOKO, outlet_ids=["o-1"])
        async with client() as c:
            ds = await _draf(c, h, db, 100_000)
            url = f"/api/outlet/daily-sales/{ds['id']}/submit"
            beda = await c.post(url, headers=h, json={"grand_total": 1_000_000})
            tetap = (await db.daily_sales.find_one({"id": ds["id"]}))["status"]
            sama = await c.post(url, headers=h, json={"grand_total": 100_000})
        return beda, tetap, sama
    beda, tetap, sama = run(go())
    assert beda.status_code == 409 and beda.json()["errors"][0]["code"] == "TOTAL_MISMATCH"
    assert "Rp 100.000" in _pesan(beda) and "Rp 1.000.000" in _pesan(beda)
    assert tetap == "draft"
    assert sama.status_code == 200 and sama.json()["data"]["status"] == "submitted"


def test_m460_klien_lama_tanpa_body_tetap_bisa_mengajukan(db):
    async def go():
        h = await make_user(db, TOKO, outlet_ids=["o-1"])
        async with client() as c:
            ds = await _draf(c, h, db, 50_000)
            return await c.post(f"/api/outlet/daily-sales/{ds['id']}/submit", headers=h)
    assert run(go()).status_code == 200


def test_m460_draf_yang_berubah_saat_diajukan_tidak_ikut_terkirim(db, monkeypatch):
    """Simpan otomatis tab lain menyelip di antara pemeriksaan & perubahan status → 409, bukan terkirim dengan angka lain."""
    async def go():
        from core.exceptions import ConflictError
        from services import daily_close_service, outlet_service
        h = await make_user(db, TOKO, outlet_ids=["o-1"])
        user = {"id": h["X-Test-User"], "permissions": TOKO, "outlet_ids": ["o-1"]}
        async with client() as c:
            ds = await _draf(c, h, db, 100_000)
            asli = daily_close_service.assert_day_open
            sekali = {"n": 0}

            async def menyelip(outlet_id, date_str):
                await asli(outlet_id, date_str)
                sekali["n"] += 1
                if sekali["n"] == 1:
                    await _draf(c, h, db, 70_000)
            monkeypatch.setattr(daily_close_service, "assert_day_open", menyelip)
            with pytest.raises(ConflictError):
                await outlet_service.submit_daily_sales(ds["id"], user=user)
        return await db.daily_sales.find_one({"id": ds["id"]})
    doc = run(go())
    assert doc["status"] == "draft" and doc["grand_total"] == 70_000


# ───────────────────────────── M-461 ─────────────────────────────

def test_m461_laporan_nol_ditolak_kecuali_dinyatakan_tidak_ada_penjualan(db):
    async def go():
        h = await make_user(db, TOKO, outlet_ids=["o-1"])
        async with client() as c:
            ds = await _draf(c, h, db, 0)
            url = f"/api/outlet/daily-sales/{ds['id']}/submit"
            out = {"nol": await c.post(url, headers=h),
                   "tanpa_alasan": await c.post(url, headers=h, json={"no_sales": True, "no_sales_reason": "  "})}
            out["draf"] = (await db.daily_sales.find_one({"id": ds["id"]}))["status"]
            out["tutup"] = await c.post(url, headers=h, json={"no_sales": True, "no_sales_reason": "Listrik padam"})
            # channel terisi tetapi bucket & pembayaran kosong (T3-02) → bukan "tidak ada penjualan"
            lain = await _draf(c, h, db, 0, channel=7_900_000, day="2026-12-13")
            u2 = f"/api/outlet/daily-sales/{lain['id']}/submit"
            out["channel_saja"] = await c.post(u2, headers=h)
            out["pura_pura_tutup"] = await c.post(u2, headers=h, json={"no_sales": True, "no_sales_reason": "Tutup"})
        return out
    o = run(go())
    assert o["nol"].status_code == 400 and "Rp 0" in _pesan(o["nol"]) and "Toko tutup" in _pesan(o["nol"])
    assert o["tanpa_alasan"].status_code == 400 and "lasan" in _pesan(o["tanpa_alasan"])
    assert o["draf"] == "draft"
    d = o["tutup"].json()["data"]
    assert d["status"] == "submitted" and d["no_sales"] is True and d["no_sales_reason"] == "Listrik padam"
    assert o["channel_saja"].status_code == 400
    assert o["pura_pura_tutup"].status_code == 400


def test_m461_channel_dan_bucket_harus_sama(db):
    async def go():
        h = await make_user(db, TOKO, outlet_ids=["o-1"])
        async with client() as c:
            ds = await _draf(c, h, db, 100_000, channel=790_000)
            return await c.post(f"/api/outlet/daily-sales/{ds['id']}/submit", headers=h)
    r = run(go())
    assert r.status_code == 400 and "Rp 790.000" in _pesan(r) and "Rp 100.000" in _pesan(r)


def test_m461_validasi_nol_jujur(db):
    """Dinyatakan tidak ada penjualan → tervalidasi tanpa jurnal; Rp 0 lama tanpa pernyataan → ditolak dengan petunjuk."""
    async def go():
        h = await make_user(db, TOKO, outlet_ids=["o-1"])
        fin = await make_user(db, ["finance.sales.validate"])
        async with client() as c:
            a = await _draf(c, h, db, 0)
            await c.post(f"/api/outlet/daily-sales/{a['id']}/submit", headers=h,
                         json={"no_sales": True, "no_sales_reason": "Libur"})
            ok = await c.post(f"/api/outlet/daily-sales/{a['id']}/validate", headers=fin)
            lama = await _draf(c, h, db, 0, day="2026-12-12")
            # laporan yang diajukan sebelum aturan ini ada
            await db.daily_sales.update_one({"id": lama["id"]}, {"$set": {"status": "submitted"},
                                                                 "$unset": {"no_sales": "", "no_sales_reason": ""}})
            tolak = await c.post(f"/api/outlet/daily-sales/{lama['id']}/validate", headers=fin)
            status = (await db.daily_sales.find_one({"id": lama["id"]}))["status"]
        return ok, tolak, status, await db.journal_entries.count_documents({"source_type": "sales"})
    ok, tolak, status, je = run(go())
    assert ok.status_code == 200 and ok.json()["data"]["status"] == "validated"
    assert ok.json()["data"]["journal_entry_id"] is None and je == 0
    assert tolak.status_code == 400 and "Tolak" in _pesan(tolak) and status == "submitted"


# ───────────────────────────── M-235 ─────────────────────────────

def test_m235_pemeriksa_penjualan_membuka_rincian_dalam_lingkupnya(db):
    async def go():
        toko = await make_user(db, TOKO, outlet_ids=["*"])
        fin = await make_user(db, ["finance.sales.validate"], outlet_ids=["o-1"])
        lain = await make_user(db, ["finance.payment.read"], outlet_ids=["o-1"])
        async with client() as c:
            a = await _draf(c, toko, db, 100_000)
            b = await _draf(c, toko, db, 50_000, outlet="o-2")
            url = "/api/outlet/daily-sales/"
            return (await c.get(url + a["id"], headers=fin), (await c.get(url + b["id"], headers=fin)).status_code,
                    (await c.get(url + a["id"], headers=lain)).status_code)
    r, luar, tanpa_izin = run(go())
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["channels"][0]["net"] == 100_000 and d["outlet_name"] == "Toko o-1"
    assert d["payment_breakdown"][0]["payment_method_name"]          # nama metode ikut, tanpa izin Master Data
    assert luar in (403, 404) and tanpa_izin == 403


# ───────────────────────────── M-223 ─────────────────────────────

async def _unggah(c, h, *, category, source_type=None, source_id=None) -> dict:
    """Sama dengan FileDropZone / ReceiptCapture: POST /api/uploads multipart."""
    form = {k: v for k, v in {"category": category, "source_type": source_type, "source_id": source_id}.items() if v}
    r = await c.post("/api/uploads", headers=h, data=form, files={"file": ("bukti.png", PNG, "image/png")})
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _hari_siap_tutup(c, db, toko, fin) -> str:
    """Penjualan hari ini (WIB) tervalidasi dan uang laci dihitung → tinggal slip setoran. Slip harus diunggah pada/after tanggal itu."""
    from core.clock import today_str
    day = today_str()
    ds = await _draf(c, toko, db, 100_000, day=day)
    assert (await c.post(f"/api/outlet/daily-sales/{ds['id']}/submit", headers=toko)).status_code == 200
    assert (await c.post(f"/api/outlet/daily-sales/{ds['id']}/validate", headers=fin)).status_code == 200
    assert (await _hitung(c, toko, 100_000, day=day)).status_code == 200
    return day


def test_m223_slip_dari_layar_penutupan_harian_diterima(db):
    async def go():
        toko = await make_user(db, [*TOKO, "outlet.daily_close.execute"], outlet_ids=["o-1", "o-2"])
        fin = await make_user(db, ["finance.sales.validate"])
        async with client() as c:
            day = await _hari_siap_tutup(c, db, toko, fin)

            async def tutup(slip):
                return await c.post("/api/outlet/daily-close/submit", headers=toko, json={
                    "outlet_id": "o-1", "date": day, "deposit_slip_attachment_id": slip["id"], "notes": ""})
            lain = await _unggah(c, toko, category="deposit_slip", source_type="daily_close_pending", source_id=f"o-2_{day}")
            r_lain = await tutup(lain)
            slip = await _unggah(c, toko, category="deposit_slip", source_type="daily_close_pending", source_id=f"o-1_{day}")
            ok = await tutup(slip)
            att = await db.attachments.find_one({"id": slip["id"]})
        return r_lain, ok, att
    lain, ok, att = run(go())
    assert lain.status_code == 400 and "toko atau tanggal lain" in _pesan(lain)
    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["status"] == "closed"
    assert att["source_type"] == "daily_close" and att["source_id"] == ok.json()["data"]["id"]


def test_m223_slip_terpakai_tetap_ditolak_kecuali_harinya_dibuka_lagi(db):
    async def go():
        toko = await make_user(db, [*TOKO, "outlet.daily_close.execute"], outlet_ids=["o-1"])
        fin = await make_user(db, ["finance.sales.validate"])
        admin = await make_user(db, ["*"])
        async with client() as c:
            day = await _hari_siap_tutup(c, db, toko, fin)
            slip = await _unggah(c, toko, category="deposit_slip", source_type="daily_close_pending", source_id=f"o-1_{day}")
            body = {"outlet_id": "o-1", "date": day, "deposit_slip_attachment_id": slip["id"]}
            rec = (await c.post("/api/outlet/daily-close/submit", headers=toko, json=body)).json()["data"]
            lagi = await c.post("/api/outlet/daily-close/submit", headers=toko, json=body)
            r = await c.post(f"/api/outlet/daily-close/{rec['id']}/reopen", headers=admin, json={"reason": "Koreksi"})
            assert r.status_code == 200, r.text
            ulang = await c.post("/api/outlet/daily-close/submit", headers=toko, json=body)
        return lagi, ulang
    lagi, ulang = run(go())
    assert lagi.status_code in (400, 409)
    assert ulang.status_code == 200, ulang.text


# ───────────────────────────── M-236 ─────────────────────────────

async def _beranda(c, h) -> dict:
    r = await c.get("/api/home/summary", headers=h)
    assert r.status_code == 200, r.text
    return {i["id"]: i for i in r.json()["data"]["perlu_tindakan"]}


def test_m236_penolakan_memberi_tahu_toko_dan_muncul_di_beranda(db):
    async def go():
        kasir = await make_user(db, TOKO, outlet_ids=["o-1"], uid="u-kasir")
        manajer = await make_user(db, TOKO, outlet_ids=["o-1"], uid="u-manajer")
        lain = await make_user(db, TOKO, outlet_ids=["o-2"], uid="u-lain")
        fin = await make_user(db, ["finance.sales.validate"], uid="u-fin")
        out = {}
        async with client() as c:
            ds = await _draf(c, kasir, db, 100_000)
            url = f"/api/outlet/daily-sales/{ds['id']}"
            await c.post(f"{url}/submit", headers=kasir)
            out["awal"] = await _beranda(c, manajer)
            r = await c.post(f"{url}/reject", headers=fin, json={"reason": "Setoran kurang Rp 50.000"})
            assert r.status_code == 200, r.text
            out["notif"] = [n async for n in db.notifications.find({"source_type": "daily_sales"}, {"_id": 0})]
            out["manajer"], out["lain"], out["fin"] = await _beranda(c, manajer), await _beranda(c, lain), await _beranda(c, fin)
            # mulai diperbaiki (kembali draft) → alasan & kartu Beranda tetap ada sampai diajukan ulang
            draf = await _draf(c, kasir, db, 150_000)
            out["draf"] = (draf["status"], draf["rejected_reason"])
            out["diperbaiki"] = await _beranda(c, manajer)
            r = await c.post(f"{url}/submit", headers=kasir, json={"grand_total": 150_000})
            out["ulang"] = r.json()["data"]["rejected_reason"]
            out["sesudah"] = await _beranda(c, manajer)
            await c.post(f"{url}/reject", headers=fin, json={"reason": "Masih kurang"})
            out["notif2"] = await db.notifications.count_documents({"source_type": "daily_sales", "user_id": "u-manajer"})
        return ds, out
    ds, o = run(go())
    assert "sales_rejected" not in "".join(o["awal"])
    assert sorted(n["user_id"] for n in o["notif"]) == ["u-kasir", "u-manajer"]          # toko itu saja, bukan Finance/toko lain
    n = o["notif"][0]
    assert n["type"] == "warn" and "Setoran kurang Rp 50.000" in n["body"] and n["link"] == f"/outlet/daily-sales/{ds['id']}/edit"
    kartu = o["manajer"][f"sales_rejected_{ds['id']}"]
    assert "Setoran kurang Rp 50.000" in kartu["label"] and "Toko o-1" in kartu["label"] and kartu["path"] == n["link"]
    assert not [k for k in (*o["lain"], *o["fin"]) if k.startswith("sales_rejected")]
    assert o["draf"] == ("draft", "Setoran kurang Rp 50.000") and f"sales_rejected_{ds['id']}" in o["diperbaiki"]
    assert o["ulang"] is None and not [k for k in o["sesudah"] if k.startswith("sales_rejected")]
    assert o["notif2"] == 2


def test_m236_beranda_persediaan_memuat_transfer_belum_diterima(db):
    async def go():
        from services import inventory_service
        gudang = await make_user(db, ["inventory.transfer.receive", "inventory.transfer.read"], outlet_ids=["o-2"])
        asal = await make_user(db, ["inventory.transfer.receive"], outlet_ids=["o-1"])
        await db.items.insert_one({"id": "i-1", "code": "I1", "name": "Beras", "unit_default": "kg", "active": True,
                                   "deleted_at": None})
        t = await inventory_service.create_transfer({"from_outlet_id": "o-1", "to_outlet_id": "o-2",
                                                     "lines": [{"item_id": "i-1", "qty": 1, "unit": "kg"}]}, user={"id": "u"})
        async with client() as c:
            draf = await _beranda(c, gudang)
            await db.transfers.update_one({"id": t["id"]}, {"$set": {"status": "in_transit"}})   # sesudah kirim
            return t, draf, await _beranda(c, gudang), await _beranda(c, asal)
    t, draf, jalan, asal = run(go())
    assert "transfers_in_transit" not in draf and "transfers_in_transit" not in asal
    assert jalan["transfers_in_transit"]["count"] == 1 and jalan["transfers_in_transit"]["path"] == f"/inventory/transfers/{t['id']}"


# ───────────────────────────── M-247 & M-242 ─────────────────────────────

async def _master_belanja(db):
    """Akun beban, kategori ber-akun GL, barang, dan metode bayar bank (kredit)."""
    await db.chart_of_accounts.insert_many([
        {"id": "a-bahan", "code": "5101", "name": "Beban Bahan", "type": "cogs", "normal_balance": "Dr", "is_postable": True,
         "active": True, "deleted_at": None},
        {"id": "a-lain", "code": "6109", "name": "Beban Lain", "type": "expense", "normal_balance": "Dr", "is_postable": True,
         "active": True, "deleted_at": None},
        {"id": "a-bank", "code": "1111", "name": "Bank", "type": "asset", "normal_balance": "Dr", "is_postable": True,
         "active": True, "deleted_at": None}])
    await db.categories.insert_one({"id": "k-telur", "name": "Telur", "gl_account_id": "a-bahan", "active": True, "deleted_at": None})
    await db.items.insert_many([
        {"id": "i-telur", "code": "TLR", "name": "Telur Ayam Negeri", "category_id": "k-telur", "active": True, "deleted_at": None},
        {"id": "i-tali", "code": "TALI", "name": "Tali Rafia", "active": True, "deleted_at": None}])
    await db.payment_methods.insert_one({"id": "pm-bank", "code": "TRF", "name": "Transfer", "type": "bank_transfer",
                                         "gl_account_id": "a-bank", "active": True, "deleted_at": None})


async def _belanja(c, h, items, **over) -> dict:
    r = await c.post("/api/outlet/urgent-purchases", headers=h, json={
        "outlet_id": "o-1", "purchase_date": DAY, "vendor_text": "Pasar", "payment_method_id": "pm-bank", "items": items, **over})
    assert r.status_code == 200, r.text
    return r.json()["data"]


BELI = ["outlet.urgent_purchase.create", "outlet.daily_sales.read"]


def test_m247_akun_dari_kategori_barang_atau_diisi_penyetuju(db):
    async def go():
        await _master_belanja(db)
        toko = await make_user(db, BELI, outlet_ids=["o-1"])
        fin = await make_user(db, ["finance.payment.approve"])
        async with client() as c:
            url = "/api/outlet/urgent-purchases"
            # barang dari master → akun kategori; dokumen lama tanpa item_id → cocok nama persis
            a = await _belanja(c, toko, [{"item_id": "i-telur", "name": "Telur Ayam Negeri", "qty": 2, "unit": "kg", "total": 62_000}])
            lama = await _belanja(c, toko, [{"name": "telur ayam negeri", "qty": 1, "total": 31_000}])
            ra, rl = [await c.post(f"{url}/{d['id']}/approve", headers=fin) for d in (a, lama)]
            # tanpa kategori ber-akun → ditolak dengan petunjuk, lalu penyetuju mengisi akunnya
            b = await _belanja(c, toko, [{"item_id": "i-telur", "name": "Telur Ayam Negeri", "qty": 1, "total": 30_000},
                                         {"item_id": "i-tali", "name": "Tali Rafia", "qty": 1, "total": 5_000}])
            detail = (await c.get(f"{url}/{b['id']}", headers=fin)).json()["data"]
            tanpa = await c.post(f"{url}/{b['id']}/approve", headers=fin)
            salah = await c.post(f"{url}/{b['id']}/approve", headers=fin, json={"item_accounts": [{"index": 1, "gl_account_id": "x"}]})
            rb = await c.post(f"{url}/{b['id']}/approve", headers=fin, json={"item_accounts": [{"index": 1, "gl_account_id": "a-lain"}]})
            # saran akun yang diterapkan pembuat dipakai server
            s = await _belanja(c, toko, [{"name": "Kantong plastik", "qty": 1, "total": 7_000}], suggested_gl_id="a-lain")
            rs = await c.post(f"{url}/{s['id']}/approve", headers=fin)
        je = await db.journal_entries.find_one({"source_id": b["id"]})
        return ra, rl, detail, tanpa, salah, rb, rs, je
    ra, rl, detail, tanpa, salah, rb, rs, je = run(go())
    assert ra.status_code == 200, ra.text
    assert rl.status_code == 200, rl.text
    assert [(i["account"] or {}).get("code") for i in detail["items"]] == ["5101", None]
    assert tanpa.status_code == 400 and "Tali Rafia" in _pesan(tanpa) and "Telur" not in _pesan(tanpa)
    assert salah.status_code == 400
    assert rb.status_code == 200, rb.text
    assert [i["gl_account_id"] for i in rb.json()["data"]["items"]] == ["a-bahan", "a-lain"]
    assert sorted((ln["coa_id"], ln["dr"], ln["cr"]) for ln in je["lines"]) == [
        ("a-bahan", 30_000, 0), ("a-bank", 0, 35_000), ("a-lain", 5_000, 0)]
    assert rs.status_code == 200, rs.text


def test_m247_setuju_dari_pusat_persetujuan_tetap_jalan(db):
    async def go():
        await _master_belanja(db)
        toko = await make_user(db, BELI, outlet_ids=["o-1"])
        fin = await make_user(db, ["finance.payment.approve"])
        async with client() as c:
            d = await _belanja(c, toko, [{"item_id": "i-telur", "name": "Telur Ayam Negeri", "qty": 1, "total": 31_000}])
            return await c.post("/api/approvals/quick-action", headers=fin,
                                json={"entity_type": "urgent_purchase", "entity_id": d["id"], "action": "approve"})
    r = run(go())
    assert r.status_code == 200, r.text


def _png(px=600) -> bytes:
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (px, px), (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


def test_m242_struk_bisa_dilihat_penyetuju_dan_tim_toko_saja(db):
    async def go():
        await _master_belanja(db)
        staf = await make_user(db, [*BELI, "outlet.petty_cash.create"], outlet_ids=["o-1"])
        rekan = await make_user(db, ["outlet.daily_sales.read"], outlet_ids=["o-1"])
        toko_lain = await make_user(db, ["outlet.daily_sales.read", "outlet.urgent_purchase.create"], outlet_ids=["o-2"])
        fin = await make_user(db, ["finance.payment.approve"])
        gudang = await make_user(db, ["inventory.balance.read"], outlet_ids=["o-1"])
        out = {}
        async with client() as c:
            async def unggah(h, src):
                r = await c.post("/api/uploads", headers=h, data={"category": "receipt", "source_type": src},
                                 files={"file": ("struk.png", _png(), "image/png")})
                return r.json()["data"]

            async def lihat(att, **params):
                return {n: (await c.get(att["url"], headers=h, params=params)).status_code
                        for n, h in (("rekan", rekan), ("fin", fin), ("lain", toko_lain), ("gudang", gudang))}
            struk = await unggah(staf, "urgent_purchase")
            out["bebas"] = await lihat(struk)                                              # belum dipakai dokumen → pribadi
            up = await _belanja(c, staf, [{"item_id": "i-telur", "name": "Telur Ayam Negeri", "qty": 1, "total": 31_000}],
                                receipt_url=f"https://erp.contoh.id{struk['url']}")
            out["up"] = await lihat(struk)
            out["link"] = (await db.attachments.find_one({"id": struk["id"]}))["source_id"] == up["id"]
            # data lama: lampiran belum tertaut ke dokumennya
            await db.attachments.update_one({"id": struk["id"]}, {"$set": {"source_id": None}})
            out["lama"] = await lihat(struk)
            kecil = await c.get(struk["url"], headers=fin, params={"thumb": "true"})
            out["thumb"] = (kecil.status_code, kecil.headers["content-type"], len(kecil.content))
            # berkas milik orang lain tidak terbuka dengan menempelkannya ke dokumen sendiri
            rahasia = await unggah(staf, "urgent_purchase")
            r = await c.post("/api/outlet/urgent-purchases", headers=toko_lain, json={
                "outlet_id": "o-2", "purchase_date": DAY, "items": [{"name": "x", "qty": 1, "total": 1000}],
                "receipt_url": rahasia["url"]})
            assert r.status_code == 200, r.text
            out["curi"] = (await lihat(rahasia))["lain"]
            # kas kecil: baris menyimpan struk → rekan toko bisa melihat
            pc = await unggah(staf, "petty_cash")
            r = await c.post("/api/outlet/petty-cash", headers=staf, json={
                "outlet_id": "o-1", "txn_date": DAY, "type": "replenish", "amount": 50_000, "description": "Isi",
                "receipt_url": pc["url"]})
            assert r.status_code == 200, r.text
            out["pc"] = await lihat(pc)
        return out
    o = run(go())
    assert o["bebas"] == {"rekan": 403, "fin": 403, "lain": 403, "gudang": 403}
    boleh = {"rekan": 200, "fin": 200, "lain": 403, "gudang": 403}
    assert o["up"] == boleh and o["lama"] == boleh and o["pc"] == boleh and o["link"]
    assert o["thumb"][0] == 200 and o["thumb"][1].startswith("image/jpeg") and o["thumb"][2] < 20_000
    assert o["curi"] == 403
