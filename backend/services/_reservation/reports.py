"""Reservation reports for Executive and Finance portals."""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from core.clock import today_local
from core.money import cents_to_float, read_cents


async def active_counts_on(day: str, outlet_ids: list[str]) -> dict[str, tuple[int, int]]:
    """Fungsi baca resmi: reservasi aktif (bukan batal/no-show) per toko pada satu tanggal → {outlet_id: (jumlah, pax)}."""
    out: dict[str, list[int]] = {}
    async for r in get_db().reservations.find({"outlet_id": {"$in": list(outlet_ids)}, "reservation_date": day,
                                               "deleted_at": None, "status": {"$nin": ["cancelled", "no_show"]}},
                                              {"_id": 0, "outlet_id": 1, "pax": 1}):
        c = out.setdefault(r["outlet_id"], [0, 0])
        c[0] += 1
        c[1] += int(r.get("pax") or 0)
    return {k: (v[0], v[1]) for k, v in out.items()}


async def deposits_moved_on(outlet_id: str, day: str) -> list[dict]:
    """Fungsi baca resmi: uang muka yang diterima (`way` = "in") dan dikembalikan ("out") satu toko pada satu tanggal, dengan
    metode bayarnya. Dipakai pembanding hitungan uang laci (M-228)."""
    out: list[dict] = []
    async for r in get_db().reservations.find(
            {"outlet_id": outlet_id, "deleted_at": None, "$or": [{"dp_received_date": day}, {"dp_refund_date": day}]},
            {"_id": 0, "dp_received_date": 1, "dp_refund_date": 1, "dp_payment_method": 1, "dp_payment_method_id": 1, "dp_refund_method": 1,
             "deposit_amount": 1, "deposit_amount_sen": 1, "dp_refund_amount": 1, "dp_refund_amount_sen": 1}):
        amount = read_cents(r, "deposit_amount")
        if r.get("dp_received_date") == day:
            out.append({"way": "in", "method": r.get("dp_payment_method"), "payment_method_id": r.get("dp_payment_method_id"),
                        "amount_sen": amount})
        if r.get("dp_refund_date") == day:      # tanpa metode tercatat = dikembalikan tunai (sama dengan jurnalnya)
            out.append({"way": "out", "method": r.get("dp_refund_method") or r.get("dp_payment_method") or "cash", "payment_method_id": None,
                        "amount_sen": amount if r.get("dp_refund_amount_sen") is None else read_cents(r, "dp_refund_amount")})
    return out


async def pending_count(outlet_ids: Optional[list[str]]) -> int:
    """Fungsi baca resmi: reservasi yang masih menunggu konfirmasi, hari ini dan seterusnya (jadwal yang sudah lewat tidak
    bisa ditindaklanjuti lagi). `outlet_ids` None = semua toko, [] = tidak ada."""
    q: dict = {"status": "pending", "deleted_at": None, "reservation_date": {"$gte": today_local().isoformat()}}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    return await get_db().reservations.count_documents(q)


async def executive_summary(
    *,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    outlet_id: Optional[str] = None,
) -> dict:
    """Aggregated reservation statistics for Executive Portal."""
    db = get_db()
    q: dict = {"deleted_at": None}
    if isinstance(outlet_id, list):  # outlet scope list from the router (SEC: POS-07)
        q["outlet_id"] = {"$in": outlet_id}
    elif outlet_id:
        q["outlet_id"] = outlet_id
    if date_from:
        q.setdefault("reservation_date", {})["$gte"] = date_from
    if date_to:
        q.setdefault("reservation_date", {})["$lte"] = date_to

    pipeline = [
        {"$match": q},
        {
            "$group": {
                "_id": "$status",
                "count": {"$sum": 1},
                "total_pax": {"$sum": "$pax"},
            }
        },
    ]
    rows = await db.reservations.aggregate(pipeline).to_list(20)
    by_status = {r["_id"]: {"count": r["count"], "total_pax": r["total_pax"]} for r in rows}

    total = sum(v["count"] for v in by_status.values())
    total_pax = sum(v["total_pax"] for v in by_status.values())

    today = today_local().isoformat()  # L-37: hari bisnis WIB (date.today() = jam server/UTC)
    upcoming_q = {
        **q,
        "status": {"$in": ["pending", "confirmed"]},
        "reservation_date": {"$gte": today},
    }
    upcoming = await db.reservations.count_documents(upcoming_q)

    outlet_pipeline = [
        {"$match": q},
        {"$group": {
            "_id": "$outlet_id",
            "count": {"$sum": 1},
            "pax": {"$sum": "$pax"},
            "confirmed": {"$sum": {"$cond": [{"$eq": ["$status", "confirmed"]}, 1, 0]}},
            "completed": {"$sum": {"$cond": [{"$eq": ["$status", "completed"]}, 1, 0]}},
        }},
    ]
    outlet_rows = await db.reservations.aggregate(outlet_pipeline).to_list(20)
    outlet_ids = [r["_id"] for r in outlet_rows if r["_id"]]
    outlet_names = {}
    async for o in db.outlets.find({"id": {"$in": outlet_ids}}):
        outlet_names[o["id"]] = o.get("name", o["id"])

    by_outlet = []
    for r in outlet_rows:
        oid = r["_id"]
        by_outlet.append({
            "outlet_id": oid,
            "outlet_name": outlet_names.get(oid, oid),
            "count": r["count"],
            "pax": r["pax"],
            "confirmed": r["confirmed"],
            "completed": r["completed"],
        })
    by_outlet.sort(key=lambda x: x["count"], reverse=True)

    return {
        "total": total,
        "total_pax": total_pax,
        "upcoming": upcoming,
        "by_status": by_status,
        "by_outlet": by_outlet,
        "date_from": date_from,
        "date_to": date_to,
    }


async def finance_deposit_summary(
    *,
    period: Optional[str] = None,
    outlet_id: Optional[str] = None,
) -> dict:
    """Deposit summary for Finance Portal.

    `totals`/`by_outlet` per status DP (rupiah). P4 (pengembalian sebagian): `refunded` = nominal yang BENAR-BENAR
    dikembalikan (`dp_refund_amount`; DP refunded lama tanpa field = DP penuh); kunci baru `retained` = porsi DP yang
    ditahan sebagai biaya pembatalan (pendapatan lain). `total_amount` = Σ DP semua status (refunded + retained = DP
    yang dikembalikan); `liability_outstanding` tetap DP paid + refund_pending (DP refunded selesai, bukan kewajiban)."""
    db = get_db()
    q: dict = {"deleted_at": None}
    if isinstance(outlet_id, list):  # outlet scope list from the router (SEC: POS-07)
        q["outlet_id"] = {"$in": outlet_id}
    elif outlet_id:
        q["outlet_id"] = outlet_id
    if period:
        q["reservation_date"] = {
            "$gte": f"{period}-01",
            "$lte": f"{period}-31",
        }

    pipeline = [
        {"$match": q},
        {"$group": {
            # legacy rows may lack deposit fields → bucket them as "none"
            "_id": {"outlet_id": "$outlet_id", "deposit_status": {"$ifNull": ["$deposit_status", "none"]}},
            "count": {"$sum": 1},
            # P3/F6 (ADR-0012): Σ integer sen (dulu Σ float rupiah), dikonversi ke rupiah sekali di bawah
            "total_deposit": {"$sum": {"$ifNull": ["$deposit_amount_sen", 0]}},
            # P4: nominal benar-benar dikembalikan (DP refunded lama tanpa field = DP penuh) & porsi ditahan
            "total_refund": {"$sum": {"$ifNull": ["$dp_refund_amount_sen", {"$ifNull": ["$deposit_amount_sen", 0]}]}},
            "total_retained": {"$sum": {"$ifNull": ["$dp_retained_amount_sen", 0]}},
        }},
    ]
    rows = await db.reservations.aggregate(pipeline).to_list(100)

    totals_sen = dict.fromkeys(("paid", "pending", "applied", "refund_pending", "refunded", "forfeited", "none",
                                "retained"), 0)
    by_outlet: dict[str, dict] = {}
    outlet_sen: dict[str, dict] = {}
    outlet_ids = set()
    for r in rows:
        oid = r["_id"]["outlet_id"]
        ds = r["_id"]["deposit_status"]
        amt = r["total_refund"] if ds == "refunded" else r["total_deposit"]
        parts = {ds: amt, "retained": r["total_retained"]} if ds == "refunded" else {ds: amt}
        outlet_ids.add(oid)
        if oid not in by_outlet:
            by_outlet[oid] = {"outlet_id": oid, "outlet_name": oid, "paid": 0, "pending": 0, "applied": 0,
                              "refund_pending": 0, "refunded": 0, "forfeited": 0, "retained": 0, "count": 0}
        for key, val in parts.items():
            totals_sen[key] = totals_sen.get(key, 0) + val
            outlet_sen.setdefault(oid, {})[key] = outlet_sen.get(oid, {}).get(key, 0) + val
            by_outlet[oid][key] = cents_to_float(outlet_sen[oid][key])
        by_outlet[oid]["count"] += r["count"]
    totals = {k: cents_to_float(v) for k, v in totals_sen.items()}

    async for o in db.outlets.find({"id": {"$in": list(outlet_ids)}}):
        if o["id"] in by_outlet:
            by_outlet[o["id"]]["outlet_name"] = o.get("name", o["id"])

    return {
        "period": period,
        "outlet_id": outlet_id,
        "totals": totals,
        "total_amount": cents_to_float(sum(totals_sen.values())),
        # P1-5 (L-18): DP yang masih menjadi kewajiban (uang muka pelanggan) — dicocokkan dengan saldo akun customer_deposit
        "liability_outstanding": cents_to_float(totals_sen.get("paid", 0) + totals_sen.get("refund_pending", 0)),
        "by_outlet": list(by_outlet.values()),
    }
