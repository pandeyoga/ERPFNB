"""Keputusan pemilik 2026-12-25, paket T bagian 1 — hari kerja toko (tanpa jaringan).

- M-462: manajer keuangan membuka kembali penjualan yang sudah disahkan selama bulannya belum ditutup. Alasan wajib, jurnal
  dibalik otomatis, toko mengisi ulang dan mengajukan lagi, orang lain mengesahkan.
- M-228: uang tunai di laci dihitung saat tutup hari dan dibandingkan dengan penjualan tunai; selisih wajib beralasan.
"""
import pytest

from core.clock import today_str
from tests.inprocess_api import client, fresh_db, make_user, run
from tests.race import race, yield_db_ops
from tests.test_uat_a import PNG, TOKO, _draf, _pesan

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
    memakai angka penjualan ini → tidak dibuka diam-diam, dan pesannya menyebut sebabnya."""
    bulan = today_str()[:7]

    async def go():
        o, out = await _orang(db), {}
        async with client() as c:
            sid = await _tervalidasi(c, db, o)
            je_id = (await db.daily_sales.find_one({"id": sid}))["journal_entry_id"]

            async def coba(nama):
                out[nama] = await _buka(c, o["fm"], sid)

            await db.accounting_periods.update_one({"period": bulan}, {"$set": {"status": "closed"}}, upsert=True)
            await coba("tutup buku")
            await db.accounting_periods.update_one({"period": bulan}, {"$set": {"status": "open"}})
            await db.journal_entries.update_one({"id": je_id}, {"$set": {"reconciled_at": "2026-12-01T00:00:00+00:00"}})
            await coba("bank")
            await db.journal_entries.update_one({"id": je_id}, {"$set": {"reconciled_at": None}})

            from services import credit_note_service
            fm = {"id": "u-fm", "permissions": FM}
            nota = await credit_note_service.create_note({
                "kind": "sales_refund", "daily_sales_id": sid, "amount": 10_000, "reason": "Salah pesanan", "date": today_str(),
                "refund_account_id": await _rekening(db, fm)}, user=fm)
            await coba("refund")
            await db.credit_notes.update_one({"id": nota["id"]}, {"$set": {"status": "void"}})

            await db.service_charge_periods.insert_one({"id": "sc-1", "period": bulan, "outlet_id": "o-1", "status": "posted",
                                                        "deleted_at": None})
            await coba("service charge")
            await db.service_charge_periods.update_one({"id": "sc-1"}, {"$set": {"status": "cancelled"}})
            await db.incentive_runs.insert_one({"id": "in-1", "period": bulan, "outlet_id": "o-1", "scheme_id": "s-1",
                                                "doc_no": "INC-1", "status": "posted", "deleted_at": None})
            await coba("insentif")
            await db.incentive_runs.update_one({"id": "in-1"}, {"$set": {"outlet_id": "o-2"}})      # toko lain: tidak menahan
            tetap = await db.daily_sales.find_one({"id": sid})
            balik = await db.journal_entries.count_documents({"source_type": "reversal"})
            await coba("bersih")
        return out, tetap, balik
    r, tetap, balik = run(go())
    kata = {"tutup buku": "ditutup", "bank": "rekonsiliasi", "refund": "refund", "service charge": "Service charge",
            "insentif": "Insentif"}
    for nama, isi in kata.items():
        assert r[nama].status_code in (400, 409) and isi in _pesan(r[nama]), (nama, r[nama].text)
    assert tetap["status"] == "validated" and balik == 0
    assert r["bersih"].status_code == 200, r["bersih"].text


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
        return sorted(r.status_code for r in hasil), len(ds["reopen_history"]), await db.journal_entries.count_documents(
            {"source_type": "reversal"}), await _pendapatan(db)
    assert run(go()) == ([200, 409], 1, 1, 0)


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
