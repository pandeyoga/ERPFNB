"""Bacaan domain outlet untuk modul lain — penjualan harian (`daily_sales`), kas kecil (`petty_cash_transactions`) dan
urgent purchase (`urgent_purchases`).

"Satu angka, satu fungsi" (audit skema 11 Des 2026, AK1–AK3; `tests/collection_access_baseline.json`): konsumen lintas
domain (dashboard, laporan, AI, tutup buku, anomali) memanggil fungsi di sini dengan kriteria bertipe; nama field, status
dan dokumen terhapus (`deleted_at`) diurus modul ini. Penulis tetap `services/outlet_service.py` (+ impor cerdas).
Nominal dijumlah dalam integer sen (`*_sen`, ADR-0012); dokumen hasil baca dihidrasi `core/money_guard` (ADR-0015).

Status penjualan: draft → submitted (menunggu validasi Finance) → validating (klaim) → validated / rejected.
Kas kecil: posted, atau menunggu persetujuan (`outlet_service.PETTY_CASH_PENDING_STATUSES`). Urgent purchase:
submitted → approving → approved.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from core.clock import date_label, local_date_str, month_bounds
from core.db import get_db
from core.money import read_cents
from utils.query_parts import put, put_budget_range, put_not, put_range

SALES_VALIDATED = "validated"
SALES_AWAITING_VALIDATION = "submitted"   # antrean validasi Finance (dulu sebagian konsumen memakai "pending_validation")
URGENT_PENDING_STATUSES = ("submitted", "approving")
URGENT_APPROVED = "approved"
URGENT_NOT_REJECTED = (*URGENT_PENDING_STATUSES, URGENT_APPROVED)      # uangnya sudah keluar, disetujui atau belum


# M-042 (keputusan pemilik 2026-12-25): Revenue/Penjualan di semua layar = TANPA service charge & pajak, sesudah diskon
# voucher — sama dengan pendapatan Laba Rugi toko itu. Yang dibayar tamu (`grand_total`) = "Total diterima" (`received`).
def net_sales_sen(doc: dict) -> int:
    """Penjualan (sen) satu daily_sales: total diterima − service charge − pajak."""
    return read_cents(doc, "grand_total") - read_cents(doc, "service_charge") - read_cents(doc, "tax_amount")


NET_SALES_FIELDS = {f: 1 for n in ("grand_total", "service_charge", "tax_amount") for f in (n, f"{n}_sen")}   # proyeksi

# Σ integer sen (ADR-0012) bahan `net_sales_sen` untuk agregasi; dijadikan satu angka di `_net_row`.
_SALES_SUMS = {"received": {"$sum": {"$ifNull": ["$grand_total_sen", 0]}},
               "service_charge": {"$sum": {"$ifNull": ["$service_charge_sen", 0]}},
               "tax": {"$sum": {"$ifNull": ["$tax_amount_sen", 0]}},
               "trx": {"$sum": {"$ifNull": ["$transaction_count", 0]}}}


def _net_row(row: dict) -> dict:
    received, sc, tax = (int(row[k] or 0) for k in ("received", "service_charge", "tax"))
    return {**row, "received": received, "service_charge": sc, "tax": tax, "total": received - sc - tax}


def _sales_q(*, sales_id: Optional[str] = None, status: Any = None, status_not: Any = None, outlet: Any = None,
             brand: Any = None, tax_type: Optional[str] = None, on: Optional[str] = None, date_from: Optional[str] = None, date_to: Optional[str] = None,
             date_before: Optional[str] = None, dates: Optional[list] = None, month: Optional[str] = None,
             prefix: Optional[str] = None, include_deleted: bool = False) -> dict:
    """Filter daily_sales. `outlet`/`brand`/`status`: nilai atau list (`$in`; list kosong = tidak cocok). Tanggal =
    `sales_date` (tanggal bisnis WIB): `on`, `dates`, `date_from` (≥), `date_to` (≤), `date_before` (<), `month`
    ("YYYY-MM"), `prefix`."""
    q: dict = {} if include_deleted else {"deleted_at": None}
    put(q, "id", sales_id)
    put(q, "status", status)
    put_not(q, "status", status_not)
    put(q, "outlet_id", outlet)
    put(q, "brand_id", brand)
    put(q, "tax_type", tax_type)
    put_range(q, "sales_date", on=on, in_=dates, gte=date_from, lte=date_to, lt=date_before, month=month, prefix=prefix)
    return q


async def find_sales(*, projection: Optional[dict] = None, sort: Optional[list] = None, skip: int = 0,
                     limit: int = 0, **crit) -> list[dict]:
    """Dokumen daily_sales (lihat `_sales_q` untuk kriteria). Tanpa `sort` = urutan alami (sama dengan query lama)."""
    cur = get_db().daily_sales.find(_sales_q(**crit), projection)
    if sort:
        cur = cur.sort(sort)
    if skip:
        cur = cur.skip(skip)
    if limit:
        cur = cur.limit(limit)
    return await cur.to_list(limit or None)


async def get_sales(**crit) -> Optional[dict]:
    """Satu daily_sales (mis. `sales_id=` atau `outlet=` + `on=`); None bila tidak ada."""
    return await get_db().daily_sales.find_one(_sales_q(**crit))


async def awaiting_sales_with_voucher(code: str) -> Optional[dict]:
    """Laporan penjualan yang sudah diajukan (belum divalidasi) dan memuat kode voucher ini, dengan nama tokonya; None bila
    tidak ada. Laporan yang ditolak melepas kodenya."""
    db = get_db()
    q = _sales_q(status=[SALES_AWAITING_VALIDATION, "validating"])
    q["voucher_code"] = code
    s = await db.daily_sales.find_one(q, {"_id": 0, "id": 1, "sales_date": 1, "outlet_id": 1})
    if s:
        s["outlet_name"] = await _outlet_name(s["outlet_id"])
    return s


async def codes_held_by_sales() -> list[str]:
    """Kode voucher di laporan penjualan yang belum disahkan (draf, diajukan, ditolak, dibuka kembali). Tamunya sudah memakai
    voucher itu pada tanggal penjualannya, jadi selama dipegang laporan tidak ditandai kedaluwarsa."""
    q = _sales_q(status_not=SALES_VALIDATED)
    q["voucher_code"] = {"$nin": [None, ""]}
    return await get_db().daily_sales.distinct("voucher_code", q)


async def _outlet_name(outlet_id: Optional[str]) -> str:
    return ((await get_db().outlets.find_one({"id": outlet_id}, {"name": 1})) or {}).get("name") or "" if outlet_id else ""


async def voucher_used_message(code: str, outlet_id: Optional[str], when: Any) -> str:
    """Kalimat penolakan voucher yang sudah dipakai, beserta toko dan tanggalnya bila tercatat (M-277)."""
    name, day = await _outlet_name(outlet_id), local_date_str(when)
    return (f"Voucher {code} sudah dipakai{f' di {name}' if name else ''}{f' tanggal {date_label(day)}' if day else ''}, "
            "jadi tidak bisa dipakai lagi.")


async def voucher_in_sales_message(code: str) -> Optional[str]:
    """Kalimat penolakan bila voucher sudah menjadi potongan di laporan penjualan yang diajukan. Tanpa ini voucher bisa
    diserahkan sekali lagi di kasir, lalu laporannya gagal divalidasi Finance."""
    s = await awaiting_sales_with_voucher(code)
    if not s:
        return None
    return (f"Voucher {code} sudah dipakai sebagai potongan di laporan penjualan {s['outlet_name']} tanggal "
            f"{date_label(s['sales_date'])} yang menunggu validasi Finance, jadi tidak bisa dipakai lagi.").replace("  ", " ")


async def count_sales(**crit) -> int:
    return await get_db().daily_sales.count_documents(_sales_q(**crit))


async def find_sales_to_fix(*, outlet: Any = None, limit: int = 0) -> list[dict]:
    """Laporan yang ditolak Finance dan belum diajukan ulang (termasuk yang sedang diperbaiki: status draft tetapi alasan
    penolakannya masih ada). Terbaru dulu."""
    q = _sales_q(outlet=outlet)
    q["$or"] = [{"status": "rejected"}, {"status": "draft", "rejected_reason": {"$nin": [None, ""]}}]
    return await get_db().daily_sales.find(q, {"_id": 0, "id": 1, "outlet_id": 1, "sales_date": 1, "status": 1,
                                               "rejected_reason": 1, "reopened_reason": 1}).sort([("sales_date", -1)]).to_list(limit or None)


async def find_reopened_sales(*, month: Optional[str] = None, outlet: Any = None) -> list[dict]:
    """M-462: hari yang pernah disahkan, dibuka kembali, dan belum disahkan lagi (sedang diperbaiki, sudah diajukan, atau
    ditolak lagi). Jurnalnya sudah dibalik, jadi omzetnya tidak ada di pembukuan. Terlama dulu, dengan nama tokonya."""
    q = _sales_q(month=month, outlet=outlet, status_not=SALES_VALIDATED)
    q["reopen_history.0"] = {"$exists": True}
    db = get_db()
    rows = await db.daily_sales.find(q, {"_id": 0, "id": 1, "outlet_id": 1, "sales_date": 1, "status": 1}) \
        .sort([("sales_date", 1), ("outlet_id", 1)]).to_list(None)
    names = {o["id"]: o.get("name") async for o in db.outlets.find(
        {"id": {"$in": sorted({r["outlet_id"] for r in rows})}}, {"_id": 0, "id": 1, "name": 1})} if rows else {}
    return [{**r, "outlet_name": names.get(r["outlet_id"]) or "Toko"} for r in rows]


async def count_awaiting_validation(**crit) -> int:
    """Daily sales menunggu validasi Finance (status `submitted`) — angka antrean validasi untuk semua konsumen."""
    return await count_sales(status=SALES_AWAITING_VALIDATION, **crit)


async def has_any_sales() -> bool:
    """Pernah ada dokumen penjualan harian (termasuk yang terhapus) — penanda onboarding."""
    return await get_db().daily_sales.find_one({}, {"_id": 1}) is not None


async def sales_totals(*, group_by: Optional[str] = None, order: Optional[str] = None, limit: Optional[int] = None,
                       **crit) -> list[dict]:
    """Σ per grup (`group_by` = "outlet_id" / "brand_id" / "sales_date" / None), nominal dalam sen: `{"_id", "total"
    (penjualan tanpa service charge & pajak, `net_sales_sen`), "received" (total diterima dari tamu), "service_charge", "tax",
    "trx" (Σ transaction_count), "days" (jumlah dokumen)}`. `order` = "total_desc" (terbesar dulu) / "key" (kunci
    grup menaik) / None (urutan agregasi); `limit` = maks. grup."""
    rows = [_net_row(r) for r in await get_db().daily_sales.aggregate([
        {"$match": _sales_q(**crit)},
        {"$group": {"_id": f"${group_by}" if group_by else None, **_SALES_SUMS, "days": {"$sum": 1}}},
        *([{"$sort": {"_id": 1}}] if order == "key" else []),
    ]).to_list(None)]
    if order == "total_desc":
        rows.sort(key=lambda r: -r["total"])
    return rows[:limit] if limit else rows


async def total_sales_sen(**crit) -> int:
    """Σ penjualan (sen, tanpa service charge & pajak) daily_sales yang cocok."""
    rows = await sales_totals(**crit)
    return rows[0]["total"] if rows else 0


async def sales_by_day_outlet(**crit) -> list[dict]:
    """Σ per (tanggal, toko): `{"date", "outlet_id", "total" (sen, tanpa service charge & pajak), "trx"}` — dasar "toko mana
    sudah melapor hari itu" (`services/sales_days.py`). Hari tanpa laporan tidak punya baris (bukan baris bernilai 0)."""
    rows = [_net_row(r) for r in await get_db().daily_sales.aggregate([
        {"$match": _sales_q(**crit)},
        {"$group": {"_id": {"date": "$sales_date", "outlet_id": "$outlet_id"}, **_SALES_SUMS}},
    ]).to_list(None)]
    return [{"date": r["_id"].get("date"), "outlet_id": r["_id"].get("outlet_id"), "total": r["total"],
             "trx": int(r["trx"] or 0)} for r in rows]


async def sum_service_charge_sen(**crit) -> int:
    """Σ service charge (sen) — basis distribusi service charge karyawan."""
    rows = await get_db().daily_sales.aggregate([
        {"$match": _sales_q(**crit)},
        {"$group": {"_id": None, "total": {"$sum": {"$ifNull": ["$service_charge_sen", 0]}}}},   # ADR-0012: Σ sen
    ]).to_list(1)
    return int(rows[0]["total"] or 0) if rows else 0


async def service_charge_by_outlet(**crit) -> dict[str, int]:
    """Σ service charge (sen) per toko — dipakai memeriksa toko yang service charge-nya belum dihitung."""
    rows = await get_db().daily_sales.aggregate([
        {"$match": _sales_q(**crit)},
        {"$group": {"_id": "$outlet_id", "total": {"$sum": {"$ifNull": ["$service_charge_sen", 0]}}}},
    ]).to_list(None)
    return {r["_id"]: int(r["total"] or 0) for r in rows if r["_id"]}


async def sum_net_revenue_sen(**crit) -> int:
    """Dasar insentif penjualan (sen) = angka Penjualan yang sama dengan layar lain, jadi sesudah diskon voucher (M-042)."""
    return await total_sales_sen(**crit)


# ───────────────────────────── kas kecil ─────────────────────────────

def _pc_pending() -> tuple:
    from services.outlet_service import PETTY_CASH_PENDING_STATUSES   # impor malas: outlet_service = penulis (berat)
    return PETTY_CASH_PENDING_STATUSES


def _pc_q(*, outlet: Any = None, status: Any = None, pending: bool = False, type_: Any = None, on: Optional[str] = None,
          date_from: Optional[str] = None, date_to: Optional[str] = None, date_before: Optional[str] = None,
          amount_sen: Optional[int] = None) -> dict:
    """Filter petty_cash_transactions non-hapus. Tanggal = `txn_date`. `pending=True` = menunggu persetujuan."""
    q: dict = {"deleted_at": None}
    put(q, "outlet_id", outlet)
    put(q, "status", list(_pc_pending()) if pending else status)
    put(q, "type", type_)
    put(q, "amount_sen", amount_sen)
    put_range(q, "txn_date", on=on, gte=date_from, lte=date_to, lt=date_before)
    return q


async def find_petty_cash(*, projection: Optional[dict] = None, sort: Optional[list] = None, limit: int = 0,
                          **crit) -> list[dict]:
    cur = get_db().petty_cash_transactions.find(_pc_q(**crit), projection)
    if sort:
        cur = cur.sort(sort)
    if limit:
        cur = cur.limit(limit)
    return await cur.to_list(limit or None)


async def get_petty_cash(**crit) -> Optional[dict]:
    return await get_db().petty_cash_transactions.find_one(_pc_q(**crit), {"_id": 0})


async def count_petty_cash(**crit) -> int:
    return await get_db().petty_cash_transactions.count_documents(_pc_q(**crit))


async def sum_petty_cash_purchases_sen(outlet_id: str, month: str) -> int:
    """Σ belanja kas kecil toko sebulan (`YYYY-MM`), sen: yang sudah dibukukan + yang menunggu persetujuan (batas sebulan M-382)."""
    first, last = month_bounds(month)
    rows = await get_db().petty_cash_transactions.aggregate([
        {"$match": _pc_q(outlet=outlet_id, type_="purchase", status=["posted", *_pc_pending()], date_from=first, date_to=last)},
        {"$group": {"_id": None, "total": {"$sum": {"$ifNull": ["$amount_sen", 0]}}}},
    ]).to_list(1)
    return int(rows[0]["total"] or 0) if rows else 0


# ───────────────────────────── urgent purchase ─────────────────────────────

def _up_q(*, outlet: Any = None, status: Any = None, pending: bool = False, on: Optional[str] = None,
          date_from: Optional[str] = None, date_before: Optional[str] = None, budget_from: Optional[str] = None,
          budget_to: Optional[str] = None) -> dict:
    q: dict = {"deleted_at": None}
    put(q, "outlet_id", outlet)
    put(q, "status", list(URGENT_PENDING_STATUSES) if pending else status)
    put_budget_range(q, "purchase_date", budget_from, budget_to)
    put_range(q, "purchase_date", on=on, gte=date_from, lt=date_before)
    return q


async def find_urgent_purchases(*, projection: Optional[dict] = None, limit: int = 0, **crit) -> list[dict]:
    cur = get_db().urgent_purchases.find(_up_q(**crit), projection)
    if limit:
        cur = cur.limit(limit)
    return await cur.to_list(limit or None)


# ───────────────────────────── struk (lampiran) ─────────────────────────────

_RECEIPT_COLLS = {"urgent_purchase": "urgent_purchases", "petty_cash": "petty_cash_transactions", "stock_waste": "adjustments"}


async def receipt_outlet_id(source_type: str, attachment: dict) -> Optional[str]:
    """Toko pemilik dokumen yang memakai struk ini (M-242); None bila tidak dipakai dokumen mana pun. Data lama belum
    menautkan struknya → dicari lewat `receipt_url`, hanya pada dokumen buatan pengunggahnya sendiri (menempelkan berkas
    orang lain ke dokumen sendiri tidak membuka berkas itu)."""
    q: dict = {"deleted_at": None}
    if attachment.get("source_id"):
        q["id"] = attachment["source_id"]
    else:
        q["created_by"] = attachment.get("uploaded_by")
        q["receipt_url"] = {"$regex": f"/api/uploads/{re.escape(attachment['id'])}$"}
    doc = await get_db()[_RECEIPT_COLLS[source_type]].find_one(q, {"_id": 0, "outlet_id": 1})
    return (doc or {}).get("outlet_id")


async def count_pending_urgent_between(start: str, end: str) -> int:
    """Urgent purchase menunggu persetujuan yang bertanggal beli atau dibuat dalam `[start, end]` (tanggal)."""
    q = _up_q(pending=True)
    q["$or"] = [{"purchase_date": {"$gte": start, "$lte": end}}, {"created_at": {"$gte": start, "$lte": end + "T23:59:59"}}]
    return await get_db().urgent_purchases.count_documents(q)
