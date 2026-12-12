"""Aturan pajak keluaran Indonesia sebagai DATA + fungsi hitung murni (P1-1; audit data 2026-12-12: L-13, L-14).

Satu tempat untuk tarif PPN berlaku-tanggal, metode DPP (harga jual vs nilai lain 11/12), kode transaksi faktur,
pembulatan rupiah, format identitas (NPWP 16 digit, NIK, NITKU 22 digit), dan kode objek pajak e-Bupot Unifikasi.
Kode lain TIDAK boleh menulis angka/format pajak sendiri — baca dari modul ini (De5 / AM-7: aturan pajak tak terparameter).

**PERLU VERIFIKASI KONSULTAN PAJAK (KP-01).** Catatan riset (12 Des 2026): halaman resmi pajak.go.id & jdih.kemenkeu.go.id
TIDAK bisa diunduh dari lingkungan pengembangan (DNS diblokir); setiap butir di bawah berasal dari hasil penelusuran yang
mengutip halaman resmi tsb (judul/URL tercantum) dan dicek silang dengan ≥ 1 sumber lain. Butir yang hanya punya sumber
sekunder ditandai `terverifikasi=False`: dipakai sebagai bawaan tetapi keluaran memberi peringatan sampai dikonfirmasi
lewat Profil Pajak; butir tanpa sumber sama sekali (mis. sebagian besar kode objek pajak) tidak diisi — tidak ditebak.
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
        "url": ["https://www.pajak.go.id/id/node/113453",
                "https://jdih.kemenkeu.go.id/api/download/ad276b82-94bd-4197-b409-af33e2842cd6/2024pmkeuangan131.pdf",
                "https://pwc.com/id/en/taxflash/assets/english/2025/taxflash-2025-01.pdf"],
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
        "judul": "PER-11/PJ/2025 Pasal 129 ayat (2)-(3): DPP, PPN, PPnBM di faktur & SPT Masa PPN dibulatkan ke rupiah "
                 "penuh; pecahan < 0,50 ke bawah, ≥ 0,50 ke atas (contoh 1.500.000,49 → 1.500.000; 1.900.000,50 → "
                 "1.900.001). SUMBER BERTENTANGAN: Pajakku menyebut 0,50 dibulatkan ke bawah — perlu konsultan.",
        "url": ["https://ortax.org/pahami-ketentuan-pembulatan-dalam-administrasi-pajak-era-coretax",
                "https://klikpajak.id/blog/berita-regulasi/cara-pembulatan-ppn-di-e-faktur-yang-benar/",
                "https://pajakku.com/artikel/ketentuan-pembulatan-dpp-dan-pph-pada-bupot-pph-pasal-21"],
    },
    "CORETAX_NSFP": {
        "judul": "Coretax: NSFP 17 digit diberikan OTOMATIS oleh DJP saat faktur ditandatangani & berhasil diunggah "
                 "(approved); PKP tidak lagi meminta/mengalokasikan nomor sendiri",
        "url": ["https://pajak.go.id/id/coretaxpedia/nomor-seri-faktur-pajak",
                "https://news.ddtc.co.id/berita/nasional/1806400/coretax-djp-nsfp-bakal-diberikan-otomatis-setelah-pkp-submit-faktur"],
    },
    "CORETAX_XML_FAKTUR": {
        "judul": "Impor faktur keluaran Coretax memakai XML (template + converter Excel→XML resmi DJP). Struktur elemen "
                 "(TaxInvoiceBulk/TIN/ListOfTaxInvoice/TaxInvoice/.../ListOfGoodService/GoodService) dicocokkan dari "
                 "≥ 2 implementasi independen yang mengikuti template DJP v1.4–v1.6 — cocokkan dengan template TERBARU.",
        "url": ["https://www.pajak.go.id/id/reformdjp/coretax/template-xml-dan-converter-excel-ke-xml",
                "https://docs.ifs.com/ifsclouddocs/25r1/lang/en/CountrySolutions/CountrySolution_pdf/IndonesiaCountrySolution.pdf",
                "https://github.com/JoanJuone/coretax-xml",
                "https://github.com/raw-dani/Coretax-XML-for-Zohobooks-Invoice"],
    },
    "CORETAX_IDENTITAS_PEMBELI": {
        "judul": "Identitas pembeli faktur: TIN (NPWP 16 digit; NIK yang sudah jadi NPWP tetap TIN), National ID (NIK, "
                 "BuyerTin diisi 0000000000000000), Passport, Other",
        "url": ["https://pajak.go.id/id/coretaxpedia/pencantuman-identitas-pembeli",
                "https://news.ddtc.co.id/berita/nasional/1812741/faktur-pajak-bagi-op-yang-belum-terdaftar-npwp-diisi-0000000000000000"],
    },
    "PMK_112_2022": {
        "judul": "NPWP 16 digit (PMK 112/2022 jo. PMK 136/2023): WP badan lama = '0' + NPWP 15 digit; OP = NIK",
        "url": ["https://www.pajak.go.id/sites/default/files/2022-07/SP-43%202022%20NPWP%20Format%20Baru%20PMK%20112%202022.pdf",
                "https://www.pwc.com/id/en/taxflash/assets/english/2022/taxflash-2022-15.pdf"],
    },
    "NITKU": {
        "judul": "NITKU 22 digit = NPWP pusat 16 digit + 6 digit nomor urut dari sistem DJP (pusat: 000000 — hanya "
                 "judul berita DDTC, perlu konfirmasi)",
        "url": ["https://www.pajak.go.id/index.php/system/files/2023-12/FAQ%20Terkait%20NITKU.pdf"],
    },
    "PBJT_RESTORAN": {
        "judul": "Makanan/minuman di restoran bukan objek PPN; dikenai PBJT daerah (UU 1/2022 HKPD Pasal 50-51, tarif "
                 "maks. 10% per Perda)",
        "url": ["https://www.pajak.go.id/id/artikel/makan-di-restoran-tidak-kena-ppn",
                "https://news.ddtc.co.id/berita/nasional/43965/djp-jelaskan-lagi-aturan-pajak-makanan-dan-minuman-di-uu-hkpd"],
    },
    "PEDAGANG_ECERAN": {
        "judul": "PKP pedagang eceran: faktur pajak digunggung tanpa identitas pembeli, direkap (bukan e-Faktur per "
                 "transaksi) — PER-11/PJ/2025 Pasal 51-55. Format XML rekap digunggung SPT Masa PPN belum diverifikasi.",
        "url": ["https://ortax.org/ketentuan-faktur-pajak-bagi-pedagang-eceran",
                "https://pajakku.com/artikel/panduan-faktur-pajak-pedagang-eceran-digunggung-terbaru"],
    },
    "KOP_PER_24_PJ_2021": {
        "judul": "Kode objek pajak e-Bupot Unifikasi: Lampiran PER-24/PJ/2021 (diubah KEP-143/2022). Daftar lengkap "
                 "TIDAK bisa diunduh saat riset — hanya kode yang ditemukan dengan sumber yang dipakai otomatis.",
        "url": ["https://www.pajak.go.id/sites/default/files/Lampiran_PER-24_PJ_2021.pdf",
                "https://ortax.org/perhatikan-ada-perubahan-kode-objek-pajak-pada-aplikasi-e-bupot-unifikasi"],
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
)

EFAKTUR_FORMATS = {
    "coretax_xml": "XML impor faktur keluaran Coretax (TaxInvoiceBulk) — bawaan sejak 2025",
    "efaktur_csv_legacy": "CSV e-Faktur Desktop lama (FK/FD) — hanya untuk kebutuhan transisi; nomor faktur dari DJP",
}
CORETAX_VAT_RATE_PCT = 12            # VATRate pada XML Coretax (persen) — dari PPN_RATE_TABLE per tanggal
CORETAX_DEFAULT_UNIT = "UM.0018"      # satuan "Unit" (daftar kode UM.xxxx di sheet Ref template DJP) — perlu verifikasi
CORETAX_DEFAULT_GOODS_CODE = "000000"  # kode barang/jasa umum
CORETAX_OPT = {"barang": "A", "jasa": "B"}

# ── Identitas ───────────────────────────────────────────────────────────────────────────────────────────────────────
EMPTY_TIN = "0000000000000000"
BUYER_DOC_TYPES = {"TIN": "NPWP", "National ID": "NIK", "Passport": "Paspor", "Other": "Identitas lain"}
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
    """Pembulatan rupiah penuh (PER-11/PJ/2025 Pasal 129 ayat (3) — setengah ke atas; perlu konsultan)."""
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
    baris persis = nilai dokumen (selisih per baris < Rp1 dari 12% × DPP nilai lain baris — perlu konsultan)."""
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
KOP_DEFAULTS: dict[str, dict] = {
    "pph23:sewa": {"kode": "24-100-02", "label": "Sewa & penghasilan lain sehubungan penggunaan harta (selain tanah/"
                   "bangunan)", "sumber": "https://news.ddtc.co.id/berita/nasional/43462/kode-objek-pajak-untuk-bukti-potong-pph-pasal-23-atas-sewa",
                   "terverifikasi": False},
    "pph42:sewa_bangunan": {"kode": "28-403-02", "label": "Persewaan tanah dan/atau bangunan",
                            "sumber": "https://news.ddtc.co.id/literasi/tips-trik/45850/cara-buat-bukti-potong-sewa-tanahbangunan-melalui-e-bupot-unifikasi",
                            "terverifikasi": False},
}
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
