"""SSOT-11: business date/time in the configured business timezone (default Asia/Jakarta).

L-37 (audit data 2026-12-12): tanggal/periode/tahun bisnis selalu diturunkan di zona bisnis (WIB), bukan UTC — transaksi
00:00–06:59 WIB dulu jatuh ke hari/periode sebelumnya, nomor dokumen 1 Januari memakai tahun lama. Timestamp tersimpan
tetap UTC (`datetime.now(timezone.utc).isoformat()`); yang diturunkan dari timestamp itu lewat `local_date_of`/`period_of`.
"""
from datetime import date, datetime
from typing import Optional
from zoneinfo import ZoneInfo

from core.config import settings

TZ = ZoneInfo(settings.timezone)


def now_local() -> datetime:
    return datetime.now(TZ)


def today_local() -> date:
    return now_local().date()


def today_str() -> str:
    return today_local().isoformat()


def period_now() -> str:
    return today_str()[:7]


def local_date_of(value) -> Optional[date]:
    """Tanggal bisnis (zona `TZ`) dari `date`/`datetime`/teks ISO. None bila tidak terbaca.

    - Timestamp ber-zona (mis. UTC `2026-12-31T17:30:00+00:00` atau `…Z`) dikonversi ke zona bisnis dulu
      → `2027-01-01`, bukan dipotong 10 karakter (`2026-12-31`).
    - Tanggal saja (`2026-12-31`) dan datetime naif dianggap sudah waktu bisnis (tidak digeser).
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


def period_of(value) -> Optional[str]:
    """`YYYY-MM` periode bisnis dari tanggal/timestamp (lihat `local_date_of`). None bila tidak terbaca."""
    d = local_date_of(value)
    return f"{d.year:04d}-{d.month:02d}" if d else None
