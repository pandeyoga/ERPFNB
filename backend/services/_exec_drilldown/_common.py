"""Executive Drilldown shared helpers."""
from core.clock import month_bounds, period_now as _biz_period, shift_period, today_local, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import timedelta
from typing import Optional

from core.exceptions import ValidationError
from core.money import read_cents
from services import outlet_reads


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


async def daily_sales_window(outlet_ids: list[str], *, days: int = 30) -> tuple[list[str], dict[tuple[str, str], dict]]:
    """Tren penjualan tervalidasi per toko: (daftar tanggal, {(outlet_id, tanggal): {"total" (sen), "trx"}}).

    Hari tanpa laporan tidak punya entri: layar mengosongkannya, bukan menggambar Rp 0 (K2-22). Hari ini baru ikut setelah
    ada laporannya; sebelum itu jendela berakhir kemarin."""
    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    cells: dict[tuple[str, str], dict] = {}
    for ds in await outlet_reads.find_sales(outlet=list(outlet_ids), status=outlet_reads.SALES_VALIDATED,
                                            date_from=(today - timedelta(days=days)).isoformat(), date_to=today.isoformat()):
        c = cells.setdefault((ds.get("outlet_id"), ds.get("sales_date")), {"total": 0, "trx": 0})
        c["total"] += read_cents(ds, "grand_total")
        c["trx"] += int(ds.get("transaction_count", 0) or 0)
    end = today if any(d == today.isoformat() for _, d in cells) else today - timedelta(days=1)
    return [(end - timedelta(days=days - 1 - i)).isoformat() for i in range(days)], cells
