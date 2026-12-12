"""Balance aggregation helpers for Trial Balance and P&L."""
from __future__ import annotations

from core.db import get_db
from services._finance.scope import coerce_scope


async def _aggregate_balance(
    coa_ids: list[str],
    period: str,
    *,
    period_only: bool = False,
    outlet_id: str | None = None,
    scope=None,
) -> dict[str, dict]:
    """Aggregate journal line totals by COA.
    Returns {coa_id: {period_dr, period_cr, cumulative_dr, cumulative_cr}}
    """
    db = get_db()
    result: dict[str, dict] = {coa_id: {"period_dr": 0.0, "period_cr": 0.0, "cumulative_dr": 0.0, "cumulative_cr": 0.0} for coa_id in coa_ids}

    pipeline = [
        {"$match": {"deleted_at": None, "status": "posted", "period": {"$lte": period}}},
        {"$unwind": "$lines"},
        {"$match": {"lines.coa_id": {"$in": coa_ids}}},
        {"$match": coerce_scope(scope, outlet_id).line_match()},
        {"$group": {
            "_id": {"coa_id": "$lines.coa_id", "is_current": {"$eq": ["$period", period]}},
            "dr": {"$sum": "$lines.dr"},
            "cr": {"$sum": "$lines.cr"},
        }},
    ]
    async for row in db.journal_entries.aggregate(pipeline):
        coa_id = row["_id"]["coa_id"]
        is_current = row["_id"]["is_current"]
        if coa_id not in result:
            result[coa_id] = {"period_dr": 0.0, "period_cr": 0.0, "cumulative_dr": 0.0, "cumulative_cr": 0.0}
        result[coa_id]["cumulative_dr"] += float(row["dr"])
        result[coa_id]["cumulative_cr"] += float(row["cr"])
        if is_current:
            result[coa_id]["period_dr"] += float(row["dr"])
            result[coa_id]["period_cr"] += float(row["cr"])
    return result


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
    bal = await _aggregate_balance(list(coa_ids), "9999-12")
    return round(sum(b["cumulative_dr"] - b["cumulative_cr"] for b in bal.values()), 2)


async def unbalanced_journals(*, tolerance: float = 0.01, sample: int = 5, db=None) -> dict:
    """KTR-JE-SEIMBANG: jurnal posted yang Σ Dr baris ≠ Σ Cr baris atau kurang dari 2 baris (dipindai di Python agar
    nilai string/None terbaca sama seperti `$convert` audit_impact, bukan diabaikan `$sum`).
    `db`: database lain (mis. hasil latihan pulih, P1-14 `backup_service.verify_database`); bawaan database aktif."""
    def num(v) -> float:
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0
    n = bad = 0
    diff_total = 0.0
    examples: list[str] = []
    async for je in (db if db is not None else get_db()).journal_entries.find({"deleted_at": None, "status": "posted"},
                                                  {"_id": 0, "id": 1, "doc_no": 1, "lines.dr": 1, "lines.cr": 1}):
        n += 1
        lines = je.get("lines") or []
        diff = abs(sum(num(ln.get("dr")) for ln in lines) - sum(num(ln.get("cr")) for ln in lines))
        if diff > tolerance or len(lines) < 2:
            bad += 1
            diff_total += diff
            if len(examples) < sample:
                examples.append(je.get("doc_no") or je.get("id"))
    return {"journals": n, "unbalanced": bad, "diff_total": round(diff_total, 2), "examples": examples}


async def journal_total_by_source(source_type: str) -> dict:
    """Σ Dr jurnal posted hidup ber-`source_type` (mis. `fixed_asset_dep`) — sisi GL rekonsiliasi register."""
    rows = await get_db().journal_entries.aggregate([
        {"$match": {"deleted_at": None, "status": "posted", "source_type": source_type}},
        {"$unwind": "$lines"},
        {"$group": {"_id": None, "dr": {"$sum": "$lines.dr"}, "ids": {"$addToSet": "$id"}}},
    ]).to_list(1)
    r = rows[0] if rows else {"dr": 0, "ids": []}
    return {"amount": round(float(r.get("dr") or 0), 2), "journals": len(r.get("ids") or [])}
