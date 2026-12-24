"""SSOT-11: waktu — satu sumber jam untuk stempel waktu (UTC) dan tanggal bisnis (zona bisnis, bawaan Asia/Jakarta).

L-37 (audit data 2026-12-12): tanggal/periode/tahun bisnis selalu diturunkan di zona bisnis (WIB), bukan UTC — transaksi
00:00–06:59 WIB dulu jatuh ke hari/periode sebelumnya, nomor dokumen 1 Januari memakai tahun lama. Yang diturunkan dari
stempel waktu lewat `local_date_of`/`period_of`.

P2-1 / KP-27 (helper stempel waktu minimum; ADR-0009) — format kanonik:
- Stempel waktu (`created_at`, `updated_at`, `*_at`) di koleksi LAMA = teks UTC ISO-8601 ber-offset `+00:00`
  (`now_iso()`, sama dengan `datetime.now(timezone.utc).isoformat()`); stempel dari sumber lain dinormalkan dengan
  `to_utc_iso`. Teks ber-`Z`, ber-offset lain (+07:00), naif, atau BSON Date di koleksi string membuat perbandingan
  rentang/urutan string salah (instan sama, teks beda; BSON Date tidak pernah cocok dengan batas teks).
- Koleksi BARU boleh BSON Date (`now_utc()`), konsisten di seluruh koleksi itu (mis. `schema_migrations`).
- Tanggal bisnis = `YYYY-MM-DD` di zona bisnis (`today_str`, `local_date_of`).
- Datetime naif dari MongoDB (pymongo tanpa `tz_aware`) adalah UTC → `as_utc` sebelum diturunkan ke tanggal bisnis.
"""
from calendar import monthrange
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from core.config import settings

TZ = ZoneInfo(settings.timezone)
UTC = timezone.utc


def now_local() -> datetime:
    return datetime.now(TZ)


def today_local() -> date:
    return now_local().date()


def today_str() -> str:
    return today_local().isoformat()


def period_now() -> str:
    return today_str()[:7]


def days_ago_str(days: int) -> str:
    """`YYYY-MM-DD` hari bisnis `days` hari sebelum hari ini (zona bisnis) — batas bawah jendela "N hari terakhir" atas
    field TANGGAL bisnis (`sales_date`, `request_date`, `order_date`, `receive_date`, `entry_date`, `movement_date`, …).
    ADR-0014 sisa utang: dulu `(datetime.now(UTC) - N hari).date()` → 00:00–06:59 WIB batasnya mundur sehari.
    Jendela atas stempel waktu (`created_at`) tetap instan UTC: `(now_utc() - timedelta(days=N)).isoformat()`."""
    return (today_local() - timedelta(days=days)).isoformat()


def now_utc() -> datetime:
    """Instan sekarang (UTC, ber-zona). Disimpan apa adanya hanya di koleksi BARU (BSON Date, KP-27)."""
    return datetime.now(UTC)


def now_iso() -> str:
    """Stempel waktu kanonik koleksi lama: `2026-12-12T03:04:05.123456+00:00` (UTC, offset eksplisit)."""
    return now_utc().isoformat()


def as_utc(dt: datetime) -> datetime:
    """Datetime ber-zona → UTC; naif dianggap UTC (begitulah pymongo mengembalikan BSON Date)."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def parse_instant(value, *, naive_tz=UTC) -> Optional[datetime]:
    """Instan (ber-zona, UTC) dari datetime / teks ISO-8601 (`Z`, offset, naif, spasi sebagai pemisah). None bila tidak
    terbaca atau hanya tanggal. Datetime/teks naif dianggap berzona `naive_tz` (bawaan UTC: stempel tulisan server)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return (value.replace(tzinfo=naive_tz) if value.tzinfo is None else value).astimezone(UTC)
    if isinstance(value, date):
        return None
    raw = str(value).strip()
    if len(raw) <= 10:
        return None
    try:
        dt = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw)
    except ValueError:
        return None
    return (dt.replace(tzinfo=naive_tz) if dt.tzinfo is None else dt).astimezone(UTC)


def to_utc_iso(value, *, naive_tz=UTC) -> Optional[str]:
    """Stempel waktu kanonik (lihat `now_iso`) dari nilai apa pun yang `parse_instant` baca; None bila tidak terbaca."""
    dt = parse_instant(value, naive_tz=naive_tz)
    return dt.isoformat() if dt else None


def business_day_bounds(day) -> tuple[str, str]:
    """Rentang stempel UTC kanonik `[awal, akhir)` untuk satu hari bisnis — untuk query `created_at` per tanggal WIB
    (memotong `created_at[:10]` memberi tanggal UTC: 00:00–06:59 WIB jatuh ke hari sebelumnya)."""
    d = day if isinstance(day, date) and not isinstance(day, datetime) else local_date_of(day)
    if d is None:
        raise ValueError(f"tanggal tidak terbaca: {day!r}")
    start = datetime.combine(d, time.min, TZ)
    return start.astimezone(UTC).isoformat(), (start + timedelta(days=1)).astimezone(UTC).isoformat()


def local_date_of(value) -> Optional[date]:
    """Tanggal bisnis (zona `TZ`) dari `date`/`datetime`/teks ISO. None bila tidak terbaca.

    - Timestamp ber-zona (mis. UTC `2026-12-31T17:30:00+00:00` atau `…Z`) dikonversi ke zona bisnis dulu
      → `2027-01-01`, bukan dipotong 10 karakter (`2026-12-31`).
    - Tanggal saja (`2026-12-31`) dan datetime naif dianggap sudah waktu bisnis (tidak digeser). Datetime naif yang
      dibaca dari MongoDB adalah UTC: lewatkan `as_utc(...)` dulu.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.astimezone(TZ).date() if value.tzinfo else value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    try:
        if len(raw) <= 10:
            return date.fromisoformat(raw)
        dt = datetime.fromisoformat(raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw)
    except ValueError:
        return None
    return dt.astimezone(TZ).date() if dt.tzinfo else dt.date()


def local_date_str(value) -> Optional[str]:
    """`YYYY-MM-DD` tanggal bisnis dari tanggal/stempel (lihat `local_date_of`); None bila tidak terbaca."""
    d = local_date_of(value)
    return d.isoformat() if d else None


def period_of(value) -> Optional[str]:
    """`YYYY-MM` periode bisnis dari tanggal/timestamp (lihat `local_date_of`). None bila tidak terbaca."""
    d = local_date_of(value)
    return f"{d.year:04d}-{d.month:02d}" if d else None


# ───────────────────────────── bulan bisnis (periode `YYYY-MM`) ─────────────────────────────
# M-022 (uji pemilik 2026-12): batas akhir bulan yang dikirim ke filter `date_to` (≤, ikut dihitung) harus hari TERAKHIR
# bulan itu. Tanggal 1 bulan berikut hanya sah untuk filter `date_before` (<).
MONTHS_ID = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")


def _ym(period) -> tuple[int, int]:
    raw = str(period or "")
    if len(raw) != 7 or raw[4] != "-" or not (raw[:4] + raw[5:]).isdigit() or not 1 <= int(raw[5:]) <= 12:
        raise ValueError(f"periode harus YYYY-MM: {period!r}")
    return int(raw[:4]), int(raw[5:])


def month_bounds(period: str) -> tuple[str, str]:
    """Hari pertama & hari terakhir bulan `YYYY-MM`, keduanya ikut dihitung (untuk `date_from`/`date_to`).
    Format salah → ValueError."""
    y, m = _ym(period)
    return f"{y:04d}-{m:02d}-01", f"{y:04d}-{m:02d}-{monthrange(y, m)[1]:02d}"


def shift_period(period: str, months: int) -> str:
    """Periode `months` bulan sesudah (+) / sebelum (−) `period`; −12 = bulan yang sama tahun lalu."""
    y, m = _ym(period)
    n = y * 12 + (m - 1) + months
    return f"{n // 12:04d}-{n % 12 + 1:02d}"


def same_day_in(period: str, day: str) -> str:
    """Tanggal yang sama dengan `day` di bulan `period`; bila bulan itu lebih pendek → hari terakhirnya
    (31 Maret → 28 Februari, bukan 3 Maret)."""
    last = month_bounds(period)[1]
    return min(f"{period}-{str(day)[8:10]}", last)


def date_label(day: str) -> str:
    """`2026-12-04` → `4 Des 2026` (kalimat untuk pengguna); teks lain dikembalikan apa adanya."""
    try:
        d = date.fromisoformat(str(day)[:10])
    except ValueError:
        return str(day)
    return f"{d.day} {MONTHS_ID[d.month - 1]} {d.year}"


def period_label(period: str) -> str:
    """`2026-11` → `Nov 2026`."""
    y, m = _ym(period)
    return f"{MONTHS_ID[m - 1]} {y}"
