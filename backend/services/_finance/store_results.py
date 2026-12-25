"""Angka laba rugi per toko & bulan untuk layar pemilik, dan tanda "belum opname" (M-042 & M-030, keputusan pemilik
2026-12-25).

M-042: "Revenue" sebulan di semua layar = pendapatan Laba Rugi (tanpa service charge & pajak, sesudah diskon voucher), jadi
kartu, laporan, dan Laba Rugi selalu satu angka. Penjualan harian per toko = `outlet_reads.net_sales_sen` (dasar jurnalnya).

M-030: HPP baru masuk pembukuan saat stok opname dibukukan. Toko yang sudah berjualan di suatu bulan tetapi HPP-nya belum ada
tampak untung penuh (margin 100%), jadi labanya ditandai belum final sampai opname bulan itu dibukukan.
"""
from __future__ import annotations

from typing import Optional

from core.clock import date_label, period_label, today_str
from core.db import get_db
from core.enums import OpnameStatus
from core.money import require_cents
from services._finance.reports import _pl_net, pl_section, profit_loss_between
from services._finance.scope import LedgerScope, coerce_scope

BADGE = "Belum opname: laba belum final"
# Mutasi barang rusak/pindah toko bisa menyentuh akun HPP tanpa opname; itu bukan HPP bulan berjalan. Jurnal opname tidak
# membuktikan bulannya sudah diopname: opname bulan lalu bisa mencatat sebagian kekurangannya di bulan ini (tanggal
# dibukukan), jadi yang dipakai sesi opnamenya sendiri.
_NOT_OPNAME = frozenset({"adjustment", "transfer", "opname"})


async def pl_rows(date_from: Optional[str] = None, date_to: Optional[str] = None, *, scope: Optional[LedgerScope] = None,
                  sections: tuple[str, ...] = ("revenue", "cogs")) -> list[dict]:
    """Baris laba rugi per (bagian, toko, brand, bulan, sumber): `{"section", "outlet_id", "brand_id", "month", "source",
    "amount"}` (sen). Akun, tanda, dan toko baris sama dengan `reports.profit_loss`; tanpa toko = Pusat."""
    db = get_db()
    section_of = {c["id"]: s async for c in db.chart_of_accounts.find({"deleted_at": None})
                  if (s := pl_section(c)) in sections}
    dates = {**({"$gte": date_from} if date_from else {}), **({"$lte": date_to} if date_to else {})}
    rows = await db.journal_entries.aggregate([
        {"$match": {"deleted_at": None, "status": "posted", **({"entry_date": dates} if dates else {})}},
        {"$unwind": "$lines"},
        {"$match": {"lines.coa_id": {"$in": list(section_of)}}},
        {"$match": coerce_scope(scope).line_match()},
        {"$group": {"_id": {"coa": "$lines.coa_id", "o": "$lines.dim_outlet", "ho": "$outlet_id", "b": "$lines.dim_brand",
                            "m": "$period", "src": "$source_type"},
                    "dr": {"$sum": "$lines.dr_sen"}, "cr": {"$sum": "$lines.cr_sen"}}},
    ]).to_list(None)
    out = []
    for r in rows:
        k, section = r["_id"], section_of[r["_id"]["coa"]]
        amount = _pl_net(section, require_cents(r["dr"]), require_cents(r["cr"]))
        if not amount:
            continue
        out.append({"section": section, "outlet_id": k.get("o") or k.get("ho") or None, "brand_id": k.get("b") or None,
                    "month": k.get("m") or "", "source": k.get("src"), "amount": amount})
    return out


async def revenue_sen(date_from: str, date_to: str, *, scope: Optional[LedgerScope] = None) -> int:
    """Revenue (sen) rentang tanggal = total pendapatan di Laba Rugi untuk cakupan yang sama."""
    return (await profit_loss_between(date_from, date_to, scope=scope))["revenue"]


def outlets_scope(outlet_ids: Optional[list[str]]) -> LedgerScope:
    """Cakupan buku untuk daftar toko layar eksekutif; None = seluruh Group (termasuk Pusat)."""
    return LedgerScope() if outlet_ids is None else LedgerScope(outlet_ids=list(outlet_ids), unallocated=False, label="outlet")


async def opname_gaps(date_from: str, date_to: str, *, scope: Optional[LedgerScope] = None,
                      rows: Optional[list[dict]] = None) -> dict[str, list[str]]:
    """{bulan: [toko]} yang di rentang itu punya penjualan tetapi HPP-nya belum dibukukan: tidak ada opname bulan itu yang dibukukan
    dan tidak ada jurnal HPP lain. `rows` = hasil `pl_rows` rentang yang sama bila pemanggil sudah membacanya."""
    from services._inventory import reads as inventory_reads
    if rows is None:
        rows = await pl_rows(date_from, date_to, scope=scope)
    sold: dict[tuple[str, str], int] = {}
    booked: set[tuple[str, str]] = set()
    for r in rows:
        key = (r["month"], r["outlet_id"])
        if r["section"] == "revenue" and r["source"] == "sales" and r["outlet_id"]:
            sold[key] = sold.get(key, 0) + r["amount"]
        elif r["section"] == "cogs" and r["amount"] and r["source"] not in _NOT_OPNAME:
            booked.add(key)
    waiting = {k for k, v in sold.items() if v > 0} - booked
    if waiting:      # opname tanpa selisih nilai tidak berjurnal, tetapi sudah selesai
        done = await inventory_reads.find_opname(status=list(OpnameStatus.BOOKED), outlet=sorted({o for _, o in waiting}),
                                                 date_from=date_from, date_to=date_to,
                                                 projection={"_id": 0, "outlet_id": 1, "opname_date": 1})
        waiting -= {(d["opname_date"][:7], d["outlet_id"]) for d in done}
    out: dict[str, list[str]] = {}
    for month, outlet in sorted(waiting):
        out.setdefault(month, []).append(outlet)
    return out


async def opname_note(date_from: str, date_to: str, *, scope: Optional[LedgerScope] = None,
                      rows: Optional[list[dict]] = None) -> dict:
    """Tanda untuk layar laba: `{"final": bool, "badge", "note", "outlets": [{"id", "name", "months"}]}`. `final=False` =
    margin dan laba bersih jangan ditampilkan sebagai angka biasa."""
    gaps = await opname_gaps(date_from, date_to, scope=scope, rows=rows)
    if not gaps:
        return {"final": True, "badge": None, "note": None, "outlets": []}
    months: dict[str, list[str]] = {}
    for month, ids in gaps.items():
        for oid in ids:
            months.setdefault(oid, []).append(month)
    names = {o["id"]: o.get("name") or o["id"] async for o in get_db().outlets.find(
        {"id": {"$in": list(months)}}, {"_id": 0, "id": 1, "name": 1})}
    outlets = sorted(({"id": o, "name": names.get(o, o), "months": m} for o, m in months.items()), key=lambda x: x["name"])
    shown = ", ".join(o["name"] for o in outlets[:5]) + (f", dan {len(outlets) - 5} toko lain" if len(outlets) > 5 else "")
    when = ", ".join(period_label(m) for m in sorted(gaps))
    return {"final": False, "badge": BADGE, "outlets": outlets,
            "note": f"Stok opname {when} belum dibukukan untuk {shown} (s.d. {date_label(min(date_to, today_str()))}), jadi "
                    "HPP-nya belum dihitung dan laba di sini masih terlalu besar."}
