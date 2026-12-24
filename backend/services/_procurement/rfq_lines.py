"""Baris RFQ & penawarannya (M-147/M-148) — murni, tanpa akses database.

Tiap barang RFQ punya kunci sendiri (`line_id`). Dulu penawaran, tabel banding, dan PO dicocokkan lewat `item_id`;
barang yang diketik bebas semuanya ber-`item_id` kosong, jadi harga & jumlah antar baris tertukar.
RFQ lama tanpa `line_id` dibaca lewat item_id yang unik, lalu urutan baris (layar selalu mengirim semua barang berurutan),
lalu nama. Harga kosong atau 0 = supplier tidak menawar barang itu (`unit_price: None`), bukan Rp 0.
"""
from __future__ import annotations

import uuid
from typing import Optional

from core.money import cents_to_float
from services._inventory.valuation import amount_sen


def _name(row: dict) -> str:
    return " ".join(str(row.get("item_name") or "").split()).casefold()


def price_of(line: Optional[dict]) -> Optional[float]:
    """Harga satuan yang benar-benar ditawarkan; kosong/0 → None (tidak menawar)."""
    p = float((line or {}).get("unit_price") or 0)  # money-ok: harga satuan penawaran (ADR-0004), bukan nominal
    return p if p > 0 else None


def new_items(rows: list[dict]) -> list[dict]:
    """Barang RFQ dari body: `line_id` dipertahankan bila dikirim & belum terpakai, selain itu dibuat baru."""
    out, used = [], set()
    for n, it in enumerate(rows, 1):
        lid = it.get("line_id")
        if not lid or lid in used:
            lid = str(uuid.uuid4())
        used.add(lid)
        out.append({
            "line_id": lid, "line_no": n, "item_id": it.get("item_id") or None, "item_name": it.get("item_name") or "",
            "qty": float(it.get("qty") or 1), "uom": it.get("uom") or "pcs", "description": it.get("description") or "",
            # money-ok: harga satuan penawaran (ADR-0004), bukan nominal
            "est_unit_price": float(it.get("est_unit_price") or 0),
        })
    return out


def items_with_ids(items: list[dict]) -> list[dict]:
    """Barang RFQ tersimpan; RFQ lama tanpa `line_id` memakai nomor urutnya sebagai kunci (tetap sama tiap dibaca)."""
    return [{**it, "line_id": it.get("line_id") or f"row-{n}"} for n, it in enumerate(items or [], 1)]


def match_lines(items: list[dict], lines: list[dict]) -> tuple[dict[str, dict], list[dict]]:
    """({line_id barang: baris penawaran}, baris yang tidak cocok dengan barang mana pun)."""
    by_id = {it["line_id"]: it for it in items}

    def unique(key):
        seen: dict = {}
        for it in items:
            k = key(it)
            if k:
                seen.setdefault(k, []).append(it["line_id"])
        return {k: v[0] for k, v in seen.items() if len(v) == 1}

    by_item, by_name = unique(lambda it: it.get("item_id")), unique(_name)
    found: dict[str, dict] = {}
    stray = []
    for i, ln in enumerate(lines or []):
        lid = ln.get("line_id")
        if lid not in by_id:
            lid = by_item.get(ln.get("item_id") or "")
            if lid is None and len(lines) == len(items) and _name(ln) in ("", _name(items[i])):
                lid = items[i]["line_id"]
            if lid is None and not ln.get("item_id"):
                lid = by_name.get(_name(ln))
        if lid is None or lid in found:
            stray.append(ln)
        else:
            found[lid] = ln
    return found, stray


def read_quote(items: list[dict], quote: dict) -> dict:
    """Penawaran satu supplier dengan satu baris per barang RFQ (urut barang) + total & kelengkapan yang dihitung ulang."""
    found, _ = match_lines(items, quote.get("lines") or [])
    lines, missing, total = [], [], 0
    for it in items:
        ln = found.get(it["line_id"]) or {}
        price = price_of(ln)
        if price is None:
            missing.append(it.get("item_name") or "")
        else:
            total += amount_sen(it.get("qty") or 0, price)
        lines.append({**ln, "line_id": it["line_id"], "item_id": it.get("item_id"),
                      "item_name": it.get("item_name") or ln.get("item_name") or "",
                      "qty": it.get("qty"), "uom": it.get("uom"), "unit_price": price})
    return {**quote, "lines": lines, "total_est": cents_to_float(total), "item_count": len(items),
            "quoted_items": len(items) - len(missing), "missing_items": missing,
            "complete": bool(items) and not missing}


def read_rfq(rfq: dict) -> dict:
    """RFQ siap baca: kunci baris selalu ada, penawaran sudah dicocokkan per baris. `*` bukan toko tujuan yang sah."""
    items = items_with_ids(rfq.get("items") or [])
    return {**rfq, "items": items, "outlet_id": rfq.get("outlet_id") if rfq.get("outlet_id") != "*" else None,
            "quotes": [read_quote(items, q) for q in rfq.get("quotes") or []]}


def compare(rfq: dict, vendor_map: dict) -> dict:
    """Tabel banding: barang × supplier. Termurah per baris hanya dari harga nyata; total termurah hanya dari
    supplier yang menawar semua barang."""
    quotes = rfq.get("quotes") or []
    names = {q["vendor_id"]: q.get("vendor_name") or vendor_map.get(q["vendor_id"], q["vendor_id"]) for q in quotes}
    rows = []
    for n, it in enumerate(rfq.get("items") or []):
        cells = {q["vendor_id"]: q["lines"][n] for q in quotes}
        prices = {vid: ln["unit_price"] for vid, ln in cells.items() if ln["unit_price"] is not None}
        best = min(prices, key=prices.get) if prices else None
        rows.append({
            "line_id": it["line_id"], "item_id": it.get("item_id"), "item_name": it.get("item_name") or "",
            "qty": it.get("qty"), "uom": it.get("uom"), "est_unit_price": it.get("est_unit_price"),
            "quotes": {vid: {"vendor_name": names[vid], "unit_price": ln["unit_price"],
                             "moq": ln.get("moq") if ln["unit_price"] is not None else None,
                             "lead_time_days": ln.get("lead_time_days") if ln["unit_price"] is not None else None,
                             "is_cheapest": vid == best} for vid, ln in cells.items()},
        })
    complete = [q for q in quotes if q["complete"]]
    lowest = min(complete, key=lambda q: q["total_est"])["vendor_id"] if complete else None
    vendors = []
    for q in quotes:
        leads = [ln.get("lead_time_days") or 0 for ln in q["lines"] if ln["unit_price"] is not None]
        vendors.append({"vendor_id": q["vendor_id"], "vendor_name": names[q["vendor_id"]], "total_est": q["total_est"],
                        "quoted_items": q["quoted_items"], "item_count": q["item_count"],
                        "missing_items": q["missing_items"], "complete": q["complete"],
                        "is_lowest_total": q["vendor_id"] == lowest,
                        "avg_lead_time": sum(leads) / len(leads) if leads else 0})
    return {"items": rows, "vendors": vendors}
