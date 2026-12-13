"""Uang sebagai integer sen (int64) — fondasi ADR-0012 (P2-8 / L-38, KP-14; rincian E-61, B-11, R1-14, R6-06).

Kenapa ada: nilai uang dihitung & disimpan sebagai float/teks di hampir semua jalur (715 `float(`, 344 `round(…, 2)`;
presisi desimal hanya di gerbang jurnal `_journal/_common._to_sen`). Akibatnya selisih pembulatan buku pembantu vs GL,
`$sum` mengabaikan nilai teks (dasar insentif kurang, B-11) dan toleransi 1 sen membuat terbayar > total (R6-06).
Keputusan pemilik KP-14: ledger & buku pembantu menyimpan **integer sen** (Rp 1 = 100 sen). Modul ini adalah SATU tempat
aritmetika uang; rencana konversi per domain ada di `docs/money/RENCANA_INTEGER_SEN.md`.

Aturan (ringkas — lengkap di ADR-0012):
- Nilai sen = `int` Python (bukan bool) dalam rentang int64. Field DB bersufiks `_sen` (`total` → `total_sen`); field
  lama tanpa sufiks = cermin rupiah desimal untuk API/frontend/AI/ekspor selama masa transisi (`dual`).
- Masuk: `to_cents(rupiah)` — teks numerik kanonik / Decimal / int / float hingga. Lebih dari 2 desimal DITOLAK kecuali
  pemanggil menyebut `rounding=` (pembulatan eksplisit). NaN/Infinity/bool/None/teks non-numerik → `MoneyError`.
- Keluar: `from_cents` (Decimal tepat) atau `cents_to_float` (JSON/cermin; tepat sampai |sen| ≤ 10^15 = Rp 10 triliun,
  batas `models.money_in.MONEY_MAX`).
- Aritmetika dihitung eksak (pecahan rasional), dibulatkan SEKALI di akhir dengan mode eksplisit. Bawaan HALF_UP (setengah
  menjauhi nol) = aturan buku besar (`_to_sen`) & batas API (`money_in._sen`). Pajak tetap memakai aturannya sendiri
  (`tax_rules_id.round_rupiah` rupiah penuh HALF_UP — PER-11/PJ/2025 Pasal 129; PKP dibulatkan ke bawah ribuan di
  `_pph21`); `round_to_unit(c, 100)` adalah padanan sen-nya. Pembagian/alokasi memakai `allocate` (sisa terbesar)
  sehingga jumlah bagian PERSIS = total.
- `legacy_to_cents` / `read_cents` hanya untuk data lama & masa campuran (toleran float bergeser, teks numerik "250000");
  teks yang bukan angka tetap ditolak agar migrasi melaporkannya, bukan diam-diam menjadi 0.

Modul ini murni (tanpa impor aplikasi/DB) — boleh dipakai dari models/, services/, scripts/ dan migrasi.
"""
from __future__ import annotations

import math
import re
from decimal import (ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP,
                     ROUND_UP, Decimal)
from fractions import Fraction
from numbers import Integral
from typing import Any, Iterable, Mapping, Optional, Sequence

SEN_PER_RUPIAH = 100
SUFFIX = "_sen"
INT64_MAX = 2 ** 63 - 1
INT64_MIN = -(2 ** 63)
# |sen| ≤ 10^15 → rupiah ≤ 15 digit signifikan → float(rupiah) kembali tepat lewat repr (round-trip). Di atas ini cermin
# float/JSON bisa bergeser; = models.money_in.MONEY_MAX (Rp 10 triliun) × 100.
FLOAT_EXACT_SEN = 10 ** 15

# Mode pembulatan (nama sama dengan modul `decimal`, supaya bisa dipakai bergantian).
HALF_UP = ROUND_HALF_UP          # setengah menjauhi nol: 0,5 → 1; -0,5 → -1 (bawaan buku besar & pajak)
HALF_EVEN = ROUND_HALF_EVEN      # banker's: hanya angka analitik turunan yang tidak diposting
HALF_DOWN = ROUND_HALF_DOWN
FLOOR = ROUND_FLOOR              # ke bawah (−∞): mis. PKP dibulatkan ke bawah ribuan
CEILING = ROUND_CEILING
DOWN = ROUND_DOWN                # menuju nol (potong)
UP = ROUND_UP                    # menjauhi nol
ROUNDINGS = (HALF_UP, HALF_EVEN, HALF_DOWN, FLOOR, CEILING, DOWN, UP)

_NUM_RX = re.compile(r"^[+-]?\d+(\.\d+)?$")   # teks kanonik: tanpa pemisah ribuan, tanpa eksponen, titik desimal


class MoneyError(ValueError):
    """Nilai uang tidak valid / di luar rentang / butuh pembulatan eksplisit. Service memetakannya ke 422."""


# ───────────────────────────── validasi & konversi ─────────────────────────────

def _is_int(v: Any) -> bool:
    return isinstance(v, Integral) and not isinstance(v, bool)


def _check_range(c: int, what: str = "nilai") -> int:
    if not INT64_MIN <= c <= INT64_MAX:
        raise MoneyError(f"{what} di luar rentang int64 sen: {c}")
    return c


def require_cents(value: Any, what: str = "nilai sen") -> int:
    """Pastikan `value` adalah integer sen (int, bukan bool/float) dalam int64. Float — walau bulat — ditolak: field
    `_sen` yang berisi float berarti ada penulis yang tidak lewat modul ini."""
    if not _is_int(value):
        raise MoneyError(f"{what} harus integer sen, bukan {type(value).__name__}")
    return _check_range(int(value), what)


def _to_fraction(value: Any, what: str) -> Fraction:
    """Angka → pecahan rasional eksak. Float dibaca lewat repr terpendek (makna desimalnya, bukan nilai binernya)."""
    if isinstance(value, bool) or value is None:
        raise MoneyError(f"{what} harus angka, bukan {value!r}")
    if _is_int(value):
        return Fraction(int(value))
    if isinstance(value, Fraction):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise MoneyError(f"{what} tidak boleh NaN/Infinity")
        return Fraction(Decimal(repr(value)))
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise MoneyError(f"{what} tidak boleh NaN/Infinity")
        return Fraction(value)
    if isinstance(value, str):
        s = value.strip()
        if not _NUM_RX.match(s):
            raise MoneyError(f"{what} bukan angka desimal kanonik (contoh 1250.50): {value[:40]!r}")
        return Fraction(Decimal(s))
    raise MoneyError(f"{what} bertipe {type(value).__name__} tidak didukung")


def _round_frac(x: Fraction, rounding: str) -> int:
    """Bulatkan pecahan eksak ke integer dengan mode `decimal` (semantik sama dengan Decimal.quantize)."""
    q, r = divmod(x.numerator, x.denominator)     # q = floor(x), 0 ≤ r < penyebut
    if r == 0:
        return q
    if rounding == FLOOR:
        return q
    if rounding == CEILING:
        return q + 1
    if rounding == DOWN:
        return q if x > 0 else q + 1
    if rounding == UP:
        return q + 1 if x > 0 else q
    twice = 2 * r
    if twice != x.denominator:
        return q if twice < x.denominator else q + 1
    # tepat setengah
    if rounding == HALF_UP:
        return q + 1 if x > 0 else q
    if rounding == HALF_DOWN:
        return q if x > 0 else q + 1
    if rounding == HALF_EVEN:
        return q if q % 2 == 0 else q + 1
    raise MoneyError(f"Mode pembulatan tidak dikenal: {rounding!r}")


def _mode(rounding: Optional[str]) -> Optional[str]:
    if rounding is not None and rounding not in ROUNDINGS:
        raise MoneyError(f"Mode pembulatan tidak dikenal: {rounding!r}")
    return rounding


def to_cents(value: Any, *, rounding: Optional[str] = None) -> int:
    """Rupiah → integer sen. `int` = rupiah bulat (250000 → 25_000_000). Teks numerik kanonik, Decimal, float hingga.

    Nilai dengan lebih dari 2 desimal (termasuk float bergeser seperti 0.1 + 0.2) → MoneyError, kecuali `rounding`
    diberikan (mis. `HALF_UP`). Hasil di luar int64 → MoneyError."""
    mode = _mode(rounding)
    x = _to_fraction(value, "Nominal") * SEN_PER_RUPIAH
    if x.denominator != 1:
        if mode is None:
            raise MoneyError(f"Nominal {value!r} punya lebih dari 2 desimal — sebutkan pembulatan (rounding=) secara "
                             "eksplisit")
        return _check_range(_round_frac(x, mode), "Nominal")
    return _check_range(x.numerator, "Nominal")


def from_cents(cents: int) -> Decimal:
    """Integer sen → rupiah Decimal tepat, selalu 2 desimal (12345 → Decimal('123.45'))."""
    return Decimal(require_cents(cents)).scaleb(-2)


def cents_to_float(cents: int) -> float:
    """Integer sen → rupiah float untuk JSON/cermin. Tepat (round-trip lewat `to_cents`) sampai |sen| ≤ 10^15."""
    c = require_cents(cents)
    if abs(c) > FLOAT_EXACT_SEN:
        raise MoneyError(f"{c} sen melebihi batas presisi float (Rp 10 triliun) — pakai from_cents (Decimal)")
    return float(Decimal(c).scaleb(-2)) + 0.0   # + 0.0: -0.0 → 0.0


def legacy_to_cents(value: Any) -> Optional[int]:
    """Nilai lama tersimpan (float bergeser, int, teks numerik "250000", Decimal128) → sen, HALF_UP — aturan yang sama
    dengan `_journal._common._to_sen`. None/"" → None (pemanggil yang memutuskan, bukan diam-diam 0). Teks non-numerik,
    bool, NaN/Infinity → MoneyError (migrasi melaporkan dokumennya)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if hasattr(value, "to_decimal") and not isinstance(value, Decimal):   # bson.Decimal128 tanpa impor bson
        value = value.to_decimal()
    return to_cents(value, rounding=HALF_UP)


# ───────────────────────────── nama field & masa campuran ─────────────────────────────

def sen_field(field: str) -> str:
    """Nama field sen untuk field rupiah: `total` → `total_sen`, `lines.$.amount` → `lines.$.amount_sen`."""
    if not field or field.endswith(SUFFIX):
        raise MoneyError(f"Nama field rupiah tidak valid: {field!r}")
    return field + SUFFIX


def dual(field: str, cents: int) -> dict:
    """Tulis-ganda masa transisi: `{field_sen: int, field: rupiah float}`. Satu-satunya cara menulis cermin rupiah —
    cermin selalu turunan nilai sen, tidak pernah dihitung terpisah."""
    c = require_cents(cents, sen_field(field))
    return {sen_field(field): c, field: cents_to_float(c)}


def read_cents(doc: Mapping, field: str, *, default: Optional[int] = 0) -> Optional[int]:
    """Baca nilai sen dari dokumen pada masa campuran: `field_sen` bila ada (wajib int), selain itu field rupiah lama
    lewat `legacy_to_cents`; keduanya kosong → `default`."""
    v = doc.get(sen_field(field))
    if v is not None:
        return require_cents(v, sen_field(field))
    legacy = legacy_to_cents(doc.get(field))
    return default if legacy is None else legacy


def sen_ready(field: str) -> dict:
    """Fragmen filter: dokumen sudah punya field sen (sudah dimigrasi). Dipakai bersama `inc_pipeline` agar dokumen lama
    yang belum di-backfill tidak dianggap 0 (update tidak cocok → pemanggil gagal tertutup)."""
    return {sen_field(field): {"$exists": True}}


def inc_pipeline(field: str, delta_cents: int) -> list[dict]:
    """Update pipeline atomik: `field_sen += delta` lalu cermin rupiah diturunkan dari nilai sen baru (bukan `$inc`
    float terpisah yang bisa bergeser). Pakai dengan filter `sen_ready(field)` (+ kondisi saldo `$expr` bila perlu)."""
    s = sen_field(field)
    d = require_cents(delta_cents, s)
    return [{"$set": {s: {"$add": [f"${s}", d]}}}, {"$set": {field: {"$divide": [f"${s}", SEN_PER_RUPIAH]}}}]


# ───────────────────────────── aritmetika ─────────────────────────────

def sum_cents(values: Iterable[int]) -> int:
    """Σ integer sen (float/teks/bool ditolak — tidak ada jumlah yang diam-diam mengabaikan nilai, lihat B-11)."""
    total = 0
    for i, v in enumerate(values):
        total += require_cents(v, f"nilai ke-{i}")
    return _check_range(total, "Jumlah")


def round_sen(value: Any, rounding: str = HALF_UP) -> int:
    """Jumlah sen pecahan (Fraction/Decimal/teks/int) → integer sen dengan mode eksplisit."""
    return _check_range(_round_frac(_to_fraction(value, "Nilai sen"), _mode(rounding) or HALF_UP))


def round_to_unit(cents: int, unit: int = SEN_PER_RUPIAH, rounding: str = HALF_UP) -> int:
    """Bulatkan sen ke kelipatan `unit` (100 = rupiah penuh, padanan `tax_rules_id.round_rupiah`)."""
    if not _is_int(unit) or unit <= 0:
        raise MoneyError("unit pembulatan harus integer positif")
    c = require_cents(cents)
    return _check_range(_round_frac(Fraction(c, int(unit)), _mode(rounding) or HALF_UP) * int(unit))


def mul_qty(qty: Any, unit_price_cents: int, *, rounding: str = HALF_UP) -> int:
    """Nominal baris = qty (desimal, boleh negatif untuk retur/koreksi) × harga satuan (sen), dibulatkan SEKALI.
    Total dokumen = Σ nominal baris (tidak dibulatkan ulang)."""
    p = require_cents(unit_price_cents, "Harga satuan")
    return _check_range(_round_frac(_to_fraction(qty, "Qty") * p, _mode(rounding) or HALF_UP), "Nominal baris")


def apply_rate(amount_cents: int, rate: Any, *, rounding: str = HALF_UP) -> int:
    """Nominal × tarif pecahan (0.11 = 11%; tipe `Rate` di models/money_in)."""
    a = require_cents(amount_cents)
    return _check_range(_round_frac(a * _to_fraction(rate, "Tarif"), _mode(rounding) or HALF_UP))


def pct(amount_cents: int, percent: Any, *, rounding: str = HALF_UP) -> int:
    """Nominal × persen (2 = 2%; tipe `Percent` di models/money_in)."""
    a = require_cents(amount_cents)
    return _check_range(_round_frac(a * _to_fraction(percent, "Persen") / 100, _mode(rounding) or HALF_UP))


def prorate(amount_cents: int, part: Any, whole: Any, *, rounding: str = HALF_UP) -> int:
    """Bagian sebanding `amount × part / whole` — mis. nilai keluar rata-rata bergerak (qty keluar / qty di tangan),
    retur/pembalikan sebagian. `part == whole` → tepat `amount` (sisa nilai habis, tidak tersisa residu sen)."""
    a = require_cents(amount_cents)
    p, w = _to_fraction(part, "Bagian"), _to_fraction(whole, "Keseluruhan")
    if w == 0:
        raise MoneyError("prorate: keseluruhan (whole) tidak boleh 0")
    if p == w:
        return a
    return _check_range(_round_frac(a * p / w, _mode(rounding) or HALF_UP))


def per_unit(value_cents: int, qty: Any, *, places: int = 6) -> Decimal:
    """Harga/biaya per satuan dalam RUPIAH (Decimal, `places` desimal, HALF_UP) — angka turunan untuk tampilan/HPP
    resep (mis. `avg_cost`), bukan nilai yang dijumlahkan; yang otoritatif tetap nilai sen + qty."""
    q = _to_fraction(qty, "Qty")
    if q == 0:
        raise MoneyError("per_unit: qty tidak boleh 0")
    x = Fraction(require_cents(value_cents), SEN_PER_RUPIAH) / q * 10 ** places
    return Decimal(_round_frac(x, HALF_UP)).scaleb(-places)


def allocate(total_cents: int, weights: Sequence[Any]) -> list[int]:
    """Bagi `total` ke bagian sebanding bobot (≥ 0) — metode sisa terbesar (largest remainder / Hamilton):
    lantai tiap bagian eksak, sisa sen dibagikan ke pecahan terbesar; seri → indeks terkecil (sama dengan
    `tax_rules_id._allocate`). Σ hasil PERSIS = total; tiap bagian = lantai atau atap bagian eksaknya; bobot lebih besar
    tidak pernah mendapat lebih kecil. Total negatif dibagi simetris (tanda dibalik). Semua bobot 0 → hanya sah bila
    total 0."""
    t = require_cents(total_cents, "Total alokasi")
    ws = [_to_fraction(w, "Bobot") for w in weights]
    if not ws:
        if t == 0:
            return []
        raise MoneyError("allocate: tidak ada bagian untuk menampung total")
    if any(w < 0 for w in ws):
        raise MoneyError("allocate: bobot tidak boleh negatif")
    wsum = sum(ws, Fraction(0))
    if wsum == 0:
        if t == 0:
            return [0] * len(ws)
        raise MoneyError("allocate: semua bobot 0, total tidak bisa dibagi")
    sign, mag = (-1, -t) if t < 0 else (1, t)
    exact = [mag * w / wsum for w in ws]
    shares = [e.numerator // e.denominator for e in exact]
    rest = mag - sum(shares)                      # 0 ≤ rest < jumlah bagian
    order = sorted(range(len(ws)), key=lambda i: (-(exact[i] - shares[i]), i))
    for i in order[:rest]:
        shares[i] += 1
    return [sign * s for s in shares]


def split_even(total_cents: int, n: int) -> list[int]:
    """Bagi rata ke `n` bagian (cicilan, porsi per karyawan); sisa sen masing-masing 1 sen ke bagian-bagian pertama.
    Σ = total."""
    if not _is_int(n) or n < 1:
        raise MoneyError("split_even: jumlah bagian harus integer ≥ 1")
    return allocate(total_cents, [1] * int(n))
