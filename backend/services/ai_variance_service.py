"""AI Variance Explainer Service — Phase 9C+ enhancement.

Uses Claude (services/ai/client.py) to explain
opname variance results in Bahasa Indonesia. Non-blocking: callers should
handle empty/error responses gracefully (the variance numbers themselves
are still always shown without the AI explanation).

Usage:
    result = await explain_opname_variance(
        session={"id": "...", "outlet_name": "...", "opname_date": "...",
                 "total_variance_value": -123456, "counted_items": 50,
                 "total_items": 50},
        lines=[{"item_name": "Susu UHT 1L", "system_qty": 24, "counted_qty": 19,
                 "variance": -5, "variance_value": -150000, "unit": "pcs"},
                ...],
        top_n=10,
    )

Returns:
    {
        "summary":         "<2-3 sentence executive summary>",
        "top_drivers":     [{"item_name": ..., "finding": ..., "suspect": ...}, ...],
        "recommended_actions": ["<action 1>", "<action 2>", ...],
        "confidence":      0..1,
    }

Or {"error": "..."} on any failure (caller falls back to silent UI).
"""
import json
import logging
import re
from typing import Optional


logger = logging.getLogger("aurora.ai_variance")


SYSTEM_PROMPT = """Anda adalah asisten audit inventory F&B berpengalaman.
Anda akan menganalisis hasil stock opname dan memberikan penjelasan singkat
mengenai variance yang ditemukan, dalam Bahasa Indonesia.

FOKUS:
- Identifikasi item dengan variance terbesar (negatif = kemungkinan loss/waste/teft;
  positif = kemungkinan recording error atau spillage tidak tercatat).
- Beri hipotesis 1-2 penyebab umum (mis. waste tidak dicatat, salah unit,
  consumption belum di-post, transfer belum di-receive, theft/loss).
- Beri 2-3 rekomendasi tindak lanjut yang konkret dan praktis.
- Output HANYA JSON valid sesuai schema. Bahasa Indonesia. Singkat & actionable.

SCHEMA:
{
  "summary": "<2-3 kalimat ringkasan executive>",
  "top_drivers": [
    {
      "item_name": "<nama item>",
      "finding": "<1 kalimat menjelaskan variance>",
      "suspect": "<kemungkinan penyebab utama, 1 frase>"
    }
  ],
  "recommended_actions": [
    "<aksi konkret 1>",
    "<aksi konkret 2>",
    "<aksi konkret 3>"
  ],
  "confidence": <0..1>
}

ATURAN:
- Output JSON ONLY, no prose, no code fences.
- Bahasa Indonesia conversational tapi profesional.
- Jangan sebut nama orang, hanya nama item dan outlet.
- Jika data terlalu kecil (counted_items < 3 atau semua variance = 0),
  set confidence rendah dan summary konservatif.
"""


def _safe_json(raw: str) -> Optional[dict]:
    raw = (raw or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```\s*$", "", raw)
    m = re.search(r"\{.*\}", raw, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


def _build_user_prompt(session: dict, lines: list, top_n: int = 10) -> str:
    """Build a compact, well-structured user prompt with only top variance items."""
    outlet = session.get("outlet_name") or session.get("outlet_id") or "-"
    date = session.get("opname_date") or session.get("date") or "-"
    period = session.get("period") or "-"
    counted = int(session.get("counted_items") or 0)
    total = int(session.get("total_items") or 0)
    # money-ok: tampilan prompt AI (format Rp ,.0f) dari sesi terserialisasi, tidak dijumlah
    total_var_value = float(session.get("total_variance_value") or 0)

    # Filter only lines with non-zero variance (rounded), sort by abs(variance_value)
    flagged = [ln for ln in lines if (ln.get("variance") is not None and float(ln.get("variance") or 0) != 0)]
    # money-ok: urutan baris menurut estimasi qty × harga satuan (prompt AI)
    flagged.sort(key=lambda x: abs(float(x.get("variance_value") or 0)), reverse=True)
    flagged = flagged[:top_n]

    lines_text = []
    for ln in flagged:
        nm = (ln.get("item_name") or "-").strip()
        sys_qty = ln.get("system_qty")
        cnt_qty = ln.get("counted_qty")
        var = ln.get("variance")
        var_val = ln.get("variance_value")
        unit = ln.get("unit") or ""
        lines_text.append(
            f"- {nm} | sistem {sys_qty} {unit} | counted {cnt_qty} {unit} | "
            f"variance {var} {unit} (Rp {var_val:,.0f})".replace(",", ".")
        )
    lines_block = "\n".join(lines_text) if lines_text else "(tidak ada item dengan variance ≠ 0)"

    return (
        f"OUTLET: {outlet}\n"
        f"TANGGAL: {date}\n"
        f"PERIOD: {period}\n"
        f"PROGRESS: {counted}/{total} items counted\n"
        f"TOTAL VARIANCE VALUE: Rp {total_var_value:,.0f}\n"
        f"TOP {len(flagged)} VARIANCE LINES (sorted by |variance value|):\n"
        f"{lines_block}\n\n"
        f"Analisis variance ini. Output JSON sesuai schema."
    ).replace(",", ".")


async def explain_opname_variance(
    *,
    session: dict,
    lines: list,
    top_n: int = 10,
    user_id: str,
) -> dict:
    """Generate AI explanation for opname variance.

    On any failure → returns dict with 'error' key. UI never blocks on this.
    On success returns: { summary, top_drivers[], recommended_actions[], confidence }
    """
    from services.ai import client as ai_client
    if not await ai_client.is_available():
        return {"error": "AI tidak diaktifkan. Anda dapat menganalisis variance secara manual."}

    if not session or not isinstance(session, dict):
        return {"error": "Session data tidak valid."}
    if not lines or not isinstance(lines, list):
        return {"error": "Lines kosong — tidak ada data variance untuk dianalisis."}

    # Quick sanity: if all variance == 0, skip the LLM call
    has_variance = any(
        float(ln.get("variance") or 0) != 0 for ln in lines
    )
    if not has_variance:
        return {
            "summary": "Tidak ada variance pada sesi opname ini. Stock fisik sesuai sistem.",
            "top_drivers": [],
            "recommended_actions": [
                "Lanjutkan operasi normal — stock fisik akurat.",
                "Pertahankan disiplin recording transfer & adjustment.",
            ],
            "confidence": 1.0,
            "_llm_skipped": True,
        }

    user_prompt = _build_user_prompt(session, lines, top_n=top_n)

    try:
        resp = await ai_client.ask(system=SYSTEM_PROMPT, user=user_prompt, feature="opname_variance",
                                   user_id=user_id, max_tokens=3000, effort="medium")
    except Exception as e:  # noqa: BLE001
        logger.exception(f"LLM variance call failed: {e}")
        return {"error": f"AI gagal menganalisis: {str(e)[:200]}"}

    if not resp:
        return {"error": "AI tidak merespon. Coba lagi nanti."}

    parsed = _safe_json(str(resp))
    if not parsed:
        logger.warning(f"Variance LLM response not JSON: {str(resp)[:200]}")
        return {"error": "Respon AI tidak valid. Lihat variance manual di bawah."}

    # Normalize
    return {
        "summary": (parsed.get("summary") or "").strip() or "Tidak ada ringkasan tersedia.",
        "top_drivers": [
            {
                "item_name": (d.get("item_name") or "").strip() or "-",
                "finding": (d.get("finding") or "").strip(),
                "suspect": (d.get("suspect") or "").strip(),
            }
            for d in (parsed.get("top_drivers") or [])[:10]
        ],
        "recommended_actions": [
            a.strip() for a in (parsed.get("recommended_actions") or [])[:5]
            if (a or "").strip()
        ],
        "confidence": float(parsed.get("confidence") or 0.5),
    }


async def explain_for_session(session_id: str, user: dict, *, top_n: Optional[int] = None) -> dict:
    """Penjelasan AI untuk satu sesi opname (POST /api/ai/opname/{id}/explain-variance).

    Sesi dibaca lewat pemiliknya (`inventory_service.get_opname`, P3 / G8 — dulu query langsung di router); sesi toko
    di luar lingkup pengguna = tidak ditemukan (P1-16). Selisih dihitung ulang dari baris server (otoritatif).
    """
    from core.db import get_db
    from core.exceptions import NotFoundError
    from core.security import doc_in_scope
    from services import inventory_service
    try:
        sess = await inventory_service.get_opname(session_id)
    except NotFoundError:
        sess = None
    if not sess or not doc_in_scope(user, sess):
        return {"error": "Sesi opname tidak ditemukan"}
    outlet_name = None
    if sess.get("outlet_id"):
        o = await get_db().outlets.find_one({"id": sess["outlet_id"]}, {"_id": 0, "name": 1})
        outlet_name = (o or {}).get("name")
    session_info = {
        "id": sess.get("id"),
        "outlet_id": sess.get("outlet_id"),
        "outlet_name": outlet_name or sess.get("outlet_id"),
        "opname_date": sess.get("opname_date"),
        "period": sess.get("period"),
        "counted_items": sess.get("counted_items") or 0,
        "total_items": sess.get("total_items") or 0,
        "total_variance_value": sess.get("total_variance_value") or 0,
    }
    lines = []
    for ln in sess.get("lines") or []:
        if ln.get("counted_qty") is None:
            continue
        booked_against = ln.get("system_qty_at_submit")                  # sudah diajukan: pembanding yang dibukukan
        system_qty = float((ln.get("system_qty") if booked_against is None else booked_against) or 0)
        counted_qty = float(ln.get("counted_qty") or 0)
        variance = counted_qty - system_qty
        # money-ok: harga satuan (ADR-0004), bukan nominal
        unit_cost = float(ln.get("unit_cost") or 0)
        lines.append({
            "item_id": ln.get("item_id"),
            "item_name": ln.get("item_name") or "-",
            "unit": ln.get("unit") or "",
            "system_qty": system_qty,
            "counted_qty": counted_qty,
            "variance": variance,
            "variance_value": variance * unit_cost,
        })
    n = max(3, min(int(top_n or 10), 25))
    return await explain_opname_variance(session=session_info, lines=lines, top_n=n, user_id=user["id"])
