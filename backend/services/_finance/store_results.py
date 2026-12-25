"""Angka laba rugi per toko & bulan untuk layar pemilik, dan tanda "belum opname" (M-042 & M-030, keputusan pemilik
2026-12-25).

M-042: "Revenue" sebulan di semua layar = pendapatan Laba Rugi (tanpa service charge & pajak, sesudah diskon voucher), jadi
kartu, laporan, dan Laba Rugi selalu satu angka. Penjualan harian per toko = `outlet_reads.net_sales_sen` (dasar jurnalnya).

M-030: HPP baru masuk pembukuan saat stok opname dibukukan. Toko yang sudah berjualan di suatu bulan tetapi belum opname tampak
untung penuh (margin 100%), jadi labanya ditandai belum final sampai opname bulan itu dibukukan untuk SEMUA barangnya
(`_inventory/reads.opname_coverage`).
"""
from __future__ import annotations

from typing import Optional

from core.clock import date_label, period_label, today_str
from core.db import get_db
from core.money import cents_to_float, require_cents
from services._finance.reports import _pl_net, pl_section, profit_loss_between
from services._finance.scope import LedgerScope, coerce_scope
from utils.rupiah import rp

BADGE = "Belum opname: laba belum final"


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


async def outside_daily_sales(date_from: Optional[str], date_to: Optional[str], *, reported_sen: int,
                              amounts: bool = True) -> Optional[str]:
    """Penjelasan untuk laporan penjualan harian SEMUA toko (`reported_sen` = Σ Revenue-nya): pendapatan di Laba Rugi rentang
    yang sama yang tidak termasuk (M-042). None = tidak ada selisih. `amounts=False` = pembaca tanpa izin angka Laba Rugi."""
    rows = await pl_rows(date_from, date_to, sections=("revenue",))
    central = sum(r["amount"] for r in rows if not r["outlet_id"])
    other = sum(r["amount"] for r in rows if r["outlet_id"]) - reported_sen
    if not central and not other:
        return None
    if not amounts:
        return "Pendapatan yang dicatat tanpa toko (Pusat) tidak termasuk di laporan ini."
    parts = [f"{rp(cents_to_float(central))} pendapatan tanpa toko (Pusat)"] if central else []
    if other:
        parts.append(f"{rp(cents_to_float(other))} pendapatan toko dari jurnal, bukan penjualan harian")
    return f"Revenue di Laba Rugi {rp(cents_to_float(reported_sen + central + other))}. Tidak termasuk di laporan ini: " \
           f"{' dan '.join(parts)}."


def outlets_scope(outlet_ids: Optional[list[str]]) -> LedgerScope:
    """Cakupan buku untuk daftar toko layar eksekutif; None = seluruh Group (termasuk Pusat)."""
    return LedgerScope() if outlet_ids is None else LedgerScope(outlet_ids=list(outlet_ids), unallocated=False, label="outlet")


async def opname_gaps(date_from: str, date_to: str, *, scope: Optional[LedgerScope] = None,
                      rows: Optional[list[dict]] = None) -> dict[str, dict[str, Optional[tuple[int, int]]]]:
    """{bulan: {toko: None | (barang dihitung, barang wajib dihitung)}} yang di rentang itu punya penjualan tetapi opnamenya
    belum dibukukan (None) atau baru sebagian. Jurnal HPP lain (barang rusak, jurnal manual) tidak menggantikan opname.
    `rows` = hasil `pl_rows` rentang yang sama bila pemanggil sudah membacanya."""
    from services._inventory import reads as inventory_reads
    if rows is None:
        rows = await pl_rows(date_from, date_to, scope=scope, sections=("revenue",))
    sold: dict[tuple[str, str], int] = {}
    for r in rows:
        if r["section"] == "revenue" and r["source"] == "sales" and r["outlet_id"]:
            key = (r["month"], r["outlet_id"])
            sold[key] = sold.get(key, 0) + r["amount"]
    selling = {k for k, v in sold.items() if v > 0}
    if not selling:
        return {}
    progress = await inventory_reads.opname_coverage(sorted({o for _, o in selling}), date_from=date_from, date_to=date_to)
    out: dict[str, dict] = {}
    for month, outlet in sorted(selling):
        part = progress.get((month, outlet))
        if part is None or part[0] < part[1]:
            out.setdefault(month, {})[outlet] = part
    return out


async def opname_note(date_from: str, date_to: str, *, scope: Optional[LedgerScope] = None,
                      rows: Optional[list[dict]] = None) -> dict:
    """Tanda untuk layar laba: `{"final": bool, "badge", "note", "outlets": [{"id", "name", "months"}]}`. `final=False` =
    margin dan laba bersih jangan ditampilkan sebagai angka biasa."""
    gaps = await opname_gaps(date_from, date_to, scope=scope, rows=rows)
    if not gaps:
        return {"final": True, "badge": None, "note": None, "outlets": []}
    months: dict[str, list[str]] = {}
    for month, found in gaps.items():
        for oid in found:
            months.setdefault(oid, []).append(month)
    names = {o["id"]: o.get("name") or o["id"] async for o in get_db().outlets.find(
        {"id": {"$in": list(months)}}, {"_id": 0, "id": 1, "name": 1})}
    outlets = sorted(({"id": o, "name": names.get(o, o), "months": m} for o, m in months.items()), key=lambda x: x["name"])
    never = [o["name"] for o in outlets if any(gaps[m][o["id"]] is None for m in o["months"])]
    part = [(o["name"], period_label(m), gaps[m][o["id"]]) for o in outlets for m in o["months"] if gaps[m][o["id"]]]
    when = ", ".join(period_label(m) for m in sorted(m for m, found in gaps.items() if None in found.values()))
    text = []
    if never:
        text.append(f"Stok opname {when} belum dibukukan untuk {_shown(never)}.")
    if part:
        text.append("Opname baru sebagian: " + _shown([
            f"{name} {done} dari {total} barang" + (f" ({month})" if len(gaps) > 1 else "") for name, month, (done, total) in part])
            + ".")
    badge = BADGE if never else "Opname belum lengkap: laba belum final" if len(part) > 1 else \
        "Opname baru {} dari {} barang: laba belum final".format(*part[0][2])
    return {"final": False, "badge": badge, "outlets": outlets, "note": " ".join(text) + (
        f" Sampai {date_label(min(date_to, today_str()))}, HPP-nya belum lengkap dan laba di sini masih terlalu besar.")}


def _shown(names: list[str], top: int = 5) -> str:
    return ", ".join(names[:top]) + (f", dan {len(names) - top} lagi" if len(names) > top else "")
