"""Laporan admin Asisten AI: pemakaian & biaya (`ai_usage`) dan kualitas (run, usulan aksi, umpan balik, otomasi).

Dipindah dari `routers/ai.py` (P3 / G8 — satu angka, satu fungsi: total bulanan tetap dari `client.month_usage`).
Bentuk respons sama dengan GET /api/ai/usage & /api/ai/quality.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from core.clock import local_date_str
from core.db import get_db


async def _usage_group(month: str, key: str, limit: int = 50) -> list[dict]:
    rows = await get_db().ai_usage.aggregate([
        {"$match": {"month": month}},
        {"$group": {"_id": f"${key}", "cost_usd": {"$sum": "$cost_usd"}, "calls": {"$sum": 1},
                    # input = baru + cache (dibaca/ditulis) — biaya cache sudah dihitung di cost_usd
                    "input_tokens": {"$sum": {"$add": [{"$ifNull": ["$input_tokens", 0]},
                                                       {"$ifNull": ["$cache_read_input_tokens", 0]},
                                                       {"$ifNull": ["$cache_creation_input_tokens", 0]}]}},
                    "output_tokens": {"$sum": "$output_tokens"},
                    "errors": {"$sum": {"$cond": [{"$eq": ["$status", "error"]}, 1, 0]}}}},
        {"$sort": {"cost_usd": -1}}, {"$limit": limit},
    ]).to_list(limit)
    return [{**{k: v for k, v in r.items() if k != "_id"}, key: r["_id"], "cost_usd": round(r["cost_usd"], 4)}
            for r in rows]


async def usage_report(month: Optional[str] = None) -> dict:
    """Pemakaian & biaya per bulan: total, per fitur, per pengguna, per hari."""
    from services.ai import client as ai_client
    db = get_db()
    summary = await ai_client.month_usage(month)
    m = summary["month"]
    by_user = await _usage_group(m, "user_id")
    names = {u["id"]: u.get("full_name") or u.get("email") async for u in db.users.find(
        {"id": {"$in": [r["user_id"] for r in by_user if r["user_id"]]}}, {"id": 1, "full_name": 1, "email": 1})}
    for r in by_user:
        r["user_name"] = names.get(r["user_id"], "Sistem" if not r["user_id"] else r["user_id"])
    daily = await db.ai_usage.aggregate([
        {"$match": {"month": m}},
        {"$group": {"_id": {"$substr": ["$ts", 0, 13]}, "cost_usd": {"$sum": "$cost_usd"}, "calls": {"$sum": 1}}},
    ]).to_list(800)
    # per jam UTC → hari WIB (sama dengan `month`): 00:00–06:59 WIB tidak jatuh ke hari sebelumnya
    per_day: dict[str, dict] = {}
    for h in daily:
        d = per_day.setdefault(local_date_str(f"{h['_id']}:00:00+00:00") or h["_id"][:10], {"cost_usd": 0.0, "calls": 0})
        d["cost_usd"] += h["cost_usd"]
        d["calls"] += h["calls"]
    policy = await ai_client.get_policy()
    return {**summary, "budget_usd": policy.get("monthly_budget_usd"),
            "by_feature": await _usage_group(m, "feature"), "by_user": by_user,
            "daily": [{"date": k, "cost_usd": round(d["cost_usd"], 4), "calls": d["calls"]} for k, d in sorted(per_day.items())]}


async def quality_report(days: int = 30) -> dict:
    """Kualitas Asisten AI: keberhasilan run, persetujuan aksi, umpan balik, otomasi (N hari terakhir)."""
    db = get_db()
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    runs = await db.ai_runs.find({"created_at": {"$gte": since}}, {"_id": 0, "status": 1, "created_at": 1, "finished_at": 1,
                                                                    "usage": 1, "channel": 1}).to_list(50000)
    durs, costs, by_channel = [], [], {}
    for r in runs:
        ch = r.get("channel") or "web"
        by_channel[ch] = by_channel.get(ch, 0) + 1
        if r.get("finished_at"):
            try:
                durs.append((datetime.fromisoformat(r["finished_at"]) - datetime.fromisoformat(r["created_at"])).total_seconds())
            except ValueError:
                pass
        if (r.get("usage") or {}).get("cost_usd") is not None:
            costs.append(float(r["usage"]["cost_usd"]))
    done = sum(1 for r in runs if r["status"] == "done")
    failed = sum(1 for r in runs if r["status"] == "failed")
    acts = await db.ai_actions.find({"created_at": {"$gte": since}}, {"_id": 0, "status": 1, "body": 1, "original_body": 1,
                                                                       "risk": 1}).to_list(50000)
    st: dict = {}
    for a in acts:
        st[a["status"]] = st.get(a["status"], 0) + 1
    decided = sum(st.get(k, 0) for k in ("done", "failed", "rejected", "simulated"))
    edited = sum(1 for a in acts if a["status"] in ("done", "failed", "simulated") and a.get("body") != a.get("original_body"))
    fb = await db.ai_feedback.find({"updated_at": {"$gte": since}}, {"_id": 0}).sort("updated_at", -1).to_list(5000)
    up = sum(1 for f in fb if f["rating"] == "up")
    down = [f for f in fb if f["rating"] == "down"]
    auto_runs = await db.ai_automation_runs.find({"started_at": {"$gte": since}}, {"_id": 0, "status": 1}).to_list(50000)
    med = sorted(durs)[len(durs) // 2] if durs else None
    return {
        "hari": days,
        "run": {"total": len(runs), "berhasil": done, "gagal": failed, "persen_berhasil": round(done / len(runs) * 100, 1) if runs else None,
                "median_detik": round(med, 1) if med is not None else None,
                "biaya_rata2_usd": round(sum(costs) / len(costs), 4) if costs else None, "per_saluran": by_channel},
        "aksi": {"diusulkan": len(acts), "per_status": st,
                 "persen_disetujui": round((st.get("done", 0) + st.get("failed", 0) + st.get("simulated", 0)) / decided * 100, 1) if decided else None,
                 "persen_diedit": round(edited / max(1, decided - st.get("rejected", 0)) * 100, 1) if decided else None,
                 "gagal_dijalankan": st.get("failed", 0)},
        "umpan_balik": {"suka": up, "tidak_suka": len(down), "persen_puas": round(up / len(fb) * 100, 1) if fb else None,
                        "keluhan_terbaru": [{"comment": f.get("comment"), "session_id": f["session_id"], "tanggal": f["updated_at"][:10]}
                                            for f in down[:10]]},
        "otomasi": {"jalan": len(auto_runs), "gagal": sum(1 for r in auto_runs if r["status"] == "error"),
                    "aktif": await db.ai_automations.count_documents({"enabled": True, "deleted_at": None})},
    }


async def policy_view() -> dict:
    """GET /api/ai/policy: kebijakan + pemakaian bulan ini + peran (untuk override per peran) + label fitur (batas per
    fitur; termasuk fitur yang sudah dipakai bulan ini walau belum berlabel)."""
    from services import user_admin_service
    from services.ai import client as ai_client
    policy = await ai_client.get_policy()
    usage = await ai_client.month_usage()
    roles = [{"id": r["id"], "name": r.get("name") or r.get("code") or r["id"], "code": r.get("code"),
              "user_count": r.get("user_count", 0)} for r in await user_admin_service.list_roles()]
    features = dict(ai_client.FEATURE_LABELS)
    for row in await _usage_group(usage["month"], "feature", limit=100):
        if row.get("feature") and row["feature"] not in features and row["feature"] != "admin_test":
            features[row["feature"]] = row["feature"]
    return {**policy, "usage": usage, "roles": roles,
            "features": [{"id": k, "label": v} for k, v in features.items()]}


async def health_report(*, probe_wa: bool = False) -> dict:
    """Kartu kesehatan AI & WA (rencana §11 observabilitas): tombol darurat & alasan, run agen 24 jam (gagal/terputus),
    latensi model rata-rata & galat 24 jam (`ai_usage`), antrean otomasi (jatuh tempo, sedang jalan, notifikasi
    tertunda jam tenang), WhatsApp (provider, terkonfigurasi, nomor tertaut, lalu lintas; `probe_wa` = cek gateway)."""
    from services import whatsapp_service
    from services.ai import client as ai_client
    from services.ai import notify
    from services.wa_bot import service as wa
    db = get_db()
    now = datetime.now(timezone.utc)
    since = (now - timedelta(hours=24)).isoformat()
    st = await ai_client.status()
    runs = await db.ai_runs.find({"created_at": {"$gte": since}}, {"_id": 0, "status": 1, "channel": 1}).to_list(50000)
    by_status: dict = {}
    for r in runs:
        by_status[r.get("status") or "?"] = by_status.get(r.get("status") or "?", 0) + 1
    lat = await db.ai_usage.aggregate([
        {"$match": {"ts": {"$gte": since}}},
        {"$group": {"_id": None, "avg": {"$avg": "$latency_ms"}, "max": {"$max": "$latency_ms"}, "calls": {"$sum": 1},
                    "errors": {"$sum": {"$cond": [{"$eq": ["$status", "error"]}, 1, 0]}}}},
    ]).to_list(1)
    lat = lat[0] if lat else {}
    auto_err = await db.ai_automation_runs.count_documents({"started_at": {"$gte": since}, "status": "error"})
    wa_state = (await whatsapp_service.connection_state() if probe_wa
                else {**await whatsapp_service.get_provider_info(), "state": "not_checked"})
    return {
        "waktu": now.isoformat(),
        "ai": {"available": st["available"], "reason": st["reason"], "model": st["model"],
               "kill_switch": not st["policy"].get("enabled", True),
               "write_actions_enabled": bool(st["policy"].get("write_actions_enabled", True))},
        "run_24j": {"total": len(runs), "gagal": by_status.get("failed", 0), "terputus": by_status.get("interrupted", 0),
                    "berjalan": by_status.get("running", 0)},
        "model_24j": {"panggilan": int(lat.get("calls") or 0), "galat": int(lat.get("errors") or 0),
                      "latensi_rata2_ms": int(lat["avg"]) if lat.get("avg") is not None else None,
                      "latensi_maks_ms": int(lat["max"]) if lat.get("max") is not None else None},
        "otomasi": {"aktif": await db.ai_automations.count_documents({"enabled": True, "deleted_at": None}),
                    "jatuh_tempo": await db.ai_automations.count_documents(
                        {"enabled": True, "deleted_at": None, "next_run_at": {"$lte": now.isoformat()}}),
                    "berjalan": await db.ai_runs.count_documents({"status": "running", "channel": "automation"}),
                    "gagal_24j": auto_err, **{f"notifikasi_{k}": v for k, v in (await notify.queue_summary()).items()}},
        "whatsapp": {**wa_state, **await wa.health()},
    }
