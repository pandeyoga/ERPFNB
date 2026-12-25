"""Owner Daily Briefing — AI-narrated personalized morning briefing.

Combines Owner Cockpit data + AI to generate natural Indonesian briefing text
that owner can read OR listen to (Web Speech API id-ID on frontend).

Output structure:
- greeting: time-of-day greeting (Selamat pagi/siang/sore/malam Pak Hadi)
- briefing_text: 4-6 sentence narrative summary in Indonesian
- voice_text: same but optimized for TTS (no special chars)
- highlights: structured data for visual display
- urgent_actions: prioritized list of items needing attention
- top_outlet: best performer yesterday
- attention_outlet: worst/dropped outlet
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from typing import Optional

from core.db import get_db
from core.money import cents_to_float, read_cents
from services import cash_position_service, outlet_reads, sales_days
from services._finance import reads as finance_reads, store_results
from core.clock import month_bounds, period_now, today_local
from core.clock import now_iso as _now
from services.period_compare import compare_window
from utils.rupiah import angka, persen

logger = logging.getLogger("aurora.daily_briefing")


def _greeting_for_hour(h: int, name: str) -> str:
    """Time-aware Indonesian greeting."""
    if 4 <= h < 11:
        return f"Selamat pagi, {name}"
    if 11 <= h < 15:
        return f"Selamat siang, {name}"
    if 15 <= h < 18:
        return f"Selamat sore, {name}"
    return f"Selamat malam, {name}"


def _format_idr(amount: float) -> str:
    """Format Rupiah with Indonesian conventions: Rp 1,2 Juta / Rp 4,5 Miliar."""
    if amount is None:
        return "Rp 0"
    a = abs(amount)
    sign = "-" if amount < 0 else ""
    id_num = str.maketrans(",.", ".,")       # titik = ribuan, koma = desimal
    if a >= 1_000_000_000:
        return f"{sign}Rp {a / 1_000_000_000:,.1f} Miliar".translate(id_num)
    if a >= 1_000_000:
        return f"{sign}Rp {a / 1_000_000:,.1f} Juta".translate(id_num)
    if a >= 1_000:
        return f"{sign}Rp {a / 1_000:,.0f} Ribu".translate(id_num)
    return f"{sign}Rp {a:,.0f}".translate(id_num)


def _sen(row: dict) -> int:
    """Baris `outlet_reads.sales_totals` (penjualan tanpa service charge & pajak) → integer sen; rupiah hanya di keluaran."""
    return int(row.get("total") or 0)


async def _aggregate_briefing_data(user: Optional[dict] = None) -> dict:
    """Heavy data aggregation — yesterday vs week-ago, urgent actions, etc.

    Persetujuan & anomali memakai fungsi baca resmi domainnya: `approval_service.pending_count(user)` (antrean
    Pusat Persetujuan; tanpa pengguna → semua yang menunggu) dan `_anomaly.queries.open_summary` (anomali berat
    terbuka, terbaru dulu menurut `created_at`).
    """
    db = get_db()
    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    yesterday = today - timedelta(days=1)
    week_ago = yesterday - timedelta(days=7)

    # ---- Sales: Yesterday vs Same day last week ----
    validated = outlet_reads.SALES_VALIDATED
    y_rows = await outlet_reads.sales_totals(group_by="outlet_id", on=yesterday.isoformat(), status=validated, limit=50)
    y_total = sum(_sen(r) for r in y_rows)

    w_rows = await outlet_reads.sales_totals(group_by="outlet_id", on=week_ago.isoformat(), status=validated, limit=50)
    w_total = sum(_sen(r) for r in w_rows)
    w_by_outlet = {r["_id"]: _sen(r) for r in w_rows}

    # Total kemarin hanya dibandingkan dengan minggu lalu bila semua toko sudah melapor (belum lapor ≠ turun 100%)
    y_report = await sales_days.day_report(yesterday)
    y_comparable = w_total > 0 and not y_report["missing"]

    # Outlet name lookup
    outlets = {}
    async for o in db.outlets.find({"deleted_at": None}, {"_id": 0, "id": 1, "name": 1}):
        outlets[o["id"]] = o.get("name", "-")

    yesterday_outlets = []
    for r in y_rows:
        rev = _sen(r)
        prev = w_by_outlet.get(r["_id"], 0)
        delta_pct = ((rev - prev) / prev * 100) if prev > 0 else None
        yesterday_outlets.append({
            "outlet_id": r["_id"],
            "outlet_name": outlets.get(r["_id"], "-"),
            "revenue": cents_to_float(rev),
            "transactions": int(r.get("trx") or 0),
            "vs_week_ago": cents_to_float(prev),
            "delta_pct": delta_pct,
        })
    yesterday_outlets.sort(key=lambda x: x["revenue"], reverse=True)
    top_outlet = yesterday_outlets[0] if yesterday_outlets else None
    # Pick attention outlet: biggest negative delta (or smallest revenue if no comp)
    attention = None
    drops = [o for o in yesterday_outlets if o["delta_pct"] is not None and o["delta_pct"] < -10]
    if drops:
        attention = min(drops, key=lambda x: x["delta_pct"])

    # ---- MTD vs Last MTD ----
    # M-022/M-023: rentang hari yang sama (dulu tanggal 31 meluber ke awal bulan ini, dan hari ini yang belum
    # dilaporkan ikut dihitung di sisi bulan lalu)
    window = await compare_window(period_now())
    # M-042: Revenue bulan berjalan = Laba Rugi (rentang hari yang sama)
    mtd_revenue = await store_results.revenue_sen(window.date_from, window.date_to)
    last_mtd_revenue = await store_results.revenue_sen(window.prev_from, window.prev_to)
    mtd_delta_pct = (((mtd_revenue - last_mtd_revenue) / last_mtd_revenue * 100)
                     if last_mtd_revenue > 0 and window.comparable else None)

    # ---- Urgent: Low stock CRITICAL items ----
    # Batas minimum & daftar yang sama dengan Low Stock Alert (dulu hanya 30 barang pertama, M-172); kritis = stok < 30%
    # batas minimum.
    from services import inventory_matrix_service
    low_stock = [{
        "item_name": r["item_name"],
        "outlet_name": r["outlet_name"] or outlets.get(r["outlet_id"], "-"),
        "balance": r["qty"],
        "par": r["par_level"],
        "deficit_pct": (r["par_level"] - r["qty"]) / r["par_level"] * 100,
    } for r in (await inventory_matrix_service.low_stock())["items"] if r["par_level"] > 0 and r["qty"] < r["par_level"] * 0.3]
    low_stock.sort(key=lambda x: x["deficit_pct"], reverse=True)

    # ---- Anomalies: severe & open, terbaru dulu — fungsi resmi domain anomali ----
    from services._anomaly.queries import open_summary
    severe = await open_summary(severity="severe", limit=5)
    anomalies = [{
        "title": a["title"] or "Anomali",
        "description": a["description"],
        "type": a["type"],
        "outlet_name": a["outlet_name"] or outlets.get(a["outlet_id"]) or "-",
    } for a in severe["items"]]

    # ---- AP Due in 7 days — canonical store is `ap_ledgers` (field: balance) ----
    week_end = today + timedelta(days=7)
    ap_due = await finance_reads.find_ap(outstanding=True, due_to=week_end.isoformat(), sort=[("due_date", 1)], limit=50,
                                         projection={"_id": 0, "vendor_id": 1, "balance": 1, "balance_sen": 1, "due_date": 1})
    ap_due_total = sum(read_cents(r, "balance") for r in ap_due)
    top_ap = [{k: v for k, v in r.items() if k != "balance_sen"}
              for r in sorted(ap_due, key=lambda x: read_cents(x, "balance"), reverse=True)[:3]]

    # ---- Cash Position ----
    cash_total, bank = await cash_position_service.group_cash()      # M-005: saldo menurut pembukuan, dibanding bank

    # ---- Pending Approvals: antrean pengguna (sama dengan Pusat Persetujuan); tanpa pengguna → semua yang menunggu ----
    from services import approval_service
    pending_approvals = await approval_service.pending_count(user if user and user.get("id") else None)

    return {
        "today": today.isoformat(),
        "yesterday": yesterday.isoformat(),
        "yesterday_total": cents_to_float(y_total),
        "yesterday_vs_week_ago": cents_to_float(w_total),
        "yesterday_delta_pct": ((y_total - w_total) / w_total * 100) if y_comparable else None,
        "yesterday_report": y_report,
        "yesterday_text": sales_days.day_total_text(_format_idr(cents_to_float(y_total)), y_report),
        "yesterday_by_outlet": yesterday_outlets,
        "top_outlet": top_outlet,
        "attention_outlet": attention,
        "mtd_revenue": cents_to_float(mtd_revenue),
        "last_mtd_revenue": cents_to_float(last_mtd_revenue),
        "mtd_delta_pct": mtd_delta_pct,
        "mtd_compare_label": window.label,
        "opname": await store_results.opname_note(*month_bounds(period_now())),      # M-030
        "cash_total": cash_total,
        "bank_summary": bank,
        "ap_due_total": cents_to_float(ap_due_total),
        "ap_due_count": len(ap_due),
        "top_ap_due": top_ap,
        "low_stock_critical": low_stock[:5],         # 5 terparah (untuk ditampilkan)
        "low_stock_critical_count": len(low_stock),  # jumlah sebenarnya
        "anomalies_severe": anomalies,               # 5 terbaru (untuk ditampilkan)
        "anomalies_severe_count": severe["count"],   # jumlah sebenarnya
        "pending_approvals": pending_approvals,
    }


def _build_briefing_prompt(data: dict, owner_name: str, time_of_day: str, greeting: str) -> str:
    """Build prompt for Gemini to produce natural briefing text."""
    top = data.get("top_outlet") or {}
    attn = data.get("attention_outlet")
    delta_pct = data.get("yesterday_delta_pct")

    delta_phrase = ""
    if delta_pct is not None:
        if delta_pct > 5:
            delta_phrase = f"naik {persen(delta_pct)} dibanding minggu lalu"
        elif delta_pct < -5:
            delta_phrase = f"turun {persen(abs(delta_pct))} dibanding minggu lalu"
        else:
            delta_phrase = f"relatif stabil ({persen(delta_pct, sign=True)})"

    mtd_delta = data.get("mtd_delta_pct")
    mtd_delta_phrase = ""
    if mtd_delta is not None:
        if mtd_delta > 5:
            mtd_delta_phrase = f", on track lebih baik {persen(mtd_delta)} vs bulan lalu ({data.get('mtd_compare_label')})"
        elif mtd_delta < -5:
            mtd_delta_phrase = f", lebih lambat {persen(abs(mtd_delta))} vs bulan lalu ({data.get('mtd_compare_label')})"

    # Stock context
    ls = data.get("low_stock_critical", [])
    stock_phrase = ""
    if ls:
        outlets_with_low = list({item['outlet_name'] for item in ls})[:2]
        stock_phrase = f"Ada {data.get('low_stock_critical_count', len(ls))} item kritis di stock terutama di {' & '.join(outlets_with_low)}."

    # Anomaly context
    n_anos = data.get("anomalies_severe_count", len(data.get("anomalies_severe", [])))
    ano_phrase = f"Ada {n_anos} anomali berat yang perlu diperhatikan." if n_anos else ""

    # AP context
    ap_phrase = ""
    if data.get("ap_due_count", 0) > 0:
        ap_phrase = f"Total {data['ap_due_count']} invoice akan jatuh tempo minggu ini ({_format_idr(data['ap_due_total'])})."

    return f"""Anda adalah AI assistant untuk pemilik group F&B Indonesia. Buat briefing pagi yang singkat, hangat, dan actionable dalam Bahasa Indonesia.

DATA HARI INI ({time_of_day}):
- Greeting target: {owner_name}
- Total revenue kemarin (tanpa service charge & pajak): {data['yesterday_text']}{f" ({delta_phrase})" if delta_phrase else ""}
- Top outlet kemarin: {f"{top['outlet_name']} dengan {_format_idr(top['revenue'])}" if top else "belum ada laporan"}
- Outlet yang perlu perhatian: {attn['outlet_name'] + ' (turun ' + str(round(abs(attn.get('delta_pct', 0)), 1)) + '%)' if attn else 'tidak ada'}
- Revenue MTD: {_format_idr(data['mtd_revenue'])}{mtd_delta_phrase}
- Laba bulan ini: {f"BELUM FINAL — {data['opname']['note']}" if not data["opname"]["final"] else "HPP sudah dibukukan"}
- Saldo kas & bank menurut pembukuan: {_format_idr(data['cash_total'])}. {data['bank_summary']['text']}
- AP jatuh tempo 7 hari: {ap_phrase or 'tidak ada urgensi'}
- Stock alert: {stock_phrase or 'tidak ada'}
- Anomali: {ano_phrase or 'tidak ada'}
- Approval pending: {data.get('pending_approvals', 0)} item

INSTRUKSI:
1. WAJIB: Mulai briefing dengan kalimat persis: "{greeting}!"  (Tidak boleh diubah)
2. Ringkasan revenue kemarin + outlet top performer (1-2 kalimat)
3. Hal-hal yang perlu diperhatikan: outlet drop, AP, stock, anomali (2-3 kalimat)
4. Closing motivasi singkat (1 kalimat)

Output: Plain text, ramah, langsung tanpa heading. Maksimal 6 kalimat. Jangan pakai bullet point. Pakai angka yang sudah diformat (jangan recompute).
"""


async def generate_daily_briefing(user: dict | None = None) -> dict:
    """Main entry — produces structured briefing payload for owner cockpit briefing page."""
    data = await _aggregate_briefing_data(user)

    owner_name = (user or {}).get("full_name", "Pak Hadi") if user else "Pak Hadi"
    # Strip parenthetical role from name if present (e.g., "Pak Hadi (Owner)")
    if "(" in owner_name:
        owner_name = owner_name.split("(")[0].strip()

    now = datetime.now(timezone.utc) + timedelta(hours=7)  # Asia/Jakarta
    h = now.hour
    greeting = _greeting_for_hour(h, owner_name)
    time_of_day = greeting.split(",")[0].replace("Selamat ", "")

    # ---- Build urgent_actions list for UI ----
    urgent_actions = []
    if data.get("attention_outlet"):
        a = data["attention_outlet"]
        urgent_actions.append({
            "type": "outlet_drop",
            "severity": "high",
            "title": f"{a['outlet_name']} turun {persen(abs(a.get('delta_pct', 0)))}",
            "description": f"Revenue kemarin {_format_idr(a['revenue'])} vs week-ago {_format_idr(a.get('vs_week_ago', 0))}",
            "action_label": "Drilldown Outlet",
            "action_link": f"/executive/outlet/{a['outlet_id']}",
        })
    for ls in data.get("low_stock_critical", [])[:3]:
        urgent_actions.append({
            "type": "low_stock",
            "severity": "high" if ls["deficit_pct"] > 80 else "medium",
            "title": f"Stock kritis: {ls['item_name']} di {ls['outlet_name']}",
            "description": f"Sisa {angka(ls['balance'], 3)} dari par {angka(ls['par'], 3)} (kurang {ls['deficit_pct']:.0f}%)",
            "action_label": "Buat PR",
            "action_link": "/inventory/low-stock",
        })
    for an in data.get("anomalies_severe", [])[:2]:
        urgent_actions.append({
            "type": "anomaly",
            "severity": "high",
            "title": an["title"],
            "description": an.get("description", ""),
            "action_label": "Review Anomali",
            "action_link": "/finance/period-closing?phase=1",
        })
    if data.get("ap_due_count", 0) > 0:
        urgent_actions.append({
            "type": "ap_due",
            "severity": "medium" if data["ap_due_total"] < 100_000_000 else "high",
            "title": f"{data['ap_due_count']} invoice jatuh tempo 7 hari",
            "description": f"Total {_format_idr(data['ap_due_total'])} — utama: {(data['top_ap_due'][0].get('vendor_name') or '-') if data['top_ap_due'] else '-'}",
            "action_label": "Buat Payment Request",
            "action_link": "/finance/ap?tab=payments",
        })
    if data.get("pending_approvals", 0) > 0:
        urgent_actions.append({
            "type": "approvals",
            "severity": "medium",
            "title": f"{data['pending_approvals']} approval menunggu Anda",
            "description": "Review & approve untuk mempercepat workflow",
            "action_label": "Buka Approvals",
            "action_link": "/my-approvals",
        })

    # ---- Try LLM-narrated briefing, fallback to deterministic ----
    briefing_text = ""
    voice_text = ""
    llm_used = False
    from services.ai import client as ai_client
    if await ai_client.is_available():
        try:
            prompt = _build_briefing_prompt(data, owner_name, time_of_day, greeting)
            briefing_text = (await ai_client.ask(
                system="Anda adalah asisten cerdas untuk pemilik bisnis F&B di Indonesia. Bahasa Anda ramah, ringkas, dan profesional.",
                user=prompt, feature="daily_briefing", user_id=user["id"] if user else ai_client.SYSTEM_USER,
                max_tokens=1500) or "").strip()
            llm_used = bool(briefing_text)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"daily_briefing_llm_failed: {e}")

    if not briefing_text:
        # Deterministic fallback briefing
        delta = data.get("yesterday_delta_pct")
        delta_str = f"({persen(delta, sign=True)} vs minggu lalu)" if delta is not None else ""
        top = data.get("top_outlet") or {}
        attn = data.get("attention_outlet")
        sentences = [
            f"{greeting}.",
            f"Total revenue kemarin: {data['yesterday_text']} {delta_str}".strip() + ".",
        ]
        if top:
            sentences.append(f"Top performer adalah {top['outlet_name']} dengan {_format_idr(top['revenue'])}.")
        if attn:
            sentences.append(f"Yang perlu perhatian: {attn['outlet_name']} turun {persen(abs(attn.get('delta_pct', 0)))}.")
        if data.get("low_stock_critical"):
            sentences.append(f"Ada {data['low_stock_critical_count']} item stock kritis yang perlu segera di-restock.")
        if data.get("ap_due_count", 0) > 0:
            sentences.append(f"{data['ap_due_count']} invoice senilai {_format_idr(data['ap_due_total'])} akan jatuh tempo minggu ini.")
        sentences.append("Semoga hari Anda produktif!")
        briefing_text = " ".join(sentences)

    # Voice text: clean special chars for TTS
    voice_text = (
        briefing_text
        .replace("Rp", "Rupiah")
        .replace("%", " persen")
        .replace("&", "dan")
        .replace("\n", " ")
    )

    return {
        "greeting": greeting,
        "owner_name": owner_name,
        "time_of_day": time_of_day,
        "today": data["today"],
        "yesterday": data["yesterday"],
        "briefing_text": briefing_text,
        "voice_text": voice_text,
        "llm_used": llm_used,
        "highlights": {
            "yesterday_total": data["yesterday_total"],
            "yesterday_report": data["yesterday_report"],
            "yesterday_delta_pct": data.get("yesterday_delta_pct"),
            "mtd_revenue": data["mtd_revenue"],
            "mtd_delta_pct": data.get("mtd_delta_pct"),
            "cash_total": data["cash_total"],
            "ap_due_total": data["ap_due_total"],
            "ap_due_count": data["ap_due_count"],
            "top_outlet": data.get("top_outlet"),
            "attention_outlet": data.get("attention_outlet"),
            "anomaly_count": data.get("anomalies_severe_count", len(data.get("anomalies_severe", []))),
            "low_stock_count": data.get("low_stock_critical_count", 0),
            "pending_approvals": data.get("pending_approvals", 0),
        },
        "urgent_actions": urgent_actions,
        "yesterday_by_outlet": data["yesterday_by_outlet"],
        "computed_at": _now(),
    }
