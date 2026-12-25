"""P1-1 pajak keluaran (audit data 2026-12-12 L-13 / L-14; asal E-19, E-41, A1-08, A1-22, A1-25, R4-26, H-14, KP-01).

Dulu: PPN invoice AR = 12 % × harga penuh per baris (tanpa DPP nilai lain 11/12, dibulatkan sen per baris); tarif dari
setelan lepas tanpa status PKP; e-Faktur membuat nomor faktur sendiri (urutan system_settings) & "faktur" ke KONSUMEN AKHIR
untuk penjualan toko, CSV bertarif 12 % tetap & memotong desimal; e-Bupot hanya PPh 23 dengan kode objek pajak karangan,
NPWP palsu, nomor bukti potong berubah tiap ekspor. Kini: Profil Pajak entitas (PKP/non-PKP berlaku-tanggal) + SATU
fungsi hitung bersumber (`services/tax_rules_id.py`), dokumen Faktur Pajak per invoice, berkas XML Coretax, NSFP dicatat
dari DJP, e-Bupot PPh 23 & 4(2) dengan identitas tervalidasi dan rujukan persisten.
Tes kontrak: data dibuat lewat produsen asli (installer produksi, `create_invoice`/`mark_sent`, payment create → submit →
approve → mark-paid), lalu konsumen (e-Faktur, e-Bupot, kueri audit E-19/E-41) diperiksa. Angka hitung = contoh resmi.
"""
import asyncio
import importlib.util
import os
import xml.etree.ElementTree as ET
from decimal import Decimal

import mongomock
import mongomock_motor
import pytest

from core import db as core_db

FM = {"id": "u-fm", "email": "fm@contoh.com", "full_name": "Finance", "outlet_ids": ["*"], "role_ids": [],
      "permissions": ["*"]}
NPWP_ENTITAS = "0012345678901000"          # 16 digit (format PMK 112/2022), bukan NPWP nyata
NPWP_PEMBELI = "0098765432109000"


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1_output_tax"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


async def _setup(db, *, profile: dict | None = None):
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    # P2-5 / L-42: FM membuat & menerbitkan invoice sendiri (usaha kecil) → peran berizin eksplisit pengecualian SoD
    await db.roles.insert_one({"id": "r-fm-solo", "code": "UJI_FM_SOLO", "permissions": ["finance.sod.override"],
                               "deleted_at": None})
    await db.users.insert_one({**FM, "permissions": None, "role_ids": ["r-fm-solo"], "status": "active",
                               "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=FM)
    if profile is not None:
        from services import tax_profile_service as tps
        await tps.save_version({"effective_from": "2025-01-01", "npwp": NPWP_ENTITAS, "pkp_name": "PT Contoh Rasa",
                                "pkp_address": "Jl. Contoh 1, Jakarta", **profile}, user=FM)
    return coa, bank


async def _customer(**kw):
    from services._ar.customer import create_customer
    return await create_customer({"name": "PT Katering Pembeli", "address": "Jl. Pembeli 2, Bandung", **kw},
                                 user_id=FM["id"])


def _line(amount=1_000_000, **kw):
    return {"description": "Paket katering", "qty": 1, "unit_price": amount, "include_ppn": True, **kw}


# ── L-13: hitung PPN — contoh resmi & pembulatan ─────────────────────────────────────────────────────────────────
def test_dpp_nilai_lain_matches_official_worked_examples():
    """PER-1/PJ/2025 & PMK 131/2024: 12 jt → DPP nilai lain 11 jt → PPN 1,32 jt (kode 04); 1 jt → PPN 110.000."""
    from services import tax_rules_id as rules
    assert len(rules.WORKED_EXAMPLES) >= 2
    for ex in rules.WORKED_EXAMPLES:
        calc = rules.compute_ppn_document([ex["harga_jual"]], rules.ppn_terms(ex["tanggal"]))
        assert calc["dpp_nilai_lain"] == ex["dpp_nilai_lain"] and calc["ppn"] == ex["ppn"]
        assert calc["kode_transaksi"] == ex["kode_transaksi"] and ex["sumber"] in rules.SOURCES
    # sebelum 2025: 11 % × harga jual, kode 01 (UU HPP Pasal 7)
    old = rules.compute_ppn_document([1_000_000], rules.ppn_terms("2024-06-30"))
    assert old["ppn"] == 110_000 and old["kode_transaksi"] == "01" and old["dpp_method"] == "harga_jual"
    with pytest.raises(ValueError):                          # di luar tabel & tanpa isian profil → tidak ditebak
        rules.ppn_terms("2021-01-01")


def test_document_level_rounding_whole_rupiah():
    """R4-26: 3 × 33.333 → PPN dokumen dibulatkan rupiah (11.000), jumlah baris = dokumen; dulu 3 × 3.999,96."""
    from services import tax_rules_id as rules
    calc = rules.compute_ppn_document([33_333] * 3, rules.ppn_terms("2026-12-01"))
    assert (calc["dpp"], calc["dpp_nilai_lain"], calc["ppn"]) == (99_999, 91_666, 11_000)
    assert sum(ln["ppn"] for ln in calc["lines"]) == calc["ppn"]
    assert sum(ln["dpp_nilai_lain"] for ln in calc["lines"]) == calc["dpp_nilai_lain"]
    assert all(ln["ppn"] == ln["ppn"].to_integral_value() for ln in calc["lines"])
    assert round(3 * 33_333 * 0.12, 2) == 11_999.88               # cara lama (kelebihan ≈ 1/12)
    # PER-11/PJ/2025 Pasal 129: < 0,50 ke bawah, ≥ 0,50 ke atas
    assert rules.round_rupiah(Decimal("1500000.49")) == 1_500_000
    assert rules.round_rupiah(Decimal("1900000.50")) == 1_900_001
    with pytest.raises(ValueError):
        rules.compute_ppn_document([-1], rules.ppn_terms("2026-12-01"))


def test_identity_normalisation():
    from services import tax_rules_id as rules
    assert rules.normalize_npwp("01.234.567.8-901.000") == "0012345678901000"
    assert rules.normalize_npwp("000000000000000") is None and rules.normalize_npwp("123") is None
    assert rules.valid_nik("3171234567890001") == "3171234567890001" and rules.valid_nik("12345") is None
    assert rules.nitku_for(NPWP_ENTITAS) == NPWP_ENTITAS + "000000"
    assert rules.nitku_for(NPWP_ENTITAS, "9" * 22) is None                 # NITKU harus diawali NPWP
    assert rules.kop_for("pph23", "sewa") == "24-100-02" and rules.kop_for("pph23", "jasa") is None
    assert rules.kop_for("pph23", "jasa", {"pph23:jasa": "24-104-14"}) == "24-104-14"


def test_ar_invoice_ppn_uses_profile_terms_single_calculation(db):
    """L-13 / A1-25: invoice 1 jt (BKP/JKP non-mewah, 2026) → PPN 110.000 (dulu 120.000); kalkulator = angka sama;
    tanggal 2024 → 11 % harga jual. Metode DPP & kode transaksi tersimpan per baris/dokumen."""
    from services import tax_service
    from services._ar.invoice import create_invoice, update_invoice

    async def go():
        await _setup(db, profile={"is_pkp": True})
        inv = await create_invoice({"customer_name": "PT A", "invoice_date": "2026-12-01",
                                    "lines": [_line(), {"description": "Ongkir", "qty": 1, "unit_price": 50_000}]},
                                   user_id=FM["id"])
        assert inv["tax_amount"] == 110_000 and inv["subtotal"] == 1_050_000 and inv["total_amount"] == 1_160_000
        assert inv["ppn_terms"]["kode_transaksi"] == "04" and inv["ppn_terms"]["dpp_nilai_lain"] == 916_667
        ppn_line, plain = inv["lines"]
        assert ppn_line["dpp_method"] == "nilai_lain_11_12" and ppn_line["ppn_rate"] == 0.12 and plain["ppn"] == 0
        calc = await tax_service.calc_ppn(1_000_000, "2026-12-01")
        assert calc["ppn_amount"] == 110_000 and calc["dpp_nilai_lain"] == 916_667 and calc["kode_transaksi"] == "04"
        # tanggal mundur ke 2024 → ketentuan tanggal itu dipakai ulang (bukan tarif setelan lepas)
        upd = await update_invoice(inv["id"], {"invoice_date": "2024-06-10"}, user_id=FM["id"])
        assert upd["tax_amount"] == 110_000 and upd["ppn_terms"]["kode_transaksi"] == "01"
        assert upd["ppn_terms"]["dpp_method"] == "harga_jual" and upd["period"] == "2024-06"
    run(go())


# ── Profil Pajak: non-PKP / belum diatur ─────────────────────────────────────────────────────────────────────────
def test_non_pkp_entity_refuses_ppn_and_efaktur(db):
    """Restoran umumnya non-PKP (PBJT, bukan PPN): invoice ber-PPN & e-Faktur ditolak 409 yang jelas."""
    from core.exceptions import ConflictError
    from services import efaktur_service as ef, tax_service
    from services._ar.invoice import create_invoice

    async def go():
        await _setup(db, profile={"is_pkp": False})
        with pytest.raises(ConflictError) as e:
            await create_invoice({"customer_name": "PT A", "invoice_date": "2026-12-01", "lines": [_line()]},
                                 user_id=FM["id"])
        assert e.value.code == "ENTITY_NOT_PKP" and e.value.status_code == 409
        ok = await create_invoice({"customer_name": "PT A", "invoice_date": "2026-12-01", "auto_post": True,
                                   "lines": [_line(include_ppn=False)]}, user_id=FM["id"])
        assert ok["status"] == "sent" and ok["tax_amount"] == 0
        assert await db.tax_invoices.count_documents({}) == 0
        for call in (ef.preview_dataset("2026-12", "keluaran"),
                     ef.create_export_job(period="2026-12", job_type="all", user_id=FM["id"])):
            with pytest.raises(ConflictError) as e:
                await call
            assert e.value.code == "ENTITY_NOT_PKP"
        assert (await tax_service.calc_ppn(1_000_000, "2026-12-01"))["enabled"] is False
    run(go())


def test_efaktur_without_profile_is_409_and_pkp_switch_is_dated(db):
    from core.exceptions import ConflictError, ValidationError
    from services import efaktur_service as ef, tax_profile_service as tps

    async def go():
        await _setup(db)
        with pytest.raises(ConflictError) as e:
            await ef.preview_dataset("2026-12", "keluaran")
        assert e.value.code == "TAX_PROFILE_MISSING"
        with pytest.raises(ValidationError):                    # PKP tanpa NPWP
            await tps.save_version({"effective_from": "2026-01-01", "is_pkp": True}, user=FM)
        with pytest.raises(ValidationError):
            await tps.save_version({"effective_from": "2026-01-01", "is_pkp": True, "npwp": NPWP_ENTITAS,
                                    "kop_map": {"pph23:jasa": "23-100-99x"}}, user=FM)
        await tps.save_version({"effective_from": "2026-01-01", "is_pkp": False, "npwp": NPWP_ENTITAS}, user=FM)
        await tps.save_version({"effective_from": "2026-12-15", "is_pkp": True, "npwp": NPWP_ENTITAS}, user=FM)
        assert (await tps.resolve("2026-12-14"))["is_pkp"] is False
        assert (await tps.resolve("2026-12-15"))["is_pkp"] is True
        assert (await ef.preview_dataset("2026-12", "keluaran"))["profile"]["npwp"] == NPWP_ENTITAS
        with pytest.raises(ConflictError):
            await ef.preview_dataset("2026-11", "keluaran")
    run(go())


def test_tax_profile_only_changes_through_versioned_endpoint_not_master_patch(db):
    """L-13 × S-21: `groups.tax_profiles` sengaja TIDAK ada di daftar putih Master Data — form Master Group yang
    mengirim ulang dokumen (gema JSON) tetap lolos, tapi mengubah profil lewat PATCH master ditolak 400 (wajib lewat
    POST /api/tax/profile: validasi NPWP/PKP + jejak audit)."""
    import json
    from core.exceptions import ValidationError
    from routers import master

    async def go():
        await _setup(db, profile={"is_pkp": True})
        before = await db.groups.find_one({"deleted_at": None}, {"_id": 0})
        assert "tax_profiles" not in master._FIELDS["groups"]
        cfg = master._ENTITIES["groups"]
        echo = {"name": before["name"], "tax_profiles": json.loads(json.dumps(before["tax_profiles"]))}
        assert master._whitelisted(cfg, echo, before) == {"name": before["name"]}
        tampered = json.loads(json.dumps(before["tax_profiles"]))
        tampered[0]["is_pkp"] = False
        with pytest.raises(ValidationError):
            master._whitelisted(cfg, {"tax_profiles": tampered}, before)
    run(go())


# ── L-14: Faktur Pajak keluaran ──────────────────────────────────────────────────────────────────────────────────
def test_pkp_invoice_requires_buyer_identity_before_posting(db):
    """E-19: PKP → identitas pembeli (NPWP, atau NIK/paspor) wajib SEBELUM invoice terbit/jurnal; tidak ada draft
    yatim dari auto_post. NIK → BuyerTin 0000000000000000 + National ID."""
    from core.exceptions import ValidationError
    from services._ar.invoice import create_invoice, mark_sent

    async def go():
        await _setup(db, profile={"is_pkp": True})
        anon = await _customer(name="Pembeli Tanpa Identitas")
        with pytest.raises(ValidationError):
            await create_invoice({"customer_id": anon["id"], "invoice_date": "2026-12-02", "auto_post": True,
                                  "lines": [_line()]}, user_id=FM["id"])
        assert await db.ar_invoices.count_documents({}) == 0 and await db.journal_entries.count_documents({}) == 0
        draft = await create_invoice({"customer_id": anon["id"], "invoice_date": "2026-12-02", "lines": [_line()]},
                                     user_id=FM["id"])
        with pytest.raises(ValidationError):
            await mark_sent(draft["id"], user_id=FM["id"])
        assert (await db.ar_invoices.find_one({"id": draft["id"]}))["je_id"] is None
        op = await _customer(name="Budi Pembeli", nik="3171234567890001")
        inv = await create_invoice({"customer_id": op["id"], "invoice_date": "2026-12-02", "auto_post": True,
                                    "lines": [_line()]}, user_id=FM["id"])
        fk = await db.tax_invoices.find_one({"source_id": inv["id"]})
        assert fk["buyer"]["buyer_document"] == "National ID" and fk["buyer"]["buyer_tin"] == "0" * 16
        assert fk["buyer"]["buyer_document_number"] == "3171234567890001" and fk["ppn"] == 110_000
    run(go())


def test_faktur_once_per_invoice_preview_burns_nothing_and_coretax_xml(db):
    """A1-08 / P0-16: dokumen faktur sekali per invoice; preview tidak membuat/menomori apa pun; ekspor ulang memakai
    dokumen & rujukan yang sama; ERP tidak membuat NSFP; XML mengikuti struktur impor Coretax."""
    from services import efaktur_service as ef
    from services._ar.invoice import create_invoice, mark_sent

    async def go():
        await _setup(db, profile={"is_pkp": True})
        cust = await _customer(npwp="09.876.543.2-109.000")
        inv1 = await create_invoice({"customer_id": cust["id"], "invoice_date": "2026-12-03", "auto_post": True,
                                     "lines": [_line(12_000_000)]}, user_id=FM["id"])
        inv2 = await create_invoice({"customer_id": cust["id"], "invoice_date": "2026-12-04",
                                     "lines": [_line(33_333, qty=3, unit_price=33_333,
                                                     goods_or_service="jasa")]}, user_id=FM["id"])
        await mark_sent(inv2["id"], user_id=FM["id"])
        assert inv1["tax_amount"] == 1_320_000
        assert await db.tax_invoices.count_documents({}) == 2
        series = await db.number_series.find_one({"code": "FK"})
        assert series["current_value"] == 2

        prev = await ef.preview_dataset("2026-12", "keluaran")
        assert len(prev["keluaran"]) == 2 and prev["missing_faktur"] == []
        assert all(r["faktur_no"] is None and r["ref"].startswith("FK-") for r in prev["keluaran"])
        assert prev["total_ppn"] == 1_320_000 + 11_000
        assert (await db.number_series.find_one({"code": "FK"}))["current_value"] == 2
        assert await db.efaktur_export_jobs.count_documents({}) == 0
        assert await db.system_settings.count_documents({"key": {"$regex": "^EFAKTUR_SEQ"}}) == 0

        job1 = await ef.create_export_job(period="2026-12", job_type="keluaran", user_id=FM["id"])
        job2 = await ef.create_export_job(period="2026-12", job_type="keluaran", user_id=FM["id"])
        assert job1["tax_invoice_refs"] == job2["tax_invoice_refs"] and len(job1["tax_invoice_refs"]) == 2
        assert (await db.number_series.find_one({"code": "FK"}))["current_value"] == 2
        assert await db.tax_invoices.count_documents({"status": "exported"}) == 2
        assert set(job1["files"]) == {"xml_keluaran"}
        again = await ef.get_export_job(job1["id"])           # isi berkas bisa diunduh ulang
        assert again["files"]["xml_keluaran"] == job1["files"]["xml_keluaran"]

        root = ET.fromstring(job1["files"]["xml_keluaran"].split("\n", 1)[1])
        assert root.tag == "TaxInvoiceBulk" and root.findtext("TIN") == NPWP_ENTITAS
        tis = root.findall("./ListOfTaxInvoice/TaxInvoice")
        assert len(tis) == 2
        t1 = next(t for t in tis if t.findtext("RefDesc") == inv1["invoice_no"])
        assert t1.findtext("TrxCode") == "04" and t1.findtext("BuyerTin") == NPWP_PEMBELI
        assert t1.findtext("BuyerDocument") == "TIN" and t1.findtext("BuyerIDTKU") == NPWP_PEMBELI + "000000"
        assert t1.findtext("SellerIDTKU") == NPWP_ENTITAS + "000000" and t1.find("BuyerAdress") is not None
        gs = t1.find("./ListOfGoodService/GoodService")
        assert (gs.findtext("Opt"), gs.findtext("TaxBase"), gs.findtext("OtherTaxBase"), gs.findtext("VATRate"),
                gs.findtext("VAT")) == ("A", "12000000", "11000000", "12", "1320000")
        t2 = next(t for t in tis if t.findtext("RefDesc") == inv2["invoice_no"])
        assert t2.find("./ListOfGoodService/GoodService").findtext("Opt") == "B"
        assert t2.find("./ListOfGoodService/GoodService").findtext("VAT") == "11000"
    run(go())


def test_invoices_from_before_profile_are_repriced_or_backfilled(db):
    """E-19 transisi: invoice terbit sebelum Profil Pajak diatur tidak punya faktur → tampil di `missing_faktur` lalu
    dibuatkan saat ekspor; draft lama dihitung ulang saat terbit dengan ketentuan profil (mis. harga_jual → 12 % penuh)."""
    from services import efaktur_service as ef, tax_profile_service as tps
    from services._ar.invoice import create_invoice, mark_sent

    async def go():
        await _setup(db)
        cust = await _customer(npwp=NPWP_PEMBELI)
        old = await create_invoice({"customer_id": cust["id"], "invoice_date": "2026-12-02", "auto_post": True,
                                    "lines": [_line()]}, user_id=FM["id"])
        draft = await create_invoice({"customer_id": cust["id"], "invoice_date": "2026-12-03", "lines": [_line()]},
                                     user_id=FM["id"])
        assert old["tax_amount"] == 110_000 and await db.tax_invoices.count_documents({}) == 0
        await tps.save_version({"effective_from": "2025-01-01", "is_pkp": True, "npwp": NPWP_ENTITAS,
                                "dpp_method": "harga_jual", "note": "barang mewah"}, user=FM)
        sent = await mark_sent(draft["id"], user_id=FM["id"])
        assert sent["tax_amount"] == 120_000 and sent["ppn_terms"]["kode_transaksi"] == "01"
        je = await db.journal_entries.find_one({"id": sent["je_id"]})
        assert round(sum(float(x.get("cr") or 0) for x in je["lines"]), 2) == 1_120_000
        prev = await ef.preview_dataset("2026-12", "keluaran")
        assert [m["invoice_id"] for m in prev["missing_faktur"]] == [old["id"]]
        assert await db.tax_invoices.count_documents({}) == 1                    # preview tidak membuat apa pun
        job = await ef.create_export_job(period="2026-12", job_type="keluaran", user_id=FM["id"])
        assert job["skipped"] == [] and len(job["tax_invoice_ids"]) == 2
        assert (await ef.preview_dataset("2026-12", "keluaran"))["missing_faktur"] == []
    run(go())


def test_record_nsfp_from_coretax(db):
    from core.exceptions import ConflictError, ValidationError
    from services import efaktur_service as ef
    from services._ar.invoice import create_invoice

    async def go():
        await _setup(db, profile={"is_pkp": True})
        cust = await _customer(npwp=NPWP_PEMBELI)
        ids = []
        for d in ("2026-12-05", "2026-12-06"):
            inv = await create_invoice({"customer_id": cust["id"], "invoice_date": d, "auto_post": True,
                                        "lines": [_line()]}, user_id=FM["id"])
            ids.append((await db.tax_invoices.find_one({"source_id": inv["id"]}))["id"])
        with pytest.raises(ConflictError):                     # belum diunggah (draft)
            await ef.record_nsfp(ids[0], {"nsfp": "1" * 17}, user=FM)
        await ef.create_export_job(period="2026-12", job_type="keluaran", user_id=FM["id"])
        with pytest.raises(ValidationError):
            await ef.record_nsfp(ids[0], {"nsfp": "123"}, user=FM)
        with pytest.raises(ValidationError):
            await ef.record_nsfp(ids[0], {}, user=FM)
        out = await ef.record_nsfp(ids[0], {"nsfp": "11111111111111111"}, user=FM)
        assert out["status"] == "approved" and out["nsfp"] == "1" * 17
        with pytest.raises(ConflictError) as e:
            await ef.record_nsfp(ids[1], {"nsfp": "1" * 17}, user=FM)
        assert e.value.code == "NSFP_DUPLICATE"
        items, _ = await ef.list_tax_invoices(period="2026-12", status="approved")
        assert [i["id"] for i in items] == [ids[0]]
    run(go())


def test_legacy_csv_behind_profile_uses_row_rate_and_rounds(db):
    """A1-22: format CSV lama hanya lewat Profil Pajak; kode 04 → DPP nilai lain, tarif dari dokumen, dibulatkan."""
    from services import efaktur_service as ef
    from services._ar.invoice import create_invoice

    async def go():
        await _setup(db, profile={"is_pkp": True, "efaktur_format": "efaktur_csv_legacy"})
        cust = await _customer(npwp=NPWP_PEMBELI)
        await create_invoice({"customer_id": cust["id"], "invoice_date": "2026-12-07", "auto_post": True,
                              "lines": [_line(1_000_000)]}, user_id=FM["id"])
        job = await ef.create_export_job(period="2026-12", job_type="keluaran", user_id=FM["id"])
        fk, fd = job["files"]["csv_keluaran"].strip().split("\n")
        fk, fd = fk.split("|"), fd.split("|")
        assert fk[0] == "FK" and fk[3] == "04" and fk[4] == "" and fk[11] == "916667" and fk[12] == "110000"
        assert fd[0] == "FD" and fd[8] == "916667" and fd[9] == "110000" and fd[11] == "12"
    run(go())


def test_retail_ppn_sales_are_digunggung_not_fake_fakturs(db):
    """A1-08: penjualan toko outlet ber-PPN = faktur digunggung (tanpa nomor/identitas), selisih PPN ditandai."""
    from services import efaktur_service as ef

    async def go():
        await _setup(db, profile={"is_pkp": True})
        await db.daily_sales.insert_many([
            {"id": "ds-1", "outlet_id": "o-1", "sales_date": "2026-12-08", "status": "validated", "deleted_at": None,
             "tax_type": "ppn", "revenue_buckets": [{"bucket": "retail", "amount": 1_000_000}], "tax_amount": 110_000},
            {"id": "ds-2", "outlet_id": "o-1", "sales_date": "2026-12-09", "status": "validated", "deleted_at": None,
             "tax_type": "ppn", "revenue_buckets": [{"bucket": "retail", "amount": 1_000_000}], "tax_amount": 120_000},
            {"id": "ds-3", "outlet_id": "o-2", "sales_date": "2026-12-09", "status": "validated", "deleted_at": None,
             "tax_type": "pb1", "revenue_buckets": [{"bucket": "food", "amount": 1_000_000}], "tax_amount": 100_000}])
        prev = await ef.preview_dataset("2026-12", "keluaran")
        assert prev["keluaran"] == [] and len(prev["digunggung"]) == 2
        by = {r["source_id"]: r for r in prev["digunggung"]}
        assert by["ds-1"]["ppn_aturan"] == 110_000 and by["ds-1"]["validation_issues"] == []
        assert by["ds-2"]["validation_issues"]
        job = await ef.create_export_job(period="2026-12", job_type="keluaran", user_id=FM["id"])
        # XML SPT PPN Lampiran I.A.5 (RetailInvoiceBulk, template resmi DJP) + CSV kerja
        assert set(job["files"]) == {"csv_digunggung", "xml_digunggung"} and job["faktur_count"] == 0
        assert await db.tax_invoices.count_documents({}) == 0
    run(go())


# ── L-14: e-Bupot Unifikasi PPh 23 & 4(2) ────────────────────────────────────────────────────────────────────────
async def _paid_withholding(db, coa, bank, *, vendor_id, wh_type, wh_subtype, rate, date="2026-12-10",
                            requested=None):
    from services import approval_service, payment_service as ps
    pay = await ps.create_payment({"payee_type": "vendor", "payee_id": vendor_id, "amount": 10_000_000,
                                   "description": f"{wh_type} {wh_subtype}", "gl_debit_id": coa["5304"],
                                   "bank_account_id": bank["id"], "request_date": requested or date, "wh_type": wh_type,
                                   "wh_subtype": wh_subtype, "wh_rate": rate}, user=FM)
    doc = await ps.submit_payment(pay["id"], user=FM)
    if doc["status"] != "approved":
        admin = await db.users.find_one({})
        await approval_service.approve("payment_request", pay["id"], user=admin)
    admin = await db.users.find_one({})
    return await ps.mark_paid(pay["id"], {"payment_date": date, "payment_ref": "TRF"}, user=admin)


def test_ebupot_covers_pph23_and_pph42_with_validated_identity_and_persistent_refs(db):
    from core.exceptions import ValidationError
    from services import ebupot_service as eb, tax_profile_service as tps

    async def go():
        coa, bank = await _setup(db, profile={"is_pkp": False})          # pemotong PPh tidak harus PKP
        await db.vendors.insert_many([
            {"id": "v-sewa", "name": "PT Sewa Alat", "npwp": "01.111.222.3-444.000", "deleted_at": None},
            {"id": "v-gedung", "name": "Ibu Pemilik Ruko", "npwp": "3171234567890002", "deleted_at": None},
            {"id": "v-jasa", "name": "CV Jasa Tanpa NPWP", "deleted_at": None}])
        p23 = await _paid_withholding(db, coa, bank, vendor_id="v-sewa", wh_type="pph23", wh_subtype="sewa", rate=2)
        await _paid_withholding(db, coa, bank, vendor_id="v-gedung", wh_type="pph42", wh_subtype="sewa_bangunan",
                                rate=10)
        await _paid_withholding(db, coa, bank, vendor_id="v-jasa", wh_type="pph23", wh_subtype="jasa", rate=2)
        prev = await eb.preview_ebupot("2026-12")
        assert prev["row_count"] == 2 and prev["skipped_count"] == 1
        assert prev["by_type"]["pph42"] == {"count": 1, "pph": 1_000_000}
        rows = {r["wh_subtype"]: r for r in prev["rows"]}
        assert rows["sewa"]["kode_objek"] == "24-100-02" and rows["sewa_bangunan"]["kode_objek"] == "28-403-02"
        assert rows["sewa"]["tanggal"] == "2026-12-10" and rows["sewa"]["npwp_terpotong"] == "0011112223444000"
        assert rows["sewa"]["dokumen_dasar"] == p23["doc_no"] and rows["sewa"]["npwp_pemotong"] == NPWP_ENTITAS
        # KOP & tarif terverifikasi (sheet REF converter BPPU resmi DJP) → tanpa peringatan; preview tanpa nomor
        assert not rows["sewa"]["warnings"] and not rows["sewa_bangunan"]["warnings"]
        assert rows["sewa"]["bukti_potong_no"] is None
        assert {i.split(" ")[0] for i in rows["jasa"]["validation_issues"]} >= {"NPWP/NIK", "Kode"}
        assert "000000000000000" not in str(prev) and "23-100" not in str(prev)

        j1 = await eb.export_ebupot("2026-12", FM["id"])
        j2 = await eb.export_ebupot("2026-12", FM["id"])
        assert j1["bukti_potong_refs"] == j2["bukti_potong_refs"] and len(j1["bukti_potong_refs"]) == 2
        assert len(j1["skipped"]) == 1 and "28-403-02" in j1["csv"] and "24-100-02" in j1["csv"]
        await db.users.update_one({"id": FM["id"]}, {"$set": {"full_name": "Rina"}}, upsert=True)
        assert {j["created_by_name"] for j in await eb.list_ebupot_jobs("2026-12")} == {"Rina"}      # nama, bukan kode pengguna
        only42 = await eb.export_ebupot("2026-12", FM["id"], "pph42")
        assert only42["row_count"] == 1 and only42["wh_types"] == ["pph42"]
        with pytest.raises(ValidationError):
            await eb.preview_ebupot("2026-12", "pph21")                    # e-Bupot 21 = modul payroll

        # KOP jasa diisi konsultan lewat Profil Pajak + NPWP vendor dilengkapi → baris ikut, tanpa peringatan KOP
        await tps.save_version({"effective_from": "2025-01-01", "is_pkp": False, "npwp": NPWP_ENTITAS,
                                "kop_map": {"pph23:jasa": "24-104-14"}}, user=FM)
        await db.vendors.update_one({"id": "v-jasa"}, {"$set": {"npwp": "021112223444000"}})
        prev = await eb.preview_ebupot("2026-12", "pph23")
        jasa = next(r for r in prev["rows"] if r["wh_subtype"] == "jasa")
        assert jasa["kode_objek"] == "24-104-14" and not jasa["validation_issues"] and not jasa["warnings"]
    run(go())


def test_ebupot_requires_withholder_npwp(db):
    from core.exceptions import ConflictError
    from services import ebupot_service as eb

    async def go():
        await _setup(db)
        with pytest.raises(ConflictError) as e:
            await eb.preview_ebupot("2026-12")
        assert e.value.code == "TAX_IDENTITY_MISSING"
    run(go())


# ── Verifikasi: kueri audit E-19 / E-41 = 0 pada data kode baru ──────────────────────────────────────────────────
def _audit_impact():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "audit_impact.py")
    spec = importlib.util.spec_from_file_location("audit_impact_p1", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.NUM = lambda p: "$" + p        # mongomock tidak punya $convert; data kode baru sudah numerik
    return mod


def _run_queries(mod, docs_by_coll: dict) -> dict:
    import time
    sync = mongomock.MongoClient()["p1_audit"]
    for name, docs in docs_by_coll.items():
        if docs:
            sync[name].insert_many([{k: v for k, v in d.items() if k != "_id"} for d in docs])
    ctx = mod.Ctx(mod.ReadOnlyDB(sync), max_time_ms=10_000, heavy_max_time_ms=10_000, skip_heavy=False,
                  examples=False, upload_dir=None, fs=False, deadline=time.monotonic() + 60)
    return {q: mod.QUERIES[q].fn(ctx) for q in ("E-19", "E-41")}


def test_audit_queries_e19_e41_zero_on_data_from_fixed_code(db):
    """E-19 & E-41 melapor 0 pada data dari produsen yang sudah diperbaiki (PKP, invoice ber-PPN terbit), dan tetap
    menangkap bentuk data lama (invoice ber-PPN tanpa dokumen faktur, 12 % × harga penuh tanpa metode DPP)."""
    from services._ar.invoice import create_invoice

    async def go():
        await _setup(db, profile={"is_pkp": True})
        cust = await _customer(npwp=NPWP_PEMBELI)
        for amt in (1_000_000, 12_000_000):
            await create_invoice({"customer_id": cust["id"], "invoice_date": "2026-12-11", "auto_post": True,
                                  "lines": [_line(amt)]}, user_id=FM["id"])
        return {c: await db[c].find({}).to_list(None) for c in ("ar_invoices", "tax_invoices")}

    data = run(go())
    mod = _audit_impact()
    res = _run_queries(mod, data)
    assert res["E-19"].jumlah == 0 and res["E-41"].jumlah == 0, (res["E-19"], res["E-41"])
    legacy = dict(data["ar_invoices"][0], id="inv-lama", tax_amount=120_000,
                  lines=[{"dpp": 1_000_000, "ppn_rate": 0.12, "ppn": 120_000}])
    res = _run_queries(mod, {"ar_invoices": data["ar_invoices"] + [legacy], "tax_invoices": data["tax_invoices"]})
    assert res["E-19"].jumlah == 1 and res["E-19"].nominal == 120_000
    assert res["E-41"].jumlah == 1 and res["E-41"].nominal == 10_000
