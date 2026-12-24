"""Uji layar putaran kedua (paket S): celah yang tersisa sesudah paket O–R, tanpa jaringan.

Aset yang jurnal perolehannya masih menunggu, jatah jurnal rekonsiliasi & akun GL rekening saat dua layar bersamaan,
template pembayaran di-Apply dua kali, impor Excel (kode kembar, field yang dibaca layar), reservasi sebelum harinya,
laba kotor = Laba Rugi, AP Aging tanggal lampau, dan kategori belanja ke akun kas. Data lewat produsen asli.
"""
import pytest

from core.exceptions import ConflictError, ValidationError
from tests.race import race, yield_db_ops
from tests.test_uat_c import app, call, db, run  # noqa: F401 (fixture)


def _msg(r) -> str:
    return ((r.json().get("errors") or [{}])[0]).get("message") or ""


# ───────────────────────────── aset menunggu jurnal perolehan ─────────────────────────────

def test_aset_yang_perolehannya_menunggu_tidak_bisa_disusutkan_dilepas_atau_direvaluasi(app, db):
    from services import fixed_asset_service as fa
    from tests.test_p3_journal_asset_controls import MGR, STAFF, _base, _period, _today

    async def go():
        coa = await _base(db)
        tunggu = await fa.create_asset({"name": "Mesin", "category": "MACH", "purchase_date": f"{_period(1)}-05",
                                        "purchase_cost": 12_000_000, "useful_life_years": 5, "acquisition_method": "paid",
                                        "acquisition_credit_id": coa["1110"]}, user_id=STAFF["id"], user=STAFF)
        siap = await fa.create_asset({"name": "Meja", "category": "FURN", "purchase_date": f"{_period(1)}-05",
                                      "purchase_cost": 6_000_000, "useful_life_years": 5}, user_id=MGR["id"])
        assert tunggu["acquisition_request_id"] and not tunggu.get("acquisition_je_id")
        for aksi in (fa.post_depreciation(tunggu["id"], _period(0), user_id=MGR["id"]),
                     fa.dispose_asset(tunggu["id"], {"disposal_date": _today(), "disposal_proceeds": 1}, user_id=MGR["id"]),
                     fa.revalue_asset(tunggu["id"], {"revaluation_date": _today(), "new_fair_value": 1}, user_id=MGR["id"])):
            with pytest.raises(ConflictError) as e:
                await aksi
            assert e.value.code == "ASSET_ACQUISITION_SUBMITTED"
        satu = await fa.post_all_depreciation(_period(0), user_id=MGR["id"])
        dua = await fa.post_all_depreciation(_period(0), user_id=MGR["id"])
        status = await fa.depreciation_status(_period(0))
        # sesudah orang lain memposting, aset itu ikut seperti biasa
        r = await call(app, "POST", f"/api/finance/journals/requests/{tunggu['acquisition_request_id']}/post", {}, user=MGR)
        assert r.status_code == 200, r.text
        tiga = await fa.post_all_depreciation(_period(0), user_id=MGR["id"])
        return siap, satu, dua, status, tiga

    _, satu, dua, status, tiga = run(go())
    pilih = lambda o: {k: o[k] for k in ("posted", "already_posted", "waiting_acquisition")}   # noqa: E731
    assert pilih(satu) == {"posted": 1, "already_posted": 0, "waiting_acquisition": 1}
    assert pilih(dua) == {"posted": 0, "already_posted": 1, "waiting_acquisition": 1}
    assert (status["waiting_acquisition"], status["due"], status["pending"]) == (1, 1, 0)      # tidak menahan tutup buku
    assert pilih(tiga) == {"posted": 1, "already_posted": 1, "waiting_acquisition": 0}


def test_penyusutan_bulan_depan_ditolak_dan_jurnalnya_tidak_mendahului_tanggal_beli(db):
    from core.clock import shift_period
    from services import fixed_asset_service as fa
    from tests.test_p3_journal_asset_controls import MGR, _base, _period

    async def go():
        await _base(db)
        beli = f"{_period(1)}-17"
        a = await fa.create_asset({"name": "Meja", "category": "FURN", "purchase_date": beli, "purchase_cost": 6_000_000,
                                   "useful_life_years": 5}, user_id=MGR["id"])
        for aksi in (fa.post_depreciation(a["id"], shift_period(_period(0), 1), user_id=MGR["id"]),
                     fa.post_all_depreciation(shift_period(_period(0), 1), user_id=MGR["id"])):
            with pytest.raises(ValidationError) as e:
                await aksi
            assert e.value.code == "PERIOD_IN_FUTURE"
        assert await fa.post_depreciation(a["id"], _period(2), user_id=MGR["id"]) is None      # bulan sebelum dibeli
        await fa.post_depreciation(a["id"], _period(1), user_id=MGR["id"])
        je = await db.journal_entries.find_one({"source_type": fa.SOURCE_DEP})
        assert je["entry_date"] == beli
    run(go())


# ───────────────────────────── dua layar bersamaan ─────────────────────────────

def test_jatah_harian_jurnal_rekonsiliasi_berlaku_untuk_dua_sesi_yang_dibukukan_bersamaan(db, monkeypatch):
    """Uji layar: dua sesi dibukukan bersamaan → Rp 999.880 langsung, padahal batasnya Rp 500.000 sehari per orang."""
    from services._bank_recon.session import create_session_from_rows
    from services.ai_finance import recon
    from tests.test_uat_c import MGR, _recon, _today

    async def go():
        biaya = [(f"BIAYA ADM {i}", -100_000) for i in range(4)]
        _, s1, a1 = await _recon(db, biaya)
        s2 = await create_session_from_rows(bank_account_id=s1["bank_account_id"], filename="mutasi-2.csv", user=MGR, rows=[
            {"id": f"x{i}", "date": _today(), "description": f"BIAYA ADM LAIN {i}", "amount": -100_000} for i in range(4)])
        a2 = await recon.analyze(s2["id"], MGR, use_ai=False)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*[recon.apply(s["id"], MGR, row_ids=[r["row_id"] for r in a["rows"]], analysis_id=a["analysis_id"])
                                for s, a in ((s1, a1), (s2, a2))])
        assert not errs, errs
        langsung = [x async for x in db.journal_entries.find({"status": "posted", "created_by": MGR["id"]})]
        diajukan = await db.manual_journal_requests.count_documents({"status": "submitted"})
        return len(langsung), diajukan

    langsung, diajukan = run(go())
    assert langsung == 5 and langsung + diajukan == 8


def test_dua_rekening_yang_disimpan_bersamaan_tidak_berbagi_akun_gl(db, monkeypatch):
    from services import cash_bank_service as cb, master_service as ms
    from tests.test_p3_journal_asset_controls import ALL, _base

    async def go():
        coa = await _base(db)
        await db.bank_accounts.update_many({}, {"$set": {"deleted_at": "2026-01-01"}})
        body = {"name": "Rekening", "bank": "BCA", "account_number": "1", "gl_account_id": coa["1110"], "active": True}
        yield_db_ops(monkeypatch)
        ok, errs = await race(cb.save_account({**body, "code": "A", "type": "bank"}, user=ALL),
                              cb.save_account({**body, "code": "B", "type": "bank"}, user=ALL),
                              ms.insert_record("bank_accounts", {**body, "code": "C"}, user_id=ALL["id"], uniq="code"))
        return len(ok), errs, await db.bank_accounts.count_documents({"gl_account_id": coa["1110"], "deleted_at": None})

    ok, errs, n = run(go())
    assert (ok, n) == (1, 1) and len(errs) == 2 and all(isinstance(e, (ConflictError, ValidationError)) for e in errs), errs


def test_template_yang_sudah_di_apply_bulan_ini_harus_disengaja(db, monkeypatch):
    from services._finance import payment_run_templates as prt
    from tests import test_p3_money_f2 as f2

    async def go():
        ctx = await f2._base(db)
        t = await prt.create_template({"name": "Sewa", "bank_account_id": ctx["bank"]["id"], "schedule_day": 5, "items": [
            {"payee_type": "other", "payee_name": "PLN", "amount": 300_000, "description": "Listrik",
             "gl_debit_id": ctx["coa"]["5304"]}]}, user=f2.A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*[prt.apply_template(t["id"], {"payment_date": "2026-12-05"}, user=f2.A) for _ in range(2)])
        lagi = await prt.apply_template(t["id"], {"payment_date": "2026-12-20", "again": True}, user=f2.A)
        januari = await prt.apply_template(t["id"], {"payment_date": "2027-01-05"}, user=f2.A)
        return ok, errs, lagi, januari, await db.payment_requests.count_documents({"template_id": t["id"]})

    ok, errs, lagi, januari, n = run(go())
    [e] = errs
    assert len(ok) == 1 and e.code == "TEMPLATE_ALREADY_APPLIED" and "Des 2026" in str(e) and ok[0]["pr_doc_nos"][0] in str(e)
    assert lagi["pr_ids"] and januari["pr_ids"] and n == 3


# ───────────────────────────── impor Excel ─────────────────────────────

def test_kode_kembar_dalam_satu_berkas_ditolak_dengan_nomor_barisnya():
    from services import excel_import_service as x
    from tests.test_uat_r import _isi_template
    out = x.parse_excel("vendors", _isi_template("vendors", [{"code": "V1", "name": "PT A"}, {"code": "V2", "name": "PT B"},
                                                             {"code": "V1", "name": "PT C"}], contoh=False))
    assert [r["code"] for r in out["valid_rows"]] == ["V2"]
    assert [(r["row_num"], r["errors"]) for r in out["invalid_rows"]] == [
        (2, ["Vendor Code V1 dipakai juga di baris 4. Satu kode hanya boleh untuk satu baris."]),
        (4, ["Vendor Code V1 dipakai juga di baris 2. Satu kode hanya boleh untuk satu baris."])]


def test_berkas_bukan_excel_dijelaskan_dalam_bahasa_indonesia():
    from services import excel_import_service as x
    with pytest.raises(ValidationError, match="tidak bisa dibaca sebagai Excel"):
        x.parse_excel("vendors", b"ini bukan excel")


def test_hasil_impor_tampil_lengkap_di_layar_yang_memakainya(db):
    """Vendor hasil impor dulu tampak nonaktif tanpa termin; item tanpa satuan & kategori; pelanggan tidak muncul di AR."""
    from services import excel_import_service as x
    from services._ar.customer import list_customers
    from services._inventory.valuation import record_movements

    async def go():
        await db.categories.insert_one({"id": "k-1", "code": "BAR", "name": "Bahan Bar", "deleted_at": None})
        async def impor(jenis, rows):
            return await x.commit_import(jenis, rows, "u-1", list(range(2, 2 + len(rows))))
        # V1 hasil impor versi lama (tanpa `active`): impor ulang membetulkannya
        await db.vendors.insert_one({"id": "v-lama", "code": "V1", "name": "PT Lama", "deleted_at": None})
        await impor("vendors", [{"code": "V1", "name": "PT Lama", "contact_person": "Bu Ani", "payment_terms_days": "45"}])
        brg = {"code": "I1", "name": "Gula", "category": "bahan bar", "unit": "kg", "min_stock": "7"}
        r = await impor("items", [brg, {"code": "I2", "name": "Es", "category": "Tidak Ada", "unit": "pcs"}])
        await impor("customers", [{"code": "C1", "name": "PT Pelanggan", "payment_terms_days": "21"}])
        gula = await db.items.find_one({"code": "I1"})
        await record_movements([{"item_id": gula["id"], "outlet_id": "o-1", "qty": 5, "unit_cost": 10_000,
                                 "movement_type": "receipt", "movement_date": "2026-12-01"}])
        satuan = await impor("items", [{**brg, "unit": "gram"}])
        return (await db.vendors.find_one({"code": "V1"}), r, gula, await db.items.find_one({"code": "I2"}),
                await list_customers(), satuan, await db.items.find_one({"code": "I1"}))

    v, r, gula, es, pelanggan, satuan, tetap = run(go())
    assert v["id"] == "v-lama" and v["active"] and v["contact_name"] == "Bu Ani" and v["default_payment_terms_days"] == 45
    assert gula["active"] and (gula["unit_default"], gula["category_id"], gula["par_level"]) == ("kg", "k-1", 7)
    assert not es.get("category_id") and [w["row_num"] for w in r["warnings"]] == [3] and "Tidak Ada" in r["warnings"][0]["message"]
    assert [(c["name"], c["credit_terms_days"]) for c in pelanggan] == [("PT Pelanggan", 21)]
    assert satuan["skipped"] == 1 and "mutasi stok dalam satuan 'kg'" in satuan["errors"][0]["error"] and tetap["unit_default"] == "kg"


def test_pratinjau_karyawan_menandai_kode_toko_yang_tidak_ada(db):
    from services import excel_import_service as x
    from tests.test_uat_r import _isi_template, _staf

    async def go():
        await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko 1", "deleted_at": None})
        return await x.preview_file("employees", _isi_template("employees", [_staf(1), _staf(2, outlet_code="ZZZ")], contoh=False))

    out = run(go())
    assert out["summary"] == {"valid": 1, "invalid": 1} and "ZZZ" in out["invalid_rows"][0]["errors"][0]


# ───────────────────────────── reservasi ─────────────────────────────

def test_selesai_baru_bisa_pada_harinya_dan_reservasi_dicari_dengan_id_atau_nomor_bertanda(db):
    from core.clock import days_ago_str
    from services._reservation.crud import create_reservation, list_reservations
    from services._reservation.status import update_status

    async def go():
        await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko 1", "active": True, "deleted_at": None})
        r = await create_reservation({"outlet_id": "o-1", "reservation_date": days_ago_str(-3), "reservation_time": "19:00",
                                         "pax": 2, "customer_name": "Tamu", "customer_phone": "081277770001"}, created_by="u-1")
        await update_status(r["id"], "confirmed", user_id="u-1")
        with pytest.raises(ValidationError, match="Selesai baru bisa dicatat pada hari itu"):
            await update_status(r["id"], "completed", user_id="u-1")
        kode = r["id"][-8:].upper()
        cari = [len((await list_reservations(search=s))[0]) for s in (kode, f"#{kode}", "0812-7777-0001", "+62 812 7777 0001",
                                                                        "Tamu", "ffffffff-tidak-ada")]
        return cari
    assert run(go()) == [1, 1, 1, 1, 1, 0]


# ───────────────────────────── angka laporan ─────────────────────────────

def test_laba_kotor_perbandingan_sama_dengan_laba_rugi(db):
    """Dulu penjualan kotor laporan harian (dengan pajak & service charge) dikurangi HPP."""
    from services._finance.reports import profit_loss
    from services._reports_analytics.comparatives import comparatives
    from tests.test_p3_journal_asset_controls import ALL, _base, _period, _today
    from services._finance.journals import post_manual_journal

    async def go():
        coa = await _base(db)
        rev = (await db.chart_of_accounts.find_one({"type": "revenue", "is_postable": True}))["id"]
        hpp = (await db.chart_of_accounts.find_one({"type": "cogs", "is_postable": True}))["id"]
        await post_manual_journal({"entry_date": _today(), "description": "uji", "lines": [
            {"coa_id": coa["1101"], "dr": 700_000}, {"coa_id": hpp, "dr": 300_000}, {"coa_id": rev, "cr": 1_000_000}]},
            user=ALL, sod_exempt="uji")
        pl = await profit_loss(period=_period(0))
        return await comparatives(metric="gross_profit", period=_period(0)), pl["revenue"]["total"] - pl["cogs"]["total"]

    cmp, laba = run(go())
    assert cmp["current"] == laba == 700_000


def test_perbandingan_memuat_pendapatan_pusat_bila_pembacanya_melihat_semua_toko(app, db):
    """Uji layar: Finance Manager dengan semua brand tercentang kehilangan pendapatan Pusat (tanpa brand) di Period Compare."""
    from services._finance.journals import post_manual_journal
    from tests.test_p3_journal_asset_controls import ALL, OWNER, _base, _period, _today

    async def go():
        coa = await _base(db)
        await db.brands.insert_many([{"id": b, "code": b, "name": b, "active": True, "deleted_at": None} for b in ("b-1", "b-2")])
        await db.outlets.insert_many([{"id": f"o-{i}", "code": f"T{i}", "name": f"Toko {i}", "brand_id": f"b-{i}", "active": True,
                                       "status": "active", "deleted_at": None} for i in (1, 2)])
        rev = (await db.chart_of_accounts.find_one({"type": "revenue", "is_postable": True}))["id"]
        for toko, nominal in ((None, 500_000), ("o-1", 200_000), ("o-2", 300_000)):
            await post_manual_journal({"entry_date": _today(), "description": "uji", "outlet_id": toko, "lines": [
                {"coa_id": coa["1101"], "dr": nominal}, {"coa_id": rev, "cr": nominal}]}, user=ALL, sod_exempt="uji")
        await db.roles.update_one({"id": OWNER["role_ids"][0]}, {"$set": {"permissions": ["finance.report.profit_loss"]}})
        out = []
        for brands in (["b-1", "b-2"], ["b-1"]):
            await db.users.update_one({"id": OWNER["id"]}, {"$set": {"outlet_ids": ["o-1", "o-2"], "brand_ids": brands}})
            r = await call(app, "GET", f"/api/reports/comparatives?metric=gross_profit&period={_period(0)}", user=OWNER)
            assert r.status_code == 200, r.text
            out.append(r.json()["data"]["current"])
        return out
    assert run(go()) == [1_000_000, 200_000]


def test_ap_aging_tanggal_lampau_tanpa_invoice_sesudahnya_dan_dengan_yang_dibayar_kemudian(db):
    """Dulu "Per tanggal" hanya menggeser umur: invoice yang belum ada ikut, yang sudah dibayar sekarang tidak terhitung."""
    from core.clock import days_ago_str
    from services._finance.ap import ap_aging
    from services._finance.ap_settlement import apply_gr_payment
    from services._finance.reads import ap_balances_as_of_sen
    from tests.test_uat_f import _base, _gr

    async def go():
        await _base(db)
        gr = await _gr(db)
        await db.ap_ledgers.update_one({"gr_id": gr["id"]}, {"$set": {"invoice_date": days_ago_str(20)}})
        await apply_gr_payment(db, gr_id=gr["id"], amount=50_000, payment_id="pay-1", payment_date=days_ago_str(5))
        out = {}
        for hari in (30, 10, 0):
            d = days_ago_str(hari)
            out[hari] = (await ap_aging(as_of=d))["grand_total"], (await ap_balances_as_of_sen([d]))[d] / 100
        return out
    assert run(go()) == {30: (0, 0), 10: (120_000, 120_000), 0: (70_000, 70_000)}


@pytest.mark.parametrize("kode,boleh", [("1102", False), ("1110", False), ("1120", False), ("5304", True)])
def test_kategori_belanja_tidak_boleh_ke_akun_uang(app, db, kode, boleh):
    """Urgent Purchase kategori berakun kas kecil dulu membukukan debit dan kredit 1102: bebannya tidak pernah ada."""
    from tests.test_p3_journal_asset_controls import ALL, _base

    async def go():
        coa = await _base(db)
        return await call(app, "POST", "/api/master/categories", {"code": "UJI", "name": "Uji", "type": "expense",
                                                                  "gl_account_id": coa[kode], "active": True}, user=ALL)
    r = run(go())
    assert (r.status_code == 200) == boleh, r.text
    assert boleh or "dipakai sebagai akun" in _msg(r)
