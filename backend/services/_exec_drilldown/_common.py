"""Executive Drilldown shared helpers."""
from core.clock import month_bounds, period_now as _biz_period, shift_period, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime, timezone
from typing import Optional

from core.exceptions import ValidationError


def _today() -> str:
    return _biz_today()


def _period_to_range(period: str) -> tuple[str, str]:
    """Convert 'YYYY-MM' → (start_iso, next_start_iso) — ujung kanan TIDAK ikut dihitung: pakai `date_before`, bukan
    `date_to` (untuk itu ada `core.clock.month_bounds`)."""
    try:
        return month_bounds(period)[0], month_bounds(shift_period(period, 1))[0]
    except ValueError as e:
        raise ValidationError("period harus 'YYYY-MM'") from e


def _resolve_period(period: Optional[str]) -> str:
    if not period:
        return _biz_period()
    return period
