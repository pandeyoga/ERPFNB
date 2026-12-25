"""Bacaan persediaan untuk modul lain — mutasi stok (`inventory_movements`) dan sesi opname (`opname_sessions`).

"Satu angka, satu fungsi" (audit skema AK1–AK3; `tests/collection_access_baseline.json`): tutup buku, dashboard,
briefing, matriks persediaan, laporan & AI memanggil fungsi di sini. Penulis mutasi tetap HANYA
`valuation.record_movements`/`reverse_movements` (ADR-0004); opname ditulis `inventory_service`. Qty = satuan dasar.
"""
from __future__ import annotations

from typing import Any, Optional

from core.db import get_db
from core.enums import OpnameStatus
from services._inventory import movement_types as MT
from utils.query_parts import put, put_range


# ───────────────────────────── mutasi stok ─────────────────────────────

def _mv_q(*, outlet: Any = None, item: Any = None, movement_type: Any = None, date_from=None, date_to=None,
          date_after=None) -> dict:
    """Filter mutasi non-hapus. Tanggal = `movement_date`; `date_after` = `$gt`."""
    q: dict = {"deleted_at": None}
    put(q, "outlet_id", outlet)
    put(q, "item_id", item)
    put(q, "movement_type", movement_type)
    put_range(q, "movement_date", gte=date_from, lte=date_to, gt=date_after)
    return q


async def find_movements(*, projection: Optional[dict] = None, sort: Optional[list] = None, limit: int = 0,
                         **crit) -> list[dict]:
    cur = get_db().inventory_movements.find(_mv_q(**crit), projection)
    if sort:
        cur = cur.sort(sort)
    if limit:
        cur = cur.limit(limit)
    return await cur.to_list(limit or None)


async def usage_since(since: str, *, item: Any = None, outlet: Any = None) -> dict[tuple[str, str], float]:
    """{(item_id, outlet_id): qty terpakai} sejak tanggal `since` (satuan dasar, > 0) — dasar batas minimum hitungan.

    Pemakaian = `issue` + transfer keluar yang tidak dibatalkan + selisih BERSIH opname & penyesuaian. Koreksi salah
    ketik (+400 lalu −400) saling meniadakan; dulu hanya sisi minusnya yang dijumlah sehingga batas minimum dan saran
    beli melonjak (M-182). Retur ke vendor bukan pemakaian. Bila bersih opname/penyesuaian bertambah → 0."""
    kinds = {t: MT.aliases(t) for t in (*MT.USAGE_TYPES, MT.TRANSFER_IN)}
    transfers = [*kinds[MT.TRANSFER_OUT], *kinds[MT.TRANSFER_IN]]
    rows = await get_db().inventory_movements.aggregate([
        {"$match": _mv_q(item=item, outlet=outlet, movement_type=sorted({a for v in kinds.values() for a in v}),
                         date_from=since)},
        # transfer dikelompokkan per dokumen: batal kirim mencatat `transfer_in` di toko asal dengan dokumen yang sama
        {"$group": {"_id": {"i": "$item_id", "o": "$outlet_id", "t": "$movement_type",
                            "r": {"$cond": [{"$in": ["$movement_type", transfers]}, "$ref_id", None]}},
                    "qty": {"$sum": "$qty"}}},
    ]).to_list(None)
    issued: dict[tuple, float] = {}
    corrected: dict[tuple, float] = {}
    moved: dict[tuple, dict[Any, list]] = {}
    for r in rows:
        key, kind, qty = (r["_id"].get("i"), r["_id"].get("o")), MT.normalize(r["_id"].get("t")), float(r["qty"] or 0)
        if kind == MT.ISSUE:
            issued[key] = issued.get(key, 0.0) - qty
        elif kind in (MT.TRANSFER_OUT, MT.TRANSFER_IN):
            if kind == MT.TRANSFER_IN and not r["_id"].get("r"):
                continue                                    # penerimaan tanpa dokumen: bukan pembatalan
            doc = moved.setdefault(key, {}).setdefault(r["_id"].get("r"), [False, 0.0])
            doc[0] = doc[0] or kind == MT.TRANSFER_OUT
            doc[1] -= qty
        else:
            corrected[key] = corrected.get(key, 0.0) - qty
    out: dict[tuple[str, str], float] = {}
    for key in {*issued, *corrected, *moved}:
        sent = sum(max(q, 0.0) for is_out, q in moved.get(key, {}).values() if is_out)
        used = max(issued.get(key, 0.0), 0.0) + max(corrected.get(key, 0.0), 0.0) + sent
        if used > 1e-6:
            out[key] = round(used, 6)
    return out


async def negative_stock_pair_count() -> int:
    """Jumlah pasangan (item × toko) bersaldo qty negatif."""
    rows = await get_db().inventory_movements.aggregate([
        {"$match": {"deleted_at": None}},
        {"$group": {"_id": {"item_id": "$item_id", "outlet_id": "$outlet_id"}, "qty": {"$sum": "$qty"}}},
        {"$match": {"qty": {"$lt": 0}}},
        {"$count": "n"},
    ]).to_list(1)
    return int(rows[0].get("n", 0)) if rows else 0


# ───────────────────────────── opname ─────────────────────────────

def _op_q(*, status: Any = None, outlet: Any = None, date_from=None, date_to=None) -> dict:
    q: dict = {"deleted_at": None}
    put(q, "status", status)
    put(q, "outlet_id", outlet)
    return put_range(q, "opname_date", gte=date_from, lte=date_to)


async def count_opname(**crit) -> int:
    return await get_db().opname_sessions.count_documents(_op_q(**crit))


async def find_opname(*, projection: Optional[dict] = None, sort: Optional[list] = None, **crit) -> list[dict]:
    cur = get_db().opname_sessions.find(_op_q(**crit), projection)
    if sort:
        cur = cur.sort(sort)
    return await cur.to_list(None)


async def opname_coverage(outlets: list[str], *, date_from: str, date_to: str) -> dict[tuple[str, str], tuple[int, int]]:
    """{(bulan, toko): (barang yang sudah dihitung, barang yang wajib dihitung)} untuk bulan yang sudah punya opname dibukukan;
    tanpa opname = tidak ada di hasil (M-030).

    Wajib dihitung = masih ada stoknya di akhir bulan itu (atau di `date_to` bila lebih awal), atau keluar-masuk di bulan itu.
    Beberapa opname sebagian dalam satu bulan saling melengkapi, juga per batch."""
    booked = await find_opname(status=list(OpnameStatus.BOOKED), outlet=list(outlets), date_from=date_from, date_to=date_to,
                               projection={"_id": 0, "outlet_id": 1, "opname_date": 1, "lines.item_id": 1, "lines.counted_qty": 1,
                                           "lines.batches.batch_id": 1, "lines.batches.system_qty": 1, "lines.batches.counted_qty": 1})
    if not booked:
        return {}
    lines: dict[tuple[str, str], list[dict]] = {}
    for d in booked:
        lines.setdefault((d["opname_date"][:7], d["outlet_id"]), []).extend(
            ln for ln in d.get("lines") or [] if ln.get("counted_qty") is not None)
    # Σ qty per bulan; selisih opname bukan barang yang keluar-masuk, tetapi tetap mengubah stoknya
    rows = await get_db().inventory_movements.aggregate([
        {"$match": _mv_q(outlet=sorted({o for _, o in lines}), date_to=f"{date_to}\uffff")},
        {"$group": {"_id": {"o": "$outlet_id", "i": "$item_id", "m": {"$substr": ["$movement_date", 0, 7]},
                            "opname": {"$eq": ["$movement_type", MT.OPNAME_DIFF]}}, "qty": {"$sum": "$qty"}}},
    ]).to_list(None)
    out = {}
    for (month, outlet), counted in lines.items():
        stock: dict[str, float] = {}
        need: set[str] = set()
        for r in rows:
            k = r["_id"]
            if k.get("o") != outlet or not k.get("i") or k["m"] > month:
                continue
            stock[k["i"]] = stock.get(k["i"], 0.0) + float(r["qty"] or 0)
            if k["m"] == month and not k["opname"]:
                need.add(k["i"])
        need |= {i for i, qty in stock.items() if abs(qty) > 1e-6}
        seen = {b.get("batch_id") for ln in counted for b in ln.get("batches") or [] if b.get("counted_qty") is not None}
        done = {ln["item_id"] for ln in counted if all(
            b.get("counted_qty") is not None or b.get("batch_id") in seen or float(b.get("system_qty") or 0) <= 1e-6
            for b in ln.get("batches") or [])}
        out[(month, outlet)] = (len(need & done), len(need))
    return out
