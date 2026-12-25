"""UAT paket B — pesanan harian dapur/bar/floor (KDO/BDO/FDO), draf PR, dan slip tutup harian — tanpa jaringan.

- M-125: nama barang & satuan tersimpan saat pesanan dibuat, dan dilengkapi saat dibaca untuk pesanan lama.
- M-127 / M-217: pesanan bisa dibuka (isi, pemohon, alasan tolak); draf bisa diubah, diajukan, dibatalkan; pesanan yang belum
  disetujui bisa dibatalkan; draf yang menahan tutup harian disebut satu per satu.
- M-216: jumlah 0/minus ditolak server dengan menyebut barisnya.
- Tutup harian: hari tanpa penjualan tidak butuh slip; Finance bisa membuka slip; notifikasinya menuju halaman Finance.
"""
import pytest

from tests.inprocess_api import client, fresh_db, make_user, run
from tests.race import race, yield_db_ops
from tests.test_uat_a import PNG, TOKO, _draf, _hitung, _pesan

DAPUR = ["outlet.kdo.create", "inventory.view", "ai.autocomplete.use"]
BAR = ["outlet.bdo.create"]
PEMBELI = ["procurement.pr.read", "procurement.pr.create", "procurement.pr.approve"]
KDO = "/api/outlet/kdo"
PESANAN = "/api/outlet/daily-orders"


@pytest.fixture()
def db(monkeypatch, tmp_path):
    from services import gl_mapping
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    mdb = fresh_db(monkeypatch, "uat_b")
    gl_mapping.invalidate_cache()

    async def seed():
        from seed import seed_production as sp
        await sp.init_production(email="pemilik@contoh.com", password="Uji#Acak-2026x")
        await mdb.brands.insert_one({"id": "b-1", "code": "B1", "name": "Brand 1", "deleted_at": None})
        for oid in ("o-1", "o-2"):
            await mdb.outlets.insert_one({"id": oid, "code": oid.upper(), "name": f"Toko {oid}", "brand_id": "b-1",
                                          "status": "active", "deleted_at": None})
        await mdb.items.insert_many([
            {"id": "i-bawang", "code": "BWG", "name": "Bawang Putih", "unit_default": "kg", "active": True, "deleted_at": None},
            {"id": "i-susu", "code": "SUSU", "name": "Susu Segar", "unit_default": "liter", "active": True, "deleted_at": None}])
        await _anggaran(mdb)
    run(seed())
    return mdb


async def _anggaran(mdb) -> None:
    """Anggaran operasional toko bulan ini lewat fungsi pemiliknya — pengajuan KDO/BDO/FDO butuh anggaran aktif."""
    import calendar
    from core.clock import today_str
    from services import outlet_budget_service as svc
    y, m = (int(x) for x in today_str().split("-")[:2])
    for oid in ("o-1", "o-2"):
        await svc.set_budget({"outlet_id": oid, "period_type": "monthly", "period_key": f"{y}-{m:02d}",
                                 "period_start": f"{y}-{m:02d}-01", "period_end": f"{y}-{m:02d}-{calendar.monthrange(y, m)[1]}",
                                 "budget_mode": "per_bucket", "kdo_budget": 9e6, "bdo_budget": 9e6, "fdo_budget": 9e6},
                                user={"id": "u-exec"})


async def _pesan_barang(c, h, *, url=KDO, status="submitted", lines=None, outlet="o-1", **over) -> dict:
    """Pesanan lewat route asli — bentuk isian sama dengan `KdoBdoList.jsx`."""
    r = await c.post(url, headers=h, json={
        "outlet_id": outlet, "status": status,
        "lines": lines or [{"item_id": "i-bawang", "name": "Bawang Putih", "qty": 5, "unit": "kg"}], **over})
    assert r.status_code == 200, r.text
    return r.json()["data"]


# ───────────────────────────── M-125 ─────────────────────────────

def test_m125_nama_dan_satuan_tersimpan_dan_terbaca_pembeli(db):
    async def go():
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        beli = await make_user(db, PEMBELI)
        async with client() as c:
            a = await _pesan_barang(c, dapur, lines=[
                {"item_id": "i-bawang", "name": "Bawang Putih", "qty": 5, "unit": "kg"},   # dipilih dari daftar
                {"item_id": "i-susu", "qty": 2},                                             # hanya id (agen AI / favorit lama)
                {"name": "susu segar", "qty": 1, "unit": "liter"},                           # diketik, cocok dengan master
                {"name": "Sarung tangan", "qty": 3, "unit": "box"}])                         # barang baru
            detail = (await c.get(f"/api/procurement/prs/{a['id']}", headers=beli)).json()["data"]
            daftar = (await c.get("/api/procurement/prs", headers=beli)).json()["data"]
        return detail, daftar, await db.purchase_requests.find_one({"id": a["id"]})
    detail, daftar, doc = run(go())
    isi = [("Bawang Putih", "kg"), ("Susu Segar", "liter"), ("Susu Segar", "liter"), ("Sarung tangan", "box")]
    assert [(ln["item_name"], ln["unit"]) for ln in doc["lines"]] == isi
    assert [ln["name"] for ln in doc["lines"]] == [n for n, _ in isi]            # dataset AI `kitchen_orders` membaca `name`
    assert [(ln["item_name"], ln["unit"]) for ln in detail["lines"]] == isi
    assert [ln["item_name"] for ln in daftar[0]["lines"]] == [n for n, _ in isi]


def test_m125_pesanan_lama_dilengkapi_saat_dibaca(db):
    async def go():
        from services import procurement_reads
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        beli = await make_user(db, PEMBELI)
        async with client() as c:
            a = await _pesan_barang(c, dapur)
            # bentuk sebelum perbaikan: hanya `name`; lalu hanya id (barangnya sudah nonaktif)
            await db.purchase_requests.update_one({"id": a["id"]}, {"$set": {"lines": [
                {"item_id": "i-bawang", "name": "Bawang Putih", "qty": 5, "unit": "kg"}, {"item_id": "i-susu", "qty": 2}]}})
            await db.items.update_one({"id": "i-susu"}, {"$set": {"active": False}})
            detail = (await c.get(f"/api/procurement/prs/{a['id']}", headers=beli)).json()["data"]
            daftar = (await c.get("/api/procurement/prs", headers=beli)).json()["data"][0]
            dapur_ = (await c.get(KDO, headers=dapur)).json()["data"][0]
            baca = await procurement_reads.get_pr(pr_id=a["id"])
        return detail, daftar, dapur_, baca
    for doc in run(go()):
        assert [(ln["item_name"], ln["name"], ln["unit"]) for ln in doc["lines"]] == [
            ("Bawang Putih", "Bawang Putih", "kg"), ("Susu Segar", "Susu Segar", "liter")]


def test_m125_pr_manual_dan_saringan_sumber(db):
    """PR manual (hanya `item_name`) terbaca sama; saringan sumber "KDO" di daftar PR menemukan pesanan dapur."""
    async def go():
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        beli = await make_user(db, PEMBELI)
        async with client() as c:
            await _pesan_barang(c, dapur)
            m = await _pesan_barang(c, beli, url="/api/procurement/prs", lines=[{"item_name": "Tisu", "qty": 1, "unit": "pak"}])
            kdo = (await c.get("/api/procurement/prs", headers=beli, params={"source": "KDO"})).json()["data"]
        return m, kdo
    m, kdo = run(go())
    assert m["lines"][0]["item_name"] == m["lines"][0]["name"] == "Tisu"
    assert [d["source"] for d in kdo] == ["kdo"]


# ───────────────────────────── M-216 ─────────────────────────────

@pytest.mark.parametrize("qty", [0, -3, None])
def test_m216_jumlah_tidak_wajar_ditolak_dengan_menyebut_barisnya(db, qty):
    async def go():
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        async with client() as c:
            draf = await _pesan_barang(c, dapur, status="draft")
            body = {"outlet_id": "o-1", "status": "submitted", "lines": [
                {"name": "Bawang Putih", "qty": 5, "unit": "kg"}, {"name": "Oat Milk", "qty": qty, "unit": "liter"}]}
            return (await c.post(KDO, headers=dapur, json=body), await c.put(f"{PESANAN}/{draf['id']}", headers=dapur, json=body),
                    await db.purchase_requests.count_documents({}))
    baru, ubah, n = run(go())
    for r in (baru, ubah):
        assert r.status_code in (400, 422), r.text
        assert "Baris 2 (Oat Milk)" in _pesan(r) and "jumlah" in _pesan(r).lower()
    assert n == 1


# ───────────────────────────── M-127 & M-217: pesanan harian ─────────────────────────────

def test_m217_pesanan_bisa_dibuka_dengan_isi_pemohon_dan_alasan_tolak(db):
    async def go():
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"], uid="u-dapur")
        bar = await make_user(db, BAR, outlet_ids=["o-1"])
        toko_lain = await make_user(db, DAPUR, outlet_ids=["o-2"])
        beli = await make_user(db, PEMBELI, uid="u-beli")
        async with client() as c:
            a = await _pesan_barang(c, dapur)
            url = f"{PESANAN}/{a['id']}"
            r = await c.post(f"/api/procurement/prs/{a['id']}/reject", headers=beli, json={"reason": "Stok masih ada 10 kg"})
            assert r.status_code == 200, r.text
            notif = await db.notifications.find_one({"user_id": "u-dapur", "source_id": a["id"]})
            return (a, (await c.get(url, headers=dapur)).json()["data"], (await c.get(url, headers=bar)).status_code,
                    (await c.get(url, headers=toko_lain)).status_code, notif)
    a, d, bar, luar, notif = run(go())
    assert d["kind"] == "kdo" and d["outlet_name"] == "Toko o-1" and d["requester_name"] == "u-dapur"
    assert d["lines"][0]["item_name"] == "Bawang Putih" and d["lines"][0]["qty"] == 5
    assert d["status"] == "rejected" and d["rejected_reason"] == "Stok masih ada 10 kg"
    assert d["approval_chain"][0]["approver_name"] == "u-beli"
    assert bar == 403 and luar == 404
    # pemberitahuan ke pembuat menuju halaman yang bisa ia buka (dulu /procurement/pr/... yang tidak diizinkan)
    assert notif["link"] == f"/outlet/daily-orders?type=kdo&id={a['id']}"


def test_m127_draf_dapur_bisa_diubah_lalu_diajukan(db):
    async def go():
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        rekan = await make_user(db, DAPUR, outlet_ids=["o-1"])
        async with client() as c:
            a = await _pesan_barang(c, dapur, status="draft")
            url = f"{PESANAN}/{a['id']}"
            simpan = await c.put(url, headers=rekan, json={"lines": [{"item_id": "i-susu", "qty": 4}], "notes": "besok pagi"})
            ajukan = await c.post(f"{url}/submit", headers=rekan)
            lagi = await c.post(f"{url}/submit", headers=rekan)
            ubah = await c.put(url, headers=rekan, json={"lines": [{"item_id": "i-susu", "qty": 9}]})
        return simpan, ajukan, lagi, ubah, await db.purchase_requests.find_one({"id": a["id"]})
    simpan, ajukan, lagi, ubah, doc = run(go())
    assert simpan.status_code == 200, simpan.text
    assert simpan.json()["data"]["status"] == "draft" and simpan.json()["data"]["notes"] == "besok pagi"
    assert ajukan.status_code == 200 and ajukan.json()["data"]["status"] == "submitted"
    assert lagi.status_code in (400, 409) and ubah.status_code == 409 and "sudah diajukan" in _pesan(ubah)
    assert [(ln["item_name"], ln["qty"], ln["unit"]) for ln in doc["lines"]] == [("Susu Segar", 4, "liter")]
    assert doc["submitted_at"]


def test_m127_simpan_dan_ajukan_sekaligus_diperiksa_anggaran(db):
    async def go():
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        async with client() as c:
            a = await _pesan_barang(c, dapur, status="draft")
            url = f"{PESANAN}/{a['id']}"
            lebih = await c.put(url, headers=dapur, json={
                "status": "submitted", "lines": [{"item_id": "i-susu", "qty": 100, "unit_cost": 1_000_000}]})
            tetap = await db.purchase_requests.find_one({"id": a["id"]})
            ok = await c.put(url, headers=dapur, json={"status": "submitted", "lines": [{"item_id": "i-susu", "qty": 6}]})
        return lebih, tetap, ok
    lebih, tetap, ok = run(go())
    assert lebih.status_code == 422 and lebih.json()["errors"][0]["code"] == "OUTLET_BUDGET_BLOCK"
    assert tetap["status"] == "draft" and tetap["lines"][0]["item_name"] == "Bawang Putih"     # draf lama utuh
    assert ok.status_code == 200 and ok.json()["data"]["status"] == "submitted" and ok.json()["data"]["lines"][0]["qty"] == 6


def test_m127_isi_draf_berubah_saat_diajukan_tidak_lolos_tanpa_periksa(db, monkeypatch):
    """Rekan menyimpan isi lain di antara cek anggaran dan perubahan status → 409, bukan terkirim tanpa diperiksa."""
    async def go():
        from core.exceptions import ConflictError
        from services import outlet_budget_service, procurement_service
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        async with client() as c:
            a = await _pesan_barang(c, dapur, status="draft")
            asli = outlet_budget_service.check_pr_against_budget

            async def menyelip(payload, **kw):
                out = await asli(payload, **kw)
                await db.purchase_requests.update_one({"id": a["id"]}, {"$set": {"updated_at": "2099-01-01T00:00:00+00:00"}})
                return out
            monkeypatch.setattr(outlet_budget_service, "check_pr_against_budget", menyelip)
            with pytest.raises(ConflictError):
                await procurement_service.submit_pr(a["id"], user={"id": "u"})
        return await db.purchase_requests.find_one({"id": a["id"]})
    assert run(go())["status"] == "draft"


def test_m217_batalkan_selama_belum_disetujui(db):
    async def go():
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"], uid="u-dapur")
        beli = await make_user(db, PEMBELI)
        out = {}
        async with client() as c:
            for nama, status in (("draf", "draft"), ("terkirim", "submitted"), ("disetujui", "submitted")):
                a = await _pesan_barang(c, dapur, status=status)
                if nama == "disetujui":
                    r = await c.post(f"/api/procurement/prs/{a['id']}/approve", headers=beli, json={})
                    assert r.status_code == 200 and r.json()["data"]["status"] == "approved", r.text
                r = await c.post(f"{PESANAN}/{a['id']}/cancel", headers=dapur, json={"reason": "Salah barang"})
                out[nama] = (r, await db.purchase_requests.find_one({"id": a["id"]}))
            lagi = await c.post(f"{PESANAN}/{out['draf'][1]['id']}/cancel", headers=dapur)
            setuju = await c.post(f"/api/procurement/prs/{out['terkirim'][1]['id']}/approve", headers=beli, json={})
        return out, lagi, setuju
    out, lagi, setuju = run(go())
    for nama in ("draf", "terkirim"):
        r, doc = out[nama]
        assert r.status_code == 200, r.text
        assert doc["status"] == "cancelled" and doc["cancelled_by"] == "u-dapur" and doc["cancelled_reason"] == "Salah barang"
    r, doc = out["disetujui"]
    assert r.status_code == 409 and "sudah disetujui" in _pesan(r) and doc["status"] == "approved"
    assert lagi.status_code == 409 and setuju.status_code == 409


def test_m127_batal_dan_setuju_bersamaan_satu_menang(db, monkeypatch):
    async def go():
        from services import procurement_service
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        beli = await make_user(db, PEMBELI)
        penyetuju = await db.users.find_one({"id": beli["X-Test-User"]})
        async with client() as c:
            a = await _pesan_barang(c, dapur)
        yield_db_ops(monkeypatch)
        ok, gagal = await race(procurement_service.cancel_pr(a["id"], user={"id": "u-dapur"}),
                               procurement_service.approve_pr(a["id"], user=penyetuju))
        return ok, gagal, await db.purchase_requests.find_one({"id": a["id"]})
    ok, gagal, doc = run(go())
    assert len(ok) == 1 and [g.status_code for g in gagal] == [409]
    assert doc["status"] == ok[0]["status"] and doc["status"] in ("cancelled", "approved")


# ───────────────────────────── M-127: draf PR manual ─────────────────────────────

def test_m127_draf_pr_manual_bisa_diubah_diajukan_dibatalkan(db):
    async def go():
        beli = await make_user(db, PEMBELI, outlet_ids=["o-1"])
        luar = await make_user(db, PEMBELI, outlet_ids=["o-2"])
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        url = "/api/procurement/prs"
        async with client() as c:
            a = await _pesan_barang(c, beli, url=url, status="draft", lines=[{"item_name": "Tisu", "qty": 1, "unit": "pak"}])
            asing = await c.put(f"{url}/{a['id']}", headers=luar, json={"lines": [{"item_name": "X", "qty": 1}]})
            ubah = await c.put(f"{url}/{a['id']}", headers=beli, json={
                "outlet_id": "o-1", "status": "submitted", "lines": [{"item_name": "Tisu", "qty": 3, "unit": "pak", "est_cost": 12_000}]})
            b = await _pesan_barang(c, beli, url=url, status="draft")
            batal = await c.post(f"{url}/{b['id']}/cancel", headers=beli, json={})
            # pesanan dapur tetap diubah lewat layar pesanan harian (harga & barang baru ditangani di sana)
            k = await _pesan_barang(c, dapur, status="draft")
            kdo = await c.put(f"{url}/{k['id']}", headers=beli, json={"lines": [{"item_name": "X", "qty": 1}]})
        return asing, ubah, batal, kdo
    asing, ubah, batal, kdo = run(go())
    assert asing.status_code == 404
    assert ubah.status_code == 200, ubah.text
    d = ubah.json()["data"]
    assert d["status"] == "submitted" and d["lines"][0]["qty"] == 3 and d["lines"][0]["est_cost"] == 12_000
    assert batal.status_code == 200 and batal.json()["data"]["status"] == "cancelled"
    assert kdo.status_code == 400 and "Daily Orders" in _pesan(kdo)


def test_m216_draf_lama_berjumlah_nol_ditolak_saat_diajukan(db):
    """Draf dari sebelum perbaikan bisa berisi jumlah 0; dulu tetap terkirim ke pembelian saat diajukan."""
    async def go():
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        async with client() as c:
            a = await _pesan_barang(c, dapur, status="draft")
            await db.purchase_requests.update_one({"id": a["id"]}, {"$set": {"lines": [{"item_id": "i-susu", "qty": 0}]}})
            r = await c.post(f"{PESANAN}/{a['id']}/submit", headers=dapur)
        return r, await db.purchase_requests.find_one({"id": a["id"]})
    r, doc = run(go())
    assert r.status_code == 400 and "Baris 1 (Susu Segar): jumlah harus lebih dari 0" in _pesan(r)
    assert doc["status"] == "draft"


# ───────────────────────────── satuan di formulir KDO/BDO/FDO (gabungan paket D) ─────────────────────────────

def test_m162_staf_dapur_bar_floor_bisa_membaca_pilihan_satuan(db):
    """Formulir pesanan harian memakai `ItemUnitField` (paket D). Tanpa izin ke daftar satuannya, staf dapur kembali
    mengetik satuan bebas dan pesanannya ditolak server."""
    async def go():
        async with client() as c:
            hasil = {}
            for izin in ("outlet.kdo.create", "outlet.bdo.create", "outlet.fdo.create"):
                h = await make_user(db, [izin], outlet_ids=["o-1"])
                hasil[izin] = (await c.get("/api/procurement/item-units", headers=h, params={"item_ids": "i-susu"})).status_code
        return hasil
    hasil = run(go())
    if set(hasil.values()) == {404}:
        pytest.skip("GET /api/procurement/item-units datang bersama paket D")
    assert hasil == dict.fromkeys(hasil, 200)


# ───────────────────────────── M-127: tutup harian ─────────────────────────────

async def _cek(c, h, day, outlet="o-1", **params) -> dict:
    r = await c.get("/api/outlet/daily-close/status", headers=h, params={"outlet_id": outlet, "date": day, **params})
    assert r.status_code == 200, r.text
    return {it["key"]: it for it in r.json()["data"]["items"]}


def test_m127_draf_penahan_tutup_harian_disebut_dan_bisa_dibereskan(db):
    async def go():
        from core.clock import today_str
        manajer = await make_user(db, [*TOKO, *DAPUR, "outlet.fdo.create", "outlet.daily_close.execute"], outlet_ids=["o-1"])
        day = today_str()
        async with client() as c:
            a = await _pesan_barang(c, manajer, status="draft")
            b = await _pesan_barang(c, manajer, url="/api/outlet/fdo", status="draft")
            sebelum = (await _cek(c, manajer, day))["kdo_bdo"]
            assert (await c.post(f"{PESANAN}/{a['id']}/submit", headers=manajer)).status_code == 200
            assert (await c.post(f"{PESANAN}/{b['id']}/cancel", headers=manajer)).status_code == 200
            sesudah = (await _cek(c, manajer, day))["kdo_bdo"]
        return a, b, sebelum, sesudah
    a, b, sebelum, sesudah = run(go())
    assert sebelum["ok"] is False and sebelum["draft_count"] == 2
    assert {(d["id"], d["doc_no"], d["kind"], d["items_count"]) for d in sebelum["drafts"]} == {
        (a["id"], a["doc_no"], "kdo", 1), (b["id"], b["doc_no"], "fdo", 1)}
    assert "ajukan atau batalkan" in sebelum["label"]
    assert sesudah["ok"] is True and sesudah["drafts"] == [] and sesudah["pr_count"] == 1       # yang batal tidak dihitung


# ───────────────────────────── slip tutup harian ─────────────────────────────

async def _tervalidasi(c, db, toko, fin, nominal, **submit) -> tuple[str, str]:
    from core.clock import today_str
    day = today_str()
    ds = await _draf(c, toko, db, nominal, day=day)
    r = await c.post(f"/api/outlet/daily-sales/{ds['id']}/submit", headers=toko, json=submit or None)
    assert r.status_code == 200, r.text
    assert (await c.post(f"/api/outlet/daily-sales/{ds['id']}/validate", headers=fin)).status_code == 200
    return day, ds["id"]


def test_hari_tanpa_penjualan_ditutup_tanpa_slip(db):
    async def go():
        toko = await make_user(db, [*TOKO, "outlet.daily_close.execute"], outlet_ids=["o-1"])
        fin = await make_user(db, ["finance.sales.validate"], uid="u-fin")
        async with client() as c:
            day, sid = await _tervalidasi(c, db, toko, fin, 0, no_sales=True, no_sales_reason="Listrik padam")
            cek = await _cek(c, toko, day)
            r = await c.post("/api/outlet/daily-close/submit", headers=toko, json={"outlet_id": "o-1", "date": day})
            notif = await db.notifications.find_one({"user_id": "u-fin", "type": "daily_close"})
        return cek, r, notif, sid
    cek, r, notif, sid = run(go())
    slip = cek["deposit_slip"]
    assert slip["ok"] is True and slip["required"] is False and slip["label"] == "Tidak ada penjualan, slip setoran tidak diperlukan"
    assert r.status_code == 200, r.text
    assert r.json()["data"]["status"] == "closed" and r.json()["data"]["deposit_slip_attachment_id"] is None
    assert "Tidak ada penjualan, slip setoran tidak diperlukan" in notif["body"] and "terlampir" not in notif["body"]


def test_hari_dengan_penjualan_tetap_wajib_slip(db):
    async def go():
        toko = await make_user(db, [*TOKO, "outlet.daily_close.execute"], outlet_ids=["o-1"])
        fin = await make_user(db, ["finance.sales.validate"])
        async with client() as c:
            day, _ = await _tervalidasi(c, db, toko, fin, 100_000)
            cek = await _cek(c, toko, day)
            r = await c.post("/api/outlet/daily-close/submit", headers=toko, json={"outlet_id": "o-1", "date": day})
        return cek, r, await db.daily_close_records.count_documents({})
    cek, r, n = run(go())
    assert cek["deposit_slip"]["ok"] is False and cek["deposit_slip"]["required"] is True
    assert r.status_code == 400 and "lip setoran" in _pesan(r) and n == 0


def test_slip_tutup_harian_bisa_dibuka_finance_dalam_lingkupnya(db):
    async def go():
        toko = await make_user(db, [*TOKO, "outlet.daily_close.execute"], outlet_ids=["o-1"])
        fin = await make_user(db, ["finance.sales.validate"], uid="u-fin")
        fin_o1 = await make_user(db, ["finance.sales.validate"], outlet_ids=["o-1"])
        fin_o2 = await make_user(db, ["finance.sales.validate"], outlet_ids=["o-2"])
        dapur = await make_user(db, DAPUR, outlet_ids=["o-1"])
        lihat = {}
        async with client() as c:
            day, sid = await _tervalidasi(c, db, toko, fin, 100_000)
            r = await c.post("/api/uploads", headers=toko, files={"file": ("slip.png", PNG, "image/png")},
                             data={"category": "deposit_slip", "source_type": "daily_close_pending", "source_id": f"o-1_{day}"})
            slip = r.json()["data"]
            assert (await _hitung(c, toko, 100_000, day=day)).status_code == 200

            async def buka(tahap):
                for nama, h in (("fin", fin), ("fin_o1", fin_o1), ("fin_o2", fin_o2), ("dapur", dapur)):
                    lihat[tahap, nama] = (await c.get(f"/api/uploads/{slip['id']}", headers=h)).status_code
            await buka("menunggu")
            r = await c.post("/api/outlet/daily-close/submit", headers=toko, json={
                "outlet_id": "o-1", "date": day, "deposit_slip_attachment_id": slip["id"]})
            assert r.status_code == 200, r.text
            await buka("ditutup")
            notif = await db.notifications.find_one({"user_id": "u-fin", "type": "daily_close"})
            rinci = (await c.get(f"/api/outlet/daily-sales/{sid}", headers=fin)).json()["data"]
        return lihat, notif, rinci, sid, slip
    lihat, notif, rinci, sid, slip = run(go())
    for tahap in ("menunggu", "ditutup"):
        assert [lihat[tahap, n] for n in ("fin", "fin_o1", "fin_o2", "dapur")] == [200, 200, 403, 403], tahap
    # notifikasi menuju halaman yang bisa dibuka Finance, dan rincian penjualannya memuat slip itu
    assert notif["link"] == f"/finance/validation?status=validated&id={sid}" and "Slip setoran terlampir" in notif["body"]
    assert rinci["daily_close"]["deposit_slip_url"] == slip["url"] and rinci["daily_close"]["status"] == "closed"
