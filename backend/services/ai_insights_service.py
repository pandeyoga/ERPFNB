"""AI Insights service: anomaly detection, sales trend summary, conversational Q&A.
Non-blocking: all calls return empty/safe defaults if AI unavailable.
"""
import json
import logging
from datetime import date, datetime, timezone
from typing import Optional

from services import executive_service
from utils.rupiah import persen, rp

logger = logging.getLogger("aurora.ai_insights")


async def _llm_chat(system: str, user_text: str, *, session_id: str = "insights", feature: str = "insights",
                    user_id: str) -> str:
    """Lightweight wrapper (Claude — services/ai/client.py). Returns empty string if unavailable."""
    from services.ai import client as ai_client
    if not await ai_client.is_available():
        return ""
    try:
        return await ai_client.ask(system=system, user=user_text, feature=feature, user_id=user_id, max_tokens=2000)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"LLM call failed: {e}")
        return ""


_BULAN = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")


def _tgl(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {_BULAN[d.month - 1]}"


def _counted(trend: dict) -> list[dict]:
    """Hari yang dihitung: di dalam jendela (s.d. hari lengkap terakhir) dan sudah ada laporannya (M-059)."""
    return [s for s in trend["series"] if s["date"] <= trend["end"] and s["total"] is not None]


async def detect_anomalies(*, days: int = 14, outlet_ids: Optional[list[str]] = None,
                           user_id: Optional[str] = None) -> dict:
    """Compute statistical anomalies on daily sales (z-score). LLM optional summary.
    Returns: {anomalies: [...], summary: str}. Hanya hari yang sudah dilaporkan; `outlet_ids` = lingkup pembaca.
    """
    trend = await executive_service.sales_trend(days=days, outlet_ids=outlet_ids)
    series = _counted(trend)
    vals = [s["total"] for s in series]
    n = len(vals)
    if n < 7:
        return {"anomalies": [], "summary": "Data harian belum cukup untuk deteksi anomali."}
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / n
    sd = var ** 0.5 if var > 0 else 0
    anomalies = []
    for s in series:
        if sd == 0:
            continue
        z = (s["total"] - mean) / sd
        if abs(z) >= 1.6 and s["total"] > 0:
            anomalies.append({
                "date": s["date"],
                "total": s["total"],
                "z_score": round(z, 2),
                # money-ok: persentase deviasi (rasio), bukan nominal
                "deviation_pct": round((s["total"] - mean) / mean * 100, 2) if mean else 0,
                "direction": "high" if z > 0 else "low",
            })
    # LLM friendly summary (optional)
    llm_sum = ""
    if anomalies and user_id:      # biaya AI selalu atas nama pengguna; tanpa pengguna → ringkasan biasa di bawah
        sys = "You are an Indonesian F&B finance analyst. Output 1-2 sentence summary in bahasa Indonesia (no JSON)."
        prompt = (
            f"Tren {days} hari: rata-rata {rp(mean)}, std {rp(sd)}. "
            f"Anomali: {anomalies[:3]}"
        )
        llm_sum = await _llm_chat(sys, prompt, session_id="anomaly", user_id=user_id)
    return {
        "days": days,
        "end": trend["end"],
        "mean": round(mean, 2),
        "sd": round(sd, 2),
        "anomalies": anomalies,
        "summary": llm_sum or (
            f"Ditemukan {len(anomalies)} hari dengan deviasi >1.6σ." if anomalies
            else "Tidak ada hari yang signifikan menyimpang dari pola."
        ),
    }


async def trend_summary(*, outlet_ids: Optional[list[str]] = None) -> dict:
    """Quick AI-friendly insight bullets: top movers, lowest day, momentum direction.

    7 hari s.d. hari lengkap terakhir vs 7 hari sebelumnya (M-059: hari yang belum dilaporkan dulu dihitung Rp 0 dan
    memunculkan "turun" setiap pagi). `delta_pct` None = belum ada pembanding yang setara."""
    trend = await executive_service.sales_trend(days=7, outlet_ids=outlet_ids)
    two_weeks = _counted(await executive_service.sales_trend(days=14, outlet_ids=outlet_ids))
    if len(two_weeks) < 2:
        return {"bullets": ["Laporan penjualan belum cukup untuk dibandingkan."], "last_7_total": trend["total"],
                "prev_7_total": trend["comparison"]["total"], "delta_pct": None, "end": trend["end"]}
    delta = trend["comparison"]["delta_pct"]
    upto = f"s.d. {_tgl(trend['end'])}"
    best = max(two_weeks, key=lambda s: s["total"])
    worst = min((s for s in two_weeks if s["total"] > 0), key=lambda s: s["total"], default=None)
    bullets = []
    if delta is not None:
        if delta > 5:
            bullets.append(f"Penjualan 7 hari {upto} naik {persen(delta)} vs 7 hari sebelumnya.")
        elif delta < -5:
            bullets.append(f"Penjualan 7 hari {upto} turun {persen(abs(delta))} vs 7 hari sebelumnya.")
        else:
            bullets.append(f"Penjualan 7 hari {upto} relatif stabil ({persen(delta, sign=True)}).")
    bullets.append(f"Hari terbaik: {_tgl(best['date'])} — {rp(best['total'])}.")
    if worst and worst["date"] != best["date"]:
        bullets.append(f"Hari terlemah: {_tgl(worst['date'])} — {rp(worst['total'])}.")
    return {
        "bullets": bullets,
        "last_7_total": trend["total"],
        "prev_7_total": trend["comparison"]["total"],
        "delta_pct": delta,
        "end": trend["end"],
    }


async def insights_pack(*, outlet_ids: Optional[list[str]] = None, user_id: Optional[str] = None) -> dict:
    """One call returning trend bullets + anomalies + KPI snapshot. `outlet_ids` = konteks & lingkup pembaca."""
    trend = await trend_summary(outlet_ids=outlet_ids)
    anomalies = await detect_anomalies(days=14, outlet_ids=outlet_ids, user_id=user_id)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "trend": trend,
        "anomalies": anomalies,
    }


async def conversational_qa(question: str, *, user: dict) -> dict:
    """Answer a natural-language finance/operations question.
    Provide grounding context: KPIs + trend + recent anomalies.
    Returns {answer, sources}
    """
    if not question or len(question.strip()) < 3:
        return {"answer": "Mohon ajukan pertanyaan yang lebih spesifik.", "sources": []}
    from services.ai import client as ai_client
    if not await ai_client.is_available():
        return {"answer": "Layanan AI tidak aktif. Hubungi admin.", "sources": []}

    scope = await executive_service.context_outlets(user)      # hanya toko dalam lingkup penanya
    kpi = await executive_service.kpis(outlet_ids=scope)
    pack = await insights_pack(outlet_ids=scope, user_id=user["id"])
    context = json.dumps({
        "kpi": kpi,
        "trend": pack["trend"],
        "anomalies": pack["anomalies"]["anomalies"][:3],
    }, ensure_ascii=False, default=str)

    sys = (
        "You are an Indonesian F&B operations & finance analyst for FnB Group (FnB Group group). "
        "Answer in bahasa Indonesia, concise (3-5 sentences max), and ground answer in given JSON context. "
        "If data not in context, say 'Data tidak tersedia.' Do NOT hallucinate numbers."
    )
    prompt = f"CONTEXT:\n{context}\n\nQUESTION:\n{question.strip()}\n\nANSWER:"
    answer = await _llm_chat(sys, prompt, feature="exec_qa_legacy", user_id=user["id"])
    if not answer:
        return {"answer": "Maaf, layanan AI sedang sibuk. Coba lagi sebentar.", "sources": []}
    sources = [
        {"label": f"KPI period {kpi['period']}", "link": "/executive"},
        {"label": "Trend 30 hari", "link": "/executive"},
    ]
    if pack["anomalies"]["anomalies"]:
        sources.append({"label": "Anomali sales", "link": "/executive"})
    return {"answer": answer.strip(), "sources": sources}
