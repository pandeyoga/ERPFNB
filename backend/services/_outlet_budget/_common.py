"""Shared imports + tiny helpers for outlet_budget package."""
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Callable, Iterable, Optional

from core.audit import log as audit_log  # noqa: F401
from core.clock import today_local
from core.db import get_db, serialize  # noqa: F401
from core.exceptions import NotFoundError, ValidationError  # noqa: F401
from core.money import read_cents, round_sen
from models.outlet_budget import BUCKETS  # noqa: F401
from core.clock import now_iso as _now  # noqa: F401 — re-ekspor untuk modul paket ini

# SSOT-07: harga baris PR yang dipakai penjaga anggaran & tier persetujuan (`unit_cost`, cadangan lama `est_cost`).
PR_PRICE_KEYS = ("unit_cost", "est_cost")


# Nama bagian anggaran pada permintaan tambahan ("other" = batas total toko, untuk pembelian selain dapur/bar/floor)
BUDGET_LABELS = {"combined": "GABUNGAN", "other": "TOKO (UMUM)"}


def budget_total_sen(budget: dict) -> int:
    """Batas belanja toko ini untuk SEMUA pembelian (M-082): budget gabungan, atau total per bagian + bagian "lain"."""
    combined = (budget.get("budget_mode") or "per_bucket").lower() == "combined"
    return read_cents(budget, "combined_budget" if combined else "total_budget")


def other_budget_sen(budget: dict) -> int:
    """Bagian total yang tidak dialokasikan ke dapur/bar/floor (tidak disimpan sendiri: total − ketiganya)."""
    if (budget.get("budget_mode") or "per_bucket").lower() == "combined":
        return 0
    return max(0, budget_total_sen(budget) - sum(read_cents(budget, f"{b}_budget") for b in BUCKETS))


def exact_num(v) -> Fraction:
    """qty / harga satuan (tarif desimal ADR-0004, boleh < 1 sen) → pecahan eksak menurut makna desimalnya
    (repr float terpendek); kosong/tak terbaca → 0 (sama dengan `float(x or 0)` lama, tanpa melempar)."""
    try:
        return Fraction(Decimal(repr(float(v or 0))))
    except (TypeError, ValueError, ArithmeticError):
        return Fraction(0)


def pr_line_price(ln: dict, price_keys: Iterable[str] = PR_PRICE_KEYS) -> Fraction:
    """Harga satuan baris PR: field pertama yang terisi dari `price_keys` (pola `a or b or 0` lama)."""
    for k in price_keys:
        if ln.get(k):
            return exact_num(ln.get(k))
    return Fraction(0)


def pr_estimate_sen(lines: Optional[Iterable[dict]], *, price_keys: Iterable[str] = PR_PRICE_KEYS,
                    fallback_price: Optional[Callable[[dict], object]] = None) -> int:
    """Estimasi nominal PR (ADR-0012) = Σ qty × harga satuan, dijumlah EKSAK lalu dibulatkan SEKALI ke sen (HALF_UP).

    Harga satuan adalah tarif desimal (ADR-0004), jadi tidak dibulatkan per baris: estimasi ini bukan nominal yang
    diposting, dan hasilnya = Σ float lama tanpa drift. `fallback_price(ln)` dipakai bila harga baris 0 (mis. harga
    acuan market list di pemeriksaan anggaran)."""
    keys = tuple(price_keys)
    total = Fraction(0)
    for ln in lines or []:
        price = pr_line_price(ln, keys)
        if price == 0 and fallback_price is not None:
            price = exact_num(fallback_price(ln))
        total += exact_num(ln.get("qty")) * price
    return round_sen(total * 100)


def budget_day(*dates: Optional[str]) -> str:
    """Hari anggaran satu pembelian yang diajukan SEKARANG (M-082): tanggal dokumennya (yang paling awal bila ada tanggal
    dibutuhkan), tetapi tidak pernah sebelum hari ini. Tanggal mundur tetap sah sebagai catatan (belanja kemarin baru
    diajukan hari ini), hanya tidak bisa dipakai untuk mengambil sisa anggaran bulan lalu; pesanan yang memang untuk bulan
    depan memakai anggaran bulan depan. Disimpan di dokumen sebagai `budget_date`."""
    today = _today().isoformat()
    return max(today, min((str(d)[:10] for d in dates if d), default=today))


def _today() -> date:
    """L-37: tanggal bisnis WIB (anggaran bulan berjalan), bukan tanggal UTC (00:00–07:00 WIB = kemarin)."""
    return today_local()
