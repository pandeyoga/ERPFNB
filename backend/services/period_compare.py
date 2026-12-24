"""Jendela pembanding antarperiode — satu aturan untuk Perbandingan, Profit & Loss, fluktuasi tutup buku & briefing.

M-023 (uji pemilik 2026-12): bulan yang masih berjalan dulu dibandingkan dengan bulan lalu yang PENUH, sehingga setiap
tengah bulan semua angka tampak turun. Aturannya kini:

- bulan yang sudah lewat → bulan penuh vs bulan penuh;
- bulan yang masih berjalan → tanggal 1 s.d. hari lengkap terakhir (`services/sales_days.py`, sama dengan Sales Trend: semua
  toko yang ditunggu sudah tervalidasi; hari sesudahnya belum dilaporkan, bukan penjualan Rp 0) vs rentang hari yang sama
  di bulan pembanding. Cakupan yang memang tidak punya penjualan (pusat) dan metrik non-penjualan (pembelian, PO, GR) memakai s.d. hari ini;
- bulan yang belum berjalan, atau bulan berjalan yang penjualannya belum ada yang divalidasi sementara bulan pembanding
  punya → tidak dibandingkan (`comparable=False` + `note`), bukan −100%.

`label` menyebut rentangnya ("1–23 Des vs 1–23 Nov") dan ditampilkan apa adanya di layar.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Optional

from core import clock
from core.exceptions import ValidationError
from services import outlet_reads, sales_days


@dataclass(frozen=True)
class CompareWindow:
    period: str
    previous: str
    date_from: str
    date_to: str
    prev_from: str
    prev_to: str
    partial: bool                  # bulan berjalan: rentang hari yang sama, bukan bulan penuh
    comparable: bool = True
    note: Optional[str] = None

    @property
    def current_label(self) -> str:
        return _range_label(self.date_from, self.date_to) if self.partial else clock.period_label(self.period)

    @property
    def previous_label(self) -> str:
        return _range_label(self.prev_from, self.prev_to) if self.partial else clock.period_label(self.previous)

    @property
    def label(self) -> str:
        same_year = self.period[:4] == self.previous[:4]
        if self.partial and same_year:       # "1–23 Des vs 1–23 Nov"
            return f"{self.current_label[:-5]} vs {self.previous_label[:-5]}"
        return f"{self.current_label} vs {self.previous_label}"

    def as_dict(self) -> dict[str, Any]:
        """Bagian respons yang sama di semua layar pembanding."""
        return {"label": self.label, "current_label": self.current_label, "previous_label": self.previous_label,
                "partial": self.partial, "comparable": self.comparable, "note": self.note,
                "range": {"from": self.date_from, "to": self.date_to},
                "previous_range": {"from": self.prev_from, "to": self.prev_to}}


def _range_label(first: str, last: str) -> str:
    a, b = int(first[8:10]), int(last[8:10])
    return f"{a}–{b} {clock.period_label(first[:7])}" if a != b else f"{a} {clock.period_label(first[:7])}"


def cogs_gap_note(window: CompareWindow, *, current: int, current_month: int, previous: int,
                  previous_month: int) -> Optional[str]:
    """Alasan HPP (dan laba kotor/bersih) kedua sisi TIDAK sebanding, atau None bila sebanding.

    HPP dicatat saat stok opname diposting, bukan setiap hari. Bila di salah satu rentang HPP-nya nol (opname belum
    diposting, atau diposting sesudah hari terakhir rentang), laba kotornya = penjualan dan persentasenya menyesatkan.
    `current`/`previous` = HPP dalam rentang pembanding; `*_month` = HPP seluruh bulannya (satuan apa pun)."""
    if (current and previous) or not (current or current_month or previous or previous_month):
        return None
    tail = "jadi HPP, laba kotor, dan laba bersih belum bisa dibandingkan."
    if not current_month:
        return f"HPP {clock.period_label(window.period)} belum dicatat (HPP masuk saat stok opname diposting), {tail}"
    if not current:
        return f"HPP {clock.period_label(window.period)} dicatat sesudah rentang {window.current_label}, {tail}"
    if previous_month:
        return f"HPP {clock.period_label(window.previous)} dicatat sesudah rentang {window.previous_label}, {tail}"
    return f"{clock.period_label(window.previous)} tidak punya HPP tercatat, {tail}"


async def _has_sales(first: str, last: str, scope: dict) -> bool:
    return bool(await outlet_reads.find_sales(status=outlet_reads.SALES_VALIDATED, date_from=first, date_to=last,
                                              projection={"_id": 0, "id": 1}, limit=1, **scope))


async def _last_complete_day(first: str, last: str, scope: dict) -> Optional[str]:
    days = await sales_days.load(scope["outlet"], date.fromisoformat(first), date.fromisoformat(last), brand=scope["brand"])
    done = days.last_complete(date.fromisoformat(last))
    return done.isoformat() if done and done.isoformat() >= first else None


async def compare_window(period: str, previous: Optional[str] = None, *, outlet: Any = None, brand: Any = None,
                         follow_sales: bool = True) -> CompareWindow:
    """Rentang yang dibandingkan untuk `period` vs `previous` (bawaan: bulan sebelumnya). `outlet`/`brand` = cakupan
    laporan (nilai/list seperti `outlet_reads`); `follow_sales=False` untuk metrik yang tidak bergantung penjualan."""
    try:
        first, last = clock.month_bounds(period)
        previous = previous or clock.shift_period(period, -1)
        p_first, p_last = clock.month_bounds(previous)
    except ValueError as e:
        raise ValidationError("period harus YYYY-MM", field="period") from e
    today = clock.today_str()
    if first > today:
        return CompareWindow(period, previous, first, last, p_first, p_last, partial=False, comparable=False,
                             note=f"{clock.period_label(period)} belum berjalan, jadi belum bisa dibandingkan.")
    if last < today:
        return CompareWindow(period, previous, first, last, p_first, p_last, partial=False)
    until, comparable, note = today, True, None
    if follow_sales:
        scope = {"outlet": outlet, "brand": brand}
        done = await _last_complete_day(first, today, scope)
        if done:
            until = done
        elif await _has_sales(first, today, scope):
            comparable = False
            note = f"Belum ada hari di {clock.period_label(period)} yang semua tokonya sudah melapor, jadi belum bisa dibandingkan."
        elif await _has_sales(p_first, clock.same_day_in(previous, today), scope):
            comparable = False
            note = f"Belum ada penjualan tervalidasi di {clock.period_label(period)}, jadi belum bisa dibandingkan."
    if until == last:
        return CompareWindow(period, previous, first, last, p_first, p_last, partial=False, comparable=comparable, note=note)
    return CompareWindow(period, previous, first, until, p_first, clock.same_day_in(previous, until), partial=True,
                         comparable=comparable, note=note)
