"""Bacaan buku besar & hutang untuk modul lain — jurnal (`journal_entries`) dan AP subledger (`ap_ledgers`).

"Satu angka, satu fungsi" (audit skema 11 Des 2026, AK1–AK3; `tests/collection_access_baseline.json`): dashboard,
laporan, AI, anomali & tutup buku memanggil fungsi di sini dengan kriteria bertipe; nama field (`entry_date`,
`period`, `balance_sen`, `due_date`, `gr_id`) & dokumen terhapus diurus modul pemilik. Penulis tetap `_journal/`,
`_finance/`, `procurement_service` dll. Uang dibaca dari sen (ADR-0012/ADR-0015; `core/money_guard` menghidrasi cermin).
"""
from __future__ import annotations

from typing import Any, Optional

from core.clock import today_str
from core.db import get_db
from core.enums import ApStatus, JournalStatus
from core.money import read_cents
from utils.query_parts import put, put_not, put_range


async def _page(cur, sort: Optional[list], limit: int) -> list[dict]:
    if sort:
        cur = cur.sort(sort)
    if limit:
        cur = cur.limit(limit)
    return await cur.to_list(limit or None)


# ───────────────────────────── jurnal ─────────────────────────────

def _je_q(*, status: Any = None, period: Any = None, source_type: Any = None, ref_source: Optional[str] = None,
          on=None, date_from=None, date_to=None, date_before=None, extra: Optional[dict] = None) -> dict:
    """Filter jurnal non-hapus. Tanggal = `entry_date`; `ref_source` = `reference.source` (mis. accrual).
    `extra` = kriteria tambahan dari fungsi lain di berkas ini."""
    q: dict = {"deleted_at": None, **(extra or {})}
    put(q, "status", status)
    put(q, "period", period)
    put(q, "source_type", source_type)
    put(q, "reference.source", ref_source)
    return put_range(q, "entry_date", on=on, gte=date_from, lte=date_to, lt=date_before)


async def find_journals(*, projection: Optional[dict] = None, sort: Optional[list] = None, limit: int = 0,
                        **crit) -> list[dict]:
    return await _page(get_db().journal_entries.find(_je_q(**crit), projection), sort, limit)


async def find_posted_journals(**kw) -> list[dict]:
    """Jurnal berstatus posted (lihat `find_journals`)."""
    return await find_journals(status=JournalStatus.POSTED, **kw)


async def direct_recon_total_sen(user_id: str, *, since: str) -> int:
    """Σ jurnal rekonsiliasi bank (aturan & Analisis AI) yang dibukukan LANGSUNG oleh satu orang sejak `since` (ISO UTC) —
    tanpa jurnal yang sudah diperiksa orang kedua (`manual_request_id`) dan yang sudah dibalik."""
    from core.money import read_cents
    rows = await find_posted_journals(projection={"_id": 0, "total_dr": 1, "total_dr_sen": 1}, extra={
        "posted_by": user_id, "posted_at": {"$gte": since}, "manual_request_id": None, "reversed": {"$ne": True},
        "$or": [{"source_type": "bank_rule"}, {"source_type": "manual", "reference.source": "bank_recon"}]})
    return sum(read_cents(r, "total_dr") for r in rows)


async def count_journals(**crit) -> int:
    return await get_db().journal_entries.count_documents(_je_q(**crit))


async def find_receipt_journal(*, image_hash: Optional[str] = None, vendor_ci: Optional[dict] = None,
                               receipt_no: Optional[str] = None, total: Optional[float] = None,
                               date: Optional[str] = None) -> Optional[dict]:
    """Jurnal struk yang sudah dibukukan (tidak dibalik) — cek duplikat struk → jurnal (`ai_finance/receipts`).
    `vendor_ci` = filter regex `reference.vendor` tanpa beda huruf (`utils.mongo_regex.exact_ci`)."""
    q: dict = {"deleted_at": None, "reversed": {"$ne": True}}
    put(q, "reference.image_hash", image_hash)
    if vendor_ci is not None:
        q["reference.vendor"] = vendor_ci
    put(q, "reference.receipt_no", receipt_no)
    put(q, "reference.total", total)
    put(q, "reference.date", date)
    return await get_db().journal_entries.find_one(q, {"doc_no": 1})


# ───────────────────────────── AP subledger ─────────────────────────────

def _ap_q(*, status: Any = None, status_not: Any = None, outstanding: bool = False, vendor: Any = None,
          outlet: Any = None, gr: Any = None, has_gr: bool = False, no_gr: bool = False, due_to: Optional[str] = None,
          invoice_from: Optional[str] = None, invoice_to: Optional[str] = None, open_balance: bool = False, has_payments: bool = False) -> dict:
    """Filter ap_ledgers non-hapus. `outstanding` = status belum lunas (`ApStatus.OUTSTANDING`); `open_balance` = saldo
    sen > 0; `due_to` = jatuh tempo ≤ tanggal; `gr` = GR sumber (nilai/list); `has_gr`/`no_gr` = ada/tanpa GR."""
    q: dict = {"deleted_at": None}
    put(q, "status", list(ApStatus.OUTSTANDING) if outstanding else status)
    put_not(q, "status", status_not)
    put(q, "vendor_id", vendor)
    put(q, "outlet_id", outlet)
    if gr is not None:
        put(q, "gr_id", gr)
    elif has_gr:
        q["gr_id"] = {"$ne": None}
    elif no_gr:
        q["gr_id"] = {"$in": [None, ""]}
    put_range(q, "due_date", lte=due_to)
    put_range(q, "invoice_date", gte=invoice_from, lte=invoice_to)
    if open_balance:
        q["balance_sen"] = {"$gt": 0}
    if has_payments:
        q["payments.0"] = {"$exists": True}
    return q


async def find_ap(*, projection: Optional[dict] = None, sort: Optional[list] = None, limit: int = 0,
                  **crit) -> list[dict]:
    return await _page(get_db().ap_ledgers.find(_ap_q(**crit), projection), sort, limit)


async def ap_open_balance_sen(*, outlet: Any = None) -> int:
    """Σ saldo hutang terbuka (sen) — eksposur AP (sumber sama dengan AP aging, SSOT-03)."""
    rows = await get_db().ap_ledgers.aggregate([
        {"$match": _ap_q(outlet=outlet, open_balance=True)},
        {"$group": {"_id": None, "t": {"$sum": "$balance_sen"}}},
    ]).to_list(1)
    return int(rows[0]["t"]) if rows else 0


async def ap_balances_as_of_sen(days: list[str], *, outlet: Any = None) -> dict[str, int]:
    """Posisi hutang (sen) pada akhir tiap tanggal `YYYY-MM-DD` di `days`. Hari ini dan sesudahnya = saldo terbuka resmi
    (`ap_open_balance_sen`, sama dengan AP Aging). Tanggal lampau = invoice bertanggal s.d. hari itu, dengan pembayaran
    sesudahnya dikembalikan ke saldo (debit note tidak bertanggal di buku pembantu, jadi dianggap sudah berlaku)."""
    now = today_str()
    past = [d for d in days if d < now]
    out = dict.fromkeys(days, 0)
    if len(past) < len(days):
        out.update(dict.fromkeys((d for d in days if d >= now), await ap_open_balance_sen(outlet=outlet)))
    if past:
        for ap in await find_ap(outlet=outlet, invoice_to=max(past), projection={
                "_id": 0, "invoice_date": 1, "balance_sen": 1, "payments.amount_sen": 1, "payments.payment_date": 1}):
            for d in past:
                out[d] += ap_balance_on_sen(ap, d)
    return out


def ap_balance_on_sen(ap: dict, day: str) -> int:
    """Sisa satu hutang (sen) pada akhir tanggal lampau `day`: 0 bila invoice-nya belum ada, dan pembayaran sesudah tanggal
    itu dikembalikan ke saldo. Dipakai posisi hutang di atas dan AP Aging "Per tanggal"."""
    if (ap.get("invoice_date") or "")[:10] > day:
        return 0
    return read_cents(ap, "balance") + sum(read_cents(p, "amount") for p in ap.get("payments") or []
                                           if (p.get("payment_date") or "")[:10] > day)
