"""Report Builder (lite) — ad-hoc multi-dimensional aggregation."""
from typing import Any, Optional

from core.db import get_db
from core.exceptions import ValidationError
from core.money import allocate, cents_to_float, prorate, read_cents
from services import outlet_reads, procurement_reads
from services._finance import reads as finance_reads

from services._reports_analytics._common import (
    SUPPORTED_DIMENSIONS, SUPPORTED_METRICS, _dim_value,
)


# P3/F7a (ADR-0012): metrik nominal dijumlah dalam integer sen (rupiah hanya di respons); metrik hitungan tetap angka.
MONEY_METRICS = frozenset({"sales", "purchase_value", "ap_exposure", "cogs", "gross_profit"})


def _by_line(amount: int, lines: list[dict]) -> list[tuple[Any, int]]:
    """Pecah nominal dokumen (sen) ke barisnya menurut nilai baris → [(item_id, bagian)] (Σ bagian = total persis)."""
    weights = [read_cents(ln, "total_cost" if ln.get("total_cost") is not None else "total") for ln in lines]
    tot = sum(weights)
    if tot > 0 and all(w >= 0 for w in weights):
        parts = allocate(amount, weights)
    else:   # bobot nol/negatif: perilaku lama (bagian sebanding; Σ bobot 0 → 0)
        parts = [prorate(amount, w, tot) if tot else 0 for w in weights]
    return [(ln.get("item_id"), p) for ln, p in zip(lines, parts)]


async def report_builder(
    *,
    dimensions: list[str],
    metrics: list[str],
    period_from: Optional[str] = None,
    period_to: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None,
    brand_ids: Optional[list[str]] = None,
    vendor_ids: Optional[list[str]] = None,
    category_ids: Optional[list[str]] = None,
    sort_by: Optional[str] = None,
    sort_dir: str = "desc",
    limit: int = 100,
) -> dict[str, Any]:
    """Run an ad-hoc aggregation. Returns rows keyed by dimension tuple + metric values.

    `period_from`/`period_to` = tanggal, keduanya ikut dihitung (≤). Untuk satu bulan pakai `core.clock.month_bounds`."""
    if not dimensions:
        raise ValidationError("Pilih minimal 1 dimensi")
    if not metrics:
        raise ValidationError("Pilih minimal 1 metrik")
    bad_dims = [d for d in dimensions if d not in SUPPORTED_DIMENSIONS]
    if bad_dims:
        raise ValidationError(f"Dimensi tidak didukung: {bad_dims}")
    bad_metrics = [m for m in metrics if m not in SUPPORTED_METRICS]
    if bad_metrics:
        raise ValidationError(f"Metrik tidak didukung: {bad_metrics}")

    db = get_db()

    # Lookup maps for human-readable labels
    outlets_map: dict[str, dict] = {}
    brands_map: dict[str, dict] = {}
    vendors_map: dict[str, dict] = {}
    categories_map: dict[str, dict] = {}
    items_map: dict[str, dict] = {}

    if "outlet" in dimensions or "brand" in dimensions or outlet_ids or brand_ids:   # brand GR/PO diturunkan dari toko
        async for o in db.outlets.find({"deleted_at": None}):
            outlets_map[o["id"]] = {"id": o["id"], "name": o.get("name", o["id"]),
                                     "brand_id": o.get("brand_id"), "code": o.get("code", "")}
    if "brand" in dimensions or brand_ids:
        async for b in db.brands.find({"deleted_at": None}):
            brands_map[b["id"]] = {"id": b["id"], "name": b.get("name", b["id"]), "code": b.get("code", "")}
    if "vendor" in dimensions or vendor_ids:
        async for v in db.vendors.find({"deleted_at": None}):
            vendors_map[v["id"]] = {"id": v["id"], "name": v.get("name", v["id"]), "code": v.get("code", "")}
    if "category" in dimensions or category_ids:
        async for c in db.categories.find({"deleted_at": None}):
            categories_map[c["id"]] = {"id": c["id"], "name": c.get("name", c["id"]), "code": c.get("code", "")}
        async for it in db.items.find({"deleted_at": None}, {"id": 1, "category_id": 1}):
            items_map[it["id"]] = {"category_id": it.get("category_id")}

    # Build aggregation result per dim_tuple
    agg: dict[tuple, dict[str, float]] = {}

    # ---- Sales / transaction_count (laporan harian) ----
    if any(m in metrics for m in ("sales", "transaction_count")):
        for d in await outlet_reads.find_sales(status=outlet_reads.SALES_VALIDATED, date_from=period_from or None,
                                               date_to=period_to or None, outlet=list(outlet_ids) if outlet_ids else None,
                                               brand=list(brand_ids) if brand_ids else None):
            outlet = outlets_map.get(d.get("outlet_id"))
            brand_id = (outlet or {}).get("brand_id") or d.get("brand_id")
            if brand_ids and brand_id not in brand_ids:
                continue
            month = (d.get("sales_date") or "")[:7]
            dim_key = tuple(_dim_value(dim, d.get("outlet_id"), brand_id, None, None, month) for dim in dimensions)
            row = agg.setdefault(dim_key, {})
            row["sales"] = row.get("sales", 0) + read_cents(d, "grand_total")
            row["transaction_count"] = row.get("transaction_count", 0.0) + float(d.get("transaction_count", 0) or 0)

    def _category(item_id: Any) -> Any:
        return (items_map.get(item_id) or {}).get("category_id")

    # ---- AP exposure = sisa hutang di buku pembantu AP (sumber AP Aging; dulu nilai GR), bertanggal invoice ----
    if "ap_exposure" in metrics:
        aps = await finance_reads.find_ap(open_balance=True, vendor=list(vendor_ids) if vendor_ids else None,
                                          outlet=list(outlet_ids) if outlet_ids else None,
                                          invoice_from=period_from or None, invoice_to=period_to or None)
        by_category = "category" in dimensions or bool(category_ids)
        gr_lines = {g["id"]: g.get("lines") or [] for g in await procurement_reads.find_grs(
            ids=[a["gr_id"] for a in aps if a.get("gr_id")], projection={"_id": 0, "id": 1, "lines": 1})} if by_category else {}
        for ap in aps:
            brand_id = (outlets_map.get(ap.get("outlet_id")) or {}).get("brand_id")
            if brand_ids and brand_id not in brand_ids:
                continue
            balance, month = read_cents(ap, "balance"), (ap.get("invoice_date") or "")[:7]
            parts = [(_category(item), part) for item, part in _by_line(balance, gr_lines.get(ap.get("gr_id"), []))] \
                if by_category else []
            for cat_id, part in parts or [(None, balance)]:     # hutang tanpa GR (saldo awal) = tanpa kategori
                if category_ids and cat_id not in category_ids:
                    continue
                r = agg.setdefault(tuple(_dim_value(dim, ap.get("outlet_id"), brand_id, ap.get("vendor_id"), cat_id, month)
                                         for dim in dimensions), {})
                r["ap_exposure"] = r.get("ap_exposure", 0) + part

    # ---- Purchase value / PO count / GR count ----
    if any(m in metrics for m in ("purchase_value", "po_count", "gr_count")):
        for gr in await procurement_reads.find_grs(date_from=period_from or None, date_to=period_to or None,
                                                   vendor=list(vendor_ids) if vendor_ids else None,
                                                   outlet=list(outlet_ids) if outlet_ids else None):
            vendor_id = gr.get("vendor_id")
            outlet_id = gr.get("outlet_id")
            outlet = outlets_map.get(outlet_id)
            brand_id = (outlet or {}).get("brand_id")
            if brand_ids and brand_id not in brand_ids:
                continue
            month = (gr.get("receive_date") or "")[:7]

            grand = read_cents(gr, "grand_total")

            # If category dimension requested → split by line.item.category
            if "category" in dimensions:
                lines = gr.get("lines", [])
                for item_id, gv in _by_line(grand, lines):
                    cat_id = _category(item_id)
                    if category_ids and cat_id not in category_ids:
                        continue
                    dim_key = tuple(_dim_value(dim, outlet_id, brand_id, vendor_id, cat_id, month) for dim in dimensions)
                    r = agg.setdefault(dim_key, {})
                    r["purchase_value"] = r.get("purchase_value", 0) + gv
                    r["po_count"] = r.get("po_count", 0.0)  # po_count is per PO - skip line split
                    r["gr_count"] = r.get("gr_count", 0.0) + (1 / max(len(lines), 1))
            else:
                if category_ids:
                    continue  # filter doesn't apply at GR level
                dim_key = tuple(_dim_value(dim, outlet_id, brand_id, vendor_id, None, month) for dim in dimensions)
                r = agg.setdefault(dim_key, {})
                r["purchase_value"] = r.get("purchase_value", 0) + grand
                r["gr_count"] = r.get("gr_count", 0.0) + 1

        # PO count
        if "po_count" in metrics:
            for po in await procurement_reads.find_pos(date_from=period_from or None, date_to=period_to or None,
                                                       vendor=list(vendor_ids) if vendor_ids else None,
                                                       outlet=list(outlet_ids) if outlet_ids else None):
                vendor_id = po.get("vendor_id")
                outlet_id = po.get("outlet_id")
                outlet = outlets_map.get(outlet_id)
                brand_id = (outlet or {}).get("brand_id")
                if brand_ids and brand_id not in brand_ids:
                    continue
                month = (po.get("order_date") or "")[:7]
                if "category" in dimensions:
                    continue  # category dim not meaningful at PO header
                dim_key = tuple(_dim_value(dim, outlet_id, brand_id, vendor_id, None, month) for dim in dimensions)
                r = agg.setdefault(dim_key, {})
                r["po_count"] = r.get("po_count", 0.0) + 1

    # ---- COGS / Gross Profit (JE side) ---- laba kotor = pendapatan bersih − HPP di buku besar, sama dengan Laba Rugi
    # (dulu memakai total laporan harian yang masih memuat pajak & service charge)
    if any(m in metrics for m in ("cogs", "gross_profit")):
        pl_type = {c["id"]: c["type"] async for c in db.chart_of_accounts.find(
            {"type": {"$in": ["cogs", "revenue"] if "gross_profit" in metrics else ["cogs"]}, "is_postable": True,
             "deleted_at": None}, {"_id": 0, "id": 1, "type": 1})}
        if pl_type:
            for je in await finance_reads.find_posted_journals(date_from=period_from or None, date_to=period_to or None):
                month = (je.get("entry_date") or je.get("period") or "")[:7]
                for ln in je.get("lines", []):
                    kind = pl_type.get(ln.get("coa_id"))
                    amount = (read_cents(ln, "dr") - read_cents(ln, "cr")) * (-1 if kind == "revenue" else 1) if kind else 0
                    if amount == 0:
                        continue
                    outlet_id = ln.get("dim_outlet")
                    if outlet_ids and outlet_id not in outlet_ids:
                        continue
                    outlet = outlets_map.get(outlet_id)
                    brand_id = (outlet or {}).get("brand_id") or ln.get("dim_brand")
                    if brand_ids and brand_id not in brand_ids:
                        continue
                    dim_key = tuple(_dim_value(dim, outlet_id, brand_id, None, None, month) for dim in dimensions)
                    r = agg.setdefault(dim_key, {})
                    r[kind] = r.get(kind, 0) + amount

    # Compute derived gross_profit & finalize
    rows_out: list[dict[str, Any]] = []
    grand_totals: dict[str, float] = {m: 0 if m in MONEY_METRICS else 0.0 for m in metrics}
    for dim_key, vals in agg.items():
        if "gross_profit" in metrics:
            vals["gross_profit"] = vals.get("revenue", 0) - vals.get("cogs", 0)
        # Extract only requested metrics
        out_row: dict[str, Any] = {}
        for i, dim in enumerate(dimensions):
            label_id = dim_key[i]
            label = label_id
            if dim == "outlet":
                label = outlets_map.get(label_id, {}).get("name", label_id) if label_id else "(tanpa outlet)"
            elif dim == "brand":
                label = brands_map.get(label_id, {}).get("name", label_id) if label_id else "(tanpa brand)"
            elif dim == "vendor":
                label = vendors_map.get(label_id, {}).get("name", label_id) if label_id else "(tanpa vendor)"
            elif dim == "category":
                label = categories_map.get(label_id, {}).get("name", label_id) if label_id else "(tanpa kategori)"
            elif dim == "month":
                label = label_id or "(no date)"
            out_row[f"dim_{dim}"] = label
            out_row[f"dim_{dim}_id"] = label_id
        for m in metrics:
            if m in MONEY_METRICS:
                c = vals.get(m, 0)
                out_row[m] = cents_to_float(c)
                grand_totals[m] += c
            else:
                v = round(vals.get(m, 0.0), 2)
                out_row[m] = v
                grand_totals[m] += v
        rows_out.append(out_row)

    # Sort
    if sort_by:
        if sort_by in metrics or sort_by.startswith("dim_"):
            rows_out.sort(key=lambda r: (r.get(sort_by) or 0), reverse=(sort_dir.lower() == "desc"))
    else:
        # Default: sort by first metric desc
        first_metric = metrics[0]
        rows_out.sort(key=lambda r: r.get(first_metric, 0), reverse=True)

    if limit and len(rows_out) > limit:
        rows_out = rows_out[:limit]

    return {
        "rows": rows_out,
        "totals": {m: cents_to_float(grand_totals[m]) if m in MONEY_METRICS else round(grand_totals.get(m, 0), 2)
                   for m in metrics},
        "row_count": len(rows_out),
        "config": {
            "dimensions": dimensions,
            "metrics": metrics,
            "filters": {
                "period_from": period_from, "period_to": period_to,
                "outlet_ids": outlet_ids, "brand_ids": brand_ids,
                "vendor_ids": vendor_ids, "category_ids": category_ids,
            },
            "sort_by": sort_by, "sort_dir": sort_dir,
        },
    }
