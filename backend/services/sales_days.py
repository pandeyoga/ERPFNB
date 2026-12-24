"""Hari penjualan yang sudah dilaporkan vs belum (M-059/M-060/M-061, uji pemakaian 2026-12-24).

Penjualan harian diinput toko sesudah tutup, jadi hari ini (dan hari yang tokonya terlambat) belum punya angka. "Belum ada
laporan" bukan penjualan Rp 0: hari tanpa laporan = `None`, dan hanya hari yang LENGKAP yang mengakhiri tren/pembanding.

Hari lengkap = ada laporan dan semua toko yang ditunggu sudah melapor (laporan tervalidasi, sama dengan angka penjualan
lain). Toko yang ditunggu pada hari D = toko aktif yang melapor pada hari yang sama minggu lalu; bila hari itu kosong
(libur), dua minggu lalu; bila juga kosong, yang melapor dalam 14 hari sebelumnya. Toko yang rutin tutup di hari tertentu
dan toko baru jadi tidak membuat semua hari "belum lengkap".
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Optional

from core.db import get_db
from services import outlet_reads

LOOKBACK = 14            # hari riwayat untuk menentukan toko yang ditunggu
MAX_LAG = 31             # sejauh ini ke belakang hari lengkap terakhir dicari
MIN_COVERAGE = 0.8       # dua periode dibandingkan hanya bila jumlah hari terlapornya hampir sama


async def active_outlet_ids(outlets: Optional[list[str]] = None) -> set[str]:
    """Toko aktif dalam cakupan (`None` = semua)."""
    q: dict = {"deleted_at": None, "active": {"$ne": False}}
    if outlets is not None:
        q["id"] = {"$in": list(outlets)}
    return {o["id"] async for o in get_db().outlets.find(q, {"_id": 0, "id": 1})}


class SalesDays:
    """Penjualan tervalidasi per hari dalam satu cakupan toko, beserta siapa yang sudah melapor."""

    def __init__(self, rows: list[dict], active: set[str]):
        self.active = active
        self._total: dict[str, int] = {}
        self._trx: dict[str, int] = {}
        self._who: dict[str, set[str]] = {}
        for r in rows:
            d = r["date"]
            self._total[d] = self._total.get(d, 0) + r["total"]
            self._trx[d] = self._trx.get(d, 0) + r["trx"]
            self._who.setdefault(d, set()).add(r["outlet_id"])

    def reported(self, d: date) -> set[str]:
        return self._who.get(d.isoformat(), set())

    def expected(self, d: date) -> set[str]:
        for back in (7, 14):
            who = self.reported(d - timedelta(days=back))
            if who:
                return who & self.active
        recent: set[str] = set()
        for i in range(1, LOOKBACK + 1):
            recent |= self.reported(d - timedelta(days=i))
        return recent & self.active

    def complete(self, d: date) -> bool:
        who = self.reported(d)
        return bool(who) and self.expected(d) <= who

    def last_complete(self, today: date) -> Optional[date]:
        return next((d for d in (today - timedelta(days=i) for i in range(MAX_LAG)) if self.complete(d)), None)

    def total_sen(self, d: date) -> Optional[int]:
        """Σ penjualan hari itu (sen); None = belum ada toko yang melapor."""
        return self._total.get(d.isoformat())

    def trx(self, d: date) -> int:
        return self._trx.get(d.isoformat(), 0)

    def window(self, start: date, end: date) -> tuple[int, int]:
        """(Σ sen, jumlah hari yang ada laporannya) untuk start..end."""
        vals = [v for i in range((end - start).days + 1)
                if (v := self.total_sen(start + timedelta(days=i))) is not None]
        return sum(vals), len(vals)


async def load(outlets: Optional[list[str]], first: date, last: date, *, brand: Any = None) -> SalesDays:
    rows = await outlet_reads.sales_by_day_outlet(
        status=outlet_reads.SALES_VALIDATED, outlet=outlets, brand=brand,
        date_from=(first - timedelta(days=LOOKBACK)).isoformat(), date_to=last.isoformat())
    return SalesDays(rows, await active_outlet_ids(outlets))


async def day_report(on: date, outlets: Optional[list[str]] = None) -> dict:
    """Siapa yang sudah melapor untuk satu hari: {"reported", "expected", "missing": [nama toko], "awaiting_validation"}.
    `missing` = toko yang ditunggu dan belum punya laporan tervalidasi; `awaiting_validation` = jumlah laporan yang sudah
    diajukan tetapi belum divalidasi Finance. Dipakai /owner, digest pagi, dan briefing (GKM-6: "Rp 0" ≠ belum lapor)."""
    days = await load(outlets, on, on)
    reported = days.reported(on)
    expected = (days.expected(on) | reported) or days.active
    names = {o["id"]: o.get("name") or o["id"] async for o in get_db().outlets.find(
        {"id": {"$in": list(expected - reported)}}, {"_id": 0, "id": 1, "name": 1})}
    return {"reported": len(reported), "expected": len(expected),
            "missing": sorted(names.get(i, i) for i in expected - reported),
            "awaiting_validation": await outlet_reads.count_awaiting_validation(outlet=outlets, on=on.isoformat())}


def report_note(rep: dict) -> str:
    """`day_report` → "5 dari 7 toko sudah melapor; belum: A, B (1 menunggu validasi)"; kosong bila semua sudah."""
    if not rep["missing"]:
        return ""
    names = ", ".join(rep["missing"][:5]) + (f", dan {len(rep['missing']) - 5} lainnya" if len(rep["missing"]) > 5 else "")
    wait = f" ({rep['awaiting_validation']} menunggu validasi)" if rep["awaiting_validation"] else ""
    return f"{rep['reported']} dari {rep['expected']} toko sudah melapor; belum: {names}{wait}"


def day_total_text(total: str, rep: dict) -> str:
    """Total satu hari untuk pesan: nominal, dengan catatan toko yang belum melapor; tanpa laporan → bukan "Rp 0"."""
    note = report_note(rep)
    if rep["reported"]:
        return f"{total} ({note})" if note else total
    wait = f", {rep['awaiting_validation']} menunggu validasi" if rep["awaiting_validation"] else ""
    return f"belum ada laporan (0 dari {rep['expected']} toko{wait})"


def delta_pct(cur: tuple[int, int], prev: tuple[int, int]) -> Optional[float]:
    """Perubahan (%) dua jendela sama panjang dari `window()`. Jumlah hari terlapor sama → dari total; berbeda sedikit →
    dari rata-rata per hari terlapor; berbeda jauh atau tanpa data → None (tidak dibandingkan)."""
    (a, n), (b, m) = cur, prev
    if not n or not m or b <= 0 or min(n, m) < MIN_COVERAGE * max(n, m):
        return None
    return round((a * m - b * n) * 100 / (b * n), 2)
