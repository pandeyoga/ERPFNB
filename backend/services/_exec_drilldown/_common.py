"""Executive Drilldown shared helpers."""
from core.clock import month_bounds, period_now as _biz_period, shift_period, today_local, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import timedelta
from typing import Optional

from core.exceptions import ValidationError
from services import outlet_reads, sales_days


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

    Jendelanya sama dengan `executive_service.sales_trend`: berakhir di hari terakhir yang semua tokonya sudah melapor
    (`sales_days`), jadi jumlah semua toko = angka brand di Overview (GKM-9). Tanpa hari lengkap → sampai laporan terakhir.
    Hari tanpa laporan tidak punya entri: layar mengosongkannya, bukan menggambar Rp 0 (K2-22)."""
    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    ids = list(outlet_ids)
    rows = await outlet_reads.sales_by_day_outlet(
        outlet=ids, status=outlet_reads.SALES_VALIDATED, date_to=today.isoformat(),
        date_from=(today - timedelta(days=sales_days.MAX_LAG + sales_days.LOOKBACK + days)).isoformat())
    cells = {(r["outlet_id"], r["date"]): {"total": r["total"], "trx": r["trx"]} for r in rows}
    end = sales_days.SalesDays(rows, await sales_days.active_outlet_ids(ids)).last_complete(today)
    if end is None:
        end = today if any(r["date"] == today.isoformat() for r in rows) else today - timedelta(days=1)
    return [(end - timedelta(days=days - 1 - i)).isoformat() for i in range(days)], cells
