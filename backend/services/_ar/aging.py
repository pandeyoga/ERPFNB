"""AR aging and reconciliation reports.

P3/F2 (ADR-0012): dijumlahkan dalam integer sen (`*_sen`, cermin lama bila belum dimigrasi) lalu dikirim sebagai rupiah —
buku pembantu piutang = akun kontrol GL persis (invarian `ar_vs_gl` tanpa toleransi)."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from core.db import get_db, serialize
from core.money import MoneyError, cents_to_float, read_cents, require_cents
from core.enums import ArStatus
from core.clock import today_local
from utils.mongo_regex import prefix_match

# Status invoice yang belum/tidak pernah dijurnal ke piutang (draft) atau sudah dibatalkan — dikecualikan dari subledger.
# SATU aturan untuk semua pembaca piutang (Finance Home, aging, rekonsiliasi, invarian `ar_vs_gl`): dulu aging &
# rekonsiliasi menghitung draft sehingga "Piutang" berbeda dari Finance Home dan dari akun kontrol GL.
SUBLEDGER_EXCLUDED_STATUSES = ArStatus.NOT_IN_SUBLEDGER  # L-40: ejaan `void` tidak pernah ditulis


def _subledger(**extra) -> dict:
    """Filter invoice yang menjadi piutang (lihat SUBLEDGER_EXCLUDED_STATUSES)."""
    return {"deleted_at": None, "status": {"$nin": list(SUBLEDGER_EXCLUDED_STATUSES)}, **extra}


async def outstanding_by_customer(customer_ids: list[str]) -> dict[str, int]:
    """Sisa tagihan (sen) per pelanggan — aturan `_subledger` yang sama dengan `aging_report().by_customer` (M-012)."""
    pipe = [{"$match": _subledger(customer_id={"$in": list(customer_ids)}, outstanding_sen={"$gt": 0})},
            {"$group": {"_id": "$customer_id", "sen": {"$sum": "$outstanding_sen"}}}]
    return {g["_id"]: require_cents(g["sen"]) async for g in get_db().ar_invoices.aggregate(pipe)}


async def ar_aging() -> dict:
    """AR Aging report bucketed: Current, 1-30d, 31-60d, 61-90d, >90d."""
    db = get_db()
    today = today_local()  # L-37: WIB
    buckets = {"current": 0, "1_30": 0, "31_60": 0, "61_90": 0, "over_90": 0}
    bucket_items: dict[str, list] = {k: [] for k in buckets}
    total_outstanding = 0

    async for inv in db.ar_invoices.find(_subledger()):
        outstanding = read_cents(inv, "outstanding")
        if outstanding <= 0:
            continue
        try:
            due = datetime.strptime(inv.get("due_date", str(today)), "%Y-%m-%d").date()
        except Exception:
            due = today
        days_overdue = (today - due).days
        item = {"id": inv["id"], "invoice_no": inv.get("invoice_no"), "customer_name": inv.get("customer_name"), "outstanding": cents_to_float(outstanding), "due_date": inv.get("due_date"), "days_overdue": days_overdue}
        total_outstanding += outstanding
        if days_overdue <= 0:
            buckets["current"] += outstanding
            bucket_items["current"].append(item)
        elif days_overdue <= 30:
            buckets["1_30"] += outstanding
            bucket_items["1_30"].append(item)
        elif days_overdue <= 60:
            buckets["31_60"] += outstanding
            bucket_items["31_60"].append(item)
        elif days_overdue <= 90:
            buckets["61_90"] += outstanding
            bucket_items["61_90"].append(item)
        else:
            buckets["over_90"] += outstanding
            bucket_items["over_90"].append(item)

    return {
        "as_of": str(today),
        "total_outstanding": cents_to_float(total_outstanding),
        "buckets": {k: cents_to_float(v) for k, v in buckets.items()},
        "items": bucket_items,
    }


async def aging_report(as_of: Optional[str] = None, customer_id: Optional[str] = None) -> dict:
    """AR Aging report with customer breakdown and optional as_of date."""
    db = get_db()
    if as_of:
        try:
            today = datetime.strptime(as_of, "%Y-%m-%d").date()
        except Exception:
            today = today_local()  # L-37: WIB
    else:
        today = today_local()  # L-37: WIB

    buckets = {"current": 0, "1_30": 0, "31_60": 0, "61_90": 0, "over_90": 0}
    bucket_labels = {"current": "Belum Jatuh Tempo", "1_30": "1-30 Hari", "31_60": "31-60 Hari", "61_90": "61-90 Hari", "over_90": ">90 Hari"}
    bucket_items: dict[str, list] = {k: [] for k in buckets}
    total_outstanding = 0
    by_customer: dict[str, dict] = {}

    async for inv in db.ar_invoices.find(_subledger(**({"customer_id": customer_id} if customer_id else {}))):
        outstanding = read_cents(inv, "outstanding")
        if outstanding <= 0:
            continue
        try:
            due = datetime.strptime(inv.get("due_date", str(today)), "%Y-%m-%d").date()
        except Exception:
            due = today
        days_overdue = (today - due).days
        item = {
            "id": inv["id"],
            "invoice_no": inv.get("invoice_no"),
            "customer_id": inv.get("customer_id"),
            "customer_name": inv.get("customer_name"),
            "outstanding": cents_to_float(outstanding),
            "due_date": inv.get("due_date"),
            "days_overdue": days_overdue,
        }
        total_outstanding += outstanding

        if days_overdue <= 0:
            key = "current"
        elif days_overdue <= 30:
            key = "1_30"
        elif days_overdue <= 60:
            key = "31_60"
        elif days_overdue <= 90:
            key = "61_90"
        else:
            key = "over_90"
        buckets[key] += outstanding
        bucket_items[key].append(item)

        cust_key = inv.get("customer_id") or inv.get("customer_name", "unknown")
        if cust_key not in by_customer:
            by_customer[cust_key] = {
                "customer_id": inv.get("customer_id"),
                "customer_name": inv.get("customer_name", ""),
                "total_outstanding": 0,
                "buckets": {k: 0 for k in buckets},
                "invoices": [],
            }
        by_customer[cust_key]["total_outstanding"] += outstanding
        by_customer[cust_key]["buckets"][key] += outstanding
        by_customer[cust_key]["invoices"].append(item)

    for c in by_customer.values():
        c["total_outstanding"] = cents_to_float(c["total_outstanding"])
        c["buckets"] = {k: cents_to_float(v) for k, v in c["buckets"].items()}
    return {
        "as_of": str(today),
        "total_outstanding": cents_to_float(total_outstanding),
        "buckets": {k: cents_to_float(v) for k, v in buckets.items()},
        "bucket_labels": bucket_labels,
        "items": bucket_items,
        "by_customer": sorted(by_customer.values(), key=lambda x: -x["total_outstanding"]),
    }


async def reconciliation_report(period: str) -> dict:
    """AR Reconciliation for a given YYYY-MM period."""
    db = get_db()

    async def _sum_outstanding_before(cutoff: str) -> int:
        total = 0
        async for inv in db.ar_invoices.find(_subledger(invoice_date={"$lt": cutoff + "-01"})):
            total += read_cents(inv, "outstanding")
        return total

    async def _sum_invoices_in_period(p: str) -> int:
        total = 0
        async for inv in db.ar_invoices.find(_subledger(period=p)):
            total += read_cents(inv, "total_amount")
        return total

    async def _sum_receipts_in_period(p: str) -> int:
        total = 0
        async for rec in db.ar_receipts.find({"receipt_date": prefix_match(p)}):
            total += read_cents(rec, "amount")
        return total

    opening = await _sum_outstanding_before(period)
    invoiced = await _sum_invoices_in_period(period)
    received = await _sum_receipts_in_period(period)
    closing = opening + invoiced - received

    return {
        "period": period,
        "opening_balance": cents_to_float(opening),
        "invoices_issued": cents_to_float(invoiced),
        "receipts_received": cents_to_float(received),
        "closing_balance": cents_to_float(closing),
    }


async def ar_subledger_balance() -> dict:
    """Saldo buku pembantu piutang = Σ `outstanding` invoice selain draft/cancelled/void (definisi sama dengan kueri
    produksi E-35 di scripts/audit_impact.py). Pembanding akun kontrol GL `ar_receivable` di job data_invariants
    (audit data 2026-12-12 P1-9 / L-25). Dibaca di Python agar `outstanding` bertipe string tetap terhitung."""
    total, n = 0, 0
    async for inv in get_db().ar_invoices.find(_subledger(), {"_id": 0, "outstanding": 1, "outstanding_sen": 1}):
        n += 1
        try:
            total += read_cents(inv, "outstanding")
        except (MoneyError, TypeError, ValueError):
            pass
    return {"balance": cents_to_float(total), "balance_sen": total, "documents": n}
