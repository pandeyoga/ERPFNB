"""Brand mix donut chart data."""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from core.money import cents_to_float, read_cents
from services._exec_drilldown._common import _resolve_period, _period_to_range
from services import outlet_reads


async def brand_mix(
    *,
    period: Optional[str] = None,
    brand_ids: Optional[list[str]] = None,
    outlet_ids: Optional[list[str]] = None,
) -> dict:
    """Revenue % per brand for the given period (validated daily sales)."""
    db = get_db()
    period = _resolve_period(period)
    period_start, next_start = _period_to_range(period)

    brands_by_id: dict[str, dict] = {}
    async for b in db.brands.find({"deleted_at": None}):
        brands_by_id[b["id"]] = {"id": b["id"], "name": b.get("name", b["id"]), "code": b.get("code", ""), "color": b.get("color")}
    outlets_by_id: dict[str, dict] = {}
    async for o in db.outlets.find({"deleted_at": None}):
        outlets_by_id[o["id"]] = {"id": o["id"], "name": o.get("name", o["id"]), "brand_id": o.get("brand_id")}


    by_brand: dict[str, dict] = {}
    grand_total = 0      # P3/F7a (ADR-0012): Σ integer sen
    for ds in await outlet_reads.find_sales(status=outlet_reads.SALES_VALIDATED, date_from=period_start,
                                            date_before=next_start, outlet=list(outlet_ids) if outlet_ids else None,
                                            brand=list(brand_ids) if brand_ids else None):
        outlet = outlets_by_id.get(ds.get("outlet_id"))
        brand_id = (outlet or {}).get("brand_id") or ds.get("brand_id")
        if not brand_id:
            continue
        if brand_ids and brand_id not in brand_ids:
            continue
        amount = read_cents(ds, "grand_total")
        if amount <= 0:
            continue
        b = brands_by_id.get(brand_id, {"id": brand_id, "name": brand_id, "code": ""})
        row = by_brand.setdefault(brand_id, {"brand_id": brand_id, "brand_name": b.get("name", brand_id), "code": b.get("code", ""), "color": b.get("color"), "total": 0, "trx": 0, "outlets": set()})
        row["total"] += amount
        row["trx"] += int(ds.get("transaction_count", 0) or 0)
        row["outlets"].add(ds.get("outlet_id"))
        grand_total += amount

    result_rows = []
    for r in sorted(by_brand.values(), key=lambda x: x["total"], reverse=True):
        share = round((r["total"] / grand_total) * 100, 2) if grand_total else 0.0  # money-ok: persentase (rasio sen)
        result_rows.append({"brand_id": r["brand_id"], "brand_name": r["brand_name"], "code": r["code"], "color": r.get("color"), "total": cents_to_float(r["total"]), "trx": r["trx"], "outlet_count": len(r["outlets"]), "share_pct": share})
    return {"period": period, "grand_total": cents_to_float(grand_total), "rows": result_rows}
