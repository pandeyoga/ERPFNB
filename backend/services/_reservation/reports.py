"""Reservation reports for Executive and Finance portals."""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from core.clock import today_local
from core.money import cents_to_float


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
    """Deposit summary for Finance Portal."""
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
        }},
    ]
    rows = await db.reservations.aggregate(pipeline).to_list(100)

    totals_sen = dict.fromkeys(("paid", "pending", "applied", "refund_pending", "refunded", "forfeited", "none"), 0)
    by_outlet: dict[str, dict] = {}
    outlet_sen: dict[str, dict] = {}
    outlet_ids = set()
    for r in rows:
        oid = r["_id"]["outlet_id"]
        ds = r["_id"]["deposit_status"]
        amt = r["total_deposit"]
        totals_sen[ds] = totals_sen.get(ds, 0) + amt
        outlet_ids.add(oid)
        if oid not in by_outlet:
            by_outlet[oid] = {"outlet_id": oid, "outlet_name": oid, "paid": 0, "pending": 0, "applied": 0,
                              "refund_pending": 0, "refunded": 0, "forfeited": 0, "count": 0}
        outlet_sen.setdefault(oid, {})[ds] = outlet_sen.get(oid, {}).get(ds, 0) + amt
        by_outlet[oid][ds] = cents_to_float(outlet_sen[oid][ds])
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
