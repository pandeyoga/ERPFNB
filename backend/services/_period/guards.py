"""Period posting guards and utility helpers."""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from core.exceptions import ValidationError
from models.money_in import YEAR_MIN
from services._period._common import _valid_period, gap_reason, implicit_status


async def is_period_locked(period: str) -> dict:
    """Return {locked, closed, status, lock_reason, locked_at, locked_by}.

    Periode yang belum terdaftar: `closed` bila lebih lama dari periode tertutup terakhir (L-31, celah kunci), selain
    itu `open`.
    """
    db = get_db()
    p = await db.accounting_periods.find_one({"period": period})
    if not p:
        status, last = await implicit_status(period, db) if _valid_period(period) else ("open", None)
        return {
            "period": period, "status": status,
            "locked": False, "closed": status == "closed",
            "lock_reason": gap_reason(last) if status == "closed" else None, "locked_at": None, "locked_by": None,
            "registered": False,
        }
    status = p.get("status", "open")
    return {
        "period": period,
        "status": status,
        "locked": status == "locked",
        "closed": status == "closed",
        "lock_reason": p.get("lock_reason") or p.get("close_reason"),
        "locked_at": p.get("locked_at") or p.get("closed_at"),
        "locked_by": p.get("locked_by") or p.get("closed_by"),
    }


def refusal(period: str, state: str, reason: Optional[str]) -> str:
    from core.clock import period_label
    why = f" Alasan: {str(reason).strip().rstrip('.')}." if (reason or "").strip() else ""
    return (f"Periode {period_label(period)} ({period}) sudah {state}, jadi transaksi bertanggal bulan itu ditolak.{why} "
            "Pakai tanggal di periode yang masih terbuka, atau minta Finance Manager membuka kembali periodenya.")


async def assert_period_unlocked(period: str, *, allow_closed: bool = False, action: str = "posting") -> None:
    """Raise ValidationError early if the target period is locked/closed."""
    if not _valid_period(period):
        # FIN-10: an unparsable period must never be treated as "unlocked"
        raise ValidationError(f"Periode tidak valid: {period!r} (format YYYY-MM)", code="PERIOD_INVALID")
    # CTL-08: reject implausible dates (typo 2062 would open a new period)
    from core.clock import today_local
    y = int(period[:4])
    if y < YEAR_MIN:       # M-504: 0202, 1998 — salah ketik, bukan periode pembukuan
        raise ValidationError(f"Tahun pada tanggal di periode {period} tidak wajar — periksa kembali tanggalnya",
                              code="PERIOD_INVALID")
    if abs(y - today_local().year) > 1 and y > today_local().year:
        raise ValidationError(f"Tanggal di periode {period} tidak wajar (lebih dari 1 tahun ke depan)", code="PERIOD_INVALID")
    info = await is_period_locked(period)
    if info["locked"]:
        raise ValidationError(
            refusal(period, "dikunci", info.get("lock_reason")),
            code="PERIOD_LOCKED",
        )
    if info["closed"] and not allow_closed:
        raise ValidationError(
            refusal(period, "ditutup", info.get("lock_reason")),
            code="PERIOD_CLOSED",
        )


def derive_period_from_date(date_str: Optional[str]) -> Optional[str]:
    """YYYY-MM periode bisnis dari tanggal/timestamp. None bila kosong.

    L-37: timestamp ber-zona (UTC) dikonversi ke WIB dulu (`core.clock.period_of`) — `2026-11-30T18:00:00+00:00` =
    1 Des WIB → `2026-12`, bukan `2026-11`. Teks yang tidak terbaca dikembalikan 7 karakter pertama (bukan None)
    supaya `assert_period_unlocked` menolaknya (PERIOD_INVALID) alih-alih pemanggil melewati cek kunci periode.
    """
    if not date_str:
        return None
    from core.clock import period_of
    return period_of(date_str) or str(date_str)[:7]
