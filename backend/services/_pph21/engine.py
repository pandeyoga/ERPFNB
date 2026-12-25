"""Mesin PPh 21 pegawai tetap — fungsi hitung MURNI (tanpa DB), angka dari `services/_pph21/rules.py`.

P1-2 (audit data 2026-12-12: L-03 / A3-02). Alur PMK 168/2023 Pasal 15:
- masa pajak SELAIN masa terakhir: TER bulanan (PP 58/2023) × penghasilan bruto sebulan (`monthly_ter`);
- masa pajak TERAKHIR (Desember, atau bulan berhenti bekerja): PPh setahun/bagian tahun dengan tarif Pasal 17
  dikurangi PPh yang sudah dipotong masa sebelumnya (`final_period`) — boleh negatif (lebih potong → dikembalikan ke
  pegawai, PMK 168/2023 Lampiran I.2).

Bruto pegawai tetap = seluruh penghasilan dari pemberi kerja (gaji, tunjangan, lembur, SC/insentif) + premi JKK, JKM,
BPJS Kesehatan porsi pemberi kerja (`bruto_with_bpjs`). Gross-up (tunjangan PPh) belum didukung.
PERLU VERIFIKASI KONSULTAN PAJAK.
"""
from __future__ import annotations

from decimal import ROUND_FLOOR, Decimal
from typing import Iterable, Optional

from services._pph21 import rules
from services.tax_rules_id import normalize_npwp, round_rupiah, valid_nik


def _dec(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x if x is not None else 0))


# ── Status PTKP & kategori ─────────────────────────────────────────────────────────────────────────────────────
def withholding_status(status) -> tuple[str, list[str]]:
    """Status PTKP untuk PEMOTONGAN. `K/I/n` (istri digabung) hanya relevan di SPT Tahunan suami → dipotong sebagai
    `K/n` dengan catatan. Status tak dikenal → ValueError.

    Sebagian terverifikasi: referensi status PTKP converter BPMP/BPA1 resmi DJP hanya memuat TK/0-3, K/0-3, HB/0-3
    (tidak ada K/I), dan PMK 168/2023 Pasal 9 ayat (4) memakai keadaan awal tahun. Pemetaan K/I/n → K/n sendiri tidak
    ditulis eksplisit di peraturan — tetap perlu konsultan."""
    s = str(status or "TK/0").strip().upper().replace(" ", "")
    notes: list[str] = []
    if s.startswith("K/I/"):
        s = "K/" + s.rsplit("/", 1)[-1]
        notes.append("Status K/I hanya untuk SPT Tahunan suami (penghasilan istri digabung) — pemotongan memakai "
                     f"{s} (perlu konsultan)")
    if s not in rules.TER_CATEGORY_BY_STATUS:
        raise ValueError(f"Status PTKP tidak dikenal: {status!r}")
    return s, notes


def ptkp_amount(status) -> int:
    """PTKP setahun untuk status pemotongan (UU HPP Pasal 7 ayat (1))."""
    s, _ = withholding_status(status)
    kawin, n = s.split("/")
    n = min(int(n), rules.PTKP_MAX_TANGGUNGAN)
    return rules.PTKP_DIRI + (rules.PTKP_KAWIN if kawin == "K" else 0) + n * rules.PTKP_TANGGUNGAN


def ter_category(status) -> str:
    s, _ = withholding_status(status)
    return rules.TER_CATEGORY_BY_STATUS[s]


def ter_rate(category: str, bruto) -> Decimal:
    """Tarif efektif bulanan (persen) untuk bruto sebulan pada kategori A/B/C."""
    table = rules.TER_MONTHLY.get(category)
    if table is None:
        raise ValueError(f"Kategori TER tidak dikenal: {category!r}")
    b = _dec(bruto)
    for upper, pct in table:
        if upper is None or b <= upper:
            return pct
    raise AssertionError("tabel TER harus diakhiri baris terbuka")


def has_tax_id(npwp=None, nik=None) -> bool:
    """Ber-NPWP bila NPWP 15/16 digit valid atau NIK 16 digit (NIK = NPWP OP penduduk, UU HPP Pasal 2 ayat (1a))."""
    return bool(normalize_npwp(npwp) or valid_nik(nik))


def _surcharge(has_id: bool) -> Decimal:
    return Decimal(1) if has_id else rules.TARIF_TANPA_NPWP_FAKTOR


# ── Bruto ───────────────────────────────────────────────────────────────────────────────────────────────────────
def bruto_with_bpjs(cash_bruto, bpjs_detail: Optional[dict]) -> Decimal:
    """Bruto PPh 21 = penghasilan tunai + premi JKK/JKM/BPJS Kesehatan yang dibayar pemberi kerja."""
    d = bpjs_detail or {}
    return _dec(cash_bruto) + sum((_dec(d.get(k)) for k in rules.BPJS_BRUTO_KEYS), Decimal(0))


def iuran_pensiun_pegawai(bpjs_detail: Optional[dict]) -> Decimal:
    """Iuran JHT + JP porsi pegawai (pengurang di perhitungan setahun, PMK 168/2023 Pasal 10 ayat (1) huruf b)."""
    d = bpjs_detail or {}
    return sum((_dec(d.get(k)) for k in rules.IURAN_PENSIUN_PEGAWAI_KEYS), Decimal(0))


# ── Masa selain masa terakhir ────────────────────────────────────────────────────────────────────────────────────
def monthly_ter(bruto, status, *, tax_id: bool = True) -> dict:
    """PPh 21 sebulan = TER(kategori status awal tahun, bruto) × bruto (dibulatkan rupiah penuh)."""
    s, notes = withholding_status(status)
    cat = rules.TER_CATEGORY_BY_STATUS[s]
    b = _dec(bruto)
    if b < 0:
        raise ValueError("Bruto PPh 21 tidak boleh negatif")
    pct = ter_rate(cat, b)
    factor = _surcharge(tax_id)
    pph = round_rupiah(b * pct / 100 * factor)
    if not tax_id:
        notes.append("Tanpa NPWP/NIK valid — tarif 20% lebih tinggi (UU PPh Pasal 21 ayat (5a))")
    return {"metode": "ter_bulanan", "status_ptkp": s, "kategori": cat, "bruto": b, "tarif_persen": pct,
            "faktor_tanpa_npwp": factor, "pph21": pph, "catatan": notes}


# ── Pasal 17 ────────────────────────────────────────────────────────────────────────────────────────────────────
def pasal17_tax(pkp) -> Decimal:
    """PPh terutang atas PKP setahun dengan lapisan Pasal 17 ayat (1) huruf a (UU HPP)."""
    pkp = _dec(pkp)
    if pkp <= 0:
        return Decimal(0)
    tax, lower = Decimal(0), Decimal(0)
    for upper, rate in rules.PASAL17_BRACKETS:
        top = pkp if upper is None else min(pkp, Decimal(upper))
        if top > lower:
            tax += (top - lower) * rate
        if upper is None or pkp <= upper:
            break
        lower = Decimal(upper)
    return round_rupiah(tax)


def biaya_jabatan(bruto_setahun, bulan_bekerja: int) -> Decimal:
    cap = min(Decimal(rules.BIAYA_JABATAN_MAX_BULAN) * int(bulan_bekerja), Decimal(rules.BIAYA_JABATAN_MAX_TAHUN))
    return min(_dec(bruto_setahun) * rules.BIAYA_JABATAN_RATE, cap)


def final_period(*, bruto_setahun, bulan_bekerja: int, status, pph21_dipotong_sebelumnya=0, iuran_pensiun=0,
                 zakat=0, disetahunkan: bool = False, tax_id: bool = True, neto_tempat_lama=0, pph21_tempat_lama=0) -> dict:
    """PPh 21 masa pajak terakhir (PMK 168/2023 Pasal 15 ayat (1) huruf b & ayat (3)).

    `bruto_setahun`/`iuran_pensiun`/`zakat` = jumlah Januari (atau bulan mulai bekerja) s.d. masa terakhir;
    `bulan_bekerja` = jumlah bulan bekerja pada pemberi kerja ini tahun ini (batas biaya jabatan Rp500.000 × bulan);
    `disetahunkan` hanya bila kewajiban pajak subjektif dimulai/berakhir di tengah tahun (mis. pegawai asing datang/
    meninggalkan Indonesia) — pegawai yang sekadar masuk/berhenti bekerja TIDAK disetahunkan (contoh Tuan B & D).
    `neto_tempat_lama`/`pph21_tempat_lama` = dari bukti potong masa terakhir pemberi kerja sebelumnya di tahun yang sama,
    bila pegawai menyerahkannya (Lampiran I.2.2.2, Tuan D di PT AB). Yang lebih dipotong tempat lama tidak dikembalikan di sini.
    Hasil `pph21_masa_terakhir` negatif = lebih dipotong (dikembalikan ke pegawai)."""
    s, notes = withholding_status(status)
    n = int(bulan_bekerja)
    if not 1 <= n <= 12:
        raise ValueError("bulan_bekerja harus 1–12")
    bruto = _dec(bruto_setahun)
    bj = biaya_jabatan(bruto, n)
    iuran, zk = _dec(iuran_pensiun), _dec(zakat)
    neto = bruto - bj - iuran - zk + _dec(neto_tempat_lama)
    neto_dasar = neto * 12 / n if disetahunkan else neto
    ptkp = Decimal(ptkp_amount(s))
    pkp = max(Decimal(0), neto_dasar - ptkp)
    pkp = (pkp / rules.PKP_PEMBULATAN).to_integral_value(rounding=ROUND_FLOOR) * rules.PKP_PEMBULATAN
    pajak_setahun = pasal17_tax(pkp)
    pajak = round_rupiah(pajak_setahun * n / 12) if disetahunkan else pajak_setahun
    lama = {}
    if _dec(neto_tempat_lama) or _dec(pph21_tempat_lama):
        lama = {"neto_tempat_lama": _dec(neto_tempat_lama), "pph21_tempat_lama": _dec(pph21_tempat_lama)}
    factor = _surcharge(tax_id)
    if not tax_id:
        pajak = round_rupiah(pajak * factor)
        notes.append("Tanpa NPWP/NIK valid — tarif 20% lebih tinggi (UU PPh Pasal 21 ayat (5a))")
    if lama:
        pajak = max(pajak - lama["pph21_tempat_lama"], Decimal(0))
    dipotong = _dec(pph21_dipotong_sebelumnya)
    return {"metode": "masa_terakhir_pasal17", "status_ptkp": s, "bulan_bekerja": n, "disetahunkan": disetahunkan,
            "bruto_setahun": bruto, "biaya_jabatan": bj, "iuran_pensiun": iuran, "zakat": zk, "neto": neto,
            "neto_disetahunkan": neto_dasar if disetahunkan else None, "ptkp": ptkp, "pkp": pkp,
            "pph21_setahun_pasal17": pajak_setahun, "pph21_terutang": pajak, "faktor_tanpa_npwp": factor,
            "pph21_dipotong_sebelumnya": dipotong, "pph21_masa_terakhir": pajak - dipotong, "catatan": notes, **lama}


def to_jsonable(d):
    """Decimal → float (semua nilai rupiah/tarif di sini terwakili tepat) agar bisa disimpan di MongoDB / JSON."""
    if isinstance(d, Decimal):
        return float(d)
    if isinstance(d, dict):
        return {k: to_jsonable(v) for k, v in d.items()}
    if isinstance(d, (list, tuple)):
        return [to_jsonable(x) for x in d]
    return d


def sum_dec(values: Iterable) -> Decimal:
    return sum((_dec(v) for v in values), Decimal(0))


def preview(monthly_bruto, status) -> dict:
    """Pratinjau kalkulator (Pusat Pajak): bruto sebulan tetap 12 bulan → PPh Jan–Nov (TER) dan Desember (Pasal 17
    setahun − 11 × TER), tanpa iuran/zakat. Kunci lama (`monthly_tax`, `annual_*`, `effective_rate`) dipertahankan."""
    m = monthly_ter(monthly_bruto, status)
    f = final_period(bruto_setahun=m["bruto"] * 12, bulan_bekerja=12, status=m["status_ptkp"],
                     pph21_dipotong_sebelumnya=m["pph21"] * 11)
    return to_jsonable({
        "metode": "TER PP 58/2023 (Jan–Nov) + Pasal 17 setahun (Desember)", "monthly_gross": m["bruto"],
        "ptkp_status": m["status_ptkp"], "ter_category": m["kategori"], "ter_rate_pct": m["tarif_persen"],
        "monthly_tax": m["pph21"], "effective_rate": m["tarif_persen"], "annual_gross": f["bruto_setahun"],
        "biaya_jabatan": f["biaya_jabatan"], "ptkp_annual": f["ptkp"], "annual_pkp": f["pkp"],
        "annual_tax": f["pph21_terutang"], "december_tax": f["pph21_masa_terakhir"],
        "engine_version": rules.ENGINE_VERSION, "catatan": m["catatan"],
        "perlu_konsultan": "Perhitungan mengikuti PP 58/2023 & PMK 168/2023 — perlu verifikasi konsultan pajak"})
