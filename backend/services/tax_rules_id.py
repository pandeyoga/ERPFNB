"""Aturan pajak keluaran Indonesia sebagai DATA + fungsi hitung murni (P1-1; audit data 2026-12-12: L-13, L-14).

Satu tempat untuk tarif PPN berlaku-tanggal, metode DPP (harga jual vs nilai lain 11/12), kode transaksi faktur,
pembulatan rupiah, format identitas (NPWP 16 digit, NIK, NITKU 22 digit), dan kode objek pajak e-Bupot Unifikasi.
Kode lain TIDAK boleh menulis angka/format pajak sendiri — baca dari modul ini (De5 / AM-7: aturan pajak tak terparameter).

**Verifikasi sumber resmi (12 Des 2026, `docs/tax/VERIFIKASI_PAJAK_2026-12.md`).** Butir yang dicocokkan dengan naskah
peraturan resmi (pajak.go.id / jdih.kemenkeu.go.id) atau template & converter XML resmi DJP ditandai
`terverifikasi: <sumber>` (field `terverifikasi=True` + `sumber`). Butir yang tidak dipastikan sumber resmi tetap
**PERLU VERIFIKASI KONSULTAN PAJAK (KP-01)**: dipakai sebagai bawaan dengan peringatan, atau tidak diisi (tidak ditebak).
"""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Iterable, Optional

RISET_TANGGAL = "2026-12-12"

# ── Sumber ──────────────────────────────────────────────────────────────────────────────────────────────────────────
SOURCES: dict[str, dict] = {
    "UU_HPP_PSL7": {
        "judul": "UU 7/2021 (HPP) Pasal 7 ayat (1): tarif PPN 11% mulai 1 April 2022; 12% paling lambat 1 Januari 2025",
        "url": ["https://www.pajak.go.id/id/artikel/pilihan-tak-mudah-penyesuaian-tarif-ppn",
                "https://klc2.kemenkeu.go.id/kms/knowledge/pemberlakuan-tarif-ppn-12-sejak-tahun-2025-fb2ffc8f/detail/",
                "https://djpb.kemenkeu.go.id/kppn/kotabumi/id/download/pengumuman/3239-penegasan-terkait-perubahan-tarif-ppn-sesuai-uu-no-7-tahun-2021-tentang-harmonisasi-peraturan-perpajakan-hpp-s-323.html"],
    },
    "PMK_131_2024": {
        "judul": "PMK 131/2024 Pasal 3: BKP selain mewah & JKP — PPN = 12% × DPP nilai lain 11/12 dari harga jual/"
                 "penggantian/nilai impor; berlaku 1 Januari 2025. Barang mewah: 12% × harga jual (Pasal 2).",
        "url": ["https://jdih.kemenkeu.go.id/api/download/ad276b82-94bd-4197-b409-af33e2842cd6/2024pmkeuangan131.pdf",
                "https://www.pajak.go.id/id/node/113453",
                "https://pwc.com/id/en/taxflash/assets/english/2025/taxflash-2025-01.pdf"],
        "terverifikasi": True,   # naskah PMK (JDIH Kemenkeu) Pasal 2-3 dibaca 2026-12-12
    },
    "PMK_11_2025": {
        "judul": "PMK 11/2025 (berlaku 4 Feb 2025) menyatukan aturan DPP nilai lain & besaran tertentu; rumus non-mewah "
                 "tetap 12% × 11/12",
        "url": ["https://pajak.go.id/sites/default/files/2025-02/SP-4%20PEMERINTAH%20TERBITKAN%20ATURAN%20DPP%20NILAI%20LAIN%20DAN%20BESARAN%20TERTENTU%20PPN.pdf"],
    },
    "PER_1_PJ_2025": {
        "judul": "PER-1/PJ/2025 Lampiran: faktur DPP nilai lain memakai kode transaksi 04; contoh harga jual "
                 "Rp12.000.000 → DPP Rp11.000.000 (11/12) → PPN 12% Rp1.320.000",
        "url": ["https://www.pajak.go.id/sites/default/files/lampiranper01pj2025.pdf",
                "https://news.ddtc.co.id/berita/nasional/1808011/ppn-12-dihitung-dengan-dpp-1112-faktur-pajaknya-sudah-via-coretax"],
    },
    "PER_11_PJ_2025_PSL129": {
        "judul": "PER-11/PJ/2025 (22 Mei 2025) Pasal 129 ayat (1)-(3): DPP & PPh pada bukti potong PPh 21/26 & Unifikasi "
                 "serta SPT Masa PPh, dan DPP/PPN/PPnBM pada Faktur Pajak & SPT Masa PPN diisi dengan pembulatan ke "
                 "rupiah penuh: kurang dari 0,50 ke bawah; sama dengan atau lebih dari 0,50 ke atas. Diubah PER-12/PJ/"
                 "2026 (berlaku 1 Okt 2026) tanpa mengubah Pasal 129.",
        "url": ["https://www.pajak.go.id/id/peraturan/y3Q2jcvwL1",
                "https://www.pajak.go.id/en/regulations/yNdK4DJlB8-per-12-pj-2026"],
        "terverifikasi": True,   # naskah resmi dibaca 2026-12-12 — menyelesaikan pertentangan sumber sekunder lama
    },
    "PER_11_PJ_2025_ECERAN": {
        "judul": "PER-11/PJ/2025 Pasal 51-53: Faktur Pajak pedagang eceran boleh tanpa identitas pembeli (nama/alamat/"
                 "NPWP), boleh berupa bon/struk, kode & nomor seri ditentukan PKP sendiri; Pasal 123: dilaporkan "
                 "digunggung di SPT Masa PPN.",
        "url": ["https://www.pajak.go.id/id/peraturan/y3Q2jcvwL1"],
        "terverifikasi": True,
    },
    "PER_11_PJ_2025_PSL37": {
        "judul": "PER-11/PJ/2025 Pasal 37: Nomor Seri Faktur Pajak 17 digit = 2 digit kode transaksi + 2 digit kode "
                 "status + 13 digit nomor urut yang diberikan DJP.",
        "url": ["https://www.pajak.go.id/id/peraturan/y3Q2jcvwL1"],
        "terverifikasi": True,
    },
    "DJP_TEMPLATE_XML": {
        "judul": "Template XML & converter Excel→XML resmi DJP (halaman Kenali Coretax): Sample Faktur PK Template v1.4 "
                 "(TaxInvoiceBulk), Converter e-Faktur Coretax v1.6 (22 Jul 2025; sheet REF & Keterangan), SPT PPN "
                 "digunggung (RetailInvoiceBulk, template v1.2 28 Okt 2025), BPPU (BpuBulk) beserta sheet REF kode "
                 "objek pajak, BPMP & BPA1.",
        "url": ["https://www.pajak.go.id/id/kenali-coretax/spt-tahunan/template-xml",
                "https://www.pajak.go.id/media/sample-faktur-pk-template-v-1-4-xml-9f784a6c",
                "https://www.pajak.go.id/media/converterefakturcoretax-v1-6-9484abb8",
                "https://www.pajak.go.id/media/spt-ppn-digunggung-xml-165271a1",
                "https://www.pajak.go.id/media/retail-xml-induk-ia5-ia9-dan-ib-935faca9",
                "https://www.pajak.go.id/media/bppu-4a993562",
                "https://www.pajak.go.id/media/bppu-excel-to-xml-v-3-51841003"],
        "terverifikasi": True,
    },
    "CORETAX_NSFP": {
        "judul": "Coretax: NSFP 17 digit diberikan OTOMATIS oleh DJP saat faktur ditandatangani & berhasil diunggah "
                 "(approved); PKP tidak lagi meminta/mengalokasikan nomor sendiri (PER-11/PJ/2025 Pasal 37: 13 digit "
                 "nomor urut diberikan DJP)",
        "url": ["https://www.pajak.go.id/id/peraturan/y3Q2jcvwL1",
                "https://pajak.go.id/id/coretaxpedia/nomor-seri-faktur-pajak"],
        "terverifikasi": True,
    },
    "CORETAX_XML_FAKTUR": {
        "judul": "Impor faktur keluaran Coretax memakai XML TaxInvoiceBulk. Urutan elemen = Sample Faktur PK Template "
                 "v1.4 resmi DJP (termasuk CustomDocMonthYear); aturan isi = sheet Keterangan converter v1.6.",
        "url": ["https://www.pajak.go.id/media/sample-faktur-pk-template-v-1-4-xml-9f784a6c",
                "https://www.pajak.go.id/media/converterefakturcoretax-v1-6-9484abb8"],
        "terverifikasi": True,
    },
    "CORETAX_IDENTITAS_PEMBELI": {
        "judul": "Converter v1.6 sheet REF & Keterangan: Jenis ID Pembeli TIN / National ID / Passport / Other ID; "
                 "NPWP/NIK Pembeli diisi 0000000000000000 bila jenis ID selain TIN; ID TKU Pembeli 22 digit NITKU untuk "
                 "TIN, selain TIN diisi 000000; kode negara IDN = Indonesia.",
        "url": ["https://www.pajak.go.id/media/converterefakturcoretax-v1-6-9484abb8",
                "https://pajak.go.id/id/coretaxpedia/pencantuman-identitas-pembeli"],
        "terverifikasi": True,
    },
    "PMK_112_2022": {
        "judul": "PMK 112/2022 (konsolidasi): Pasal 2 ayat (4) NIK diaktivasi sebagai NPWP; Pasal 7 ayat (2) NPWP 15 "
                 "digit → 16 digit dengan menambah angka 0 di depan; Pasal 1 angka 6 definisi NITKU.",
        "url": ["https://jdih.kemenkeu.go.id/download/b0704e44-4871-4180-a453-ad3246d7a8bd/PMK%20112%202022.pdf",
                "https://www.pajak.go.id/sites/default/files/2022-07/SP-43%202022%20NPWP%20Format%20Baru%20PMK%20112%202022.pdf"],
        "terverifikasi": True,
    },
    "NITKU": {
        "judul": "NITKU 22 digit = NPWP 16 digit + 6 digit; pusat = NPWP + 000000. Format dipastikan dari template "
                 "resmi DJP (SellerIDTKU/IDPlaceOfBusinessActivity = TIN + 000000; Keterangan 'Wajib diisi 22 digit "
                 "NITKU'); definisi NITKU di PMK 112/2022 Pasal 1 angka 6.",
        "url": ["https://www.pajak.go.id/media/sample-faktur-pk-template-v-1-4-xml-9f784a6c",
                "https://www.pajak.go.id/media/bppu-4a993562",
                "https://www.pajak.go.id/index.php/system/files/2023-12/FAQ%20Terkait%20NITKU.pdf"],
        "terverifikasi": True,
    },
    "PBJT_RESTORAN": {
        "judul": "UU 1/2022 (HKPD) Pasal 50-51: makanan/minuman restoran objek PBJT (pajak daerah); Pasal 57 ayat (1) "
                 "dasar pengenaan = jumlah yang dibayar konsumen; Pasal 58 tarif maks. 10% per Perda; Pasal 59 ayat "
                 "(3) terutang saat pembayaran, penyerahan, atau konsumsi.",
        "url": ["https://jdih.kemenkeu.go.id/api/download/770ecf1d-664b-48a1-88f4-8849b8ca7258/1TAHUN2022UU.pdf",
                "https://www.pajak.go.id/id/artikel/makan-di-restoran-tidak-kena-ppn"],
        "terverifikasi": True,
    },
    "PEDAGANG_ECERAN": {
        "judul": "PKP pedagang eceran: faktur digunggung tanpa identitas pembeli (PER-11/PJ/2025 Pasal 51-53, 123); "
                 "rekap SPT Masa PPN Lampiran I.A.5 = XML RetailInvoiceBulk (template resmi DJP v1.2: DPP nilai lain = "
                 "ROUND(11/12 × harga jual, 0); PPN = ROUND(DPP nilai lain × 12%, 0) per baris).",
        "url": ["https://www.pajak.go.id/id/peraturan/y3Q2jcvwL1",
                "https://www.pajak.go.id/media/spt-ppn-digunggung-xml-165271a1",
                "https://www.pajak.go.id/media/retail-xml-induk-ia5-ia9-dan-ib-935faca9"],
        "terverifikasi": True,
    },
    "KOP_BPPU_REF": {
        "judul": "Kode objek pajak e-Bupot Unifikasi beserta tarif: sheet REF converter BPPU Excel→XML resmi DJP "
                 "(mis. 24-100-02 Sewa selain tanah/bangunan 2%; 24-104-03 Jasa Konsultan 2%; 28-403-02 Persewaan "
                 "Tanah dan/atau Bangunan 10%). Lampiran A PER-11/PJ/2025 diganti PER-12/PJ/2026 (1 Okt 2026) — "
                 "cocokkan bila DJP memperbarui converter.",
        "url": ["https://www.pajak.go.id/media/bppu-excel-to-xml-v-3-51841003",
                "https://www.pajak.go.id/en/regulations/yNdK4DJlB8-per-12-pj-2026"],
        "terverifikasi": True,
    },
    "UU_KUP_PSL28_11": {
        "judul": "UU 28/2007 (KUP) Pasal 28 ayat (11): buku, catatan & dokumen dasar pembukuan wajib disimpan 10 tahun.",
        "url": ["https://jdih.kemenkeu.go.id/api/download/fulltext/2007/28TAHUN2007UU.htm"],
        "terverifikasi": True,
    },
}

# ── PPN: tarif & metode DPP berlaku-tanggal ─────────────────────────────────────────────────────────────────────────
# (berlaku_mulai, tarif pecahan, sumber). Tanggal sebelum entri pertama tidak didukung (isi `ppn_rate` di Profil Pajak).
PPN_RATE_TABLE: tuple[tuple[str, Decimal, str], ...] = (
    ("2022-04-01", Decimal("0.11"), "UU_HPP_PSL7"),
    ("2025-01-01", Decimal("0.12"), "UU_HPP_PSL7"),
)

DPP_METHODS: dict[str, dict] = {
    "harga_jual": {
        "label": "DPP = harga jual/penggantian (barang mewah, atau transaksi sebelum 2025)",
        "factor": Fraction(1), "kode_transaksi": "01", "sumber": "PMK_131_2024",
    },
    "nilai_lain_11_12": {
        "label": "DPP nilai lain 11/12 × harga jual (BKP non-mewah & JKP, mulai 1 Jan 2025)",
        "factor": Fraction(11, 12), "kode_transaksi": "04", "sumber": "PER_1_PJ_2025",
    },
}
# Metode bawaan per tanggal bila Profil Pajak tidak menyebut metode.
DEFAULT_DPP_METHOD_TABLE: tuple[tuple[str, str], ...] = (
    ("2022-04-01", "harga_jual"),
    ("2025-01-01", "nilai_lain_11_12"),
)

# Contoh hitung resmi/terpublikasi — dipakai tes (backend/tests/test_p1_output_tax.py).
WORKED_EXAMPLES: tuple[dict, ...] = (
    {"sumber": "PER_1_PJ_2025", "tanggal": "2025-02-01", "harga_jual": 12_000_000, "dpp_nilai_lain": 11_000_000,
     "ppn": 1_320_000, "kode_transaksi": "04"},
    {"sumber": "PMK_131_2024", "tanggal": "2025-02-01", "harga_jual": 1_000_000, "dpp_nilai_lain": 916_667,
     "ppn": 110_000, "kode_transaksi": "04"},   # 1 jt → PPN 110.000 (artikel resmi & Bisnis.com); DPP dibulatkan rupiah
    # Converter e-Faktur Coretax v1.6 resmi DJP, sheet DetailFaktur: harga 12.000.000 × 10 → DPP 120.000.000 →
    # DPP nilai lain (=11/12*DPP) 110.000.000 → PPN (=DPP lain × 12/100) 13.200.000, kode transaksi 04.
    {"sumber": "DJP_TEMPLATE_XML", "tanggal": "2025-04-08", "harga_jual": 120_000_000, "dpp_nilai_lain": 110_000_000,
     "ppn": 13_200_000, "kode_transaksi": "04"},
)

# Template XML SPT PPN digunggung (RetailInvoiceBulk) resmi DJP v1.2 (28 Okt 2025), sheet DATA: per baris
# OtherTaxBaseSellingPrice = ROUND(11/12 × TaxBaseSellingPrice, 0); VAT = ROUND(OtherTaxBaseSellingPrice × 12%, 0).
# (harga jual, DPP nilai lain, PPN) — angka dihitung ulang dari rumus template, dicek dengan compute_ppn_document.
DIGUNGGUNG_WORKED_EXAMPLES: tuple[tuple[int, int, int], ...] = (
    (10_120_500, 9_277_125, 1_113_255),
    (9_030_200, 8_277_683, 993_322),
    (10_855_100, 9_950_508, 1_194_061),
    (8_438_400, 7_735_200, 928_224),
    (8_436_000, 7_733_000, 927_960),
    (5_952_900, 5_456_825, 654_819),
    (12_872_000, 11_799_333, 1_415_920),
)

# Kode transaksi Faktur Pajak (Converter e-Faktur Coretax v1.6 resmi DJP, sheet REF-General) — terverifikasi.
KODE_TRANSAKSI: dict[str, str] = {
    "01": "Kepada pihak yang bukan Pemungut PPN",
    "02": "Kepada Pemungut PPN Instansi Pemerintah",
    "03": "Kepada Pemungut PPN selain Instansi Pemerintah",
    "04": "DPP Nilai Lain",
    "05": "Besaran tertentu",
    "06": "Kepada orang pribadi pemegang paspor luar negeri (Pasal 16E UU PPN)",
    "07": "Penyerahan dengan fasilitas PPN tidak dipungut/ditanggung pemerintah",
    "08": "Penyerahan dengan fasilitas dibebaskan PPN",
    "09": "Penyerahan aktiva (Pasal 16D UU PPN)",
    "10": "Penyerahan lainnya",
}

EFAKTUR_FORMATS = {
    "coretax_xml": "XML impor faktur keluaran Coretax (TaxInvoiceBulk) — bawaan sejak 2025",
    "efaktur_csv_legacy": "CSV e-Faktur Desktop lama (FK/FD) — hanya untuk kebutuhan transisi; nomor faktur dari DJP",
}
CORETAX_VAT_RATE_PCT = 12            # VATRate pada XML Coretax (persen) — dari PPN_RATE_TABLE per tanggal
# terverifikasi: Converter e-Faktur Coretax v1.6 sheet REF — UM.0018 = "Unit"; Code 000000 & Opt A (Barang) / B (Jasa)
# sesuai Sample Faktur PK Template v1.4 dan sheet REF.
CORETAX_DEFAULT_UNIT = "UM.0018"
CORETAX_DEFAULT_GOODS_CODE = "000000"  # kode barang/jasa umum
CORETAX_OPT = {"barang": "A", "jasa": "B"}
CORETAX_COUNTRY_INDONESIA = "IDN"      # sheet REF negara: IDN = Indonesia (IND = India; contoh XML v1.4 memakai IND)

# Urutan elemen TaxInvoice & GoodService = Sample Faktur PK Template v1.4 resmi DJP (terverifikasi).
CORETAX_FAKTUR_ELEMENTS: tuple[str, ...] = (
    "TaxInvoiceDate", "TaxInvoiceOpt", "TrxCode", "AddInfo", "CustomDoc", "CustomDocMonthYear", "RefDesc",
    "FacilityStamp", "SellerIDTKU", "BuyerTin", "BuyerDocument", "BuyerCountry", "BuyerDocumentNumber", "BuyerName",
    "BuyerAdress", "BuyerEmail", "BuyerIDTKU", "ListOfGoodService")
CORETAX_GOOD_SERVICE_ELEMENTS: tuple[str, ...] = (
    "Opt", "Code", "Name", "Unit", "Price", "Qty", "TotalDiscount", "TaxBase", "OtherTaxBase", "VATRate", "VAT",
    "STLGRate", "STLG")
# SPT Masa PPN Lampiran I.A.5 (penyerahan dengan faktur digunggung) — XML RetailInvoiceBulk resmi DJP (terverifikasi).
CORETAX_RETAIL_ELEMENTS: tuple[str, ...] = (
    "TrxCode", "BuyerName", "BuyerIdOpt", "BuyerIdNumber", "GoodServiceOpt", "SerialNo", "TransactionDate",
    "TaxBaseSellingPrice", "OtherTaxBaseSellingPrice", "VAT", "STLG", "Info")
RETAIL_TRX_CODE_NORMAL = "Normal"     # sheet TrxCode: Normal = Lampiran I.A.5; 07/08 = I.A.9; NoVAT = I.B

# ── Identitas ───────────────────────────────────────────────────────────────────────────────────────────────────────
EMPTY_TIN = "0000000000000000"
# Jenis ID Pembeli (Converter e-Faktur Coretax v1.6 sheet REF) — terverifikasi; dulu "Other" (bukan nilai resmi).
BUYER_DOC_TYPES = {"TIN": "NPWP", "National ID": "NIK", "Passport": "Paspor", "Other ID": "Identitas lain"}
NITKU_PUSAT_SUFFIX = "000000"

_DIGITS = re.compile(r"\D")


def digits(v) -> str:
    return _DIGITS.sub("", str(v or ""))


def normalize_npwp(v) -> Optional[str]:
    """NPWP → 16 digit (PMK 112/2022): 15 digit lama → '0' + 15 digit; 16 digit apa adanya; selain itu None.
    Nol semua dianggap kosong (bukan identitas)."""
    d = digits(v)
    if len(d) == 15:
        d = "0" + d
    if len(d) != 16 or set(d) == {"0"}:
        return None
    return d


def valid_nik(v) -> Optional[str]:
    d = digits(v)
    return d if len(d) == 16 and set(d) != {"0"} else None


def nitku_for(npwp16: Optional[str], nitku=None) -> Optional[str]:
    """NITKU 22 digit; bila kosong → NPWP + 000000 (pusat). Harus diawali NPWP yang sama."""
    d = digits(nitku)
    if d:
        return d if len(d) == 22 and (not npwp16 or d.startswith(npwp16)) else None
    return f"{npwp16}{NITKU_PUSAT_SUFFIX}" if npwp16 else None


# ── Hitung ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def _dec(x) -> Decimal:
    if isinstance(x, Decimal):
        return x
    return Decimal(str(x if x is not None else 0))


def round_rupiah(x) -> Decimal:
    """Pembulatan rupiah penuh — terverifikasi: PER-11/PJ/2025 Pasal 129 ayat (3) (naskah resmi pajak.go.id):
    pecahan kurang dari 0,50 dibulatkan ke bawah, sama dengan atau lebih dari 0,50 ke atas (= ROUND_HALF_UP)."""
    return _dec(x).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _from_table(table, on_date: str):
    hit = None
    for start, *rest in table:
        if on_date >= start:
            hit = rest
    return hit


def statutory_ppn_rate(on_date: str) -> Optional[Decimal]:
    hit = _from_table(PPN_RATE_TABLE, str(on_date)[:10])
    return hit[0] if hit else None


def statutory_dpp_method(on_date: str) -> Optional[str]:
    hit = _from_table(DEFAULT_DPP_METHOD_TABLE, str(on_date)[:10])
    return hit[0] if hit else None


def ppn_terms(on_date: str, *, rate=None, dpp_method: Optional[str] = None) -> dict:
    """Ketentuan PPN pada tanggal faktur: tarif (Profil Pajak > tabel), metode DPP, faktor, kode transaksi.
    Galat ValueError bila tanggal di luar tabel & profil tidak mengisi tarif/metode."""
    r = _dec(rate) if rate not in (None, "") else statutory_ppn_rate(on_date)
    m = dpp_method or statutory_dpp_method(on_date)
    if r is None or m is None:
        raise ValueError(f"Tarif/metode DPP PPN untuk tanggal {on_date} tidak ada di tabel — isi di Profil Pajak")
    if m not in DPP_METHODS:
        raise ValueError(f"Metode DPP tidak dikenal: {m!r}")
    if r <= 0 or r >= 1:
        raise ValueError("Tarif PPN harus pecahan 0–1 (contoh 0.12)")
    meta = DPP_METHODS[m]
    return {"rate": r, "rate_pct": float(r * 100), "dpp_method": m, "factor": meta["factor"],
            "kode_transaksi": meta["kode_transaksi"]}


def _allocate(total: Decimal, weights: list[Decimal]) -> list[Decimal]:
    """Bagi `total` (rupiah bulat) ke baris sebanding bobot — sisa terbesar, jumlah baris PERSIS = total."""
    n = len(weights)
    if n == 0:
        return []
    wsum = sum(weights)
    if wsum == 0:
        base = [Decimal(0)] * n
        base[0] = total
        return base
    exact = [total * w / wsum for w in weights]
    floors = [e.to_integral_value(rounding="ROUND_FLOOR") for e in exact]
    rest = int(total - sum(floors))
    order = sorted(range(n), key=lambda i: (exact[i] - floors[i], -i), reverse=True)
    for i in order[:rest]:
        floors[i] += 1
    return floors


def compute_ppn_document(line_amounts: Iterable, terms: dict) -> dict:
    """SATU fungsi hitung PPN dokumen (AR invoice, kalkulator, e-Faktur) — L-13 / A1-25 / R4-26.

    Tingkat dokumen (bukan per baris dalam sen): DPP = Σ harga jual baris dibulatkan rupiah; DPP nilai lain =
    rupiah(DPP × faktor); PPN = rupiah(DPP nilai lain × tarif). Nilai per baris = alokasi sisa terbesar sehingga jumlah
    baris persis = nilai dokumen.

    Terverifikasi: rumus 11/12 & 12% (PMK 131/2024 Pasal 3; contoh converter Coretax v1.6 & template digunggung v1.2)
    dan pembulatan rupiah (PER-11/PJ/2025 Pasal 129). BELUM PASTI (perlu konsultan): template DJP menghitung PER BARIS
    (DPP lain = 11/12 × DPP baris; PPN = tarif × DPP lain baris, maks. 2 desimal; kolom PPN "Validasi DJP: Tidak"),
    sedangkan di sini baris = alokasi nilai dokumen (selisih per baris < Rp1)."""
    amounts = [_dec(a) for a in line_amounts]
    if any(a < 0 for a in amounts):
        raise ValueError("Nilai baris ber-PPN tidak boleh negatif")
    rate, factor = _dec(terms["rate"]), terms["factor"]
    dpp = round_rupiah(sum(amounts, Decimal(0)))
    dpp_nl = round_rupiah(dpp * factor.numerator / factor.denominator)
    ppn = round_rupiah(dpp_nl * rate)
    line_dpp = _allocate(dpp, amounts)
    line_nl = _allocate(dpp_nl, line_dpp)
    line_ppn = _allocate(ppn, line_nl)
    return {"dpp": dpp, "dpp_nilai_lain": dpp_nl, "ppn": ppn, "rate": rate, "dpp_method": terms["dpp_method"],
            "kode_transaksi": terms["kode_transaksi"],
            "lines": [{"dpp": a, "dpp_nilai_lain": b, "ppn": c} for a, b, c in zip(line_dpp, line_nl, line_ppn)]}


# ── e-Bupot Unifikasi: kode objek pajak (KOP) ───────────────────────────────────────────────────────────────────────
# kunci "<wh_type>:<wh_subtype>" (subtype dari models/tax.py PPH23/PPH42_SERVICE_TYPES). `kode=None` = belum ada sumber
# yang bisa dicek → baris e-Bupot ditahan sampai KOP diisi di Profil Pajak (`kop_map`) oleh konsultan. JANGAN menebak.
_KOP_SRC = "KOP_BPPU_REF"   # sheet REF converter BPPU Excel→XML resmi DJP (kode, nama, tarif) — terverifikasi


def _kop(kode: str, label: str, tarif) -> dict:
    return {"kode": kode, "label": label, "tarif_pct": tarif, "sumber": _KOP_SRC, "terverifikasi": True}


KOP_DEFAULTS: dict[str, dict] = {
    "pph23:sewa": _kop("24-100-02", "Sewa dan penghasilan lain sehubungan dengan penggunaan harta kecuali sewa tanah "
                       "dan/atau bangunan yang telah dikenai PPh Pasal 4 ayat (2)", 2),
    "pph23:royalti": _kop("24-103-01", "Royalti", 15),
    "pph23:teknik": _kop("24-104-01", "Jasa Teknik", 2),
    "pph23:manajemen": _kop("24-104-02", "Jasa Manajemen", 2),
    "pph23:konsultan": _kop("24-104-03", "Jasa Konsultan", 2),
    "pph42:sewa_bangunan": _kop("28-403-02", "Persewaan Tanah dan/atau Bangunan", 10),
}
# Sengaja TIDAK diisi (baris ditahan sampai konsultan mengisi `kop_map`): pph23:jasa (umum — REF memuat puluhan kode jasa
# 24-104-xx, mis. 24-104-36 kebersihan, 24-104-39 katering), pph23:bunga (REF: 24-102-01 bunga; models/tax.py memberi
# label "Bunga/Hadiah" yang bisa juga 24-100-01 hadiah), pph23:dividen (REF: 24-101-01 Dividen 15%, tetapi label
# models/tax.py "Dividen ke WP Badan" bertentangan dengan UU 7/2021 Pasal 4 ayat (3) huruf f angka 1 b): dividen dalam
# negeri yang diterima WP badan dalam negeri dikecualikan dari objek PPh — perlu konsultan), pph42:konstruksi_* (kategori PP 51/2008 di models/tax.py tidak
# sepadan dengan kode PP 9/2022 28-409-xx) dan pph42:hak_tanah (pengalihan hak — bukan bukti potong BPPU biasa).
BUPOT_TYPES = {"pph23": "PPh Pasal 23", "pph42": "PPh Pasal 4 ayat (2)"}   # PPh 21/26 → e-Bupot 21 (modul payroll)


def kop_for(wh_type: str, wh_subtype: Optional[str], overrides: Optional[dict] = None) -> Optional[str]:
    """Kode objek pajak: Profil Pajak (`kop_map`, isian konsultan) > data bersumber di atas > None (ditahan)."""
    key = f"{wh_type}:{wh_subtype or ''}"
    ov = (overrides or {}).get(key)
    if ov:
        return str(ov).strip()
    d = KOP_DEFAULTS.get(key)
    return d["kode"] if d else None


KOP_PATTERN = re.compile(r"^\d{2}-\d{3}-\d{2}$")
