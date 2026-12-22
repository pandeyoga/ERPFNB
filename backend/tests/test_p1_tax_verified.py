"""Verifikasi aturan pajak terhadap sumber RESMI (P1 gelombang 2, B7; KP-01 / H-14; laporan
`docs/tax/VERIFIKASI_PAJAK_2026-12.md`).

Setiap angka & urutan elemen di tes ini disalin dari dokumen resmi yang diunduh 12 Des 2026:
- PER-11/PJ/2025 Pasal 129 (https://www.pajak.go.id/id/peraturan/y3Q2jcvwL1) — pembulatan rupiah;
- Sample Faktur PK Template v1.4 & Converter e-Faktur Coretax v1.6 (https://www.pajak.go.id/media/...) — urutan elemen
  TaxInvoice, kode transaksi 01-10, jenis ID pembeli, contoh DetailFaktur 120 jt → 110 jt → 13,2 jt;
- Template XML SPT PPN digunggung v1.2 (RetailInvoiceBulk) — contoh baris DPP lain & PPN;
- Template BPMP / BPA1 / BPPU resmi — urutan elemen, KOP & tarif, contoh TER.
Tes yang menandai PERBAIKAN gagal pada kode lama (sebelum commit ini): urutan elemen faktur (tanpa CustomDocMonthYear),
XML digunggung (tidak ada), jenis ID "Other ID" (dulu "Other"), KOP jasa konsultan/teknik/manajemen/royalti (dulu None),
contoh resmi DJP pada WORKED_EXAMPLES, dan sumber Pasal 129 yang dulu bertanda bertentangan.
"""
import xml.etree.ElementTree as ET
from decimal import Decimal

import pytest

# Urutan resmi — disalin dari "Sample Faktur PK Template v.1.4.xml" (pajak.go.id/media/sample-faktur-pk-template-...)
OFFICIAL_TAXINVOICE_ORDER = [
    "TaxInvoiceDate", "TaxInvoiceOpt", "TrxCode", "AddInfo", "CustomDoc", "CustomDocMonthYear", "RefDesc",
    "FacilityStamp", "SellerIDTKU", "BuyerTin", "BuyerDocument", "BuyerCountry", "BuyerDocumentNumber", "BuyerName",
    "BuyerAdress", "BuyerEmail", "BuyerIDTKU", "ListOfGoodService"]
OFFICIAL_GOODSERVICE_ORDER = ["Opt", "Code", "Name", "Unit", "Price", "Qty", "TotalDiscount", "TaxBase", "OtherTaxBase",
                              "VATRate", "VAT", "STLGRate", "STLG"]
# "SPT PPN DIgunggung.xml" (pajak.go.id/media/spt-ppn-digunggung-xml-165271a1)
OFFICIAL_RETAIL_ORDER = ["TrxCode", "BuyerName", "BuyerIdOpt", "BuyerIdNumber", "GoodServiceOpt", "SerialNo",
                         "TransactionDate", "TaxBaseSellingPrice", "OtherTaxBaseSellingPrice", "VAT", "STLG", "Info"]
# "bpmp.xml" & "bpa1.xml" (pajak.go.id/media/bpmp-043e3dc2, bpa1-9e30156d)
OFFICIAL_BPMP_ORDER = ["TaxPeriodMonth", "TaxPeriodYear", "CounterpartOpt", "CounterpartPassport", "CounterpartTin",
                       "StatusTaxExemption", "Position", "TaxCertificate", "TaxObjectCode", "Gross", "Rate",
                       "IDPlaceOfBusinessActivity", "WithholdingDate"]
OFFICIAL_BPA1_ORDER = ["WorkForSecondEmployer", "TaxPeriodMonthStart", "TaxPeriodMonthEnd", "TaxPeriodYear",
                       "CounterpartOpt", "CounterpartPassport", "CounterpartTin", "TaxExemptOpt", "StatusOfWithholding",
                       "CounterpartPosition", "TaxObjectCode", "NumberOfMonths", "SalaryPensionJhtTht", "GrossUpOpt",
                       "IncomeTaxBenefit", "OtherBenefit", "Honorarium", "InsurancePaidByEmployer", "Natura",
                       "TantiemBonusThr", "PensionContributionJhtThtFee", "Zakat", "PrevWhTaxSlip", "TaxCertificate",
                       "Article21IncomeTax", "IDPlaceOfBusinessActivity", "WithholdingDate"]
NPWP = "0012345678901000"   # 16 digit format PMK 112/2022 — bukan NPWP nyata


def _strip_decl(xml: str) -> ET.Element:
    return ET.fromstring(xml.split("\n", 1)[1])


# ── Pembulatan (PER-11/PJ/2025 Pasal 129 ayat (3)) ───────────────────────────────────────────────────────────
def test_rounding_boundary_per_11_pj_2025_pasal_129():
    """< 0,50 ke bawah; ≥ 0,50 ke atas. Dulu sumber ditandai bertentangan (sekunder) → kini naskah resmi."""
    from services import tax_rules_id as rules
    from services._pph21 import rules as pph21_rules
    assert rules.round_rupiah(Decimal("100.49")) == 100
    assert rules.round_rupiah(Decimal("100.4999")) == 100
    assert rules.round_rupiah(Decimal("100.50")) == 101
    assert rules.round_rupiah(Decimal("100.51")) == 101
    src = rules.SOURCES["PER_11_PJ_2025_PSL129"]
    assert src["terverifikasi"] is True and "https://www.pajak.go.id/id/peraturan/y3Q2jcvwL1" in src["url"]
    assert "BERTENTANGAN" not in src["judul"]
    assert pph21_rules.SOURCES["PER_11_PJ_2025_PSL129"]["terverifikasi"] is True


# ── DPP nilai lain & kode transaksi (PMK 131/2024; converter Coretax v1.6) ──────────────────────────────────
def test_djp_converter_detailfaktur_example():
    """Converter v1.6 sheet DetailFaktur: 12.000.000 × 10 → DPP 120 jt → DPP lain 110 jt → PPN 13,2 jt, kode 04."""
    from services import tax_rules_id as rules
    ex = [e for e in rules.WORKED_EXAMPLES if e["sumber"] == "DJP_TEMPLATE_XML"]
    assert ex, "contoh resmi DJP harus ada di WORKED_EXAMPLES"
    calc = rules.compute_ppn_document([12_000_000 * 10], rules.ppn_terms("2025-04-08"))
    assert (calc["dpp"], calc["dpp_nilai_lain"], calc["ppn"], calc["kode_transaksi"]) == \
        (120_000_000, 110_000_000, 13_200_000, "04")


def test_kode_transaksi_matches_djp_reference():
    from services import tax_rules_id as rules
    assert sorted(rules.KODE_TRANSAKSI) == [f"{i:02d}" for i in range(1, 11)]
    assert rules.KODE_TRANSAKSI["04"] == "DPP Nilai Lain"
    assert {m["kode_transaksi"] for m in rules.DPP_METHODS.values()} <= set(rules.KODE_TRANSAKSI)
    # Jenis ID Pembeli resmi: TIN / National ID / Passport / Other ID (dulu "Other" — tidak dikenal Coretax)
    assert set(rules.BUYER_DOC_TYPES) == {"TIN", "National ID", "Passport", "Other ID"}
    assert rules.CORETAX_DEFAULT_UNIT == "UM.0018" and rules.CORETAX_COUNTRY_INDONESIA == "IDN"


# ── XML faktur keluaran (Sample Faktur PK Template v1.4) ─────────────────────────────────────────────────────
def _doc(buyer):
    return {"tanggal_faktur": "2026-12-01", "kode_transaksi": "04", "source_no": "INV-1", "doc_no": "FK-2026-00001",
            "seller": {"nitku": NPWP + "000000"}, "buyer": buyer,
            "lines": [{"opt": "A", "code": "000000", "name": "Paket", "unit": "UM.0018", "price": 12_000_000,
                       "qty": 10, "discount": 0, "tax_base": 120_000_000, "other_tax_base": 110_000_000,
                       "vat_rate_pct": 12, "vat": 13_200_000}]}


def test_coretax_faktur_xml_element_order_equals_official_sample():
    """Dulu `CustomDocMonthYear` tidak ditulis → urutan berbeda dari template resmi v1.4."""
    from services import efaktur_service as ef
    buyer, issues = ef.buyer_block({"nik": "3171234567890001", "name": "Budi", "address": "Jl. A 1"})
    assert not issues
    root = _strip_decl(ef.generate_coretax_xml([_doc(buyer)], {"npwp": NPWP, "nitku": NPWP + "000000"}))
    assert root.tag == "TaxInvoiceBulk" and [c.tag for c in root] == ["TIN", "ListOfTaxInvoice"]
    ti = root.find("./ListOfTaxInvoice/TaxInvoice")
    assert [c.tag for c in ti] == OFFICIAL_TAXINVOICE_ORDER
    gs = ti.find("./ListOfGoodService/GoodService")
    assert [c.tag for c in gs] == OFFICIAL_GOODSERVICE_ORDER
    # Keterangan converter v1.6: selain TIN → NPWP/NIK pembeli 0000000000000000, ID TKU pembeli 000000; negara IDN
    assert (ti.findtext("BuyerTin"), ti.findtext("BuyerDocument"), ti.findtext("BuyerIDTKU"),
            ti.findtext("BuyerCountry")) == ("0000000000000000", "National ID", "000000", "IDN")
    assert (gs.findtext("TaxBase"), gs.findtext("OtherTaxBase"), gs.findtext("VATRate"), gs.findtext("VAT")) == \
        ("120000000", "110000000", "12", "13200000")
    # ID TKU penjual 22 digit NITKU
    assert len(ti.findtext("SellerIDTKU")) == 22


# ── Digunggung (RetailInvoiceBulk, template resmi v1.2) ──────────────────────────────────────────────────────
def test_digunggung_official_rows_and_xml():
    """Baris contoh template DJP v1.2 (ROUND(11/12×harga,0), ROUND(×12%,0)) = compute_ppn_document; XML baru."""
    from services import efaktur_service as ef
    from services import tax_rules_id as rules
    official = [(10_120_500, 9_277_125, 1_113_255), (9_030_200, 8_277_683, 993_322),
                (10_855_100, 9_950_508, 1_194_061), (8_438_400, 7_735_200, 928_224),
                (8_436_000, 7_733_000, 927_960), (5_952_900, 5_456_825, 654_819),
                (12_872_000, 11_799_333, 1_415_920)]
    assert list(rules.DIGUNGGUNG_WORKED_EXAMPLES) == official
    rows = []
    for i, (harga, nl, ppn) in enumerate(official, start=1):
        calc = rules.compute_ppn_document([harga], rules.ppn_terms(f"2025-09-{i:02d}"))
        assert (calc["dpp_nilai_lain"], calc["ppn"]) == (nl, ppn)
        rows.append({"source_id": f"ds-{i}", "serial_no": f"DS-{i}", "tanggal": f"2025-09-{i:02d}",
                     "harga_jual": harga, "dpp_nilai_lain": float(calc["dpp_nilai_lain"]),
                     "ppn_aturan": float(calc["ppn"]), "goods_service_opt": "A"})
    root = _strip_decl(ef.generate_digunggung_xml(rows, {"npwp": NPWP}, "2025-09"))
    assert root.tag == "RetailInvoiceBulk"
    assert [c.tag for c in root] == ["TIN", "TaxPeriodMonth", "TaxPeriodYear", "ListOfRetailInvoice"]
    assert (root.findtext("TIN"), root.findtext("TaxPeriodMonth"), root.findtext("TaxPeriodYear")) == (NPWP, "9", "2025")
    items = root.findall("./ListOfRetailInvoice/RetailInvoice")
    assert len(items) == 7 and all([c.tag for c in it] == OFFICIAL_RETAIL_ORDER for it in items)
    first = items[0]
    assert (first.findtext("TrxCode"), first.findtext("BuyerIdOpt"), first.findtext("BuyerIdNumber")) == \
        ("Normal", "NIK", "0000000000000000")
    assert (first.findtext("TaxBaseSellingPrice"), first.findtext("OtherTaxBaseSellingPrice"),
            first.findtext("VAT")) == ("10120500", "9277125", "1113255")


# ── e-Bupot 21 (BPMP & BPA1) ─────────────────────────────────────────────────────────────────────────────────
def _payroll_row():
    ln = {"employee_id": "e1", "ptkp_status": "K/2", "pph21_bruto": 14_000_000,
          "pph21_detail": {"tarif_persen": 5, "bulan": ["2026-01", "2026-12"],
                           "komponen_setahun": {"gaji": 150_000_000, "lembur": 1_000_000, "service_charge": 500_000,
                                                "insentif": 2_000_000, "premi_bpjs_pemberi_kerja": 900_000,
                                                "iuran_pensiun_pegawai": 3_000_000}}}
    return [{"line": ln, "cycle": {"payroll_date": "2026-12-25"}}]


def test_bpmp_bpa1_element_order_equals_official_samples():
    from services._hr_payroll import ebupot21
    wh = {"npwp": NPWP, "nitku": NPWP + "000000"}
    ids = {"e1": {"tin": "3171234567890001", "position": "Staf"}}
    bpmp = ET.fromstring(ebupot21._bpmp(_payroll_row(), "2026-11", wh, ids).split("\n", 1)[1])
    item = bpmp.find("./ListOfMmPayroll/MmPayroll")
    assert bpmp.tag == "MmPayrollBulk" and [c.tag for c in item] == OFFICIAL_BPMP_ORDER
    assert (item.findtext("CounterpartOpt"), item.findtext("TaxObjectCode"), item.findtext("TaxCertificate")) == \
        ("Resident", "21-100-01", "N/A")
    bpa1 = ET.fromstring(ebupot21._bpa1(_payroll_row(), "2026-12", wh, ids).split("\n", 1)[1])
    a1 = bpa1.find("./ListOfA1/A1")
    assert bpa1.tag == "A1Bulk" and [c.tag for c in a1] == OFFICIAL_BPA1_ORDER
    assert a1.findtext("Article21IncomeTax") == "0" and a1.findtext("StatusOfWithholding") == "FullYear"


@pytest.mark.parametrize("status,bruto,rate", [
    # sheet DATA converter BPMP resmi DJP (status, bruto, tarif %)
    ("TK/0", 6_300_001, 1), ("K/2", 14_000_000, 5), ("K/3", 15_000_000, 5), ("TK/1", 5_700_000, 0.5),
    ("TK/3", 6_900_000, 0.75), ("K/3", 40_000_000, 15)])
def test_ter_rates_match_djp_bpmp_converter_examples(status, bruto, rate):
    from services._pph21 import engine
    out = engine.monthly_ter(bruto, status)
    assert out["tarif_persen"] == Decimal(str(rate))


def test_kpi_k_i_and_hb_statuses():
    """Referensi status PTKP BPMP/BPA1 DJP: TK/0-3, K/0-3, HB/0-3 — tidak ada K/I (→ K/n). HB belum didukung."""
    from services._pph21 import engine
    assert engine.withholding_status("K/I/2")[0] == "K/2"
    with pytest.raises(ValueError):
        engine.withholding_status("HB/0")


def test_tarif_tanpa_npwp_120_persen():
    """UU 36/2008 Pasal 21 ayat (5a): tanpa NPWP tarif 20% lebih tinggi."""
    from services._pph21 import engine
    with_id = engine.monthly_ter(10_000_000, "TK/0")["pph21"]
    without = engine.monthly_ter(10_000_000, "TK/0", tax_id=False)["pph21"]
    assert without == (with_id * Decimal("1.2")).quantize(Decimal("1"))


# ── KOP e-Bupot Unifikasi (sheet REF converter BPPU resmi DJP) ───────────────────────────────────────────────
def test_kop_defaults_match_official_reference_and_rates():
    """Dulu hanya sewa & sewa bangunan (sumber sekunder, belum terverifikasi); kini kode + tarif dari REF resmi.
    Tarif jenis objek (`WITHHOLDING_OBJECTS`, satu sumber Tax Center/form Pembayaran) = tarif referensi KOP."""
    from services import tax_rules_id as rules
    official = {"pph23:sewa": ("24-100-02", 2), "pph23:royalti": ("24-103-01", 15),
                "pph23:teknik": ("24-104-01", 2), "pph23:manajemen": ("24-104-02", 2),
                "pph23:konsultan": ("24-104-03", 2), "pph42:sewa_bangunan": ("28-403-02", 10)}
    for key, (kode, tarif) in official.items():
        d = rules.KOP_DEFAULTS[key]
        assert (d["kode"], d["tarif_pct"], d["terverifikasi"]) == (kode, tarif, True)
        assert rules.KOP_PATTERN.match(d["kode"])
        wh_type, sub = key.split(":")
        assert rules.withholding_object(wh_type, sub)["tarif_pct"] == tarif   # tarif bawaan ERP = tarif referensi DJP
        assert rules.kop_for(wh_type, sub) == kode
    # tidak ditebak: jasa umum (puluhan 24-104-xx), kode lama bunga/hadiah & dividen ke WP badan (UU HPP Pasal 4(3)f),
    # konstruksi PP 51/2008 (REF tidak memuat kode umumnya), hak tanah (disetor sendiri penjual, PP 34/2016 Pasal 3)
    for key in ("pph23:jasa", "pph23:bunga", "pph23:dividen", "pph42:konstruksi_kecil", "pph42:hak_tanah"):
        wh_type, sub = key.split(":")
        assert rules.kop_for(wh_type, sub) is None


def test_every_source_marked_verified_has_official_url():
    from services import tax_rules_id as rules
    official_hosts = ("https://www.pajak.go.id/", "https://pajak.go.id/", "https://jdih.kemenkeu.go.id/")
    for key, src in rules.SOURCES.items():
        if src.get("terverifikasi"):
            assert src["url"][0].startswith(official_hosts), key
