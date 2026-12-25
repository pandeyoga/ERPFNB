"""Phase 11C — Owner Daily Digest service.

Builds + dispatches the daily owner digest:
  - Yesterday's revenue per outlet
  - MTD vs target  - AP due this week
  - Top anomalies last 24h
  - Pending approvals count

Channels: telegram, in-app (notifications). Email is a future stub.
"""
import logging
import uuid
from datetime import datetime, timezone, timedelta
from html import escape
from typing import Optional

from core.db import get_db, serialize
from core.money import cents_to_float, read_cents, sum_cents
from services import cash_position_service, outlet_reads, sales_days, telegram_service, whatsapp_service, email_service
from services._finance import reads as finance_reads, store_results
from services.cache_service import cache_or_compute
from core.clock import date_label, month_bounds, now_iso as _now

logger = logging.getLogger("aurora.owner_digest")


# ====================== SUBSCRIPTION CRUD ======================

async def list_subscriptions(user_id: str) -> list[dict]:
    db = get_db()
    rows = await db.digest_subscriptions.find({
        "user_id": user_id, "deleted_at": None,
    }).to_list(50)
    return [serialize(r) for r in rows]


async def upsert_subscription(
    user_id: str, *, channel: str, target: str,
    enabled: bool = True, schedule_cron: str = "0 6 * * *",
) -> dict:
    db = get_db()
    if channel not in ("telegram", "email", "inapp", "whatsapp"):
        from core.exceptions import ValidationError
        raise ValidationError(
            "Channel harus telegram | whatsapp | email | inapp", field="channel")
    existing = await db.digest_subscriptions.find_one({
        "user_id": user_id, "channel": channel, "deleted_at": None,
    })
    if existing:
        await db.digest_subscriptions.update_one(
            {"id": existing["id"]},
            {"$set": {
                "target": target,
                "enabled": enabled,
                "schedule_cron": schedule_cron,
                "updated_at": _now(),
            }},
        )
        return await get_subscription(existing["id"])
    rec = {
        "id": str(uuid.uuid4()),
        "user_id": user_id,
        "channel": channel,
        "target": target,
        "enabled": enabled,
        "schedule_cron": schedule_cron,
        "last_sent_at": None,
        "registered_at": _now(),
        "created_at": _now(),
        "updated_at": _now(),
        "deleted_at": None,
    }
    await db.digest_subscriptions.insert_one(rec)
    return serialize(rec)


async def get_subscription(sub_id: str) -> Optional[dict]:
    db = get_db()
    row = await db.digest_subscriptions.find_one({"id": sub_id, "deleted_at": None})
    return serialize(row) if row else None


async def delete_subscription(sub_id: str, user_id: str) -> bool:
    db = get_db()
    res = await db.digest_subscriptions.update_one(
        {"id": sub_id, "user_id": user_id, "deleted_at": None},
        {"$set": {"deleted_at": _now(), "enabled": False, "updated_at": _now()}},
    )
    return res.modified_count > 0


# S-18 / R3-12: `/digest` manual lewat bot Telegram per langganan dibatasi (agregasi berat; dulu tanpa batas).
MANUAL_DIGEST_COOLDOWN_MIN = 10


async def find_telegram_subscription(chat_id) -> Optional[dict]:
    """Langganan digest Telegram yang aktif untuk chat ini (perintah `/digest` dari bot)."""
    return await get_db().digest_subscriptions.find_one({
        "channel": "telegram", "target": str(chat_id), "enabled": True, "deleted_at": None,
    }, {"_id": 0})


async def telegram_chat_for(user_id: str) -> Optional[str]:
    """Chat Telegram aktif milik pengguna (langganan digest) — kanal notifikasi/cadangan Monitor & Otomasi AI."""
    sub = await get_db().digest_subscriptions.find_one(
        {"user_id": user_id, "channel": "telegram", "enabled": True, "deleted_at": None}, {"_id": 0, "target": 1},
        sort=[("updated_at", -1)])
    target = str((sub or {}).get("target") or "").strip()
    return target or None


async def claim_manual_digest_slot(sub_id: str) -> bool:
    """Klaim atomik jatah `/digest` manual (1× per MANUAL_DIGEST_COOLDOWN_MIN menit per langganan)."""
    now = datetime.now(timezone.utc)
    cutoff = (now - timedelta(minutes=MANUAL_DIGEST_COOLDOWN_MIN)).isoformat()
    res = await get_db().digest_subscriptions.update_one(
        {"id": sub_id, "$or": [{"last_manual_digest_at": None}, {"last_manual_digest_at": {"$lte": cutoff}}]},
        {"$set": {"last_manual_digest_at": now.isoformat()}})
    return bool(res.modified_count)


# ====================== DIGEST BUILDER ======================

@cache_or_compute("owner_digest_payload", ttl_sec=45)
async def build_digest_payload(user: dict | None = None) -> dict:
    """Aggregate yesterday's stats + MTD + alerts into a structured payload.

    - `pending_approvals` = `approval_service.pending_count(user)` (antrean Pusat Persetujuan pengguna itu;
      `user=None` → semua dokumen yang menunggu).
    - `anomaly_*` = anomali terbuka yang BARU terdeteksi 24 jam terakhir menurut `created_at`
      (`services._anomaly.queries.open_summary(since=...)`; alasan created_at vs updated_at ada di sana).
    - `yesterday_report` = toko yang sudah/belum melapor kemarin (`sales_days.day_report`), agar Rp 0 tidak tertukar
      dengan belum ada laporan.
    """
    db = get_db()
    from core.clock import today_local
    today = today_local()  # CTL-04: WIB business date (06:00 WIB run → yesterday, not 2 days ago)
    yesterday = today - timedelta(days=1)
    week_end = today + timedelta(days=7)

    # 1) Yesterday revenue per outlet
    yesterday_rows = [{**r, "revenue_sen": int(r.get("total") or 0)}   # ADR-0012 F3: Σ integer sen
                      for r in await outlet_reads.sales_totals(group_by="outlet_id", on=yesterday.isoformat(),
                                                               status=outlet_reads.SALES_VALIDATED, limit=100)]
    yesterday_total = cents_to_float(sum_cents(r["revenue_sen"] for r in yesterday_rows))
    outlet_map = {}
    async for o in db.outlets.find({"deleted_at": None}, {"name": 1, "id": 1}):
        outlet_map[o["id"]] = o.get("name", "-")
    yesterday_by_outlet = []
    for r in yesterday_rows:
        yesterday_by_outlet.append({
            "outlet_id": r["_id"],
            "outlet_name": outlet_map.get(r["_id"], "-"),
            "revenue": cents_to_float(r["revenue_sen"]),
            "transactions": int(r.get("trx", 0) or 0),
        })
    yesterday_by_outlet.sort(key=lambda x: x["revenue"], reverse=True)
    yesterday_report = await sales_days.day_report(yesterday)

    # 2) MTD
    # M-042: Revenue bulan berjalan = pendapatan di Laba Rugi (tanpa service charge & pajak), satu angka di semua layar
    period_range = month_bounds(today.strftime("%Y-%m"))
    mtd_revenue = cents_to_float(await store_results.revenue_sen(*period_range))
    opname = await store_results.opname_note(*period_range)      # M-030: laba belum final bila HPP belum dibukukan

    # 3) AP due this week — canonical store is `ap_ledgers` (field: balance)
    ap_due_rows = await finance_reads.find_ap(outstanding=True, due_to=week_end.isoformat(),
                                              projection={"vendor_id": 1, "balance": 1, "balance_sen": 1, "due_date": 1})
    ap_due_total = cents_to_float(sum_cents(read_cents(r, "balance") for r in ap_due_rows))   # ADR-0012: Σ sen

    # 4) Anomali terbuka yang BARU terdeteksi 24 jam terakhir (created_at) — fungsi resmi domain anomali
    from services._anomaly.queries import open_summary
    cut_24h = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    anomalies_24h = await open_summary(since=cut_24h, limit=5)

    # 5) Pending approvals — antrean pengguna (sama dengan Pusat Persetujuan); tanpa pengguna → semua yang menunggu
    from services import approval_service
    pending_count = await approval_service.pending_count(user if user and user.get("id") else None)

    # 6) Cash position snapshot
    cash_total, bank = await cash_position_service.group_cash()      # M-005: saldo menurut pembukuan, dibanding bank

    return {
        "date": today.isoformat(),
        "yesterday": yesterday.isoformat(),
        "yesterday_total": yesterday_total,
        "yesterday_by_outlet": yesterday_by_outlet,
        "yesterday_report": yesterday_report,
        "mtd_revenue": mtd_revenue,
        "mtd_period": today.strftime("%Y-%m"),
        "opname": opname,
        "ap_due_total": ap_due_total,
        "ap_due_count": len(ap_due_rows),
        "anomaly_count": anomalies_24h["count"],
        "anomaly_severe": anomalies_24h["severe"],
        "anomalies": anomalies_24h["items"],
        "pending_approvals": pending_count,
        "cash_total": cash_total,
        "bank_summary": bank,
        "computed_at": _now(),
    }


def _yesterday_text(payload: dict, fmt_rp) -> str:
    return sales_days.day_total_text(fmt_rp(payload["yesterday_total"]), payload["yesterday_report"])


def render_telegram_text(payload: dict) -> str:
    """Format digest as Telegram Markdown."""
    def fmt_rp(v):
        return f"Rp {int(v):,}".replace(",", ".")
    
    lines = []
    lines.append("*🌅 FnB Group — Daily Digest*")
    lines.append(f"_{date_label(payload['yesterday'])}_\n")
    lines.append(f"💵 *Saldo kas & bank (pembukuan):* {fmt_rp(payload['cash_total'])}")
    lines.append(f"🏦 {payload['bank_summary']['text']}")
    lines.append(f"💰 *Revenue Kemarin:* {_yesterday_text(payload, fmt_rp)}")
    if payload["yesterday_by_outlet"]:
        lines.append("")
        lines.append("*Per Outlet:*")
        for o in payload["yesterday_by_outlet"][:6]:
            lines.append(f"  • {o['outlet_name']}: {fmt_rp(o['revenue'])} ({o['transactions']} txn)")
    lines.append("")
    lines.append(f"📊 *Revenue bulan ini:* {fmt_rp(payload['mtd_revenue'])}")
    if payload["opname"]["note"]:
        lines.append(f"📦 *{payload['opname']['badge']}.* {payload['opname']['note']}")
    lines.append(f"📋 *AP jatuh tempo 7 hari:* {fmt_rp(payload['ap_due_total'])} ({payload['ap_due_count']} invoice)")
    lines.append(f"⏳ *Pending approvals:* {payload['pending_approvals']}")
    if payload["anomaly_count"]:
        lines.append(f"⚠️ *Anomalies 24h:* {payload['anomaly_count']} ({payload['anomaly_severe']} severe)")
        for a in payload.get("anomalies", [])[:3]:
            lines.append(f"  • _{a.get('type')}_: {a.get('description', '-')[:80]}")
    else:
        lines.append("✅ Tidak ada anomaly 24 jam terakhir")
    lines.append("")
    lines.append("_Sent by FnB Group Owner Digest_")
    return "\n".join(lines)


def render_inapp(payload: dict) -> dict:
    def fmt_rp(v):
        return f"Rp {int(v):,}".replace(",", ".")
    
    return {
        "title": f"\U0001f305 Daily Digest \u2014 {date_label(payload['yesterday'])}",
        "body": (
            f"Kas & bank {fmt_rp(payload['cash_total'])} ({payload['bank_summary']['text'].rstrip('.')}) | "
            f"Revenue kemarin {_yesterday_text(payload, fmt_rp)} | "
            f"Revenue bulan ini {fmt_rp(payload['mtd_revenue'])} | "
            f"AP 7d {fmt_rp(payload['ap_due_total'])} | "
            f"Pending approval {payload['pending_approvals']} | "
            f"Anomalies {payload['anomaly_count']}"
        ),
        "link": "/owner",
    }


def render_whatsapp_text(payload: dict) -> str:
    """Format digest as plain-text for WhatsApp (no markdown)."""
    def fmt_rp(v):
        return f"Rp {int(v):,}".replace(",", ".")
    
    lines = []
    lines.append(f"*FnB Group \u2014 Daily Digest*\n_{date_label(payload['yesterday'])}_\n")
    lines.append(f"\U0001f4b5 Saldo kas & bank (pembukuan): {fmt_rp(payload['cash_total'])}")
    lines.append(f"\U0001f3e6 {payload['bank_summary']['text']}")
    lines.append(f"\U0001f4b0 Revenue Kemarin: {_yesterday_text(payload, fmt_rp)}")
    if payload["yesterday_by_outlet"]:
        lines.append("\n*Per Outlet:*")
        for o in payload["yesterday_by_outlet"][:6]:
            lines.append(f"  - {o['outlet_name']}: {fmt_rp(o['revenue'])} ({o['transactions']} txn)")
    lines.append(f"\n\U0001f4c8 Revenue bulan ini: {fmt_rp(payload['mtd_revenue'])}")
    if payload["opname"]["note"]:
        lines.append(f"\U0001f4e6 {payload['opname']['badge']}. {payload['opname']['note']}")
    lines.append(f"\U0001f4cb AP 7d: {fmt_rp(payload['ap_due_total'])} ({payload['ap_due_count']} inv)")
    lines.append(f"\u23f3 Pending: {payload['pending_approvals']}")
    if payload["anomaly_count"]:
        lines.append(f"\u26a0\ufe0f Anomalies: {payload['anomaly_count']} ({payload['anomaly_severe']} severe)")
    else:
        lines.append("\u2705 No anomaly")
    return "\n".join(lines)


def render_email_html(payload: dict) -> tuple[str, str]:
    """Return (subject, html) for the digest email."""
    fmt_rp = lambda v: f"Rp {int(v):,}".replace(",", ".")
    subject = f"FnB Group \u2014 Daily Digest {date_label(payload['yesterday'])}"
    opname_row = (f'<tr><td colspan="2" style="padding:6px 0;color:#92400e">{escape(payload["opname"]["badge"])}. '
                  f'{escape(payload["opname"]["note"])}</td></tr>') if payload["opname"]["note"] else ""
    html = f"""
    <div style="font-family:system-ui,Segoe UI,sans-serif;max-width:600px;margin:0 auto;padding:24px;color:#0f172a">
      <h2 style="margin:0 0 6px">\U0001f305 FnB Group \u2014 Daily Digest</h2>
      <div style="color:#64748b;margin-bottom:16px">{date_label(payload['yesterday'])}</div>
      <table style="width:100%;border-collapse:collapse">
        <tr><td style="padding:6px 0">\U0001f4b5 Saldo kas &amp; bank (pembukuan)</td><td style="text-align:right"><b>{fmt_rp(payload['cash_total'])}</b></td></tr>
        <tr><td colspan="2" style="padding:0 0 6px;color:#64748b">{escape(payload['bank_summary']['text'])}</td></tr>
        <tr><td style="padding:6px 0">\U0001f4b0 Revenue Kemarin</td><td style="text-align:right"><b>{escape(_yesterday_text(payload, fmt_rp))}</b></td></tr>
        <tr><td style="padding:6px 0">\U0001f4c8 Revenue bulan ini</td><td style="text-align:right"><b>{fmt_rp(payload['mtd_revenue'])}</b></td></tr>
        {opname_row}
        <tr><td style="padding:6px 0">\U0001f4cb AP 7d</td><td style="text-align:right">{fmt_rp(payload['ap_due_total'])} ({payload['ap_due_count']} inv)</td></tr>
        <tr><td style="padding:6px 0">\u23f3 Pending Approvals</td><td style="text-align:right">{payload['pending_approvals']}</td></tr>
        <tr><td style="padding:6px 0">\u26a0\ufe0f Anomalies (24h)</td><td style="text-align:right">{payload['anomaly_count']} ({payload['anomaly_severe']} severe)</td></tr>
      </table>
      <div style="margin-top:16px;padding-top:12px;border-top:1px solid #e2e8f0;font-size:12px;color:#64748b">
        Sent by FnB Group Owner Digest. Manage subscription at /owner/digest-settings.
      </div>
    </div>
    """
    return subject, html


# ====================== DISPATCH ======================

async def send_digest_to_user(user: dict) -> dict:
    """Build digest + send to all active subscriptions of the user.

    S-12 / R3-02: pengguna nonaktif (dinonaktifkan lewat dialog Edit/dihapus) tidak dikirimi apa pun — berlaku untuk
    `/digest` Telegram, tombol Kirim sekarang, dan job harian.
    """
    from core.security import is_active_user
    if not is_active_user(user):
        return {"sent": 0, "channels": [], "skipped": "user_inactive"}
    db = get_db()
    payload = await build_digest_payload(user)
    subs = await list_subscriptions(user["id"])
    if not subs:
        # Fallback: in-app notification anyway
        inapp = render_inapp(payload)
        await db.notifications.insert_one({
            "id": str(uuid.uuid4()),
            "user_id": user["id"],
            "type": "owner_digest",
            "title": inapp["title"],
            "body": inapp["body"],
            "link": inapp["link"],
            "read_at": None,
            "created_at": _now(),
        })
        await _log_digest(user["id"], "inapp", "sent", payload)
        return {"sent": 1, "channels": ["inapp"]}

    sent_channels = []
    text = render_telegram_text(payload)
    inapp = render_inapp(payload)
    wa_text = render_whatsapp_text(payload)
    email_subject, email_html = render_email_html(payload)
    for sub in subs:
        if not sub.get("enabled"):
            continue
        ch = sub["channel"]
        if ch == "telegram":
            res = await telegram_service.send_message(sub["target"], text)
            await _log_digest(user["id"], "telegram", "sent" if res.get("sent") else "failed", payload, target=sub["target"], detail=res)
            if res.get("sent"):
                sent_channels.append("telegram")
        elif ch == "whatsapp":
            res = await whatsapp_service.send_message(sub["target"], wa_text)
            await _log_digest(user["id"], "whatsapp", "sent" if res.get("sent") else "failed", payload, target=sub["target"], detail=res)
            if res.get("sent"):
                sent_channels.append("whatsapp")
        elif ch == "inapp":
            await db.notifications.insert_one({
                "id": str(uuid.uuid4()),
                "user_id": user["id"],
                "type": "owner_digest",
                "title": inapp["title"],
                "body": inapp["body"],
                "link": inapp["link"],
                "read_at": None,
                "created_at": _now(),
            })
            await _log_digest(user["id"], "inapp", "sent", payload)
            sent_channels.append("inapp")
        elif ch == "email":
            target = sub.get("target") or user.get("email")
            if not target:
                await _log_digest(user["id"], "email", "skipped_no_target", payload)
            elif not (await email_service.is_real_provider_configured_async()):
                await _log_digest(user["id"], "email", "skipped_no_provider", payload, target=target)
            else:
                res = await email_service.send_email(
                    to=[target], subject=email_subject, html=email_html,
                )
                ok = res.get("status") == "sent"
                await _log_digest(user["id"], "email", "sent" if ok else "failed", payload, target=target, detail=res)
                if ok:
                    sent_channels.append("email")
        # Update last_sent
        await db.digest_subscriptions.update_one(
            {"id": sub["id"]},
            {"$set": {"last_sent_at": _now()}},
        )
    return {"sent": len(sent_channels), "channels": sent_channels}


async def send_digest_to_all_subscribers() -> dict:
    """Scheduler entry point. Iterates over distinct user_ids with active subs.
    B10 fix: batch-load user docs (was N+1 find_one per uid in loop).
    """
    db = get_db()
    user_ids = await db.digest_subscriptions.distinct(
        "user_id", {"enabled": True, "deleted_at": None})
    # Batch-load all subscriber users in one query
    users_raw = await db.users.find(
        {"id": {"$in": user_ids}, "deleted_at": None, "status": "active"}
    ).to_list(len(user_ids) + 1) if user_ids else []
    users_map = {u["id"]: u for u in users_raw}
    sent_total = 0
    for uid in user_ids:
        u = users_map.get(uid)
        if not u:
            continue
        try:
            res = await send_digest_to_user(u)
            sent_total += res.get("sent", 0)
        except Exception:  # noqa: BLE001
            logger.exception(f"send_digest_to_user failed for user {uid}")
    return {"users": len(user_ids), "sends_total": sent_total}


async def _log_digest(user_id: str, channel: str, status: str,
                       payload: dict, *, target: str | None = None,
                       detail: dict | None = None) -> None:
    db = get_db()
    # digest_logs = arsip kirim (tidak dibaca ulang sebagai angka) → ringkasan tetap rupiah salinan payload (ADR-0012
    # §4, F7b); nilai payload sudah dihitung dari sen.
    await db.digest_logs.insert_one({
        "id": str(uuid.uuid4()),
        "user_id": user_id,
        "channel": channel,
        "status": status,
        "target": target,
        "summary": {
            "yesterday_total": payload["yesterday_total"],
            "mtd_revenue": payload["mtd_revenue"],
            "ap_due_total": payload["ap_due_total"],
            "anomaly_count": payload["anomaly_count"],
        },
        "detail": detail,
        "sent_at": _now(),
    })
