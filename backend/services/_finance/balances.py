"""Balance aggregation helpers for Trial Balance and P&L."""
from __future__ import annotations

from core.db import get_db
from core.money import HALF_UP, MoneyError, cents_to_float, legacy_to_cents, read_cents, require_cents, to_cents
from services._finance.scope import coerce_scope


_BAL_KEYS = ("period_dr", "period_cr", "cumulative_dr", "cumulative_cr")


async def _aggregate_balance_sen(
    coa_ids: list[str],
    period: str,
    *,
    period_only: bool = False,
    outlet_id: str | None = None,
    scope=None,
    until: str | None = None,
    since: str | None = None,
) -> dict[str, dict]:
    """Aggregate journal line totals by COA dalam integer sen (P3/F1 `$sum` `lines.*_sen`; F7a: penjumlahan di Python
    juga dalam sen, ADR-0012). Returns {coa_id: {period_dr, period_cr, cumulative_dr, cumulative_cr}} (int sen).
    `until` (YYYY-MM-DD, ikut dihitung) = hanya jurnal bertanggal s.d. hari itu (pembanding bulan berjalan, M-023);
    `since` = mulai tanggal itu, sehingga `cumulative_*` = Σ rentang since..until (lihat `reports.profit_loss_between`)."""
    db = get_db()
    result: dict[str, dict] = {coa_id: dict.fromkeys(_BAL_KEYS, 0) for coa_id in coa_ids}
    dates = {**({"$gte": since} if since else {}), **({"$lte": until} if until else {})}

    pipeline = [
        {"$match": {"deleted_at": None, "status": "posted", "period": {"$lte": period},
                    **({"entry_date": dates} if dates else {})}},
        {"$unwind": "$lines"},
        {"$match": {"lines.coa_id": {"$in": coa_ids}}},
        {"$match": coerce_scope(scope, outlet_id).line_match()},
        {"$group": {
            "_id": {"coa_id": "$lines.coa_id", "is_current": {"$eq": ["$period", period]}},
            "dr": {"$sum": "$lines.dr_sen"},     # P3/F1 (ADR-0012): Σ integer sen
            "cr": {"$sum": "$lines.cr_sen"},
        }},
    ]
    async for row in db.journal_entries.aggregate(pipeline):
        coa_id = row["_id"]["coa_id"]
        is_current = row["_id"]["is_current"]
        b = result.setdefault(coa_id, dict.fromkeys(_BAL_KEYS, 0))
        dr, cr = require_cents(row["dr"]), require_cents(row["cr"])
        b["cumulative_dr"] += dr
        b["cumulative_cr"] += cr
        if is_current:
            b["period_dr"] += dr
            b["period_cr"] += cr
    return result


async def _aggregate_balance(
    coa_ids: list[str],
    period: str,
    *,
    period_only: bool = False,
    outlet_id: str | None = None,
    scope=None,
) -> dict[str, dict]:
    """Aggregate journal line totals by COA (rupiah, turunan `_aggregate_balance_sen`).
    Returns {coa_id: {period_dr, period_cr, cumulative_dr, cumulative_cr}}
    """
    sen = await _aggregate_balance_sen(coa_ids, period, period_only=period_only, outlet_id=outlet_id, scope=scope)
    return {coa_id: {k: cents_to_float(v) for k, v in b.items()} for coa_id, b in sen.items()}


def is_debit_normal(normal_balance: str | None) -> bool:
    """SSOT-17: normalise 'Dr'/'debit'/'D' vs 'Cr'/'credit'/'C'. Default debit."""
    return not (normal_balance or "d").strip().lower().startswith("c")


def _prev_period(period: str) -> str:
    """Return the preceding YYYY-MM period."""
    try:
        y, m = period.split("-")
        y_i, m_i = int(y), int(m)
        if m_i == 1:
            return f"{y_i - 1:04d}-12"
        return f"{y_i:04d}-{m_i - 1:02d}"
    except Exception:  # noqa: BLE001
        return period


# ── Invarian buku besar (data_invariants, audit data 2026-12-12 P1-9 / L-25; definisi = KTR-JE-SEIMBANG) ───────
async def gl_net(coa_ids: list[str]) -> float:
    """Saldo Dr − Cr seluruh jurnal posted untuk akun `coa_ids` (semua periode) — sisi GL rekonsiliasi subledger."""
    if not coa_ids:
        return 0.0
    bal = await _aggregate_balance_sen(list(coa_ids), "9999-12")
    return cents_to_float(sum(b["cumulative_dr"] - b["cumulative_cr"] for b in bal.values()))   # F7a: Σ sen


async def unbalanced_journals(*, tolerance: float = 0.0, sample: int = 5, db=None) -> dict:
    """KTR-JE-SEIMBANG: jurnal posted yang Σ Dr baris ≠ Σ Cr baris atau kurang dari 2 baris (dipindai di Python, bukan
    `$sum` yang mengabaikan nilai teks). P3/F1 (ADR-0012): dihitung dalam integer sen (`lines.*_sen`, atau cermin lama
    bila belum dimigrasi — mis. cadangan lama yang dipulihkan); toleransi bawaan 0 sen; nilai tak terbaca atau cermin
    rupiah ≠ sen (dokumen rusak/diubah di luar aplikasi) = tak seimbang.
    `db`: database lain (mis. hasil latihan pulih, P1-14 `backup_service.verify_database`); bawaan database aktif."""
    def sen(lines: list, side: str):
        try:
            vals = [(read_cents(ln, side), legacy_to_cents(ln.get(side))) for ln in lines]
        except (MoneyError, AttributeError):
            return None
        return None if any(m is not None and m != c for c, m in vals) else sum(c for c, _ in vals)
    tol = to_cents(tolerance, rounding=HALF_UP)
    n = bad = diff_total = 0
    examples: list[str] = []
    async for je in (db if db is not None else get_db()).journal_entries.find({"deleted_at": None, "status": "posted"}, {
            "_id": 0, "id": 1, "doc_no": 1, "lines.dr": 1, "lines.cr": 1, "lines.dr_sen": 1, "lines.cr_sen": 1}):
        n += 1
        lines = je.get("lines") or []
        dr, cr = sen(lines, "dr"), sen(lines, "cr")
        diff = abs(dr - cr) if dr is not None and cr is not None else None
        if diff is None or diff > tol or len(lines) < 2:
            bad += 1
            diff_total += diff or 0
            if len(examples) < sample:
                examples.append(je.get("doc_no") or je.get("id"))
    return {"journals": n, "unbalanced": bad, "diff_total": cents_to_float(diff_total), "examples": examples}


async def journal_total_by_source(source_type: str) -> dict:
    """Σ Dr jurnal posted hidup ber-`source_type` (mis. `fixed_asset_dep`) — sisi GL rekonsiliasi register."""
    rows = await get_db().journal_entries.aggregate([
        {"$match": {"deleted_at": None, "status": "posted", "source_type": source_type}},
        {"$unwind": "$lines"},
        {"$group": {"_id": None, "dr": {"$sum": "$lines.dr_sen"}, "ids": {"$addToSet": "$id"}}},
    ]).to_list(1)
    r = rows[0] if rows else {"dr": 0, "ids": []}
    return {"amount": cents_to_float(r.get("dr") or 0), "journals": len(r.get("ids") or [])}
