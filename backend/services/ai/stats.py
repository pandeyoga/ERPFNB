"""Laporan admin Asisten AI: pemakaian & biaya (`ai_usage`) dan kualitas (run, usulan aksi, umpan balik, otomasi).

Dipindah dari `routers/ai.py` (P3 / G8 — satu angka, satu fungsi: total bulanan tetap dari `client.month_usage`).
Bentuk respons sama dengan GET /api/ai/usage & /api/ai/quality.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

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
        {"$group": {"_id": {"$substr": ["$ts", 0, 10]}, "cost_usd": {"$sum": "$cost_usd"}, "calls": {"$sum": 1}}},
        {"$sort": {"_id": 1}},
    ]).to_list(40)
    policy = await ai_client.get_policy()
    return {**summary, "budget_usd": policy.get("monthly_budget_usd"),
            "by_feature": await _usage_group(m, "feature"), "by_user": by_user,
            "daily": [{"date": d["_id"], "cost_usd": round(d["cost_usd"], 4), "calls": d["calls"]} for d in daily]}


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
