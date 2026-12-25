"""Keputusan pemilik 2026-12-25, paket T bagian 1 — hari kerja toko (tanpa jaringan).

- M-462: manajer keuangan membuka kembali penjualan yang sudah disahkan selama bulannya belum ditutup. Alasan wajib, jurnal
  dibalik otomatis, toko mengisi ulang dan mengajukan lagi, orang lain mengesahkan.
- M-228: uang tunai di laci dihitung saat tutup hari dan dibandingkan dengan penjualan tunai; selisih wajib beralasan.
"""
import pytest

from core.clock import date_label, today_str
from tests.inprocess_api import client, fresh_db, make_user, run
from tests.race import race, yield_db_ops
from tests.test_uat_a import PNG, TOKO, _draf, _hitung, _pesan

FM = ["finance.sales.validate", "finance.sales.reopen", "finance.journal_entry.read"]
MANAJER = [*TOKO, "outlet.daily_close.execute"]
ALASAN = "Total kartu salah ketik, harusnya Rp 90.000"


@pytest.fixture()
def db(monkeypatch, tmp_path):
    from services import gl_mapping
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    mdb = fresh_db(monkeypatch, "keputusan_t")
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


async def _orang(db) -> dict:
    return {"toko": await make_user(db, MANAJER, outlet_ids=["o-1"], uid="u-toko"),
            "fin": await make_user(db, ["finance.sales.validate"], uid="u-fin"),
            "fm": await make_user(db, FM, uid="u-fm")}


async def _ajukan(c, h, sid, **body):
    r = await c.post(f"/api/outlet/daily-sales/{sid}/submit", headers=h, json=body or None)
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _sah(c, h, sid) -> dict:
    r = await c.post(f"/api/outlet/daily-sales/{sid}/validate", headers=h)
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _tervalidasi(c, db, o, nominal=100_000, **submit) -> str:
    ds = await _draf(c, o["toko"], db, nominal, day=today_str())
    await _ajukan(c, o["toko"], ds["id"], **submit)
    await _sah(c, o["fin"], ds["id"])
    return ds["id"]


async def _buka(c, h, sid, reason=ALASAN):
    return await c.post(f"/api/outlet/daily-sales/{sid}/reopen", headers=h, json={"reason": reason})


async def _slip(c, h) -> str:
    r = await c.post("/api/uploads", headers=h, files={"file": ("slip.png", PNG, "image/png")}, data={
        "category": "deposit_slip", "source_type": "daily_close_pending", "source_id": f"o-1_{today_str()}"})
    return r.json()["data"]["id"]


async def _pendapatan(db) -> int:
    """Σ kredit − debit (sen) akun pendapatan makanan di buku besar."""
    from services import gl_mapping
    akun, tot = await gl_mapping.resolve("revenue_food"), 0
    async for je in db.journal_entries.find({"status": "posted", "deleted_at": None}):
        tot += sum(ln["cr_sen"] - ln["dr_sen"] for ln in je["lines"] if ln["coa_id"] == akun)
    return tot


# ───────────────────────────── M-462 ─────────────────────────────

def test_m462_dibuka_dibalik_diisi_ulang_lalu_disahkan_orang_lain(db):
    async def go():
        o, out = await _orang(db), {}
        penyetuju_toko = await make_user(db, [*MANAJER, "finance.sales.validate"], outlet_ids=["o-1"], uid="u-dobel")
        async with client() as c:
            sid = await _tervalidasi(c, db, o)
            assert (await _hitung(c, o["toko"], 100_000, day=today_str())).status_code == 200
            r = await c.post("/api/outlet/daily-close/submit", headers=o["toko"], json={
                "outlet_id": "o-1", "date": today_str(), "deposit_slip_attachment_id": await _slip(c, o["toko"])})
            assert r.status_code == 200, r.text
            r = await _buka(c, o["fm"], sid)
            assert r.status_code == 200, r.text
            out["buka"], out["net_buka"] = r.json()["data"], await _pendapatan(db)
            out["tutup"] = [d async for d in db.daily_close_records.find({}, {"_id": 0, "status": 1, "reopened_reason": 1})]
            out["notif"] = await db.notifications.find_one({"user_id": "u-toko", "source_type": "daily_sales"})
            # toko mengisi ulang di dokumen yang sama, lalu mengajukan lagi
            ds = await _draf(c, penyetuju_toko, db, 90_000, day=today_str())
            out["draf"] = ds
            ajuan = await _ajukan(c, penyetuju_toko, ds["id"])
            out["sendiri"] = await c.post(f"/api/outlet/daily-sales/{sid}/validate", headers=penyetuju_toko)
            out["sah"], out["ajuan"] = await _sah(c, o["fin"], sid), ajuan
            out["net_sah"] = await _pendapatan(db)
            # dibuka kedua kali: kunci jurnalnya tetap tidak bentrok
            assert (await _buka(c, o["fm"], sid, "Masih salah")).status_code == 200
            out["net_buka2"] = await _pendapatan(db)
            ds = await _draf(c, o["toko"], db, 95_000, day=today_str())
            await _ajukan(c, o["toko"], sid)
            await _sah(c, o["fin"], sid)
            out["net_sah2"] = await _pendapatan(db)
            out["rinci"] = (await c.get(f"/api/outlet/daily-sales/{sid}", headers=o["fin"])).json()["data"]
        out["jurnal"] = [j async for j in db.journal_entries.find({}, {"_id": 0}).sort("created_at", 1)]
        return sid, out
    sid, o = run(go())
    b = o["buka"]
    assert (b["status"], b["reopened_reason"], b["rejected_reason"]) == ("rejected", ALASAN, ALASAN)
    assert b["journal_entry_id"] is None and o["net_buka"] == 0
    assert o["tutup"] == [{"status": "reopened", "reopened_reason": f"Penjualan dibuka kembali: {ALASAN}"}]
    assert "dibuka kembali" in o["notif"]["title"] and ALASAN in o["notif"]["body"]
    assert o["notif"]["link"] == f"/outlet/daily-sales/{sid}/edit"
    assert o["draf"]["id"] == sid and o["draf"]["reopened_reason"] == ALASAN          # alasan tetap tampil selama diperbaiki
    assert o["ajuan"]["reopened_reason"] is None and o["ajuan"]["status"] == "submitted"
    assert o["sendiri"].status_code == 403                                           # yang mengajukan tidak mengesahkan sendiri
    assert o["sah"]["status"] == "validated" and o["net_sah"] == 9_000_000
    assert o["net_buka2"] == 0 and o["net_sah2"] == 9_500_000
    asli = [j for j in o["jurnal"] if j["source_type"] == "sales"]
    balik = [j for j in o["jurnal"] if j["source_type"] == "reversal"]
    assert len(asli) == 3 and len(balik) == 2 and len({j["source_id"] for j in asli}) == 3
    assert {j["entry_date"] for j in balik} == {today_str()}                         # dibalik di tanggal yang sama
    riwayat = o["rinci"]["reopen_history"]
    assert [h["reason"] for h in riwayat] == [ALASAN, "Masih salah"]
    assert [h["grand_total"] for h in riwayat] == [100_000, 90_000] and riwayat[0]["by_name"] == "u-fm"
    assert o["rinci"]["journal_entry_id"] == asli[-1]["id"]


def test_m462_hanya_manajer_keuangan_beralasan_di_lingkupnya(db):
    async def go():
        o = await _orang(db)
        fm_lain = await make_user(db, FM, outlet_ids=["o-2"], uid="u-fm-lain")
        async with client() as c:
            sid = await _tervalidasi(c, db, o)
            out = {"toko": await _buka(c, o["toko"], sid), "staf": await _buka(c, o["fin"], sid),
                   "kosong": await _buka(c, o["fm"], sid, "   "), "toko_lain": await _buka(c, fm_lain, sid)}
            tetap = await db.daily_sales.find_one({"id": sid})
            assert (await _buka(c, o["fm"], sid)).status_code == 200
            out["lagi"] = await _buka(c, o["fm"], sid)              # sudah kembali ke toko: tidak ada lagi yang dibuka
        return out, tetap, await db.journal_entries.count_documents({"source_type": "reversal"})
    r, tetap, balik = run(go())
    assert {k: v.status_code for k, v in r.items()} == {"toko": 403, "staf": 403, "kosong": 400, "toko_lain": 403, "lagi": 409}
    assert "Alasan" in _pesan(r["kosong"]) and "sudah disahkan" in _pesan(r["lagi"])
    assert tetap["status"] == "validated" and tetap["journal_entry_id"] and not tetap.get("reopen_history")
    assert balik == 1


def test_m462_ditolak_bila_efek_turunannya_sudah_final(db):
    """Bulan tutup buku, jurnal yang sudah dicocokkan dengan bank, refund, service charge, dan insentif yang sudah diposting
    memakai angka penjualan ini → tidak dibuka diam-diam, dan pesannya menyebut sebabnya. Semua lewat jalan aslinya; yang bisa
    dibatalkan dibatalkan lagi, supaya terbukti hanya sebab itu yang menahan."""
    bulan = today_str()[:7]

    async def go():
        from services import credit_note_service
        from services._bank_recon import session as recon
        o, out = await _orang(db), {}
        satu, dua, tiga = [await make_user(db, ["*"], uid=f"u-semua-{n}") for n in (1, 2, 3)]
        fm = {"id": "u-fm", "permissions": FM}
        for toko in ("o-1", "o-2"):
            await db.employees.insert_one({"id": f"e-{toko}", "code": toko, "full_name": f"Karyawan {toko}", "outlet_id": toko,
                                           "status": "active", "deleted_at": None})
        async with client() as c:
            async def kirim(url, h, body=None):
                r = await c.post(url, headers=h, json=body or {})
                assert r.status_code == 200, (url, r.text)
                return r.json()["data"]

            async def coba(nama):
                out[nama] = await _buka(c, o["fm"], sid)

            async def insentif(toko):
                skema = await kirim("/api/hr/incentive-schemes", satu, {
                    "code": f"INS-{toko}", "name": f"Insentif {toko}", "scope_type": "outlet", "scope_id": toko,
                    "rule_type": "pct_of_sales", "rule_data": {"pct": 0.02}, "employee_ids": [f"e-{toko}"]})
                r = await kirim("/api/hr/incentive-runs/calculate", satu, {"scheme_id": skema["id"], "period": bulan})
                await kirim(f"/api/hr/incentive-runs/{r['id']}/approve", dua)
                return await kirim(f"/api/hr/incentive-runs/{r['id']}/post", tiga, {"confirm_incomplete": True})

            # penjualan yang dibayar transfer, dengan service charge
            trf = await kirim("/api/master/payment-methods", satu, {"code": "TRF", "name": "Transfer", "type": "transfer"})
            jual = {"sales_date": today_str(), "service_charge": 5_000, "tax_amount": 0, "transaction_count": 1,
                    "channels": [{"channel": "dine_in", "gross": 100_000, "discount": 0, "net": 100_000}],
                    "revenue_buckets": [{"bucket": "food", "amount": 100_000}],
                    "payment_breakdown": [{"payment_method_id": trf["id"], "amount": 105_000}]}
            sid = (await kirim("/api/outlet/daily-sales/draft", o["toko"], {"outlet_id": "o-1", **jual}))["id"]
            await _ajukan(c, o["toko"], sid)
            je_id = (await _sah(c, o["fin"], sid))["journal_entry_id"]

            await kirim(f"/api/finance/periods/{bulan}/close", satu, {"reason": "Uji"})
            await coba("tutup buku")
            await kirim(f"/api/finance/periods/{bulan}/unlock", dua, {"reason": "Uji"})

            rek = await _rekening(db, fm)
            sesi = await recon.create_session_from_rows(bank_account_id=rek, filename="mutasi.csv", user=fm, rows=[
                {"id": "r1", "date": today_str(), "description": "TRF MASUK", "amount": 105_000}])
            assert sesi["rows"][0]["match_target_id"] == je_id
            await recon.commit_session(sesi["id"], user=fm)
            await coba("bank")
            await recon.reverse_commit(sesi["id"], user=fm)
            await recon.unmatch_row(sesi["id"], "r1", user=fm)

            nota = await credit_note_service.create_note({
                "kind": "sales_refund", "daily_sales_id": sid, "amount": 10_000, "reason": "Salah pesanan", "date": today_str(),
                "refund_account_id": rek}, user=fm)
            await coba("refund")
            await credit_note_service.void_note(nota["id"], user=fm, reason="Uji")
            [bisa] = await credit_note_service.sources("sales_refund", outlet_id="o-1")
            assert bisa["id"] == sid and bisa["creditable"] > 0 and "blocked" not in bisa

            from tests.staff_days import fill_days
            await fill_days(bulan)                                            # hari kerja toko wajib diisi dulu (M-362)
            sc = await kirim("/api/hr/service-charges/calculate", satu, {"outlet_id": "o-1", "period": bulan})
            await kirim(f"/api/hr/service-charges/{sc['id']}/approve", dua)
            await kirim(f"/api/hr/service-charges/{sc['id']}/post", tiga, {"confirm_incomplete": True})
            await coba("service charge")
            await kirim(f"/api/hr/service-charges/{sc['id']}/cancel", tiga, {"reason": "Uji batal"})

            lain = (await kirim("/api/outlet/daily-sales/draft", satu, {"outlet_id": "o-2", **jual}))["id"]
            await _ajukan(c, satu, lain)
            await _sah(c, dua, lain)
            await insentif("o-2")                       # insentif toko lain tidak menahan
            tetap = await db.daily_sales.find_one({"id": sid})
            balik = await db.journal_entries.count_documents({"source_type": "reversal", "source_id": je_id})
            await coba("bersih")
            [tunggu] = await credit_note_service.sources("sales_refund", outlet_id="o-1")      # R22: disebut, bukan hilang
            assert (tunggu["id"], tunggu["creditable"]) == (sid, 0) and "sedang dibuka kembali" in tunggu["blocked"]
            await _ajukan(c, o["toko"], sid)
            await _sah(c, o["fin"], sid)
            await insentif("o-1")
            await coba("insentif")
            akhir = await db.daily_sales.find_one({"id": sid})
        return out, tetap, balik, akhir
    r, tetap, balik, akhir = run(go())
    kata = {"tutup buku": "ditutup", "bank": "rekonsiliasi", "refund": "refund", "service charge": "Service charge",
            "insentif": "Insentif"}
    for nama, isi in kata.items():
        assert r[nama].status_code in (400, 409) and isi in _pesan(r[nama]), (nama, r[nama].text)
    assert tetap["status"] == "validated" and not tetap.get("reopen_history") and balik == 0
    assert r["bersih"].status_code == 200, r["bersih"].text
    assert akhir["status"] == "validated" and len(akhir["reopen_history"]) == 1


def test_m462_bulan_tidak_bisa_ditutup_sebelum_disahkan_lagi(db):
    """Sahkan → buka lagi → tutup/kunci bulan ditolak di tiap tahap perbaikan → sahkan lagi → tutup bulan berhasil."""
    bulan = today_str()[:7]

    async def go():
        o, out = await _orang(db), {"tolak": [], "cek": []}
        bos = await make_user(db, ["finance.period.close_step", "finance.period.lock", "finance.journal_entry.read"], uid="u-bos")
        async with client() as c:
            async def cek():
                r = await c.get(f"/api/finance/periods/{bulan}/closing-checks", headers=bos)
                d = r.json()["data"]
                return next(x for x in d["checks"] if x["id"] == "daily_sales"), d["summary"]

            async def ditolak(tahap):
                out["cek"].append((tahap, await cek()))
                for aksi in ("close", "lock"):
                    out["tolak"].append(await c.post(f"/api/finance/periods/{bulan}/{aksi}", headers=bos, json={"reason": "Tutup"}))

            sid = await _tervalidasi(c, db, o)
            out["sebelum"] = await cek()
            assert (await _buka(c, o["fm"], sid)).status_code == 200
            await ditolak("rejected")
            await _draf(c, o["toko"], db, 90_000, day=today_str())
            await ditolak("draft")
            await _ajukan(c, o["toko"], sid)
            await ditolak("submitted")
            out["status"] = (await db.accounting_periods.find_one({"period": bulan}) or {}).get("status", "open")
            await _sah(c, o["fin"], sid)
            out["sesudah"] = await cek()
            out["tutup"] = await c.post(f"/api/finance/periods/{bulan}/close", headers=bos, json={"reason": "Tutup"})
        out["jurnal"] = [j async for j in db.journal_entries.find({"source_type": {"$in": ["sales", "reversal"]}})]
        return sid, out, await _pendapatan(db)

    sid, o, omzet = run(go())
    assert o["sebelum"][0]["status"] == "ok" and o["sebelum"][1]["can_close"]
    for tahap, (c, ringkas) in o["cek"]:
        assert (c["status"], c["blocker"], ringkas["can_close"], ringkas["can_lock"]) == ("fail", True, False, False), tahap
        assert f"Toko o-1 {date_label(today_str())} dibuka kembali dan belum disahkan lagi" in c["detail"], tahap
        tab = "submitted" if tahap == "submitted" else "rejected"
        assert c["fix_link"] == f"/finance/validation?status={tab}&id={sid}", tahap
    assert len(o["tolak"]) == 6
    for r in o["tolak"]:
        assert r.status_code == 400 and "Toko o-1" in _pesan(r) and date_label(today_str()) in _pesan(r), r.text
    assert o["status"] == "open"
    assert o["sesudah"][0]["status"] == "ok" and o["tutup"].status_code == 200, o["tutup"].text
    assert omzet == 9_000_000 and [j["source_type"] for j in o["jurnal"]].count("reversal") == 1
    assert len(o["jurnal"]) == 3 and all(j["total_dr_sen"] == j["total_cr_sen"] for j in o["jurnal"])


def test_m462_impor_yang_dibatalkan_tidak_menghapus_hari_yang_dibuka_kembali(db):
    """Hari dari file impor disahkan, dibuka kembali, lalu impornya dibatalkan → laporannya tetap ada dan tetap menahan tutup
    bulan; tanpa ini omzet hari itu hilang diam-diam."""
    async def go():
        from services import outlet_reads, upload_service
        from services.smart_import import service
        from tests import smart_import_samples as smp
        o = await _orang(db)
        semua = {"id": "u-semua", "email": "s@contoh.test", "permissions": ["*"], "outlet_ids": ["*"]}
        await db.outlets.update_one({"id": "o-1"}, {"$set": {"name": "The Lounge"}})
        nama, isi, _ = smp.moka_transactions()
        f = await upload_service.save_upload(file_bytes=isi, filename=nama, content_type="text/csv", user=semua, category="import")
        b = await service.create_batch(semua, attachment_id=f["id"], use_ai=False)
        await service.commit(b["id"], semua)
        ds = await db.daily_sales.find_one({"outlet_id": "o-1", "sales_date": "2026-11-20"})
        async with client() as c:
            await _ajukan(c, o["toko"], ds["id"])
            await _sah(c, o["fin"], ds["id"])
            r = await _buka(c, o["fm"], ds["id"])
            assert r.status_code == 200, r.text
        hasil = (await service.rollback(b["id"], semua))["rollback"]["days"]
        sisa = [d["sales_date"] async for d in db.daily_sales.find({"deleted_at": None})]
        return {d["date"]: d["rollback"] for d in hasil}, sisa, await outlet_reads.find_reopened_sales(month="2026-11")
    hasil, sisa, menahan = run(go())
    assert "pernah disahkan" in hasil["2026-11-20"] and "dihapus" in hasil["2026-11-21"]
    assert sisa == ["2026-11-20"] and [(m["sales_date"], m["outlet_name"]) for m in menahan] == [("2026-11-20", "The Lounge")]


async def _rekening(db, user) -> str:
    from services import cash_bank_service as cb
    return (await cb.save_account({"code": "BCA-1", "name": "BCA", "type": "bank", "bank": "BCA", "account_number": "1",
                                   "gl_account_id": (await db.chart_of_accounts.find_one({"code": "1110"}))["id"]}, user=user))["id"]


def test_m462_dua_manajer_membuka_bersamaan_jurnal_dibalik_sekali(db, monkeypatch):
    async def go():
        o = await _orang(db)
        fm2 = await make_user(db, FM, uid="u-fm2")
        async with client() as c:
            sid = await _tervalidasi(c, db, o)
            yield_db_ops(monkeypatch)
            hasil, galat = await race(_buka(c, o["fm"], sid), _buka(c, fm2, sid))   # POST /api/outlet/daily-sales/{id}/reopen
        assert not galat, galat
        ds = await db.daily_sales.find_one({"id": sid})
        kalah = next(r for r in hasil if r.status_code == 409)
        return sorted(r.status_code for r in hasil), len(ds["reopen_history"]), await db.journal_entries.count_documents(
            {"source_type": "reversal"}), await _pendapatan(db), _pesan(kalah)
    *angka, pesan = run(go())
    assert angka == [[200, 409], 1, 1, 0]
    assert pesan == "Penjualan ini baru saja dibuka pengguna lain. Muat ulang halaman."       # bukan istilah jurnal


def test_m462_daftar_validasi_terbaru_dulu_dan_bisa_disaring(db):
    """GET /api/finance/validation-queue: yang sudah disahkan terbaru dulu (di situlah tombol buka kembali), yang menunggu
    terlama dulu; disaring tanggal & toko."""
    async def go():
        o = await _orang(db)
        toko2 = await make_user(db, TOKO, outlet_ids=["o-2"], uid="u-toko2")
        async with client() as c:
            for hari in ("2026-12-10", "2026-12-12", "2026-12-11"):
                for h, outlet in ((o["toko"], "o-1"), (toko2, "o-2")):
                    ds = await _draf(c, h, db, 90_000 if (hari, outlet) == ("2026-12-11", "o-2") else 50_000, day=hari, outlet=outlet)
                    await _ajukan(c, h, ds["id"])
                    if hari != "2026-12-10" or outlet == "o-1":
                        await _sah(c, o["fin"], ds["id"])
            ds = await _draf(c, toko2, db, 50_000, day="2026-12-13", outlet="o-2")
            await _ajukan(c, toko2, ds["id"])

            async def daftar(**p):
                r = await c.get("/api/finance/validation-queue", headers=o["fin"], params=p)
                assert r.status_code == 200, r.text
                return [(d["sales_date"][-2:], d["outlet_id"]) for d in r.json()["data"]], r.json()["meta"]["total"]
            return (await daftar(status="validated"), await daftar(status="submitted"),
                    await daftar(status="validated", date_from="2026-12-11", date_to="2026-12-11", outlet_id="o-2"),
                    await daftar(status="validated", sort_by="sales_date", sort_dir="asc", per_page=2),
                    await daftar(status="validated", sort_by="grand_total", sort_dir="desc", per_page=1),
                    (await c.get("/api/finance/validation-queue", headers=o["fin"], params={"date_from": "kemarin"})).status_code)
    sah, tunggu, saring, urut_tanggal, urut_nominal, salah = run(go())
    assert sah == ([("12", "o-1"), ("12", "o-2"), ("11", "o-1"), ("11", "o-2"), ("10", "o-1")], 5)
    assert tunggu == ([("10", "o-2"), ("13", "o-2")], 2)
    assert saring == ([("11", "o-2")], 1) and salah == 422
    # uji C R12: urutan dari judul kolom berlaku untuk seluruh daftar, bukan hanya halaman yang sedang tampil
    assert urut_tanggal == ([("10", "o-1"), ("11", "o-1")], 5) and urut_nominal == ([("11", "o-2")], 5)


def test_m462_hari_tanpa_penjualan_bisa_dibuka_kembali(db):
    async def go():
        o = await _orang(db)
        async with client() as c:
            sid = await _tervalidasi(c, db, o, 0, no_sales=True, no_sales_reason="Listrik padam")
            r = await _buka(c, o["fm"], sid, "Ternyata toko buka sore hari")
            await _draf(c, o["toko"], db, 50_000, day=today_str())
            await _ajukan(c, o["toko"], sid)
            sah = await _sah(c, o["fin"], sid)
        return r, sah, await _pendapatan(db)
    r, sah, net = run(go())
    assert r.status_code == 200, r.text
    assert sah["no_sales"] is False and sah["journal_entry_id"] and net == 5_000_000


def test_m462_voucher_tetap_milik_laporan_itu_sampai_kodenya_dihapus(db):
    """Voucher sudah dipakai tamu hari itu: selama laporan diperbaiki kodenya tidak bisa dipakai lagi di kasir, dan laporan yang
    sama tetap boleh memakainya walau sudah lewat masa berlaku."""
    async def go():
        o = await _orang(db)
        await db.redemptions.insert_one({"id": "rd-1", "voucher_code": "HEMAT10", "status": "pending", "reward_name": "Hemat",
                                         "expires_at": None, "deleted_at": None, "benefit": None})
        async with client() as c:
            ds = await _draf(c, o["toko"], db, 100_000, day=today_str())
            await db.daily_sales.update_one({"id": ds["id"]}, {"$set": {"voucher_code": "HEMAT10"}})
            await _ajukan(c, o["toko"], ds["id"])
            await _sah(c, o["fin"], ds["id"])
            await db.redemptions.update_one({"id": "rd-1"}, {"$set": {"expires_at": "2026-01-01T00:00:00+00:00"}})
            assert (await _buka(c, o["fm"], ds["id"])).status_code == 200
            from services.voucher_service import validate_voucher
            lain = await validate_voucher("HEMAT10", outlet_id="o-1", sales_date=today_str())
            sama = await validate_voucher("HEMAT10", outlet_id="o-1", sales_date=today_str(), held_by=ds["id"])
            tahan = (await db.redemptions.find_one({"id": "rd-1"}))["status"]
            await _draf(c, o["toko"], db, 80_000, day=today_str())      # diisi ulang tanpa voucher
            await _ajukan(c, o["toko"], ds["id"])
            await _sah(c, o["fin"], ds["id"])
        return lain, sama, tahan, (await db.redemptions.find_one({"id": "rd-1"}))["status"]
    lain, sama, tahan, akhir = run(go())
    assert lain["valid"] is False and sama["valid"] is True
    assert tahan == "claimed" and akhir == "pending"


def test_m462_izin_sampai_ke_instalasi_baru_dan_lama(db):
    """Instalasi baru (seed produksi) dan instalasi lama (peran sudah ada tanpa izin ini) sama-sama mendapat izinnya; izin yang
    dicabut admin sesudahnya tidak dikembalikan."""
    kode = "finance.sales.reopen"

    async def go():
        from core.perms_catalog import PERMISSIONS_CATALOG
        from services.rbac_sync import ensure_rbac_grants
        baru = [r["code"] async for r in db.roles.find({"permissions": kode}, {"code": 1})]
        # instalasi lama: peran bawaan dibuat sebelum izin ini ada
        await db.roles.update_many({"code": "FINANCE_MANAGER"}, {"$pull": {"permissions": kode, "default_permissions": kode}})
        await ensure_rbac_grants()
        lama = await db.roles.find_one({"code": "FINANCE_MANAGER"})
        await db.roles.update_many({"code": "FINANCE_MANAGER"}, {"$pull": {"permissions": kode}})
        await ensure_rbac_grants()
        dicabut = await db.roles.find_one({"code": "FINANCE_MANAGER"})
        return baru, lama, dicabut, kode in {p["code"] for p in PERMISSIONS_CATALOG}
    baru, lama, dicabut, katalog = run(go())
    assert katalog and baru == ["FINANCE_MANAGER"]
    assert kode in lama["permissions"] and kode in lama["default_permissions"]
    assert kode not in dicabut["permissions"]


# ───────────────────────────── M-228 ─────────────────────────────

async def _laci(c, h, day=None) -> dict:
    r = await c.get("/api/outlet/daily-close/status", headers=h, params={"outlet_id": "o-1", "date": day or today_str()})
    assert r.status_code == 200, r.text
    return next(i for i in r.json()["data"]["items"] if i["key"] == "cash_count")


async def _tutup(c, h):
    return await c.post("/api/outlet/daily-close/submit", headers=h, json={
        "outlet_id": "o-1", "date": today_str(), "deposit_slip_attachment_id": await _slip(c, h)})


def test_m228_cocok_lalu_hari_ditutup(db):
    async def go():
        o = await _orang(db)
        async with client() as c:
            belum = await _laci(c, o["toko"])                              # penjualan belum diajukan
            dini = await _hitung(c, o["toko"], 100_000, day=today_str())
            sid = await _tervalidasi(c, db, o)
            siap = await _laci(c, o["toko"])
            tanpa = await _tutup(c, o["toko"])                             # hari tidak bisa ditutup tanpa hitungan
            r = await _hitung(c, o["toko"], 100_000, day=today_str())
            tutup = await _tutup(c, o["toko"])
            beku = await _hitung(c, o["toko"], 90_000, day=today_str(), alasan="Terlambat")
            riwayat = (await c.get("/api/outlet/daily-close", headers=o["toko"], params={"outlet_id": "o-1"})).json()["data"]
            rinci = (await c.get(f"/api/outlet/daily-sales/{sid}", headers=o["fin"])).json()["data"]
        kabar = await db.notifications.count_documents({"user_id": "u-fin", "title": {"$regex": "Selisih"}})
        return belum, dini, siap, tanpa, r, tutup, beku, riwayat, rinci, kabar, await db.daily_close_records.find_one({})
    belum, dini, siap, tanpa, r, tutup, beku, riwayat, rinci, kabar, rec = run(go())
    assert (belum["ok"], belum["status"], belum["count"]) == (False, "not_ready", None) and dini.status_code == 400
    # pembanding tidak dikirim server sebelum hitungan diisi, supaya tidak disalin
    assert (siap["ok"], siap["status"], siap["count"]) == (False, "not_counted", None) and "100.000" not in str(siap)
    assert tanpa.status_code == 400 and "Uang tunai di laci" in _pesan(tanpa)
    d = r.json()["data"]
    assert d["ok"] is True and (d["count"]["counted"], d["count"]["expected"], d["count"]["difference"]) == (100_000, 100_000, 0)
    assert tutup.status_code == 200, tutup.text
    assert beku.status_code == 400                                         # hari yang sudah ditutup tidak bisa dihitung ulang
    assert (rec["cash_counted_sen"], rec["cash_expected_sen"], rec["cash_difference_sen"]) == (10_000_000, 10_000_000, 0)
    assert rec["cash_counts"][0]["counted_cash_sen"] == 10_000_000
    assert riwayat[0]["cash_counted"] == 100_000 and riwayat[0]["cash_difference"] == 0
    assert rinci["cash_count"]["counted"] == 100_000 and rinci["cash_count"]["difference"] == 0 and kabar == 0


@pytest.mark.parametrize("nominal,kata", [(99_999, "kurang Rp 1"), (100_001, "lebih Rp 1")])
def test_m228_selisih_sekecil_apa_pun_wajib_beralasan(db, nominal, kata):
    async def go():
        o = await _orang(db)
        await make_user(db, ["finance.sales.validate"], outlet_ids=["o-2"], uid="u-fin2")
        async with client() as c:
            sid = await _tervalidasi(c, db, o)
            tanpa = (await _hitung(c, o["toko"], nominal, day=today_str())).json()["data"]
            ditolak = await _tutup(c, o["toko"])
            sebelum = await db.notifications.count_documents({"title": {"$regex": "Selisih uang laci"}})
            kosong = (await _hitung(c, o["toko"], nominal, day=today_str(), alasan="   ")).json()["data"]
            isi = (await _hitung(c, o["toko"], nominal, day=today_str(), alasan="Kembalian salah")).json()["data"]
            tutup = await _tutup(c, o["toko"])
            rinci = (await c.get(f"/api/outlet/daily-sales/{sid}", headers=o["fin"])).json()["data"]
        kabar = [n async for n in db.notifications.find({"title": {"$regex": "Selisih uang laci"}})]
        je = await db.journal_entries.count_documents({})
        return tanpa, ditolak, sebelum, kosong, isi, tutup, rinci, kabar, je, sid
    tanpa, ditolak, sebelum, kosong, isi, tutup, rinci, kabar, je, sid = run(go())
    assert (tanpa["ok"], tanpa["status"]) == (False, "needs_reason") and kata in tanpa["label"]
    assert ditolak.status_code == 400 and sebelum == 0
    assert kosong["ok"] is False and isi["ok"] is True and isi["count"]["times"] == 1        # menambah alasan ≠ menghitung ulang
    assert tutup.status_code == 200, tutup.text
    laci = rinci["cash_count"]
    assert (laci["difference"], laci["reason"], laci["counted_by_name"]) == (nominal - 100_000, "Kembalian salah", "u-toko")
    penerima = {n["user_id"] for n in kabar}
    assert "u-fin" in penerima and not {"u-fin2", "u-toko"} & penerima
    k = next(n for n in kabar if n["user_id"] == "u-fin")
    assert kata in k["body"] and "Kembalian salah" in k["body"] and sid in k["link"]
    assert je == 1                                                                          # hanya jurnal penjualan


def test_m228_hitungan_pertama_tetap_terlihat_dan_alasan_lama_tidak_berlaku_untuk_selisih_baru(db):
    async def go():
        o = await _orang(db)
        async with client() as c:
            sid = await _tervalidasi(c, db, o)
            await _hitung(c, o["toko"], 80_000, day=today_str(), alasan="Belum ketemu")
            ulang = (await _hitung(c, o["toko"], 95_000, day=today_str())).json()["data"]
            akhir = (await _hitung(c, o["toko"], 100_000, day=today_str())).json()["data"]
            rinci = (await c.get(f"/api/outlet/daily-sales/{sid}", headers=o["fin"])).json()["data"]
        return ulang, akhir, rinci["cash_count"]
    ulang, akhir, laci = run(go())
    assert ulang["ok"] is False and ulang["count"]["reason"] is None
    assert akhir["ok"] is True and laci["times"] == 3
    assert [(h["counted"], h["difference"], h["reason"]) for h in laci["history"]] == [
        (80_000, -20_000, "Belum ketemu"), (95_000, -5_000, None)]


def test_m228_uang_muka_dan_belanja_tunai_ikut_dihitung_dan_dijelaskan(db):
    async def go():
        from services._reservation import deposit
        o, hari = await _orang(db), today_str()
        for rid, metode in (("rs-1", "cash"), ("rs-2", "qris"), ("rs-3", "cash")):
            await db.reservations.insert_one({"id": rid, "outlet_id": "o-1", "status": "confirmed", "customer_name": "Tamu",
                                              "reservation_date": hari, "deposit_status": "pending", "deposit_amount": 50_000,
                                              "deposit_amount_sen": 5_000_000, "dp_payment_method": metode, "deleted_at": None})
            await deposit.receive_deposit(rid, user_id="u-toko", received_date=hari)
        await deposit.refund_deposit("rs-3", user_id="u-toko", refund_date=hari)
        tunai = (await db.payment_methods.find_one({"code": "CASH"}))["id"]
        kecil = (await db.payment_methods.find_one({"code": "PETTY"}) or {}).get("id")
        toko = await make_user(db, [*MANAJER, "outlet.urgent_purchase.create"], outlet_ids=["o-1"], uid="u-beli")
        async with client() as c:
            for pm, nilai in ((tunai, 15_000), (None, 5_000), *(((kecil, 7_000),) if kecil else ())):
                r = await c.post("/api/outlet/urgent-purchases", headers=toko, json={
                    "outlet_id": "o-1", "purchase_date": hari, "payment_method_id": pm, "vendor_text": "Warung",
                    "items": [{"name": "Es", "qty": 1, "unit": "pcs", "cost": nilai, "total": nilai}]})
                assert r.status_code == 200, r.text
            await _tervalidasi(c, db, o)
            return (await _hitung(c, o["toko"], 130_000, day=hari)).json()["data"]
    d = run(go())
    assert {b["key"]: b["amount"] for b in d["count"]["breakdown"]} == {
        "sales": 100_000, "deposit_in": 100_000, "deposit_out": -50_000, "urgent": -20_000}
    assert d["count"]["expected"] == 130_000 and d["ok"] is True


def test_m228_penjualan_diperbaiki_sesudah_dihitung_selisihnya_dihitung_ulang(db):
    async def go():
        o = await _orang(db)
        async with client() as c:
            sid = await _tervalidasi(c, db, o)
            await _hitung(c, o["toko"], 90_000, day=today_str(), alasan="Salah kembalian")
            await _buka(c, o["fm"], sid)
            await _draf(c, o["toko"], db, 95_000, day=today_str())
            await _ajukan(c, o["toko"], sid)
            beda = await _laci(c, o["toko"])
            await _sah(c, o["fin"], sid)
            await _buka(c, o["fm"], sid)
            await _draf(c, o["toko"], db, 90_000, day=today_str())
            await _ajukan(c, o["toko"], sid)
            return beda, await _laci(c, o["toko"])
    beda, pas = run(go())
    assert beda["ok"] is False and beda["count"]["difference"] == -5_000      # alasan lama untuk selisih lain tidak berlaku
    assert pas["ok"] is True and pas["count"]["difference"] == 0


def test_m228_daftar_validasi_memakai_selisih_yang_sama_dengan_rincian(db):
    """Toko menghitung laci, Finance menolak, toko mengubah tunainya lalu mengajukan lagi: daftar Sales Validation tidak lagi
    menampilkan selisih & alasan lama. Hari yang sudah ditutup memakai angka yang dibekukan, seperti rinciannya."""
    async def go():
        o, out = await _orang(db), []
        async with client() as c:
            async def lihat(sid):
                r = await c.get("/api/finance/validation-queue", headers=o["fin"], params={"date_from": today_str()})
                assert r.status_code == 200, r.text
                baris = next(d for d in r.json()["data"] if d["id"] == sid)
                rinci = (await c.get(f"/api/outlet/daily-sales/{sid}", headers=o["fin"])).json()["data"]
                out.append((baris, rinci["cash_count"]))
            sid = (await _draf(c, o["toko"], db, 100_000, day=today_str()))["id"]
            await _ajukan(c, o["toko"], sid)
            await lihat(sid)                                                            # belum dihitung
            await _hitung(c, o["toko"], 50_000, day=today_str(), alasan="Salah memberi kembalian")
            await lihat(sid)
            r = await c.post(f"/api/outlet/daily-sales/{sid}/reject", headers=o["fin"], json={"reason": "Tunai kurang satu nota"})
            assert r.status_code == 200, r.text
            await _draf(c, o["toko"], db, 200_000, day=today_str())
            await _ajukan(c, o["toko"], sid)
            await lihat(sid)                                                            # tunai berubah sesudah dihitung
            await _hitung(c, o["toko"], 199_000, day=today_str(), alasan="Kembalian")
            await _sah(c, o["fin"], sid)
            assert (await _tutup(c, o["toko"])).status_code == 200
            await lihat(sid)                                                            # hari sudah ditutup
        return out
    belum, hitung, ubah, tutup = run(go())
    for baris, rinci in (belum, hitung, ubah, tutup):
        assert baris["cash_count"] == rinci
        assert "cash_difference" not in baris                                           # angka saat menghitung tidak ikut dikirim
    assert belum[1] is None
    assert [(r["difference"], r["reason"]) for _b, r in (hitung, ubah, tutup)] == [
        (-50_000, "Salah memberi kembalian"), (-150_000, None), (-1_000, "Kembalian")]


def test_m228_beberapa_laci_dan_uang_modal_siap_untuk_aplikasi_kasir(db):
    async def go():
        o = await _orang(db)
        async with client() as c:
            await _tervalidasi(c, db, o)
            r = await c.post("/api/outlet/daily-close/cash-count", headers=o["toko"], json={
                "outlet_id": "o-1", "date": today_str(), "cash_counts": [
                    {"counted_cash": 260_000, "opening_float": 200_000, "shift_id": "sh-1", "terminal_id": "t-1", "label": "Pagi"},
                    {"counted_cash": 40_000, "shift_id": "sh-2", "terminal_id": "t-1", "label": "Malam"}]})
        return r.json()["data"], await db.daily_sales.find_one({})
    d, ds = run(go())
    assert d["ok"] is True and d["count"]["counted"] == 100_000
    assert [(x["shift_id"], x["counted_cash_sen"], x["opening_float_sen"]) for x in ds["cash_counts"]] == [
        ("sh-1", 26_000_000, 20_000_000), ("sh-2", 4_000_000, 0)]


def test_m228_hanya_pemegang_izin_di_tokonya(db):
    async def go():
        o = await _orang(db)
        staf = await make_user(db, TOKO, outlet_ids=["o-1"])
        lain = await make_user(db, MANAJER, outlet_ids=["o-2"])
        async with client() as c:
            await _tervalidasi(c, db, o)
            kode = [(await _hitung(c, h, 100_000, day=today_str())).status_code for h in (staf, lain)]
            minus = (await _hitung(c, o["toko"], -1, day=today_str())).status_code
        return kode, minus, (await db.daily_sales.find_one({})).get("cash_counted_sen")
    kode, minus, tersimpan = run(go())
    assert kode == [403, 403] and minus == 422 and tersimpan is None


def test_m228_dua_orang_menghitung_bersamaan_satu_yang_tersimpan(db, monkeypatch):
    async def go():
        o = await _orang(db)
        dua = await make_user(db, MANAJER, outlet_ids=["o-1"], uid="u-toko2")
        async with client() as c:
            await _tervalidasi(c, db, o)
            yield_db_ops(monkeypatch)
            hasil, galat = await race(                                     # POST /api/outlet/daily-close/cash-count
                _hitung(c, o["toko"], 90_000, day=today_str(), alasan="A"), _hitung(c, dua, 95_000, day=today_str(), alasan="B"))
        assert not galat, galat
        ds = await db.daily_sales.find_one({})
        return hasil, ds, await db.notifications.count_documents({"user_id": "u-fin", "title": {"$regex": "Selisih uang laci"}})
    hasil, ds, kabar = run(go())
    assert sorted(r.status_code for r in hasil) == [200, 409]
    menang = next(r for r in hasil if r.status_code == 200).json()["data"]["count"]
    assert ds["cash_counted"] == menang["counted"] and not ds.get("cash_count_history") and kabar == 1


def test_m228_hari_tanpa_penjualan_tidak_perlu_menghitung(db):
    async def go():
        o = await _orang(db)
        async with client() as c:
            await _tervalidasi(c, db, o, 0, no_sales=True, no_sales_reason="Listrik padam")
            laci = await _laci(c, o["toko"])
            r = await c.post("/api/outlet/daily-close/submit", headers=o["toko"], json={"outlet_id": "o-1", "date": today_str()})
        return laci, r
    laci, r = run(go())
    assert laci["ok"] is True and laci["required"] is False and r.status_code == 200, r.text
