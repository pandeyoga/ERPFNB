"""Anomaly: list / detail / triage / summary."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from core.db import get_db, serialize
from core.scope import and_outlet_scope, outlet_condition
from services.cache_service import cache_or_compute, cache_invalidate
from utils.mongo_regex import contains_ci

from services._anomaly.helpers import _now_iso, ANOMALY_TYPE_LABELS, VALID_STATUSES

logger = logging.getLogger("aurora.anomaly")


# Status "terbuka" = belum selesai ditangani (sama dengan counts["open"] di `summary`). resolved/false_positive = selesai.
OPEN_STATUSES = ("open", "acknowledged", "investigating")
UNRESOLVED = "unresolved"       # nilai saringan `status` untuk seluruh OPEN_STATUSES

# "severe" > "none" > "mild" menurut abjad, jadi urut turun = yang berat lebih dulu.
SORTS = {
    "severity": [("severity", -1), ("created_at", -1), ("id", 1)],
    "newest": [("created_at", -1), ("id", 1)],
    "oldest": [("created_at", 1), ("id", 1)],
    "amount": [("observed_value", -1), ("created_at", -1), ("id", 1)],
}


def _events_query(*, type: Optional[str] = None, severity: Optional[str] = None, status: Optional[str] = None,
                  outlet_id: Optional[str] = None, vendor_id: Optional[str] = None, date_from: Optional[str] = None,
                  date_to: Optional[str] = None, days: Optional[int] = None, search: Optional[str] = None,
                  outlet_ids: Optional[list] = None) -> dict:
    """Saringan temuan — SATU untuk daftar dan kedua ekspor. `outlet_ids` = lingkup toko pemanggil (None = Group);
    temuan tanpa toko hanya untuk lingkup Group (S-09). `days` = terdeteksi dalam N hari terakhir (seperti `summary`)."""
    q: dict = {"deleted_at": None}
    and_outlet_scope(q, outlet_ids)
    if type:
        q["type"] = type
    if severity:
        q["severity"] = severity
    if status:
        q["status"] = {"$in": list(OPEN_STATUSES)} if status == UNRESOLVED else status
    if outlet_condition(outlet_id) is not None:  # konteks brand/toko (core/scope.py)
        q["outlet_id"] = outlet_condition(outlet_id)
    if vendor_id:
        q["vendor_id"] = vendor_id
    if date_from:
        q.setdefault("scan_date", {})["$gte"] = date_from
    if date_to:
        q.setdefault("scan_date", {})["$lte"] = date_to
    if days:
        q["created_at"] = {"$gte": (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()}
    if search and search.strip():
        has = contains_ci(search.strip())
        q.setdefault("$and", []).append({"$or": [{f: has} for f in ("title", "message", "description")]})
    return q


async def list_events(*, page: int = 1, per_page: int = 50, sort: str = "severity", **filters) -> tuple[list[dict], dict]:
    """Daftar temuan, yang berat lebih dulu (`SORTS`); saringan = `_events_query`.

    `meta`: `total`/`total_pages` untuk saringan ini; `severity_counts` (tanpa saringan tingkat) dan `unresolved` (tanpa
    saringan tingkat & status) dihitung server, jadi kartu di layar tidak menghitung dari baris yang kebetulan dimuat."""
    coll = get_db().anomaly_events
    q = _events_query(**filters)
    cursor = coll.find(q).sort(SORTS[sort]).skip(max(0, (page - 1) * per_page)).limit(per_page)
    items = [serialize(d) async for d in cursor]
    total = await coll.count_documents(q)
    by_severity = {"severe": 0, "mild": 0}
    async for r in coll.aggregate([{"$match": _events_query(**{**filters, "severity": None})},
                                   {"$group": {"_id": "$severity", "n": {"$sum": 1}}}]):
        by_severity[r["_id"] or "none"] = r["n"]
    unresolved = await coll.count_documents(_events_query(**{**filters, "severity": None, "status": UNRESOLVED}))
    return items, {"page": page, "per_page": per_page, "total": total, "total_pages": -(-total // per_page),
                   "severity_counts": by_severity, "unresolved": unresolved}


async def export_events(*, limit: int = 1000, **filters) -> tuple[list[dict], int]:
    """Dokumen temuan untuk ekspor (berat lebih dulu) + jumlah sebenarnya bila melebihi `limit`."""
    coll = get_db().anomaly_events
    q = _events_query(**filters)
    docs = [serialize(d) async for d in coll.find(q).sort(SORTS["severity"]).limit(limit)]
    return docs, await coll.count_documents(q)


def _brief(d: dict) -> dict:
    """Bentuk ringkas satu anomali untuk konsumen lintas domain (digest, briefing, laporan)."""
    t = d.get("type")
    return {
        "id": d.get("id"),
        "type": t,
        "type_label": ANOMALY_TYPE_LABELS.get(t, t),
        "severity": d.get("severity"),
        "status": d.get("status"),
        "title": d.get("title") or ANOMALY_TYPE_LABELS.get(t, t),
        "message": d.get("message"),
        # detektor menulis `message`, AI Auditor menulis `description`
        "description": d.get("message") or d.get("description") or d.get("title") or "",
        "outlet_id": d.get("outlet_id"),
        "outlet_name": d.get("outlet_name"),
        "created_at": d.get("created_at"),
        "updated_at": d.get("updated_at"),
        "scan_date": d.get("scan_date"),
        "link": f"/finance/period-closing?phase=1&id={d.get('id')}",
    }


async def open_count_by_outlet(outlet_ids: list[str]) -> dict[str, int]:
    """Jumlah anomali terbuka (`OPEN_STATUSES`) per toko — briefing harian toko."""
    out: dict[str, int] = {}
    async for a in get_db().anomaly_events.find({"outlet_id": {"$in": list(outlet_ids)}, "deleted_at": None,
                                                 "status": {"$in": list(OPEN_STATUSES)}}, {"_id": 0, "outlet_id": 1}):
        out[a["outlet_id"]] = out.get(a["outlet_id"], 0) + 1
    return out


async def open_summary(*, since: Optional[str] = None, severity: Optional[str] = None, limit: int = 5) -> dict:
    """Fungsi baca RESMI anomali terbuka (satu angka, satu fungsi) → {"count", "severe", "items"}.

    - Terbuka = status di `OPEN_STATUSES`, tidak terhapus.
    - `since` (ISO UTC) = hanya anomali BARU sejak waktu itu, menurut `created_at` (saat pertama terdeteksi).
      `updated_at` sengaja tidak dipakai: `upsert_event` memperbaruinya setiap scan ulang sumber yang sama, sehingga
      anomali lama akan terus terlihat "baru". Field `detected_at` tidak pernah ditulis (audit B3).
    - `severity` menyaring jenis tingkat (mis. "severe"); `items` = `limit` anomali terbaru (urut `created_at`).
    """
    db = get_db()
    q: dict = {"deleted_at": None, "status": {"$in": list(OPEN_STATUSES)}}
    if since:
        q["created_at"] = {"$gte": since}
    if severity:
        q["severity"] = severity
    count = await db.anomaly_events.count_documents(q)
    severe = count if severity == "severe" else await db.anomaly_events.count_documents({**q, "severity": "severe"})
    items = [_brief(d) async for d in db.anomaly_events.find(q, {"_id": 0}).sort([("created_at", -1)]).limit(limit)
             ] if limit > 0 else []                                  # Mongo: limit(0) = tanpa batas
    return {"count": count, "severe": severe, "items": items}


async def _last_scan_doc() -> Optional[dict]:
    """Catatan scan anomali terakhir (ditulis `batch.scan_all`) — satu pembaca untuk summary & /last-scan."""
    return await get_db().system_settings.find_one({"key": "last_anomaly_scan"}, {"_id": 0})


async def last_scan_info() -> Optional[dict]:
    """GET /api/anomalies/last-scan: waktu & jumlah scan terakhir (None bila belum pernah)."""
    doc = await _last_scan_doc()
    if not doc:
        return None
    return {"last_scan_at": doc.get("value"), "counts": doc.get("counts", {}), "updated_at": doc.get("updated_at")}


async def list_assignees() -> list[dict]:
    """UI-04: pengguna aktif yang bisa menangani feed anomali (peran ber-izin `*` / `anomaly.feed.read` /
    `finance.sales.validate`) — untuk pemilih penanggung jawab (staf finance tidak punya akses /admin/users)."""
    db = get_db()
    roles = await db.roles.find({}, {"_id": 0, "id": 1, "code": 1, "permissions": 1}).to_list(200)
    ok_roles = {r["id"]: r.get("code") for r in roles
                if {"*", "anomaly.feed.read", "finance.sales.validate"} & set(r.get("permissions") or [])}
    users = await db.users.find(
        {"deleted_at": None, "status": "active", "role_ids": {"$in": list(ok_roles)}},
        {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role_ids": 1},
    ).sort("full_name", 1).to_list(500)
    return [{"id": u["id"], "full_name": u.get("full_name"), "email": u.get("email"),
             "roles": [ok_roles[r] for r in u.get("role_ids", []) if r in ok_roles]} for u in users]


async def get_event(event_id: str) -> Optional[dict]:
    db = get_db()
    d = await db.anomaly_events.find_one({"id": event_id, "deleted_at": None})
    if not d:
        return None
    return serialize(d)


async def triage_event(
    event_id: str, *, new_status: str, note: Optional[str] = None,
    user: dict,
    assigned_to: Optional[str] = None,  # Phase 5C.3
) -> dict:
    if new_status not in VALID_STATUSES:
        from core.exceptions import ValidationError
        raise ValidationError(f"status tidak valid. Pilih: {', '.join(VALID_STATUSES)}")
    db = get_db()
    d = await db.anomaly_events.find_one({"id": event_id, "deleted_at": None})
    if not d:
        from core.exceptions import NotFoundError
        raise NotFoundError("Anomaly event")

    now = _now_iso()
    update: dict[str, Any] = {"status": new_status, "updated_at": now}
    
    # Phase 5C.3: Handle assignment
    if assigned_to is not None:
        update["assigned_to"] = assigned_to
        update["assigned_at"] = now
        update["assigned_by"] = user["id"]
    
    if new_status == "acknowledged":
        update.update({"acknowledged_by": user["id"], "acknowledged_at": now,
                       "acknowledged_note": note})
    elif new_status in ("resolved", "false_positive"):
        update.update({"resolved_by": user["id"], "resolved_at": now,
                       "resolution_note": note})
    elif new_status == "investigating":
        if not d.get("acknowledged_at"):
            update.update({"acknowledged_by": user["id"], "acknowledged_at": now,
                           "acknowledged_note": note})
    
    # Phase 5C.3: Append comment to timeline if note provided
    if note:
        comment = {
            "user_id": user["id"],
            "user_name": user.get("full_name", user.get("email", "Unknown")),
            "note": note,
            "timestamp": now,
            "action": new_status,
        }
        await db.anomaly_events.update_one(
            {"id": event_id},
            {"$push": {"comments": comment}}
        )

    await db.anomaly_events.update_one({"id": event_id}, {"$set": update})
    fresh = await db.anomaly_events.find_one({"id": event_id})
    # Invalidate cached summary
    try:
        await cache_invalidate("anomaly_summary")
    except Exception:  # noqa: BLE001
        pass
    return serialize(fresh)


@cache_or_compute("anomaly_summary", ttl_sec=60)
async def summary(days: int = 7, outlet_ids: Optional[list[str]] = None) -> dict:
    """Ringkasan temuan yang terdeteksi N hari terakhir untuk Overview eksekutif & grafik Anomaly Feed.

    - `severe`, `mild`, rincian per tipe/toko, dan `recent` hanya menghitung yang BELUM selesai (`OPEN_STATUSES`), sama
      dengan daftar temuannya. Dulu yang sudah selesai ikut: Overview 20 berat, daftar temuan 19 (GKM-5).
    - `total` = semua (terbuka + selesai) dalam N hari; `open_all` = yang belum selesai tanpa batas waktu.
    - `outlet_ids` = lingkup toko pembaca (None = Group; P1-16): anomali tanpa toko hanya untuk Group."""
    db = get_db()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    q = {"deleted_at": None, "created_at": {"$gte": cutoff}}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}

    counts = {"severe": 0, "mild": 0, "open": 0, "total": 0, "resolved": 0}
    by_type: dict[str, dict] = {}
    by_outlet: dict[str, dict] = {}
    recent: list[dict] = []

    outlets_map: dict[str, dict] = {}
    async for o in db.outlets.find({"deleted_at": None}):
        outlets_map[o["id"]] = {"name": o.get("name", o["id"]), "code": o.get("code", "")}

    async for d in db.anomaly_events.find(q).sort([("created_at", -1)]):
        sev = d.get("severity", "none")
        status = d.get("status", "open")
        counts["total"] += 1
        if status not in OPEN_STATUSES:
            counts["resolved"] += 1
            continue
        counts["open"] += 1
        if sev == "severe":
            counts["severe"] += 1
        elif sev == "mild":
            counts["mild"] += 1

        t = d.get("type", "other")
        bt = by_type.setdefault(t, {"type": t, "label": ANOMALY_TYPE_LABELS.get(t, t),
                                    "severe": 0, "mild": 0, "total": 0})
        bt["total"] += 1
        if sev == "severe":
            bt["severe"] += 1
        elif sev == "mild":
            bt["mild"] += 1

        oid = d.get("outlet_id")
        if oid:
            bo = by_outlet.setdefault(oid, {
                "outlet_id": oid,
                "outlet_name": outlets_map.get(oid, {}).get("name", oid),
                "outlet_code": outlets_map.get(oid, {}).get("code", ""),
                "severe": 0, "mild": 0, "total": 0,
            })
            bo["total"] += 1
            if sev == "severe":
                bo["severe"] += 1
            elif sev == "mild":
                bo["mild"] += 1

        if len(recent) < 10:
            recent.append({
                "id": d.get("id"),
                "type": t, "type_label": ANOMALY_TYPE_LABELS.get(t, t),
                "severity": sev, "status": status,
                "title": d.get("title"),
                "deviation_pct": d.get("deviation_pct"),
                "outlet_id": oid,
                "outlet_name": outlets_map.get(oid, {}).get("name") if oid else None,
                "created_at": d.get("created_at"),
                "link": f"/finance/period-closing?phase=1&id={d.get('id')}",
            })

    open_q = _events_query(outlet_ids=outlet_ids, status=UNRESOLVED)
    open_all = {"count": await db.anomaly_events.count_documents(open_q),
                "severe": await db.anomaly_events.count_documents({**open_q, "severity": "severe"})}

    # Last scan metadata
    last_scan_doc = await _last_scan_doc()
    last_scan = None
    if last_scan_doc:
        last_scan = {
            "updated_at": last_scan_doc.get("updated_at"),
            "counts": last_scan_doc.get("counts", {}),
        }

    return {
        "days": days,
        "counts": counts,
        "open_all": open_all,
        "by_type": list(by_type.values()),
        "by_outlet": sorted(by_outlet.values(), key=lambda x: x["total"], reverse=True)[:10],
        "recent": recent,
        "last_scan": last_scan,
    }


# Phase 5C.3: CSV Export
async def export_to_csv(**filters) -> list[dict]:
    """Export anomalies as CSV-ready list of dicts (saringan = `_events_query`, dibatasi `outlet_ids` pemanggil, S-09)."""
    db = get_db()

    # Fetch outlet & vendor names for readable export
    outlets_map = {}
    async for o in db.outlets.find({"deleted_at": None}):
        outlets_map[o["id"]] = o.get("name", o["id"])
    
    vendors_map = {}
    async for v in db.vendors.find({"deleted_at": None}):
        vendors_map[v["id"]] = v.get("name", v["id"])

    docs, _ = await export_events(**filters)      # maks. 1000 baris
    rows = []
    for d in docs:
        rows.append({
            "ID": d.get("id", ""),
            "Type": ANOMALY_TYPE_LABELS.get(d.get("type"), d.get("type", "")),
            "Severity": d.get("severity", ""),
            "Status": d.get("status", ""),
            "Title": d.get("title", ""),
            "Message": d.get("message", ""),
            "Observed": d.get("observed_value", ""),
            "Baseline": d.get("baseline_value", ""),
            "Deviation %": d.get("deviation_pct", ""),
            "Z-Score": d.get("z_score", ""),
            "Outlet": outlets_map.get(d.get("outlet_id"), d.get("outlet_id", "")),
            "Vendor": vendors_map.get(d.get("vendor_id"), d.get("vendor_id", "")),
            "Period": d.get("period", ""),
            "Created At": d.get("created_at", ""),
            "Acknowledged At": d.get("acknowledged_at", ""),
            "Resolved At": d.get("resolved_at", ""),
            "Assigned To": d.get("assigned_to", ""),
        })
    return rows
