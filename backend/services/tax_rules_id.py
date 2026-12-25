"""Aturan pajak keluaran Indonesia sebagai DATA + fungsi hitung murni (P1-1; audit data 2026-12-12: L-13, L-14).

Satu tempat untuk tarif PPN berlaku-tanggal, metode DPP (harga jual vs nilai lain 11/12), kode transaksi faktur,
pembulatan rupiah, format identitas (NPWP 16 digit, NIK, NITKU 22 digit), serta objek, tarif & kode objek pajak PPh
potong (PPh 23 / PPh 4 ayat (2), berlaku-tanggal, `WITHHOLDING_OBJECTS`) untuk Tax Center, form Pembayaran & e-Bupot.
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

from utils.rupiah import persen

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
                 "cocokkan bila DJP memperbarui converter. Dibaca ulang 2026-12-22 (berkas diubah DJP 4 Sep 2025): "
                 "konstruksi PP 9/2022 28-409-22…28, dividen 24-101-01 (PPh 23) / 28-419-01 (OP dalam negeri, final "
                 "10%), bunga 24-102-01, hadiah 24-100-01; sheet DATA contoh 28-403-02 DPP 10.000 × 10% = 1.000.",
        "url": ["https://www.pajak.go.id/media/bppu-excel-to-xml-v-3-51841003",
                "https://www.pajak.go.id/en/regulations/yNdK4DJlB8-per-12-pj-2026"],
        "terverifikasi": True,
    },
    "UU_KUP_PSL28_11": {
        "judul": "UU 28/2007 (KUP) Pasal 28 ayat (11): buku, catatan & dokumen dasar pembukuan wajib disimpan 10 tahun.",
        "url": ["https://jdih.kemenkeu.go.id/api/download/fulltext/2007/28TAHUN2007UU.htm"],
        "terverifikasi": True,
    },
    # ── PPh potong (PPh 23 / PPh 4 ayat (2)) — naskah resmi dibaca 2026-12-22 (docs/tax/VERIFIKASI_PAJAK_2026-12.md #19)
    "UU_PPH_PSL23": {
        "judul": "UU PPh Pasal 23 (UU 36/2008, berlaku 1 Jan 2009; susunan dalam satu naskah edisi 2023, tidak diubah "
                 "UU HPP): ayat (1) huruf a — 15% dari bruto atas dividen (Pasal 4 ayat (1) huruf g), bunga, royalti, "
                 "hadiah/penghargaan/bonus selain yang dipotong PPh 21; huruf c — 2% atas sewa & penggunaan harta "
                 "(kecuali yang dikenai PPh Pasal 4 ayat (2)) serta jasa teknik, manajemen, konstruksi, konsultan & jasa "
                 "lain; ayat (1a) tanpa NPWP tarif 100% lebih tinggi; ayat (4) huruf c TIDAK dipotong atas dividen "
                 "Pasal 4 ayat (3) huruf f dan dividen orang pribadi Pasal 17 ayat (2c).",
        "url": ["https://jdih.kemenkeu.go.id/api/download/fulltext/2008/36TAHUN2008UU.htm",
                "https://jdih.kemenkeu.go.id/api/download/50e4f976-7d46-4bbc-9230-e213a1674197/"
                "6ba9bf742c1740638310f4687d17e8e4.pdf"],
        "terverifikasi": True,
    },
    "UU_HPP_DIVIDEN": {
        "judul": "UU 7/2021 (HPP) Pasal 3 angka 1 → UU PPh Pasal 4 ayat (3) huruf f angka 1: dividen dari dalam negeri "
                 "yang diterima WP orang pribadi dalam negeri (sepanjang diinvestasikan di Indonesia dalam jangka waktu "
                 "tertentu) dan/atau WP BADAN dalam negeri dikecualikan dari objek PPh; berlaku Tahun Pajak 2022 "
                 "(UU HPP Pasal 17 ayat (1)). UU PPh Pasal 17 ayat (2c)–(2d): dividen ke WP orang pribadi dalam negeri "
                 "paling tinggi 10% dan bersifat final (besaran diatur PP).",
        "url": ["https://jdih.kemenkeu.go.id/api/download/a9faab97-aca7-4f87-9fdc-faa8123d1454/7TAHUN2021UU.pdf"],
        "terverifikasi": True,
    },
    "PP_9_2022": {
        "judul": "PP 9/2022 (Perubahan Kedua PP 51/2008, LN 2022 No. 47) Pasal I angka 3 → Pasal 3 ayat (1): PPh final "
                 "jasa konstruksi a. 1,75% pekerjaan konstruksi penyedia ber-SBU kualifikasi kecil / SKK perseorangan; "
                 "b. 4% pekerjaan konstruksi tanpa SBU/SKK; c. 2,65% pekerjaan konstruksi penyedia lain (Penjelasan: "
                 "antara lain kualifikasi menengah, besar, spesialis); d. 2,65% pekerjaan konstruksi terintegrasi "
                 "ber-SBU; e. 4% terintegrasi tanpa SBU; f. 3,5% konsultansi konstruksi ber-SBU/SKK; g. 6% konsultansi "
                 "tanpa SBU/SKK. Pasal II angka 1: pembayaran kontrak SEBELUM berlaku → PP 51/2008 jo PP 40/2009, "
                 "pembayaran SEJAK berlaku → PP ini (menurut tanggal pembayaran); Pasal II angka 3: berlaku tanggal "
                 "diundangkan, 21 Februari 2022. Pasal 10D: dievaluasi setelah 3 Tahun Pajak (JDIH 22 Des 2026: PP 9/2022 "
                 "masih perubahan terakhir PP 51/2008).",
        "url": ["https://jdih.kemenkeu.go.id/api/download/9f4b118b-2f73-43d0-9537-b07663657f60/9TAHUN2022PP.pdf",
                "https://jdih.kemenkeu.go.id/dok/pp-9-tahun-2022",
                "https://www.pajak.go.id/id/siaran-pers/tarif-pph-final-jasa-konstruksi-turun"],
        "terverifikasi": True,
    },
    "PP_51_2008": {
        "judul": "PP 51/2008 (naskah asli) Pasal 3 ayat (1): pelaksanaan konstruksi a. 2% kualifikasi usaha kecil, "
                 "b. 4% tanpa kualifikasi usaha, c. 3% selain a & b; perencanaan/pengawasan d. 4% dengan kualifikasi "
                 "usaha, e. 6% tanpa kualifikasi usaha; Pasal 12: berlaku 1 Januari 2008. PP 40/2009 hanya mengubah "
                 "Pasal 10 (peralihan).",
        "url": ["https://jdih.kemenkeu.go.id/api/download/fulltext/2008/51TAHUN2008PP.htm",
                "https://jdih.kemenkeu.go.id/api/download/f3367178-b387-4326-b3d6-1c7bd1ec6fb1/40TAHU2009PP.pdf"],
        "terverifikasi": True,
    },
    "PP_34_2017": {
        "judul": "PP 34/2017 Pasal 4 ayat (1): PPh final atas persewaan tanah dan/atau bangunan 10% dari jumlah bruto "
                 "nilai persewaan; Pasal 7: berlaku 2 Januari 2018.",
        "url": ["https://jdih.kemenkeu.go.id/api/download/fulltext/2017/34TAHUN2017PP.pdf"],
        "terverifikasi": True,
    },
    "PP_34_2016": {
        "judul": "PP 34/2016 Pasal 2 ayat (1): PPh final pengalihan hak atas tanah dan/atau bangunan 2,5% (1% rumah "
                 "sederhana oleh pengembang; 0% kepada pemerintah/BUMN/BUMD penugasan); Pasal 3 ayat (1): DISETOR "
                 "SENDIRI oleh penerima penghasilan (penjual) sebelum akta ditandatangani — bukan dipotong pembeli; "
                 "Pasal 12: berlaku 30 hari sejak diundangkan (8 Agustus 2016).",
        "url": ["https://jdih.kemenkeu.go.id/api/download/fulltext/2016/34TAHUN2016PP.pdf"],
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


# ── PPh potong (PPh 23 / PPh 4 ayat (2)): objek, tarif & KOP berlaku-tanggal ───────────────────────────────────────
# SATU sumber untuk daftar jenis PPh potong (Tax Center, form Pembayaran, kalkulator `/api/tax/calculate`, e-Bupot
# Unifikasi). Dulu tiga salinan berbeda (models/tax.py, PaymentForm.jsx, KOP_DEFAULTS) dengan tarif konstruksi PP 51/2008
# dan label "Dividen ke WP Badan" (bertentangan UU HPP) — temuan #19 docs/tax/VERIFIKASI_PAJAK_2026-12.md.
#
# Kunci = (wh_type, kode `wh_subtype`). Kode TIDAK pernah dipakai ulang untuk arti lain: kategori yang berubah dasar
# hukumnya mendapat kode baru, kode lama tetap ada (dokumen lama) dengan `berlaku_sampai`/`ditawarkan=False`.
# Berlaku-tanggal menurut TANGGAL PEMBAYARAN/PEMOTONGAN (PP 9/2022 Pasal II angka 1). `kop` = kode objek pajak dari sheet
# REF converter BPPU resmi DJP (`KOP_BPPU_REF`); None = tidak bisa dipastikan → baris e-Bupot ditahan sampai `kop_map`
# Profil Pajak diisi konsultan. JANGAN menebak. Semua butir tetap PERLU VERIFIKASI KONSULTAN PAJAK.
_KOP_SRC = "KOP_BPPU_REF"
_PP9_MULAI = "2022-02-21"        # PP 9/2022 Pasal II angka 3 — diundangkan & berlaku 21 Februari 2022
_PP51_SAMPAI = "2022-02-20"      # pembayaran sebelum PP 9/2022 berlaku → PP 51/2008 jo PP 40/2009 (Pasal II angka 1 a)
_PP51_MULAI = "2008-01-01"       # PP 51/2008 Pasal 12
_UU_PPH_2009 = "2009-01-01"      # UU 36/2008 berlaku 1 Januari 2009 (Pasal 23 ayat (1) tarif 15% / 2%)
_HPP_TP2022 = "2022-01-01"       # UU HPP Pasal 17 ayat (1): ketentuan PPh (Pasal 3) berlaku Tahun Pajak 2022


def _wh(wh_type: str, kode: str, label: str, tarif_pct: str, *, kop: Optional[str] = None, kop_nama: str = "",
        mulai: str, sampai: Optional[str] = None, dasar: str, sumber: tuple, ditawarkan: bool = True,
        catatan: str = "") -> dict:
    return {"wh_type": wh_type, "code": kode, "label": label, "tarif_pct": Decimal(tarif_pct), "kop": kop,
            "kop_nama": kop_nama, "berlaku_mulai": mulai, "berlaku_sampai": sampai, "dasar": dasar,
            "sumber": tuple(sumber) + ((_KOP_SRC,) if kop else ()), "ditawarkan": ditawarkan, "catatan": catatan}


_P23 = ("UU_PPH_PSL23",)
WITHHOLDING_OBJECTS: tuple[dict, ...] = (
    # ── PPh Pasal 23 (UU PPh Pasal 23 ayat (1)) ──
    _wh("pph23", "jasa", "Jasa lain (umum)", "2", mulai=_UU_PPH_2009, dasar="UU PPh Pasal 23 ayat (1) huruf c angka 2",
        sumber=_P23, catatan="KOP per jenis jasa (REF: puluhan kode 24-104-xx, mis. 24-104-36 kebersihan, 24-104-39 "
                             "katering) — isi `kop_map` Profil Pajak; baris e-Bupot ditahan sampai diisi."),
    _wh("pph23", "teknik", "Jasa teknik", "2", kop="24-104-01", kop_nama="Jasa Teknik", mulai=_UU_PPH_2009,
        dasar="UU PPh Pasal 23 ayat (1) huruf c angka 2", sumber=_P23),
    _wh("pph23", "manajemen", "Jasa manajemen", "2", kop="24-104-02", kop_nama="Jasa Manajemen", mulai=_UU_PPH_2009,
        dasar="UU PPh Pasal 23 ayat (1) huruf c angka 2", sumber=_P23),
    _wh("pph23", "konsultan", "Jasa konsultan", "2", kop="24-104-03", kop_nama="Jasa Konsultan", mulai=_UU_PPH_2009,
        dasar="UU PPh Pasal 23 ayat (1) huruf c angka 2", sumber=_P23),
    _wh("pph23", "sewa", "Sewa & penggunaan harta selain tanah/bangunan", "2", kop="24-100-02",
        kop_nama="Sewa dan penghasilan lain sehubungan dengan penggunaan harta kecuali sewa tanah dan/atau bangunan "
                 "yang telah dikenai PPh Pasal 4 ayat (2)",
        mulai=_UU_PPH_2009, dasar="UU PPh Pasal 23 ayat (1) huruf c angka 1", sumber=_P23),
    _wh("pph23", "royalti", "Royalti", "15", kop="24-103-01", kop_nama="Royalti", mulai=_UU_PPH_2009,
        dasar="UU PPh Pasal 23 ayat (1) huruf a angka 3", sumber=_P23),
    _wh("pph23", "bunga_nonfinal", "Bunga (selain bunga yang dikenai PPh final Pasal 4 ayat (2))", "15",
        kop="24-102-01", kop_nama="Bunga Selain yang Dikenakan PPh Pasal 4 ayat (2)", mulai=_UU_PPH_2009,
        dasar="UU PPh Pasal 23 ayat (1) huruf a angka 2", sumber=_P23,
        catatan="Bunga deposito/tabungan bank dikenai PPh final Pasal 4 ayat (2); penghasilan yang dibayar ke bank "
                "tidak dipotong (Pasal 23 ayat (4) huruf a)."),
    _wh("pph23", "hadiah", "Hadiah, penghargaan, bonus (selain yang dipotong PPh 21)", "15", kop="24-100-01",
        kop_nama="Hadiah, Penghargaan, Bonus dan Lainnya Selain yang Telah Dipotong PPh Pasal 21 Ayat (1) Huruf E UU PPh",
        mulai=_UU_PPH_2009, dasar="UU PPh Pasal 23 ayat (1) huruf a angka 4", sumber=_P23),
    _wh("pph23", "dividen_objek", "Dividen — hanya penerima yang masih objek PPh 23 (bukan WP badan/OP dalam negeri)",
        "15", kop="24-101-01", kop_nama="Dividen", mulai=_HPP_TP2022, dasar="UU PPh Pasal 23 ayat (1) huruf a angka 1",
        sumber=_P23 + ("UU_HPP_DIVIDEN",),
        catatan="Dividen dalam negeri ke WP badan dalam negeri BUKAN objek PPh (UU PPh Pasal 4 ayat (3) huruf f angka 1 "
                "huruf b, diubah UU HPP) dan tidak dipotong (Pasal 23 ayat (4) huruf c); ke WP orang pribadi dalam "
                "negeri pakai PPh 4(2) 'Dividen ke orang pribadi'. Penerima yang tersisa (mis. bentuk usaha tetap) — "
                "pastikan dengan konsultan."),
    # kode lama — tetap untuk dokumen lama, tidak ditawarkan untuk transaksi baru
    _wh("pph23", "bunga", "Bunga / Hadiah (kode lama — pilih Bunga atau Hadiah)", "15", mulai=_UU_PPH_2009,
        dasar="UU PPh Pasal 23 ayat (1) huruf a angka 2 & 4", sumber=_P23, ditawarkan=False,
        catatan="Label lama menggabungkan bunga (KOP 24-102-01) dan hadiah (KOP 24-100-01) — KOP tidak bisa dipastikan; "
                "dokumen lama diisi lewat `kop_map` (pph23:bunga) setelah diperiksa."),
    _wh("pph23", "dividen", "Dividen ke WP Badan (kode lama — umumnya bukan objek PPh)", "15", mulai=_UU_PPH_2009,
        dasar="UU PPh Pasal 23 ayat (1) huruf a angka 1; Pasal 4 ayat (3) huruf f", sumber=_P23 + ("UU_HPP_DIVIDEN",),
        ditawarkan=False,
        catatan="Sejak Tahun Pajak 2022 (UU HPP) dividen dalam negeri ke WP badan dalam negeri dikecualikan dari objek "
                "PPh (UU PPh Pasal 4 ayat (3) huruf f angka 1 huruf b) dan tidak dipotong PPh 23 (Pasal 23 ayat (4) "
                "huruf c). Potongan lama berlabel ini perlu diperiksa konsultan; KOP tidak diisi otomatis."),
    # ── PPh Pasal 4 ayat (2) — final ──
    _wh("pph42", "sewa_bangunan", "Sewa tanah/bangunan", "10", kop="28-403-02",
        kop_nama="Persewaan Tanah dan/atau Bangunan", mulai="2018-01-02", dasar="PP 34/2017 Pasal 4 ayat (1)",
        sumber=("PP_34_2017",)),
    _wh("pph42", "dividen_op", "Dividen ke WP orang pribadi dalam negeri (final)", "10", kop="28-419-01",
        kop_nama="Dividen yang Diterima/Diperoleh Wajib Pajak Orang Pribadi Dalam Negeri", mulai=_UU_PPH_2009,
        dasar="UU PPh Pasal 17 ayat (2c)", sumber=("UU_HPP_DIVIDEN",),
        catatan="Tidak terutang bila dividen diinvestasikan di Indonesia sesuai ketentuan (UU PPh Pasal 4 ayat (3) "
                "huruf f angka 1 huruf a, sejak Tahun Pajak 2022). Tarif 10% = REF DJP 28-419-01 (UU: paling tinggi "
                "10%, besaran diatur PP)."),
    # PP 9/2022 — pembayaran sejak 21 Feb 2022
    _wh("pph42", "konstruksi_sbu_kecil",
        "Pekerjaan konstruksi — SBU kualifikasi kecil / SKK perseorangan", "1.75", kop="28-409-22",
        kop_nama="Pekerjaan Konstruksi yang Dilakukan oleh Penyedia Jasa yang Memiliki Sertifikat Badan Usaha "
                 "Kualifikasi Kecil atau Sertifikat Kompetensi Kerja untuk Usaha Orang Perseorangan",
        mulai=_PP9_MULAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf a (PP 9/2022)", sumber=("PP_9_2022",)),
    _wh("pph42", "konstruksi_tanpa_sertifikat", "Pekerjaan konstruksi — tanpa SBU/SKK", "4", kop="28-409-23",
        kop_nama="Pekerjaan Konstruksi yang Dilakukan oleh Penyedia Jasa yang Tidak Memiliki Sertifikat Badan Usaha "
                 "Atau Sertifikat Kompetensi Kerja untuk Usaha Orang Perseorangan",
        mulai=_PP9_MULAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf b (PP 9/2022)", sumber=("PP_9_2022",)),
    _wh("pph42", "konstruksi_sbu_lain",
        "Pekerjaan konstruksi — penyedia lain (kualifikasi menengah/besar/spesialis)", "2.65", kop="28-409-24",
        kop_nama="Pekerjaan Konstruksi yang Dilakukan oleh Penyedia Jasa yang Memiliki Sertifikat Selain Sertifikat "
                 "Badan Usaha Kualifikasi Kecil atau Sertifikat Kompetensi Kerja untuk Usaha Orang Perseorangan",
        mulai=_PP9_MULAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf c (PP 9/2022)", sumber=("PP_9_2022",)),
    _wh("pph42", "konstruksi_terintegrasi_sbu", "Pekerjaan konstruksi terintegrasi — ber-SBU", "2.65",
        kop="28-409-25", kop_nama="Pekerjaan Konstruksi Terintegrasi yang Dilakukan oleh Penyedia Jasa yang Memiliki "
                                  "Sertifikat Badan Usaha",
        mulai=_PP9_MULAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf d (PP 9/2022)", sumber=("PP_9_2022",)),
    _wh("pph42", "konstruksi_terintegrasi_tanpa_sbu", "Pekerjaan konstruksi terintegrasi — tanpa SBU", "4",
        kop="28-409-26", kop_nama="Pekerjaan Konstruksi Terintegrasi yang Dilakukan oleh Penyedia Jasa yang Tidak "
                                  "Memiliki Sertifikat Badan Usaha",
        mulai=_PP9_MULAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf e (PP 9/2022)", sumber=("PP_9_2022",)),
    _wh("pph42", "konsultansi_konstruksi_sbu", "Konsultansi konstruksi (perencanaan/pengawasan) — ber-SBU/SKK", "3.5",
        kop="28-409-27", kop_nama="Jasa Konsultansi Konstruksi yang Dilakukan oleh Penyedia Jasa yang Memiliki "
                                  "Sertifikat Badan Usaha atau Sertifikat Kompetensi Kerja untuk Usaha Orang Perseorangan",
        mulai=_PP9_MULAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf f (PP 9/2022)", sumber=("PP_9_2022",)),
    _wh("pph42", "konsultansi_konstruksi_tanpa_sertifikat",
        "Konsultansi konstruksi (perencanaan/pengawasan) — tanpa SBU/SKK", "6", kop="28-409-28",
        kop_nama="Jasa Konsultansi Konstruksi yang Dilakukan oleh Penyedia Jasa yang Tidak Memiliki Sertifikat Badan "
                 "Usaha atau Sertifikat Kompetensi Kerja untuk Usaha Orang Perseorangan",
        mulai=_PP9_MULAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf g (PP 9/2022)", sumber=("PP_9_2022",)),
    # PP 51/2008 asli — HANYA pembayaran sebelum 21 Feb 2022 (kode lama; label lama "Besar"/"Kecil" keliru dikoreksi)
    _wh("pph42", "konstruksi_kecil", "Pelaksanaan konstruksi — kualifikasi usaha kecil (PP 51/2008)", "2",
        mulai=_PP51_MULAI, sampai=_PP51_SAMPAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf a", sumber=("PP_51_2008",),
        catatan="Untuk pembayaran sejak 21 Feb 2022 pakai kategori PP 9/2022."),
    _wh("pph42", "konstruksi_menengah", "Pelaksanaan konstruksi — kualifikasi selain kecil (PP 51/2008)", "3",
        mulai=_PP51_MULAI, sampai=_PP51_SAMPAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf c", sumber=("PP_51_2008",),
        catatan="Untuk pembayaran sejak 21 Feb 2022 pakai kategori PP 9/2022."),
    _wh("pph42", "konstruksi_besar", "Pelaksanaan konstruksi — tanpa kualifikasi usaha (PP 51/2008)", "4",
        mulai=_PP51_MULAI, sampai=_PP51_SAMPAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf b", sumber=("PP_51_2008",),
        catatan="Label lama 'Konstruksi (Besar)' keliru: tarif 4% PP 51/2008 = penyedia tanpa kualifikasi usaha."),
    _wh("pph42", "konstruksi_perencanaan", "Perencanaan/pengawasan konstruksi — dengan kualifikasi usaha (PP 51/2008)",
        "4", mulai=_PP51_MULAI, sampai=_PP51_SAMPAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf d",
        sumber=("PP_51_2008",), catatan="Label lama '… Kecil' keliru: 4% = penyedia dengan kualifikasi usaha."),
    _wh("pph42", "konstruksi_perencanaan_besar",
        "Perencanaan/pengawasan konstruksi — tanpa kualifikasi usaha (PP 51/2008)", "6", mulai=_PP51_MULAI,
        sampai=_PP51_SAMPAI, dasar="PP 51/2008 Pasal 3 ayat (1) huruf e", sumber=("PP_51_2008",),
        catatan="Label lama '… Besar' keliru: 6% = penyedia tanpa kualifikasi usaha."),
    _wh("pph42", "hak_tanah", "Pengalihan hak atas tanah/bangunan (disetor sendiri oleh penjual)", "2.5",
        mulai="2016-09-07", dasar="PP 34/2016 Pasal 2 ayat (1) huruf a", sumber=("PP_34_2016",), ditawarkan=False,
        catatan="PP 34/2016 Pasal 3 ayat (1): PPh disetor sendiri oleh penjual sebelum akta ditandatangani — bukan "
                "dipotong pembeli; tidak ditawarkan di form Pembayaran. Tanggal mulai = 30 hari sejak diundangkan "
                "8 Agustus 2016 (perkiraan hari)."),
)
_WH_BY_KEY: dict[tuple, dict] = {(o["wh_type"], o["code"]): o for o in WITHHOLDING_OBJECTS}
WH_RULE_TYPES = ("pph23", "pph42")
# Kategori PP 51/2008 → padanan PP 9/2022 (Pasal 3 ayat (1), golongan penyedia yang sama) untuk pesan galat saat kode
# dipakai di luar masa berlakunya. Hanya petunjuk: pengguna yang memilih; TIDAK mengganti kode otomatis.
WH_PADANAN: dict[tuple, str] = {
    ("pph42", "konstruksi_kecil"): "konstruksi_sbu_kecil",
    ("pph42", "konstruksi_menengah"): "konstruksi_sbu_lain",
    ("pph42", "konstruksi_besar"): "konstruksi_tanpa_sertifikat",
    ("pph42", "konstruksi_perencanaan"): "konsultansi_konstruksi_sbu",
    ("pph42", "konstruksi_perencanaan_besar"): "konsultansi_konstruksi_tanpa_sertifikat",
}


def _valid_on(o: dict, d: str) -> bool:
    return o["berlaku_mulai"] <= d and (o["berlaku_sampai"] is None or d <= o["berlaku_sampai"])


def withholding_object(wh_type: str, code: Optional[str], on_date: Optional[str] = None) -> Optional[dict]:
    """Objek PPh potong `(wh_type, code)`; dengan `on_date` hanya bila berlaku pada tanggal itu (selain itu None)."""
    o = _WH_BY_KEY.get((wh_type, code or ""))
    if o is None or (on_date is not None and not _valid_on(o, str(on_date)[:10])):
        return None
    return o


def withholding_date_issue(wh_type: str, code: Optional[str], on_date: str) -> Optional[str]:
    """Pesan bila kode yang DIKENAL tidak berlaku pada `on_date` (mis. konstruksi PP 51/2008 untuk pembayaran sejak
    21 Feb 2022), menyebut kode padanannya; None = berlaku / kode tidak dikenal (diputuskan pemanggil)."""
    d = str(on_date)[:10]
    o = withholding_object(wh_type, code)
    if o is None or _valid_on(o, d):
        return None
    new = [b if a == o["code"] else a for (t, a), b in WH_PADANAN.items() if t == wh_type and o["code"] in (a, b)]
    use = [r for r in (withholding_object(wh_type, c, d) for c in new) if r]
    hint = " / ".join(f"'{r['code']}' ({r['label']}, {persen(r['tarif_pct'], 2)})" for r in use)
    return (f"Jenis {wh_type} '{o['code']}' ({o['dasar']}) hanya berlaku untuk pembayaran {o['berlaku_mulai']} s.d. "
            f"{o['berlaku_sampai'] or 'sekarang'}, bukan {d} — "
            + (f"gunakan {hint}" if hint else "pilih jenis yang berlaku"))


def withholding_objects(wh_type: str, on_date: str, *, include_inactive: bool = False) -> list[dict]:
    """Daftar objek untuk tanggal: bawaan = yang berlaku & ditawarkan (transaksi baru); `include_inactive` = semua kode
    (termasuk kode lama/tidak berlaku, untuk menampilkan dokumen lama), urutan data."""
    d = str(on_date)[:10]
    return [o for o in WITHHOLDING_OBJECTS if o["wh_type"] == wh_type
            and (include_inactive or (o["ditawarkan"] and _valid_on(o, d)))]


def withholding_object_view(o: dict, on_date: Optional[str] = None) -> dict:
    """Bentuk JSON untuk API/UI: `rate` pecahan (SSOT-18) + `rate_pct` persen (satuan `wh_rate` API, P0-6)."""
    pct = o["tarif_pct"]
    return {"code": o["code"], "label": o["label"], "rate": float(pct / 100), "rate_pct": float(pct),
            "kop": o["kop"], "kop_nama": o["kop_nama"], "berlaku_mulai": o["berlaku_mulai"],
            "berlaku_sampai": o["berlaku_sampai"], "dasar": o["dasar"], "sumber": list(o["sumber"]),
            "ditawarkan": o["ditawarkan"], "catatan": o["catatan"],
            "berlaku": _valid_on(o, str(on_date)[:10]) if on_date else None}


# Kompatibel dengan pemakai lama (e-Bupot, tes): "<wh_type>:<kode>" → KOP bersumber (hanya objek ber-KOP).
KOP_DEFAULTS: dict[str, dict] = {
    f"{o['wh_type']}:{o['code']}": {"kode": o["kop"], "label": o["kop_nama"], "tarif_pct": o["tarif_pct"],
                                    "sumber": _KOP_SRC, "terverifikasi": True}
    for o in WITHHOLDING_OBJECTS if o["kop"]
}
BUPOT_TYPES = {"pph23": "PPh Pasal 23", "pph42": "PPh Pasal 4 ayat (2)"}   # PPh 21/26 → e-Bupot 21 (modul payroll)


def kop_for(wh_type: str, wh_subtype: Optional[str], overrides: Optional[dict] = None,
            on_date: Optional[str] = None) -> Optional[str]:
    """Kode objek pajak: Profil Pajak (`kop_map`, isian konsultan) > objek bersumber di atas (yang berlaku pada
    `on_date` bila diberikan) > None (baris ditahan)."""
    key = f"{wh_type}:{wh_subtype or ''}"
    ov = (overrides or {}).get(key)
    if ov:
        return str(ov).strip()
    o = withholding_object(wh_type, wh_subtype, on_date)
    return o["kop"] if o else None


KOP_PATTERN = re.compile(r"^\d{2}-\d{3}-\d{2}$")
