"""Brand mix donut chart data."""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from core.clock import month_bounds
from core.money import cents_to_float
from services._exec_drilldown._common import _period_to_range, _resolve_period
from services._finance import store_results
from services import outlet_reads


async def brand_mix(
    *,
    period: Optional[str] = None,
    brand_ids: Optional[list[str]] = None,
    outlet_ids: Optional[list[str]] = None,
) -> dict:
    """Revenue per brand sebulan = pendapatan Laba Rugi brand itu (M-042); jumlah transaksi dari penjualan harian. Pendapatan
    tanpa toko & brand (Pusat, mis. invoice pelanggan) punya baris sendiri supaya totalnya sama dengan Laba Rugi."""
    db = get_db()
    period = _resolve_period(period)
    _period_to_range(period)      # format salah → ValidationError
    period_start, period_end = month_bounds(period)

    brands_by_id: dict[str, dict] = {}
    async for b in db.brands.find({"deleted_at": None}):
        brands_by_id[b["id"]] = {"id": b["id"], "name": b.get("name", b["id"]), "code": b.get("code", ""), "color": b.get("color")}
    outlets_by_id: dict[str, dict] = {}
    async for o in db.outlets.find({"deleted_at": None}):
        outlets_by_id[o["id"]] = {"id": o["id"], "name": o.get("name", o["id"]), "brand_id": o.get("brand_id")}

    shown = list(outlet_ids) if outlet_ids else None
    if brand_ids:
        shown = [o for o, d in outlets_by_id.items() if d["brand_id"] in brand_ids and (shown is None or o in shown)]
    by_brand: dict[Optional[str], dict] = {}
    grand_total = 0      # P3/F7a (ADR-0012): Σ integer sen
    for r in await store_results.pl_rows(period_start, period_end, scope=store_results.outlets_scope(shown),
                                         sections=("revenue",)):
        brand_id = (outlets_by_id.get(r["outlet_id"]) or {}).get("brand_id") or r["brand_id"]
        b = brands_by_id.get(brand_id) or {"name": brand_id or "Pusat"}
        row = by_brand.setdefault(brand_id, {"brand_id": brand_id, "brand_name": b.get("name"), "code": b.get("code", ""),
                                             "color": b.get("color"), "total": 0, "trx": 0, "outlets": set()})
        row["total"] += r["amount"]
        grand_total += r["amount"]
    for d in await outlet_reads.sales_totals(group_by="outlet_id", status=outlet_reads.SALES_VALIDATED, outlet=shown,
                                             date_from=period_start, date_to=period_end):
        row = by_brand.get((outlets_by_id.get(d["_id"]) or {}).get("brand_id"))
        if row:
            row["trx"] += int(d["trx"] or 0)
            row["outlets"].add(d["_id"])
    by_brand = {k: v for k, v in by_brand.items() if v["total"]}

    result_rows = []
    for r in sorted(by_brand.values(), key=lambda x: x["total"], reverse=True):
        share = round((r["total"] / grand_total) * 100, 2) if grand_total else 0.0  # money-ok: persentase (rasio sen)
        result_rows.append({"brand_id": r["brand_id"], "brand_name": r["brand_name"], "code": r["code"], "color": r.get("color"), "total": cents_to_float(r["total"]), "trx": r["trx"], "outlet_count": len(r["outlets"]), "share_pct": share})
    return {"period": period, "grand_total": cents_to_float(grand_total), "rows": result_rows}
