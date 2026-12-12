"""Aturan PPh 21 pegawai tetap sebagai DATA berlaku-tanggal (P1-2; audit data 2026-12-12: L-03, A3-02).

Mesin hitung (`services/_pph21/engine.py`) hanya membaca modul ini — tidak ada angka pajak lain yang ditulis di kode.
Setiap butir mencantumkan sumber (dokumen resmi yang diunduh & dibaca pada `RISET_TANGGAL`) dan dicek silang dengan
≥ 1 sumber lain (contoh perhitungan resmi di lampiran PMK 168/2023 dan Penjelasan PP 58/2023 dipakai sebagai tes).

**PERLU VERIFIKASI KONSULTAN PAJAK** sebelum dipakai untuk setoran/lapor resmi. Butir yang hanya punya sumber sekunder
ditandai `terverifikasi=False`.

Tabel TER (Lampiran PP 58/2023) diketik dari PDF resmi JDIH Kemenkeu; batas atas "sampai dengan" inklusif, baris
terakhir terbuka. Pembacaan OCR yang ragu dipastikan dari ejaan kata di naskah (mis. "lima juta empat ratus ribu").
"""
from __future__ import annotations

from decimal import Decimal

RISET_TANGGAL = "2026-12-12"
ENGINE_VERSION = "ter-2024.1"          # disimpan pada siklus payroll (`pph21_engine_version`)
METHOD_TER = "ter"

SOURCES: dict[str, dict] = {
    "PP_58_2023": {
        "judul": "PP 58/2023 tentang Tarif Pemotongan PPh Pasal 21 (TER bulanan kategori A/B/C & harian; berlaku "
                 "1 Januari 2024). Pasal 2 ayat (3)-(4): kategori menurut status PTKP pada awal tahun pajak. "
                 "Penjelasan Pasal 2 ayat (1): contoh Tuan R (K/0) — Jan–Nov TER, Desember tarif Pasal 17.",
        "url": ["https://jdih.kemenkeu.go.id/api/download/e47c3fc4-a912-4bf1-bcad-335fee3f71f8/2023pp058.pdf",
                "https://www.pajak.go.id/id/peraturan/vlJWafGb43"],
    },
    "PMK_168_2023": {
        "judul": "PMK 168/2023 juknis PPh 21/26: Pasal 5 ayat (3) bruto pegawai termasuk premi JKK/JKM/BPJS Kesehatan "
                 "yang dibayar pemberi kerja; Pasal 8 ayat (4) PKP dibulatkan ke bawah ribuan; Pasal 9 ayat (4) PTKP "
                 "keadaan awal tahun; Pasal 10 biaya jabatan 5% maks Rp500.000/bulan (Rp6.000.000/tahun), iuran "
                 "pensiun/JHT/JP pegawai, zakat lewat pemberi kerja; Pasal 15 masa pajak terakhir = selisih PPh "
                 "setahun (Pasal 17) dikurangi PPh yang dipotong Jan–masa sebelumnya. Lampiran: contoh Tuan A–H.",
        "url": ["https://jdih.kemenkeu.go.id/api/download/e60a82e0-b218-40f5-9d18-b924aa1e11ce/2023pmkeuangan168.pdf"],
    },
    "UU_HPP_2021": {
        "judul": "UU 7/2021 (HPP): Pasal 7 ayat (1) PTKP Rp54 jt diri, +Rp4,5 jt kawin, +Rp54 jt istri digabung, "
                 "+Rp4,5 jt per tanggungan (maks 3); Pasal 17 ayat (1) huruf a lapisan 5/15/25/30/35% (60 jt/250 jt/"
                 "500 jt/5 M) dengan contoh PKP Rp6 M → Rp1.794.000.000; Pasal 2 ayat (1a) NIK sebagai NPWP OP penduduk.",
        "url": ["https://jdih.kemenkeu.go.id/api/download/a9faab97-aca7-4f87-9fdc-faa8123d1454/7TAHUN2021UU.pdf"],
    },
    "UU_PPH_36_2008_PSL21_5A": {
        "judul": "UU 36/2008 Pasal 21 ayat (5a): tarif bagi WP yang tidak memiliki NPWP lebih tinggi 20% daripada tarif "
                 "bagi WP ber-NPWP. NIK berlaku sebagai NPWP (UU HPP Pasal 2 ayat (1a)) — perlu konsultan apakah NIK "
                 "yang belum dipadankan tetap dianggap ber-NPWP.",
        "url": ["https://jdih.kemenkeu.go.id/api/download/fulltext/2008/36TAHUN2008UU.htm"],
    },
    "PER_11_PJ_2025_PSL129": {
        "judul": "PER-11/PJ/2025 (22 Mei 2025) Pasal 129 ayat (1) huruf a & ayat (3): DPP & PPh pada Bukti Pemotongan "
                 "PPh Pasal 21/26 diisi dengan pembulatan ke rupiah penuh — kurang dari 0,50 ke bawah, sama dengan atau "
                 "lebih dari 0,50 ke atas (= `tax_rules_id.round_rupiah`, ROUND_HALF_UP). Naskah resmi dibaca "
                 "2026-12-12; tidak diubah PER-12/PJ/2026.",
        "url": ["https://www.pajak.go.id/id/peraturan/y3Q2jcvwL1"],
        "terverifikasi": True,
    },
    "CORETAX_BPMP_BPA1": {
        "judul": "Template XML & converter Excel resmi DJP (Coretax): BPMP (bukti potong bulanan pegawai tetap, root "
                 "MmPayrollBulk) dan BPA1 (bukti potong A1 masa pajak terakhir, root A1Bulk); kode objek 21-100-01 "
                 "pegawai tetap; Article21IncomeTax pada BPA1 'DIISI 0' (petunjuk converter).",
        "url": ["https://www.pajak.go.id/id/kenali-coretax/spt-tahunan/template-xml",
                "https://www.pajak.go.id/media/bpmp-043e3dc2", "https://www.pajak.go.id/media/bpa1-9e30156d",
                "https://www.pajak.go.id/media/bpa1-excel-to-xml-182c0d0f"],
    },
}

# ── PTKP (UU HPP Pasal 7 ayat (1); PMK 168/2023 Pasal 9) ────────────────────────────────────────────────────────
PTKP_DIRI = 54_000_000
PTKP_KAWIN = 4_500_000
PTKP_ISTRI_DIGABUNG = 54_000_000      # hanya SPT Tahunan suami (penghasilan istri digabung) — bukan pemotongan
PTKP_TANGGUNGAN = 4_500_000
PTKP_MAX_TANGGUNGAN = 3

# ── Kategori TER bulanan (PP 58/2023 Pasal 2 ayat (4)) ─────────────────────────────────────────────────────────
TER_CATEGORY_BY_STATUS = {
    "TK/0": "A", "TK/1": "A", "K/0": "A",
    "TK/2": "B", "TK/3": "B", "K/1": "B", "K/2": "B",
    "K/3": "C",
}

# ── Tabel TER bulanan (Lampiran PP 58/2023) — (batas atas inklusif rupiah | None = tak terbatas, tarif persen) ──
_D = Decimal
TER_MONTHLY: dict[str, tuple[tuple, ...]] = {
    "A": (
        (5_400_000, _D("0")), (5_650_000, _D("0.25")), (5_950_000, _D("0.5")), (6_300_000, _D("0.75")),
        (6_750_000, _D("1")), (7_500_000, _D("1.25")), (8_550_000, _D("1.5")), (9_650_000, _D("1.75")),
        (10_050_000, _D("2")), (10_350_000, _D("2.25")), (10_700_000, _D("2.5")), (11_050_000, _D("3")),
        (11_600_000, _D("3.5")), (12_500_000, _D("4")), (13_750_000, _D("5")), (15_100_000, _D("6")),
        (16_950_000, _D("7")), (19_750_000, _D("8")), (24_150_000, _D("9")), (26_450_000, _D("10")),
        (28_000_000, _D("11")), (30_050_000, _D("12")), (32_400_000, _D("13")), (35_400_000, _D("14")),
        (39_100_000, _D("15")), (43_850_000, _D("16")), (47_800_000, _D("17")), (51_400_000, _D("18")),
        (56_300_000, _D("19")), (62_200_000, _D("20")), (68_600_000, _D("21")), (77_500_000, _D("22")),
        (89_000_000, _D("23")), (103_000_000, _D("24")), (125_000_000, _D("25")), (157_000_000, _D("26")),
        (206_000_000, _D("27")), (337_000_000, _D("28")), (454_000_000, _D("29")), (550_000_000, _D("30")),
        (695_000_000, _D("31")), (910_000_000, _D("32")), (1_400_000_000, _D("33")), (None, _D("34")),
    ),
    "B": (
        (6_200_000, _D("0")), (6_500_000, _D("0.25")), (6_850_000, _D("0.5")), (7_300_000, _D("0.75")),
        (9_200_000, _D("1")), (10_750_000, _D("1.5")), (11_250_000, _D("2")), (11_600_000, _D("2.5")),
        (12_600_000, _D("3")), (13_600_000, _D("4")), (14_950_000, _D("5")), (16_400_000, _D("6")),
        (18_450_000, _D("7")), (21_850_000, _D("8")), (26_000_000, _D("9")), (27_700_000, _D("10")),
        (29_350_000, _D("11")), (31_450_000, _D("12")), (33_950_000, _D("13")), (37_100_000, _D("14")),
        (41_100_000, _D("15")), (45_800_000, _D("16")), (49_500_000, _D("17")), (53_800_000, _D("18")),
        (58_500_000, _D("19")), (64_000_000, _D("20")), (71_000_000, _D("21")), (80_000_000, _D("22")),
        (93_000_000, _D("23")), (109_000_000, _D("24")), (129_000_000, _D("25")), (163_000_000, _D("26")),
        (211_000_000, _D("27")), (374_000_000, _D("28")), (459_000_000, _D("29")), (555_000_000, _D("30")),
        (704_000_000, _D("31")), (957_000_000, _D("32")), (1_405_000_000, _D("33")), (None, _D("34")),
    ),
    "C": (
        (6_600_000, _D("0")), (6_950_000, _D("0.25")), (7_350_000, _D("0.5")), (7_800_000, _D("0.75")),
        (8_850_000, _D("1")), (9_800_000, _D("1.25")), (10_950_000, _D("1.5")), (11_200_000, _D("1.75")),
        (12_050_000, _D("2")), (12_950_000, _D("3")), (14_150_000, _D("4")), (15_550_000, _D("5")),
        (17_050_000, _D("6")), (19_500_000, _D("7")), (22_700_000, _D("8")), (26_600_000, _D("9")),
        (28_100_000, _D("10")), (30_100_000, _D("11")), (32_600_000, _D("12")), (35_400_000, _D("13")),
        (38_900_000, _D("14")), (43_000_000, _D("15")), (47_400_000, _D("16")), (51_200_000, _D("17")),
        (55_800_000, _D("18")), (60_400_000, _D("19")), (66_700_000, _D("20")), (74_500_000, _D("21")),
        (83_200_000, _D("22")), (95_600_000, _D("23")), (110_000_000, _D("24")), (134_000_000, _D("25")),
        (169_000_000, _D("26")), (221_000_000, _D("27")), (390_000_000, _D("28")), (463_000_000, _D("29")),
        (561_000_000, _D("30")), (709_000_000, _D("31")), (965_000_000, _D("32")), (1_419_000_000, _D("33")),
        (None, _D("34")),
    ),
}

# ── Tarif Pasal 17 ayat (1) huruf a (UU HPP) — (batas atas PKP | None, tarif) ─────────────────────────────────────
PASAL17_BRACKETS: tuple[tuple, ...] = (
    (60_000_000, _D("0.05")), (250_000_000, _D("0.15")), (500_000_000, _D("0.25")),
    (5_000_000_000, _D("0.30")), (None, _D("0.35")),
)

# ── Pengurang (PMK 168/2023 Pasal 10) ────────────────────────────────────────────────────────────────────────────
BIAYA_JABATAN_RATE = _D("0.05")
BIAYA_JABATAN_MAX_BULAN = 500_000
BIAYA_JABATAN_MAX_TAHUN = 6_000_000
PKP_PEMBULATAN = 1_000                 # dibulatkan ke bawah hingga ribuan rupiah penuh (Pasal 8 ayat (4))
TARIF_TANPA_NPWP_FAKTOR = _D("1.2")    # UU PPh Pasal 21 ayat (5a): lebih tinggi 20%

# ── Unsur bruto dari BPJS (PMK 168/2023 Pasal 5 ayat (3) huruf d & e; Pasal 7 huruf c) ──────────────────────────
# Premi JKK, JKM dan BPJS Kesehatan yang dibayar pemberi kerja = penghasilan bruto pegawai. Iuran JHT/JP porsi
# pemberi kerja BUKAN bruto (dikecualikan). Iuran JHT/JP porsi pegawai = pengurang di perhitungan setahun.
BPJS_BRUTO_KEYS = ("jkk_employer", "jkm_employer", "jkes_employer")
IURAN_PENSIUN_PEGAWAI_KEYS = ("jht_employee", "jp_employee")

# ── Coretax e-Bupot 21 ───────────────────────────────────────────────────────────────────────────────────────────
# terverifikasi (CORETAX_BPMP_BPA1): sheet REF converter BPMP/BPA1 — 21-100-01 pegawai tetap; CounterpartOpt Resident /
# Foreign; status PTKP TK/0-3, K/0-3, HB/0-3 (tidak ada K/I → K/I/n dipotong sebagai K/n, lihat engine).
# HB/0-3 (status PTKP lain di referensi DJP) belum didukung mesin TER — karyawan berstatus itu ditolak sebagai status
# tak dikenal sampai kategori TER-nya dipastikan konsultan (PP 58/2023 Pasal 2 ayat (4) hanya menyebut TK & K).
KOP_PEGAWAI_TETAP = "21-100-01"
CORETAX_STATUS_PTKP = ("TK/0", "TK/1", "TK/2", "TK/3", "K/0", "K/1", "K/2", "K/3")
CORETAX_COUNTERPART_OPT = {"resident": "Resident", "foreign": "Foreign"}

RULESETS: tuple[dict, ...] = (
    {"effective_from": "2024-01-01", "version": ENGINE_VERSION,
     "sources": ["PP_58_2023", "PMK_168_2023", "UU_HPP_2021", "UU_PPH_36_2008_PSL21_5A", "PER_11_PJ_2025_PSL129"]},
)


def ruleset_for(period: str) -> dict | None:
    """Ruleset yang berlaku untuk periode `YYYY-MM` (None = sebelum TER berlaku → tidak dihitung mesin ini)."""
    hit = None
    for rs in RULESETS:
        if f"{period}-01" >= rs["effective_from"]:
            hit = rs
    return hit
