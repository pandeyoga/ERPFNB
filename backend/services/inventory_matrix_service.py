"""Posisi stok terhadap batas minimum (par): matriks, stok menipis, dan cek stok toko.

Satu aturan untuk semua layar, pengingat, dan saran beli (M-172, M-173, M-174, M-182): `stock_positions` menghitung stok,
batas minimum, dan status setiap barang aktif × toko aktif; `stock_balance_matrix`, `low_stock`, dan `stock_check` hanya
menyajikannya. Barang yang belum pernah bermutasi di sebuah toko ikut dihitung dengan stok 0 (habis).

Batas minimum (par), yang paling khusus dulu:
  1. item.par_levels[outlet_id]    (diisi per toko)
  2. item.par_level                (diisi per barang)
  3. hitungan                      (pemakaian rata-rata per hari × hari cadangan; `_inventory.reads.usage_since`)
  4. 0                             (tanpa batas → hanya "habis" yang dilaporkan)

Status: `critical` = stok 0 atau minus, `low` = di bawah batas minimum, `ok` = cukup.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Optional

from core.clock import days_ago_str  # SSOT-11: WIB business date
from core.db import get_db
from core.money import cents_to_float
from services._inventory import reads as inventory_reads
from services._inventory.units import convert_price, load_items

CRITICAL, LOW, OK, INACTIVE = "critical", "low", "ok", "inactive"


def _safe_float(v, default: float = 0.0) -> float:
    try:
        return float(v) if v is not None else default
    except Exception:  # noqa: BLE001
        return default


def resolve_par_level(item: dict, outlet_id: str, computed_par: float = 0.0) -> tuple[float, str]:
    """Pick the most specific par level for (item, outlet).

    Returns (par_level, source) where source ∈ {explicit_outlet, explicit_default, computed, none}.
    """
    par_levels = item.get("par_levels") or {}
    if isinstance(par_levels, dict):
        v = par_levels.get(outlet_id)
        if v is not None:
            return _safe_float(v), "explicit_outlet"
    v = item.get("par_level")
    if v is not None:
        return _safe_float(v), "explicit_default"
    if computed_par > 0:
        return computed_par, "computed"
    return 0.0, "none"


def stock_status(qty: float, par: float) -> str:
    """Status stok terhadap batas minimum — satu-satunya penentu "habis / rendah / cukup" di aplikasi."""
    if qty <= 0:
        return CRITICAL
    return LOW if par > 0 and qty < par else OK


async def stock_positions(
    *,
    outlet_ids: Optional[list[str]] = None,
    category_id: Optional[str] = None,
    search: Optional[str] = None,
    days_for_par: int = 30,
    par_buffer_days: int = 7,
) -> tuple[list[dict], list[dict], dict[tuple[str, str], dict]]:
    """(toko aktif, barang aktif, {(item_id, outlet_id): posisi}) untuk SEMUA pasangan, tanpa batas jumlah baris.

    Posisi: qty, value_sen, par_level, par_source, status, last_movement_at, last_unit_cost. Nilai dari satu fungsi
    valuasi (`_inventory.valuation.stock_rows`), pemakaian dari satu bacaan (`usage_since`)."""
    from services._inventory.valuation import stock_rows
    db = get_db()
    outlet_q: dict = {"deleted_at": None, "active": True}
    if outlet_ids is not None:
        outlet_q["id"] = {"$in": list(outlet_ids)}
    outlets = [{"id": o["id"], "code": o.get("code", ""), "name": o.get("name", "")}
               for o in await db.outlets.find(outlet_q).sort("name", 1).to_list(None)]
    item_q: dict = {"deleted_at": None, "active": True}
    if category_id:
        item_q["category_id"] = category_id
    if search:
        rx = {"$regex": re.escape(search), "$options": "i"}
        item_q["$or"] = [{"name": rx}, {"code": rx}, {"sku": rx}, {"name_local": rx}]
    items = await db.items.find(item_q).sort("name", 1).to_list(None) if outlets else []
    if not items:
        return outlets, [], {}

    oids, iids = [o["id"] for o in outlets], [it["id"] for it in items]
    balances = {(r["item_id"], r["outlet_id"]): r for r in await stock_rows(outlet_ids=oids, item_ids=iids)}
    # movement_date = tanggal bisnis WIB (ADR-0014)
    usage = await inventory_reads.usage_since(days_ago_str(days_for_par), item=iids, outlet=oids)
    # S-1: nama baru yang diketik dapur (menunggu ditinjau) belum menjadi barang persediaan sebelum punya mutasi stok —
    # dulu satu ketikan menambah baris "habis" di semua toko
    moved = {iid for iid, _ in balances}
    items = [it for it in items if it.get("ml_status") != "pending_review" or it["id"] in moved]
    pos: dict[tuple[str, str], dict] = {}
    for it in items:
        for oid in oids:
            bal = balances.get((it["id"], oid)) or {}
            qty = round(_safe_float(bal.get("qty")), 3)
            computed = round(usage.get((it["id"], oid), 0.0) / max(days_for_par, 1) * par_buffer_days, 2)
            par, source = resolve_par_level(it, oid, computed_par=computed)
            par = round(par, 3)
            pos[(it["id"], oid)] = {
                "qty": qty,
                "value_sen": max(int(bal.get("value_sen") or 0), 0) if qty > 0 else 0,   # nilai stok dalam sen (ADR-0012)
                "par_level": par,
                "par_source": source,
                "status": stock_status(qty, par),
                "last_movement_at": bal.get("last_movement_at"),
                "last_unit_cost": round(_safe_float(bal.get("avg_cost")), 2),  # money-ok: harga rata-rata per satuan (ADR-0004), bukan nominal
            }
    return outlets, items, pos


# =================== STOCK BALANCE MATRIX ===================

async def stock_balance_matrix(
    *,
    outlet_ids: Optional[list[str]] = None,
    category_id: Optional[str] = None,
    search: Optional[str] = None,
    include_zero: bool = True,
    days_for_par: int = 30,
    par_buffer_days: int = 7,
) -> dict:
    """Pivot view: rows = items, cols = outlets.

    Returns:
      {
        "outlets": [{id, code, name}, ...],
        "rows": [{
          item_id, item_name, item_code, unit, category_id,
          cells: [{outlet_id, qty, par_level, par_source, status, below_par, zero, last_movement_at, last_unit_cost}],
          totals: {qty, item_value},
        }],
        "totals": {by_outlet: {outlet_id: {qty, value}}, grand_total_value},
      }
    """
    outlet_lookup, items, pos = await stock_positions(
        outlet_ids=outlet_ids, category_id=category_id, search=search,
        days_for_par=days_for_par, par_buffer_days=par_buffer_days)
    if not pos:
        return {"outlets": outlet_lookup, "rows": [], "totals": {"by_outlet": {}, "grand_total_value": 0.0}}

    rows = []
    by_outlet_totals: dict[str, dict[str, float]] = {o["id"]: {"qty": 0.0, "value": 0} for o in outlet_lookup}
    grand_total_sen = 0

    for it in items:
        cells = []
        item_qty_total = 0.0
        item_value_sen = 0

        for o in outlet_lookup:
            oid = o["id"]
            p = pos[(it["id"], oid)]
            qty, value_sen = p["qty"], p["value_sen"]
            cells.append({
                "outlet_id": oid,
                "qty": qty,
                "value": cents_to_float(value_sen),
                "par_level": p["par_level"],
                "par_source": p["par_source"],
                "status": p["status"],
                "below_par": p["par_level"] > 0 and qty < p["par_level"],
                "zero": qty == 0,
                "negative": qty < 0,
                "last_movement_at": p["last_movement_at"],
                "last_unit_cost": p["last_unit_cost"],
            })

            item_qty_total += qty
            item_value_sen += value_sen
            by_outlet_totals[oid]["qty"] += qty
            by_outlet_totals[oid]["value"] += value_sen
            grand_total_sen += value_sen

        if not include_zero and item_qty_total == 0 and not any(c["below_par"] for c in cells):
            continue

        rows.append({
            "item_id": it["id"],
            "item_name": it.get("name"),
            "item_code": it.get("code"),
            "unit": it.get("unit_default"),
            "category_id": it.get("category_id"),
            "cells": cells,
            "totals": {
                "qty": round(item_qty_total, 3),
                "value": cents_to_float(item_value_sen),
            },
        })

    # Round totals
    for oid, tots in by_outlet_totals.items():
        tots["qty"] = round(tots["qty"], 3)
        tots["value"] = cents_to_float(tots["value"])

    return {
        "outlets": outlet_lookup,
        "rows": rows,
        "totals": {
            "by_outlet": by_outlet_totals,
            "grand_total_value": cents_to_float(grand_total_sen),
        },
        "as_of": datetime.now(timezone.utc).isoformat(),
    }


# =================== CELL MOVEMENT DRILLDOWN ===================

async def movements_by_cell(
    *, item_id: str, outlet_id: str, limit: int = 30,
) -> list[dict]:
    """Recent movements for a single (item, outlet) cell."""
    out = []
    for m in await inventory_reads.find_movements(item=item_id, outlet=outlet_id, limit=max(1, min(limit, 200)),
                                                  sort=[("movement_date", -1), ("created_at", -1)]):
        out.append({
            "id": m.get("id"),
            "movement_date": m.get("movement_date"),
            "movement_type": m.get("movement_type"),
            "qty": _safe_float(m.get("qty")),
            "unit": m.get("unit"),
            "unit_cost": _safe_float(m.get("unit_cost")),
            "total_cost": _safe_float(m.get("total_cost")),
            "source_type": m.get("source_type"),
            "source_id": m.get("source_id"),
            "source_doc_no": m.get("source_doc_no"),
            "note": m.get("note"),
            "created_at": m.get("created_at"),
        })
    return out


# =================== LOW STOCK ALERTS ===================

async def low_stock(
    *,
    outlet_ids: Optional[list[str]] = None,
    include_zero: bool = True,
    include_negative: bool = True,
    days_for_par: int = 30,
    par_buffer_days: int = 7,
    limit: Optional[int] = None,
) -> dict:
    """Barang habis atau di bawah batas minimum di toko yang diminta, yang paling genting dulu.

    `total_below`, `critical`, `low`, dan `by_outlet` SELALU dihitung dari semua baris; `limit` hanya memotong `items`
    (widget beranda). Dulu daftar berhenti diam-diam di 200 baris dan jumlahnya ikut salah (M-172).

    Returns:
      {
        total_below, critical, low: int,
        by_outlet: [{outlet_id, outlet_name, total, critical, low}, ...],
        outlets: [{id, name}, ...],
        items: [{
          item_id, item_name, item_code, unit, outlet_id, outlet_name,
          qty, par_level, par_source, deficit, suggested_reorder,
          last_vendor_id, last_vendor_name, last_unit_cost, last_purchase_date,
          severity: "critical" (zero/negative) | "low" (below par),
        }],
      }
    """
    db = get_db()
    matrix = await stock_balance_matrix(
        outlet_ids=outlet_ids,
        include_zero=True,
        days_for_par=days_for_par,
        par_buffer_days=par_buffer_days,
    )

    # Pull last vendor/cost per item from goods_receipts (1 batch)
    item_ids = [r["item_id"] for r in matrix["rows"]]
    vendor_lookup_ids: set[str] = set()
    last_gr_by_item: dict[str, dict] = {}
    if item_ids:
        try:
            from services import procurement_reads
            for r in (await procurement_reads.last_posted_gr_line_by_item(item_ids)).values():
                last_gr_by_item[r["_id"]] = r
                if r.get("vendor_id"):
                    vendor_lookup_ids.add(r["vendor_id"])
        except Exception:  # noqa: BLE001
            pass

    vendor_name_by_id: dict[str, str] = {}
    if vendor_lookup_ids:
        async for v in db.vendors.find({"id": {"$in": list(vendor_lookup_ids)}}, {"id": 1, "name": 1}):
            vendor_name_by_id[v["id"]] = v.get("name", "")

    outlet_name_by_id = {o["id"]: o["name"] for o in matrix["outlets"]}
    items_by_id = await load_items(last_gr_by_item)

    items_below: list[dict] = []
    for row in matrix["rows"]:
        gr_hit = last_gr_by_item.get(row["item_id"])
        last_vendor_id = (gr_hit or {}).get("vendor_id")
        last_vendor_name = vendor_name_by_id.get(last_vendor_id) if last_vendor_id else None
        last_unit_cost = convert_price(items_by_id.get(row["item_id"]), _safe_float((gr_hit or {}).get("unit_cost")),
                                       (gr_hit or {}).get("unit")) or 0.0           # per satuan dasar, seperti qty
        last_purchase_date = (gr_hit or {}).get("received_date")

        for cell in row["cells"]:
            qty = cell["qty"]
            par = cell["par_level"]
            zero = cell["zero"]
            negative = cell["negative"]
            below = cell["below_par"]

            if not (below or (include_zero and zero) or (include_negative and negative)):
                continue
            if par <= 0 and not (include_zero or include_negative):
                # nothing actionable
                continue

            deficit = max(par - qty, 0.0) if par > 0 else max(0 - qty, 0.0)
            # saran beli = kekurangan dibulatkan ke atas ke satuan utuh
            suggested = math.ceil(round(deficit, 3))

            items_below.append({
                "item_id": row["item_id"],
                "item_name": row["item_name"],
                "item_code": row["item_code"],
                "unit": row["unit"],
                "outlet_id": cell["outlet_id"],
                "outlet_name": outlet_name_by_id.get(cell["outlet_id"], ""),
                "qty": qty,
                "par_level": par,
                "par_source": cell["par_source"],
                "deficit": round(deficit, 3),
                "suggested_reorder": suggested,
                "last_vendor_id": last_vendor_id,
                "last_vendor_name": last_vendor_name,
                "last_unit_cost": last_unit_cost,
                "last_purchase_date": last_purchase_date,
                "severity": cell["status"],
                "below_par": below,
                "zero": zero,
                "negative": negative,
            })

    # Sort: critical first, then by deficit desc
    items_below.sort(key=lambda x: (
        0 if x["severity"] == "critical" else 1,
        -x["deficit"],
    ))

    by_outlet = {o["id"]: {"outlet_id": o["id"], "outlet_name": o["name"], "total": 0, CRITICAL: 0, LOW: 0}
                 for o in matrix["outlets"]}
    for r in items_below:
        by_outlet[r["outlet_id"]]["total"] += 1
        by_outlet[r["outlet_id"]][r["severity"]] += 1

    return {
        "total_below": len(items_below),
        "critical": sum(o[CRITICAL] for o in by_outlet.values()),
        "low": sum(o[LOW] for o in by_outlet.values()),
        "by_outlet": list(by_outlet.values()),
        "outlets": matrix["outlets"],
        "items": items_below if limit is None else items_below[:limit],
        "as_of": datetime.now(timezone.utc).isoformat(),
    }


# =================== CEK STOK TOKO ===================

_STATUS_ORDER = {CRITICAL: 0, LOW: 1, OK: 2, INACTIVE: 3}
STATUS_FILTERS = {"below": (CRITICAL, LOW), CRITICAL: (CRITICAL,), LOW: (LOW,), OK: (OK,)}


async def stock_check(
    *,
    outlet_ids: Optional[list[str]] = None,
    search: Optional[str] = None,
    status: Optional[str] = None,
    page: int = 1,
    per_page: Optional[int] = None,
) -> dict:
    """Cek stok toko: semua barang × toko beserta batas minimum dan statusnya; yang habis dan rendah paling atas.

    Jumlah `critical`/`low` di `summary` sama dengan `low_stock` (keduanya dari `stock_positions`) dan tidak dipengaruhi
    `search`/`status`. Stok yang tersisa pada barang atau toko nonaktif tetap tampil (`inactive`) supaya jumlah nilainya
    sama dengan nilai persediaan."""
    from services._inventory.valuation import stock_rows
    db = get_db()
    outlets, items, pos = await stock_positions(outlet_ids=outlet_ids)
    names = {o["id"]: o["name"] for o in outlets}
    info = {it["id"]: it for it in items}
    left = [r for r in await stock_rows(outlet_ids=outlet_ids)
            if (r["item_id"], r["outlet_id"]) not in pos and abs(r["qty"]) > 1e-6]
    if left:
        info.update({d["id"]: d async for d in db.items.find(
            {"id": {"$in": list({r["item_id"] for r in left} - set(info))}}, {"_id": 0, "id": 1, "name": 1, "code": 1, "unit_default": 1})})
        names.update({o["id"]: o.get("name", "") async for o in db.outlets.find(
            {"id": {"$in": list({r["outlet_id"] for r in left} - set(names))}}, {"_id": 0, "id": 1, "name": 1})})
    cells = [(k, p) for k, p in pos.items()] + [((r["item_id"], r["outlet_id"]), {
        "qty": round(r["qty"], 3), "value_sen": max(r["value_sen"], 0) if r["qty"] > 0 else 0, "par_level": 0.0,
        "par_source": "none", "status": INACTIVE, "last_movement_at": r.get("last_movement_at"),
        "last_unit_cost": r["avg_cost"]}) for r in left]
    rows = [{
        "item_id": iid, "item_name": (info.get(iid) or {}).get("name") or "(Barang tidak dikenal)",
        "item_code": (info.get(iid) or {}).get("code"), "unit": (info.get(iid) or {}).get("unit_default") or "pcs",
        "outlet_id": oid, "outlet_name": names.get(oid) or "",
        "total_value": cents_to_float(p["value_sen"]), **{k: v for k, v in p.items() if k != "value_sen"},
    } for (iid, oid), p in cells]
    summary = {
        "items": len(rows),
        CRITICAL: sum(1 for r in rows if r["status"] == CRITICAL),
        LOW: sum(1 for r in rows if r["status"] == LOW),
        "total_value": cents_to_float(sum(p["value_sen"] for _, p in cells)),
    }
    if search and search.strip():
        s = search.strip().lower()
        rows = [r for r in rows if s in r["item_name"].lower() or s in (r["item_code"] or "").lower()]
    if status in STATUS_FILTERS:
        rows = [r for r in rows if r["status"] in STATUS_FILTERS[status]]
    # barang habis yang punya batas minimum (dipakai di toko itu) mendahului yang tidak pernah dipakai
    rows.sort(key=lambda r: (_STATUS_ORDER[r["status"]], r["par_level"] <= 0, r["item_name"].lower(), r["outlet_name"]))
    total = len(rows)
    if per_page:
        rows = rows[(page - 1) * per_page:page * per_page]
    return {"items": rows, "total": total, "summary": summary}
