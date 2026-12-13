"""Upah lembur untuk payroll (S-08 / A3-08 / KP-08; P1-2) — hitung murni + aturan sebagai data.

Lembur DISETUJUI (manajer toko berlingkup, `services/self_service.py`) dibayar lewat payroll: baris disatukan per
(karyawan, tanggal), jam pertama 1,5× upah sejam, jam berikutnya 2× (PP 35/2021 Pasal 31 ayat (1), hari kerja);
upah sejam = 1/173 × upah sebulan (Pasal 32). Upah sebulan = gaji pokok + tunjangan Salary Master (semua komponen
Salary Master dianggap tunjangan tetap). Batas 4 jam/hari & 18 jam/minggu (Pasal 26) → peringatan, bukan blokir.

PERLU VERIFIKASI KONSULTAN KETENAGAKERJAAN: naskah resmi PP 35/2021 tidak bisa diunduh saat riset (verifikasi ulang
12 Des 2026: peraturan.go.id memutus koneksi, peraturan.bpk.go.id menampilkan tantangan Cloudflare, JDIH Kemnaker tidak
terjangkau — lihat docs/tax/VERIFIKASI_PAJAK_2026-12.md; sumber sekunder di bawah); lembur hari istirahat mingguan/libur resmi (pengali 2×/3×/4×) BELUM didukung — pengajuan lembur tidak
mencatat jenis hari.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date as _date
from decimal import Decimal

from core.money import cents_to_float, to_cents
from services.tax_rules_id import round_rupiah

RISET_TANGGAL = "2026-12-12"
SOURCES = {
    "PP_35_2021": {
        "judul": "PP 35/2021 Pasal 26 ayat (1) (lembur maks 4 jam/hari & 18 jam/minggu), Pasal 31 ayat (1) (hari kerja: "
                 "jam pertama 1,5×, jam berikutnya 2× upah sejam), Pasal 32 (upah sejam = 1/173 × upah sebulan)",
        "url": ["https://www.hukumonline.com/klinik/a/cara-hitung-upah-lembur-per-jam-ini-rumusnya!-lt4b7e3965556d3/",
                "https://www.online-pajak.com/pajak/kalkulator-lembur-rumus-upah-lembur-sesuai-pp-35-2021/",
                "https://peraturan.go.id/files3/pp-no-35-tahun-2021_asli.pdf"],
        "terverifikasi": False,
    },
}
PEMBAGI_UPAH_SEJAM = 173
PENGALI_JAM_PERTAMA = Decimal("1.5")
PENGALI_JAM_BERIKUTNYA = Decimal("2")
MAKS_JAM_HARI = 4
MAKS_JAM_MINGGU = 18


def weighted_hours(hours) -> Decimal:
    """Jam tertimbang satu hari kerja: jam pertama ×1,5, sisanya ×2 (pecahan jam ikut proporsional)."""
    h = Decimal(str(hours or 0))
    if h <= 0:
        return Decimal(0)
    first = min(h, Decimal(1))
    return first * PENGALI_JAM_PERTAMA + (h - first) * PENGALI_JAM_BERIKUTNYA


def overtime_pay(upah_sebulan, requests: list[dict], *, name: str = "") -> dict:
    """Upah lembur dari daftar pengajuan disetujui (`date`, `hours`, `id`). Return nominal (rupiah penuh) + rincian."""
    by_date: dict[str, Decimal] = defaultdict(Decimal)
    for r in requests:
        by_date[str(r.get("date"))[:10]] += Decimal(str(r.get("hours") or 0))
    upah = Decimal(str(upah_sebulan or 0))
    hourly = upah / PEMBAGI_UPAH_SEJAM
    weighted = sum((weighted_hours(h) for h in by_date.values()), Decimal(0))
    warnings: list[str] = []
    by_week: dict[tuple, Decimal] = defaultdict(Decimal)
    for d, h in sorted(by_date.items()):
        if h > MAKS_JAM_HARI:
            warnings.append(f"{name}: lembur {d} {h} jam > {MAKS_JAM_HARI} jam/hari (PP 35/2021 Pasal 26)")
        try:
            by_week[_date.fromisoformat(d).isocalendar()[:2]] += h
        except ValueError:
            pass
    for (y, w), h in sorted(by_week.items()):
        if h > MAKS_JAM_MINGGU:
            warnings.append(f"{name}: lembur minggu {y}-W{w:02d} {h} jam > {MAKS_JAM_MINGGU} jam/minggu (PP 35/2021)")
    if requests and upah <= 0:
        warnings.append(f"{name}: upah sebulan 0 — upah lembur tidak bisa dihitung")
    return {"hours": float(sum(by_date.values(), Decimal(0))), "weighted_hours": float(weighted),
            # rupiah penuh (round_rupiah, PP 35/2021) → rupiah lewat sen, tepat
            "hourly_wage": cents_to_float(to_cents(round_rupiah(hourly))),
            "amount": cents_to_float(to_cents(round_rupiah(hourly * weighted))),
            "request_ids": [r["id"] for r in requests], "doc_nos": [r.get("doc_no") for r in requests],
            "warnings": warnings}
