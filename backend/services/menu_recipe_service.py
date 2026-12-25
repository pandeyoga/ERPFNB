"""Resep (BOM) per menu & perhitungan HPP — dasar analisis food cost dan riset resep dengan Asisten AI.

Resep: {menu_item_id, yield_qty (porsi), lines: [{item_id, qty, unit, waste_pct, note}], instructions}. Biaya bahan =
harga beli terakhir dari GR (rata-rata tertimbang 90 hari bila ada; fallback penawaran termurah berlaku / katalog
vendor) per satuan item; satuan resep dikonversi (g→kg, ml→l). Satuan beda dimensi (pcs vs kg) tidak dikonversi →
ditandai agar dilengkapi (mis. berat per butir). Food cost % = HPP / harga jual (sebelum pajak).
"""
from __future__ import annotations

import re
import uuid
from collections import defaultdict
from typing import Optional

from core.audit import log as audit_log
from core.db import get_db
from core.clock import days_ago_str, today_local
from core.exceptions import NotFoundError, ValidationError
from core.money import cents_to_float, read_cents
from services.ai_purchasing.units import dim_of
from core.clock import now_iso as _now
from utils.rupiah import persen

FOOD_COST_ALERT = 0.35


async def item_costs(item_ids: list[str]) -> dict[str, dict]:
    """→ {item_id: {cost, unit, source, date}} per satuan item.

    L-15 (E-21/A2-04): sumber utama = biaya rata-rata tertimbang bergerak persediaan (`_inventory.valuation`, satu fungsi
    yang sama dengan nilai stok & GL), per satuan dasar item. Item tanpa riwayat stok → rata-rata GR 90 hari (data lama),
    lalu penawaran supplier / katalog vendor."""
    from services._inventory.valuation import item_avg_costs
    db = get_db()
    # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
    out: dict[str, dict] = {k: {"cost": round(v["cost"], 2), "unit": v.get("unit"), "source": "rata-rata persediaan",
                                "date": None} for k, v in (await item_avg_costs(item_ids)).items()}
    item_ids = [i for i in item_ids if i not in out]
    since = days_ago_str(90)  # receive_date = tanggal bisnis WIB (ADR-0014)
    agg: dict[str, dict] = {}
    from services import procurement_reads
    for g in await procurement_reads.find_grs(item=list(item_ids), projection={"_id": 0, "receive_date": 1, "lines": 1},
                                              sort=[("receive_date", -1)]):
        for ln in g.get("lines") or []:
            iid = ln.get("item_id")
            if iid not in item_ids or not ln.get("unit_cost"):
                continue
            # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
            a = agg.setdefault(iid, {"qty": 0.0, "val": 0.0, "last": float(ln["unit_cost"]), "unit": ln.get("unit"),
                                     "date": g.get("receive_date")})
            if str(g.get("receive_date") or "") >= since:
                q = float(ln.get("qty_received") or ln.get("qty") or 0)
                a["qty"] += q
                # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
                a["val"] += q * float(ln["unit_cost"])
    out.update({k: {"cost": round(v["val"] / v["qty"], 2) if v["qty"] else v["last"], "unit": v["unit"],
                    "source": "GR rata-rata 90 hari" if v["qty"] else "GR terakhir", "date": v["date"]} for k, v in agg.items()})
    missing = [i for i in item_ids if i not in out]
    if missing:
        async for o in db.supplier_prices.find({"item_id": {"$in": missing}, "deleted_at": None}, {"_id": 0}).sort("price", 1):
            # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
            out.setdefault(o["item_id"], {"cost": float(o["price"]), "unit": o.get("unit"), "source": "penawaran supplier",
                                          "date": o.get("valid_from")})
        async for v in db.vendor_items.find({"item_id": {"$in": missing}, "current_price": {"$gt": 0}}, {"_id": 0}):
            # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
            out.setdefault(v["item_id"], {"cost": float(v["current_price"]), "unit": v.get("unit"), "source": "katalog vendor",
                                          "date": None})
    return out


async def cost_recipe(lines: list[dict], yield_qty: float, price: Optional[float]) -> dict:
    db = get_db()
    ids = [ln.get("item_id") for ln in lines if ln.get("item_id")]
    items = {i["id"]: i async for i in db.items.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "name": 1, "unit_default": 1})}
    costs = await item_costs(ids)
    out, total, issues = [], 0.0, []
    for ln in lines:
        it = items.get(ln.get("item_id"))
        qty = float(ln.get("qty") or 0)
        waste = float(ln.get("waste_pct") or 0) / 100
        row = {**ln, "item_name": (it or {}).get("name") or ln.get("item_name"), "biaya": None}
        if not it:
            issues.append(f"Bahan {ln.get('item_name') or ln.get('item_id')} belum ada di master item")
            out.append(row)
            continue
        c = costs.get(it["id"])
        if not c:
            issues.append(f"{it['name']}: belum ada harga beli/penawaran")
            out.append(row)
            continue
        cu, cf = dim_of(c.get("unit") or it.get("unit_default"))
        ru, rf = dim_of(ln.get("unit") or it.get("unit_default"))
        if cu != ru:
            issues.append(f"{it['name']}: satuan resep '{ln.get('unit')}' tidak bisa dikonversi ke satuan harga '{c.get('unit')}'")
            out.append(row)
            continue
        qty_in_cost_unit = qty * rf / cf
        line_cost = qty_in_cost_unit * c["cost"] * (1 + waste)
        total += line_cost
        # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
        row.update({"biaya": round(line_cost, 2), "harga_satuan": c["cost"], "satuan_harga": c.get("unit"), "sumber_harga": c["source"]})
        out.append(row)
    yq = float(yield_qty or 1) or 1
    # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
    hpp = round(total / yq, 2)
    # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
    fc = round(hpp / float(price), 4) if price else None
    # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
    return {"lines": out, "total_bahan": round(total, 2), "porsi": yq, "hpp_per_porsi": hpp, "harga_jual": price,
            # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
            "food_cost_pct": round(fc * 100, 1) if fc is not None else None, "margin_per_porsi": round(float(price) - hpp, 2) if price else None,
            "lengkap": not issues, "masalah": issues,
            "peringatan": (f"Food cost {persen(fc * 100)} di atas {persen(FOOD_COST_ALERT * 100)}" if fc and fc > FOOD_COST_ALERT else None)}


async def get_recipe(menu_item_id: str) -> dict:
    db = get_db()
    m = await db.menu_items.find_one({"id": menu_item_id, "deleted_at": None}, {"_id": 0})
    if not m:
        raise NotFoundError("Menu")
    r = await db.recipes.find_one({"menu_item_id": menu_item_id, "deleted_at": None}, {"_id": 0})
    cost = await cost_recipe((r or {}).get("lines") or [], (r or {}).get("yield_qty") or 1, m.get("price"))
    return {"menu": m, "recipe": r, "costing": cost}


async def save_recipe(menu_item_id: str, payload: dict, *, user: dict) -> dict:
    db = get_db()
    m = await db.menu_items.find_one({"id": menu_item_id, "deleted_at": None}, {"_id": 0, "id": 1, "name": 1})
    if not m:
        raise NotFoundError("Menu")
    lines = []
    for ln in payload.get("lines") or []:
        if not ln.get("item_id") or float(ln.get("qty") or 0) <= 0:
            raise ValidationError("Pilih barang dan isi jumlahnya (lebih dari 0) untuk setiap bahan")
        waste = float(ln.get("waste_pct") or 0)
        if not 0 <= waste < 100:
            raise ValidationError("waste_pct harus 0–99")
        lines.append({"item_id": ln["item_id"], "qty": float(ln["qty"]), "unit": (ln.get("unit") or "").strip() or None,
                      "waste_pct": waste, "note": (ln.get("note") or "")[:200]})
    if not lines:
        raise ValidationError("Resep minimal 1 bahan")
    yq = float(payload.get("yield_qty") or 1)
    if yq <= 0:
        raise ValidationError("yield_qty (porsi) harus > 0")
    cur = await db.recipes.find_one({"menu_item_id": menu_item_id, "deleted_at": None}, {"_id": 0})
    doc = {"menu_item_id": menu_item_id, "yield_qty": yq, "lines": lines, "instructions": (payload.get("instructions") or "")[:5000],
           "version": ((cur or {}).get("version") or 0) + 1, "updated_at": _now(), "updated_by": user["id"]}
    if cur:
        await db.recipe_versions.insert_one({**cur, "archived_at": _now()})
        await db.recipes.update_one({"id": cur["id"]}, {"$set": doc})
        rid = cur["id"]
    else:
        rid = str(uuid.uuid4())
        await db.recipes.insert_one({"id": rid, **doc, "created_at": _now(), "created_by": user["id"], "deleted_at": None})
    if "price" in payload and payload["price"] is not None:
        # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
        await db.menu_items.update_one({"id": menu_item_id}, {"$set": {"price": float(payload["price"])}})
    await audit_log(user_id=user["id"], entity_type="recipe", entity_id=rid, action="update" if cur else "create",
                    after={"menu": m["name"], "version": doc["version"], "lines": len(lines)})
    return await get_recipe(menu_item_id)


async def costing_overview(brand_id: Optional[str] = None) -> dict:
    db = get_db()
    q: dict = {"deleted_at": None}
    if brand_id:
        q["brand_id"] = brand_id
    menus = await db.menu_items.find(q, {"_id": 0}).sort("name", 1).to_list(3000)
    recipes = {r["menu_item_id"]: r async for r in db.recipes.find({"menu_item_id": {"$in": [m["id"] for m in menus]}, "deleted_at": None},
                                                                   {"_id": 0})}
    rows = []
    for m in menus:
        r = recipes.get(m["id"])
        c = await cost_recipe(r["lines"], r.get("yield_qty") or 1, m.get("price")) if r else None
        rows.append({"id": m["id"], "name": m["name"], "brand_id": m.get("brand_id"), "category": m.get("category"),
                     "bucket": m.get("bucket"), "price": m.get("price"), "needs_review": m.get("needs_review", False),
                     "aliases": len(m.get("aliases") or []), "has_recipe": bool(r),
                     "hpp": (c or {}).get("hpp_per_porsi"), "food_cost_pct": (c or {}).get("food_cost_pct"),
                     "lengkap": (c or {}).get("lengkap"), "peringatan": (c or {}).get("peringatan")})
    with_fc = [x for x in rows if x["food_cost_pct"] is not None]
    return {"rows": rows, "ringkasan": {"menu": len(rows), "dengan_resep": sum(1 for x in rows if x["has_recipe"]),
                                        "food_cost_rata2": round(sum(x["food_cost_pct"] for x in with_fc) / len(with_fc), 1) if with_fc else None,
                                        "di_atas_batas": sum(1 for x in with_fc if x["food_cost_pct"] > FOOD_COST_ALERT * 100),
                                        "perlu_ditinjau": sum(1 for x in rows if x["needs_review"])}}


async def menu_engineering(brand_id: Optional[str] = None, *, start: Optional[str] = None, end: Optional[str] = None,
                           outlet_ids: Optional[list[str]] = None) -> dict:
    """Menu engineering (Kasavana–Smith): popularitas (porsi terjual vs 70% × rata-rata) × kontribusi margin per porsi
    (harga − HPP vs rata-rata tertimbang) → Star (pertahankan), Plowhorse (populer, margin rendah → naikkan harga/kurangi
    porsi), Puzzle (margin tinggi, kurang laku → promosikan/reposisi), Dog (pertimbangkan hapus/ganti)."""
    from datetime import date, timedelta
    db = get_db()
    end = end or (today_local() - timedelta(days=1)).isoformat()  # L-37: hari bisnis WIB (date.today() = jam server/UTC)
    start = start or (date.fromisoformat(end) - timedelta(days=29)).isoformat()
    q: dict = {"deleted_at": None, "business_date": {"$gte": start, "$lte": end}, "void": {"$ne": True}, "menu_item_id": {"$ne": None}}
    if brand_id:
        q["brand_id"] = brand_id
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": outlet_ids}
    sold: dict[str, dict] = {}
    async for ln in db.sales_lines.find(q, {"_id": 0, "menu_item_id": 1, "qty": 1, "amount": 1, "amount_sen": 1}):
        x = sold.setdefault(ln["menu_item_id"], {"qty": 0.0, "omzet_sen": 0})
        x["qty"] += float(ln.get("qty") or 0)
        x["omzet_sen"] += read_cents(ln, "amount")   # ADR-0012 (F7b): omzet = Σ sen detail POS
    for x in sold.values():
        x["omzet"] = cents_to_float(x.pop("omzet_sen"))
    if not sold:
        return {"periode": [start, end], "rows": [], "ringkasan": {"menu": 0},
                "catatan": "Belum ada detail penjualan per menu pada periode ini — impor ekspor POS per item lewat Impor Cerdas."}
    menus = {m["id"]: m async for m in db.menu_items.find({"id": {"$in": list(sold)}}, {"_id": 0})}
    recipes = {r["menu_item_id"]: r async for r in db.recipes.find({"menu_item_id": {"$in": list(sold)}, "deleted_at": None}, {"_id": 0})}
    rows = []
    for mid, s in sold.items():
        m = menus.get(mid) or {}
        # money-ok: HPP resep & harga jual menu = biaya/harga PER PORSI dari harga satuan (ADR-0004, ADR-0012 §4 — estimasi costing, tidak dibukukan)
        price = float(m.get("price") or 0) or (s["omzet"] / s["qty"] if s["qty"] else 0)
        r = recipes.get(mid)
        c = await cost_recipe(r["lines"], r.get("yield_qty") or 1, price) if r else None
        hpp = (c or {}).get("hpp_per_porsi")
        rows.append({"id": mid, "menu": m.get("name") or mid, "kategori": m.get("category"), "terjual": round(s["qty"], 1),
                     "omzet": round(s["omzet"], 0), "harga": round(price, 0), "hpp": hpp,
                     "margin_per_porsi": round(price - hpp, 0) if hpp is not None else None,
                     "food_cost_pct": (c or {}).get("food_cost_pct")})
    n = len(rows)
    total_qty = sum(r["terjual"] for r in rows) or 1
    pop_cut = 0.7 / n
    with_m = [r for r in rows if r["margin_per_porsi"] is not None]
    avg_margin = (sum(r["margin_per_porsi"] * r["terjual"] for r in with_m) / sum(r["terjual"] for r in with_m)) if with_m else None
    advice = {"Star": "Pertahankan kualitas & posisi di menu; jangan diskon.",
              "Plowhorse": "Laku tapi margin tipis: naikkan harga sedikit, kecilkan porsi, atau ganti bahan lebih murah.",
              "Puzzle": "Margin bagus tapi kurang laku: promosikan, foto lebih menarik, rekomendasi staf, pindah posisi di menu.",
              "Dog": "Kurang laku & margin rendah: pertimbangkan hapus atau ganti resep."}
    for r in rows:
        r["porsi_pct"] = round(r["terjual"] / total_qty * 100, 1)
        popular = r["terjual"] / total_qty >= pop_cut
        if r["margin_per_porsi"] is None or avg_margin is None:
            r["kelas"], r["saran"] = ("Populer (resep belum ada)" if popular else "Kurang laku (resep belum ada)"), "Lengkapi resep agar margin terhitung."
            continue
        high = r["margin_per_porsi"] >= avg_margin
        r["kelas"] = "Star" if popular and high else "Plowhorse" if popular else "Puzzle" if high else "Dog"
        r["saran"] = advice[r["kelas"]]
    rows.sort(key=lambda r: -r["omzet"])
    count = defaultdict(int)
    for r in rows:
        count[r["kelas"]] += 1
    return {"periode": [start, end], "rows": rows,
            "ringkasan": {"menu": n, "rata2_margin_per_porsi": round(avg_margin, 0) if avg_margin is not None else None,
                          "batas_populer_pct": round(pop_cut * 100, 1), "per_kelas": dict(count)}}


# ---------------- Master menu ERP (/api/menu/items) — P3 / G8: dipindah apa adanya dari routers/menu_master.py ----------------
# Master menu per brand + alias nama per sumber (POS, GoFood, …) untuk mencocokkan baris penjualan hasil impor ke menu yang
# sama walau namanya berbeda; item dari impor bertanda needs_review.
BUCKETS = ("food", "beverage", "other")


def norm_menu_name(s) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


async def list_menu_items(*, brand_id: Optional[str], q: Optional[str], needs_review: Optional[bool],
                          limit: int) -> list[dict]:
    flt: dict = {"deleted_at": None}
    if brand_id:
        flt["brand_id"] = brand_id
    if needs_review is not None:
        flt["needs_review"] = needs_review
    if q:
        flt["$or"] = [{"name_norm": {"$regex": re.escape(norm_menu_name(q))}},
                      {"aliases.name_norm": {"$regex": re.escape(norm_menu_name(q))}}]
    return await get_db().menu_items.find(flt, {"_id": 0}).sort("name", 1).limit(limit).to_list(limit)


async def create_menu_item(payload: dict, *, user: dict) -> dict:
    """{brand_id, name, category?, bucket?: food|beverage|other, price?, aliases?: [nama lain]}"""
    name = str(payload.get("name") or "").strip()
    if not name or not payload.get("brand_id"):
        raise ValidationError("brand_id dan name wajib diisi")
    db = get_db()
    if await db.menu_items.find_one({"brand_id": payload["brand_id"], "name_norm": norm_menu_name(name),
                                     "deleted_at": None}):
        raise ValidationError(f"Menu '{name}' sudah ada di brand ini")
    bucket = payload.get("bucket") or "food"
    if bucket not in BUCKETS:
        raise ValidationError("bucket harus food / beverage / other")
    doc = {"id": str(uuid.uuid4()), "brand_id": payload["brand_id"], "name": name, "name_norm": norm_menu_name(name),
           "category": payload.get("category"), "bucket": bucket, "price": payload.get("price"), "active": True,
           "aliases": [{"source": "manual", "name": a, "name_norm": norm_menu_name(a)}
                       for a in payload.get("aliases") or [] if str(a).strip()],
           "origin": "manual", "needs_review": False, "created_at": _now(), "created_by": user["id"], "deleted_at": None}
    await db.menu_items.insert_one(doc)
    doc.pop("_id", None)
    await audit_log(user_id=user["id"], entity_type="menu_item", entity_id=doc["id"], action="create", after={"name": name})
    return doc


async def update_menu_item(item_id: str, payload: dict, *, user: dict) -> dict:
    """{name?, category?, bucket?, price?, active?, needs_review?, add_aliases?: [..], remove_aliases?: [..]}"""
    db = get_db()
    cur = await db.menu_items.find_one({"id": item_id, "deleted_at": None}, {"_id": 0})
    if not cur:
        raise NotFoundError("Menu")
    upd: dict = {"updated_at": _now(), "updated_by": user["id"]}
    for k in ("category", "price", "active", "needs_review"):
        if k in payload:
            upd[k] = payload[k]
    if "bucket" in payload:
        if payload["bucket"] not in BUCKETS:
            raise ValidationError("bucket harus food / beverage / other")
        upd["bucket"] = payload["bucket"]
    if payload.get("name"):
        upd["name"], upd["name_norm"] = str(payload["name"]).strip(), norm_menu_name(payload["name"])
    removed = {norm_menu_name(x) for x in payload.get("remove_aliases") or []}
    aliases = [a for a in cur.get("aliases") or [] if a.get("name_norm") not in removed]
    for a in payload.get("add_aliases") or []:
        if norm_menu_name(a) and norm_menu_name(a) not in {x.get("name_norm") for x in aliases}:
            aliases.append({"source": "manual", "name": str(a).strip(), "name_norm": norm_menu_name(a)})
    upd["aliases"] = aliases
    await db.menu_items.update_one({"id": item_id}, {"$set": upd})
    await audit_log(user_id=user["id"], entity_type="menu_item", entity_id=item_id, action="update",
                    before={k: cur.get(k) for k in upd if k in cur}, after=upd)
    return {**cur, **upd}


async def merge_menu_items(item_id: str, source_ids: list, *, user: dict) -> dict:
    """Gabungkan menu duplikat ke item ini — nama & alias sumber jadi alias, baris penjualan dipindah."""
    db = get_db()
    target = await db.menu_items.find_one({"id": item_id, "deleted_at": None}, {"_id": 0})
    if not target:
        raise NotFoundError("Menu")
    ids = [i for i in source_ids or [] if i != item_id]
    aliases = list(target.get("aliases") or [])
    seen = {a.get("name_norm") for a in aliases} | {target["name_norm"]}
    merged = 0
    async for src in db.menu_items.find({"id": {"$in": ids}, "deleted_at": None}, {"_id": 0}):
        for a in [{"source": "gabung", "name": src["name"], "name_norm": src["name_norm"]}, *(src.get("aliases") or [])]:
            if a.get("name_norm") not in seen:
                aliases.append(a)
                seen.add(a.get("name_norm"))
        await db.sales_lines.update_many({"menu_item_id": src["id"]}, {"$set": {"menu_item_id": item_id}})
        await db.menu_items.update_one({"id": src["id"]}, {"$set": {"deleted_at": _now(), "merged_into": item_id}})
        merged += 1
    await db.menu_items.update_one({"id": item_id}, {"$set": {"aliases": aliases, "updated_at": _now()}})
    await audit_log(user_id=user["id"], entity_type="menu_item", entity_id=item_id, action="merge", after={"source_ids": ids})
    return {"merged": merged, "aliases": len(aliases)}


async def delete_menu_item(item_id: str, *, user: dict) -> None:
    r = await get_db().menu_items.update_one({"id": item_id, "deleted_at": None}, {"$set": {"deleted_at": _now()}})
    if not r.matched_count:
        raise NotFoundError("Menu")
    await audit_log(user_id=user["id"], entity_type="menu_item", entity_id=item_id, action="delete")
