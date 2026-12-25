"""Scheduler job implementations."""
from __future__ import annotations

import logging
from utils.rupiah import rp

logger = logging.getLogger("aurora.scheduler")


async def _notify_ops(text: str) -> None:
    """DUP-02: telegram_service.send_message needs a chat_id — ops alerts go to TELEGRAM_OPS_CHAT_ID.
    Without it the alert is only logged (previously every alert died on a swallowed TypeError)."""
    import os
    chat_id = os.environ.get("TELEGRAM_OPS_CHAT_ID")
    if not chat_id:
        logger.info("ops alert (no TELEGRAM_OPS_CHAT_ID): %s", text.replace("\n", " | "))
        return
    from services import telegram_service
    await telegram_service.send_message(chat_id, text)


async def job_anomaly_scan() -> None:
    from services._anomaly.batch import scan_all
    result = await scan_all()
    logger.info("anomaly_scan: %s", result)


async def job_ai_auditor() -> None:
    from services.ai_audit.auditor import run
    result = await run(days=60)
    logger.info("ai_auditor: %s", result)


async def job_ai_automations() -> None:
    from services.ai.automations import tick
    n = await tick()
    if n:
        logger.info("ai_automations: %d dijalankan", n)


async def job_ai_inbox() -> None:
    from services.ai.inbox import poll
    n = await poll()
    if n:
        logger.info("ai_inbox: %d email baru", n)


async def job_recurring_journals() -> None:
    """F3d: posting jurnal berulang yang jatuh tempo."""
    from services.recurring_journal_service import run_due
    res = await run_due()
    if res.get("posted") or res.get("failed"):
        logger.info("recurring_journals: %s", res)


async def job_outbox_dispatch() -> None:
    """P1-13 / L-33: kirim efek samping transactional outbox yang jatuh tempo (at-least-once, retry backoff,
    dead-letter → alarm). Lihat core/outbox.py."""
    from core import outbox
    res = await outbox.dispatch_due()
    if res.get("pending") or res.get("dead"):
        logger.warning("outbox_dispatch: %s", res)


async def job_claim_sweeper() -> None:
    """L-33 / R2-08: selesaikan/lepas/alarm dokumen yang macet di status antara klaim. Lihat services/claim_sweeper.py."""
    from services.claim_sweeper import sweep
    res = await sweep()
    if res.get("finished") or res.get("released") or res.get("alerted"):
        logger.warning("claim_sweeper: %s", {k: v for k, v in res.items() if k != "items"})


async def job_data_invariants() -> None:
    """P1-9 / L-25: rekonsiliasi harian subledger vs GL + TB/JE seimbang; gagal → alarm Finance Lead."""
    from services.data_invariants import run_invariants
    res = await run_invariants(trigger="schedule")
    logger.info("data_invariants: %s (gagal: %s)", res["status"], res["failed"])


async def job_inventory_batch_expiry() -> None:
    """L-48 / ADR-0013: selaraskan batch = stok buku, tandai batch kedaluwarsa, peringatan hampir/sudah kedaluwarsa per
    toko (outbox notification.push). Lihat services/_inventory/batches.run_expiry_job."""
    from services._inventory.batches import run_expiry_job
    res = await run_expiry_job()
    if res.get("expired") or res.get("near") or res.get("synced_items"):
        logger.info("inventory_batch_expiry: %s", res)


async def job_data_retention() -> None:
    """AK6: satu job retensi untuk semua kebijakan di registri (`core/collections.py` RETENTION) — arsip log/audit/
    notifikasi/riwayat scheduler/sesi QA, hapus cache OCR & data AI sesuai `retention_days` kebijakan AI.
    Menggantikan job `ai_retention` (alias tetap diterima, lihat `_state.JOB_ALIASES`)."""
    from services.archival_service import JOB_MAX_SECONDS, run_archival
    res = await run_archival(max_seconds=JOB_MAX_SECONDS)
    moved = {n: {"arsip": r.get("archived", 0), "hapus": r.get("deleted", 0)}
             for n, r in res["summary"].items() if r.get("archived") or r.get("deleted")}
    if moved or res["more"]:
        logger.info("data_retention: %s%s", moved, " (masih ada sisa, lanjut run berikutnya)" if res["more"] else "")
    if res["errors"]:
        raise RuntimeError(f"retensi gagal untuk {sorted(res['errors'])}: {res['errors']}")


async def job_low_stock_digest() -> None:
    from services import inventory_matrix_service
    res = await inventory_matrix_service.low_stock()
    low, total = res["items"], res["total_below"]
    logger.info("low_stock_digest: %d items (%d critical)", total, res["critical"])
    if not total:
        return
    try:
        lines = [f"⚠️ {item.get('item_name', item.get('item_id', ''))} @ {item.get('outlet_name', '')}: "
                 f"stok {item.get('qty', 0)}" for item in low[:20]]
        msg = (f"📦 *Low Stock Digest* ({total} item: {res['critical']} habis, {res['low']} di bawah batas minimum)\n"
               + "\n".join(lines))
        if total > len(lines):
            msg += f"\n… dan {total - len(lines)} item lain, lihat Low Stock Alert."
        await _notify_ops(msg)
    except Exception as e:  # noqa: BLE001
        logger.warning("low_stock_digest telegram failed: %s", e)


async def job_ar_aging_alert() -> None:
    from services._ar import ar_aging
    aging = await ar_aging()
    overdue_90 = float(aging.get("buckets", {}).get("over_90", 0))
    if overdue_90 <= 0:
        return
    try:
        await _notify_ops(f"🚨 *AR Aging Alert*\nAR >90 hari: {rp(overdue_90)}")
    except Exception as e:  # noqa: BLE001
        logger.warning("ar_aging_alert telegram failed: %s", e)


async def job_sales_reminder() -> None:
    from core.db import get_db
    from datetime import timedelta
    from core.clock import today_local
    db = get_db()
    yesterday = (today_local() - timedelta(days=1)).isoformat()  # business date (WIB), not UTC
    outlets = await db.outlets.find({"deleted_at": None, "active": {"$ne": False}}).to_list(50)
    missing_outlets = []
    for o in outlets:
        from services import outlet_reads
        has_sales = await outlet_reads.get_sales(outlet=o["id"], on=yesterday)
        if not has_sales:
            missing_outlets.append(o.get("name", o["id"]))
    if not missing_outlets:
        return
    try:
        outlets_str = ", ".join(missing_outlets)
        await _notify_ops(f"⏰ *Sales Reminder*\nBelum ada daily sales untuk {yesterday}:\n{outlets_str}")
    except Exception as e:  # noqa: BLE001
        logger.warning("sales_reminder telegram failed: %s", e)


async def job_payroll_due_reminder() -> None:
    from core.clock import today_local as _today
    today_day = _today().day
    if today_day not in (20, 25):
        return
    period = _today().strftime("%Y-%m")
    from services._hr_payroll import reads as payroll_reads
    existing = await payroll_reads.count_cycles(period=period)
    if existing > 0:
        return
    try:
        await _notify_ops(f"💰 *Payroll Reminder*\nPayroll untuk {period} belum dibuat. Tanggal hari ini: {today_day}.")
    except Exception as e:  # noqa: BLE001
        logger.warning("payroll_due_reminder telegram failed: %s", e)


async def job_period_close_reminder() -> None:
    from datetime import timedelta
    from core.clock import today_local
    today = today_local()
    if today.day not in range(27, 32) and today.day not in (1, 2, 3):
        return
    try:
        from services._period import is_period_locked
        today_dt = today
        if today_dt.day <= 3:
            last_month = today_dt.replace(day=1) - timedelta(days=1)
            period = last_month.strftime("%Y-%m")
        else:
            period = today_dt.strftime("%Y-%m")
        info = await is_period_locked(period)
        if info.get("status") == "open":
            await _notify_ops(f"📅 *Period Close Reminder*\nPeriod {period} masih OPEN. Jangan lupa close setelah semua data diinput.")
    except Exception as e:  # noqa: BLE001
        logger.warning("period_close_reminder telegram failed: %s", e)


async def job_voucher_expiry_check() -> None:
    """L-55 / R2-18: tandai voucher kedaluwarsa setiap hari (voucher HR `vouchers` + voucher reward loyalty
    `redemptions`, lewat fungsi modul pemiliknya) — dulu hanya ditandai saat redeem dicoba — lalu kabari ops voucher
    yang kedaluwarsa ≤ 7 hari ke depan. Tanpa jurnal breakage (voucher gratis/tukar poin; lihat `expire_due_vouchers`)."""
    from core.db import get_db
    from core.clock import today_str
    from services import reward_service
    from services._hr.voucher import count_expiring_vouchers, expire_due_vouchers
    today = today_str()
    hr = await expire_due_vouchers(today=today)
    loyalty = await reward_service.expire_due_redemptions(get_db())
    if hr["expired"] or loyalty["expired"]:
        logger.info("voucher_expiry_check: %d voucher HR & %d voucher reward ditandai expired",
                    hr["expired"], loyalty["expired"])
    soon = await count_expiring_vouchers(today=today, days=7)
    if not soon:
        return
    try:
        await _notify_ops(f"🎫 *Voucher Expiry Alert*\n{soon} voucher kedaluwarsa dalam 7 hari.")
    except Exception as e:  # noqa: BLE001
        logger.warning("voucher_expiry_check telegram failed: %s", e)


async def job_service_charge_reminder() -> None:
    from core.clock import period_now
    from services._hr.service_charge import count_pending_service_charge
    period = period_now()
    pending = await count_pending_service_charge(period)
    if pending <= 0:
        return
    try:
        await _notify_ops(f"💼 *Service Charge Reminder*\n{pending} service charge {period} menunggu distribusi.")
    except Exception as e:  # noqa: BLE001
        logger.warning("service_charge_reminder telegram failed: %s", e)


async def job_held_money() -> None:
    """M-006: uang tunai belum disetor & uang kartu/QRIS belum masuk bank melewati batas hari → manajer toko + keuangan."""
    from services.held_money_service import run_held_money_job
    res = await run_held_money_job()
    if res["sent"]:
        logger.info("held_money: %s", res)


async def job_ops_heartbeat() -> None:
    """W1-SEC: heartbeat ke pemantau luar (HEALTHCHECK_PING_URL) — tidak melakukan apa pun bila kosong."""
    from services.ops_alerts import heartbeat
    res = await heartbeat()
    if res.get("configured") and not (res.get("db_ok") and res.get("pinged")):
        logger.warning("ops_heartbeat: %s", res)


async def job_flush_logs() -> None:
    """Persist buffered in-memory application logs into the log_entries collection."""
    from core.logging_config import get_db_sink
    written = await get_db_sink().flush_to_db()
    if written:
        logger.info("flush_logs: persisted %d log entries", written)


async def job_owner_digest() -> None:
    """CTL-04: daily owner digest (Telegram) for all active subscribers."""
    from services.owner_digest_service import send_digest_to_all_subscribers
    result = await send_digest_to_all_subscribers()
    logger.info("owner_digest: %s", result)


async def job_report_schedules() -> None:
    """CTL-05: run user-defined report schedules that are due this minute (WIB)."""
    from services.report_schedule_service import run_due_schedules
    await run_due_schedules()


async def job_cms_schedule_publish() -> dict:
    """DUP-01: publish CMS drafts whose publish_at has passed and retract items past unpublish_at.

    G6 (P3): status ditulis pemilik koleksi CMS (`services/cms/schedule.py`), bukan job ini."""
    from services.cms.schedule import publish_due
    out = await publish_due()
    logger.info("cms_schedule_publish: %s", out)
    return out
