"""Actuals + pace computation (per-outlet, per-period)."""
from datetime import datetime
from fractions import Fraction

from core.money import HALF_UP, cents_to_float, read_cents, round_sen, to_cents
from services._outlet_budget._common import get_db, BUCKETS, _today, pr_estimate_sen
from services._procurement.pr_progress import committed_lines


def _sen(v) -> int:
    """Nominal rupiah keluaran `compute_actuals` (sudah tepat 2 desimal) → integer sen."""
    return to_cents(v or 0, rounding=HALF_UP)


async def compute_actuals(outlet_id: str, period_start: str, period_end: str) -> dict:
    """Sum approved PR amounts in (period_start, period_end] grouped by source bucket.

    Statuses counted as "committed" spending:
      - approved
      - awaiting_approval (pending but already submitted — reserves budget)
      - converted_to_po

    Draft & rejected are excluded.

    Returns:
        {
          "kdo": <float>, "fdo": <float>, "bdo": <float>,
          "combined": <float>,   # alias for total of KDO+FDO+BDO (used in combined mode)
          "total": <float>, "count": <int>,
        }
    """
    db = get_db()
    q = {
        "outlet_id": outlet_id,
        "deleted_at": None,
        "source": {"$in": list(BUCKETS)},
        "status": {"$in": ["submitted", "awaiting_approval", "approved", "converted", "converted_to_po"]},  # CTL-06/SSOT-19
        "request_date": {"$gte": period_start, "$lte": period_end},
    }
    # ADR-0012: estimasi per PR dalam integer sen (SSOT-07 `pr_estimate_sen`), Σ per bucket eksak; keluaran rupiah
    sen = {"kdo": 0, "fdo": 0, "bdo": 0, "total": 0}
    count = 0
    async for pr in db.purchase_requests.find(q):
        total = pr_estimate_sen(committed_lines(pr))
        bucket = pr.get("source", "")
        if bucket in sen:
            sen[bucket] += total
            sen["total"] += total
            count += 1
    out = {k: cents_to_float(v) for k, v in sen.items()}
    out["count"] = count
    # Combined alias = total of all 3 buckets
    out["combined"] = out["total"]
    return out


def compute_pace(budget_doc: dict, actuals: dict) -> dict:
    """Compute pace metrics for UI.

    Returns dict with per-bucket pct_used, status (green|amber|red),
    days_elapsed/total, time_elapsed_pct, and run-rate projections.

    Mode-aware:
      - per_bucket: returns kdo/fdo/bdo cells + a synthesized "total_combined" cell.
      - combined:   returns a single "combined" cell (kdo/fdo/bdo cells still
                    present for visibility, but their `budget` will be 0 and pct=0).
    """
    try:
        start = datetime.strptime(budget_doc["period_start"], "%Y-%m-%d").date()
        end = datetime.strptime(budget_doc["period_end"], "%Y-%m-%d").date()
    except Exception:
        return {}
    today = _today()
    if today < start:
        time_elapsed = 0.0
        days_elapsed = 0
    elif today > end:
        time_elapsed = 1.0
        days_elapsed = (end - start).days + 1
    else:
        days_elapsed = (today - start).days + 1
        days_total = max(1, (end - start).days + 1)
        time_elapsed = days_elapsed / days_total
    days_total = max(1, (end - start).days + 1)

    threshold = float(budget_doc.get("alert_threshold_pct", 80.0))
    mode = (budget_doc.get("budget_mode") or "per_bucket").lower()

    # Proyeksi akhir periode = realisasi ÷ porsi waktu berjalan, eksak (pecahan hari) lalu dibulatkan sekali ke sen
    if today < start:
        elapsed = Fraction(0)
    elif today > end:
        elapsed = Fraction(1)
    else:
        elapsed = Fraction(days_elapsed, days_total)

    def _cell(budget_c: int, actual_c: int) -> dict:
        """Satu sel anggaran vs realisasi — nominal integer sen (ADR-0012), persentase dari rasio sen."""
        pct = (actual_c / budget_c * 100.0) if budget_c > 0 else 0.0
        remaining = max(0, budget_c - actual_c)
        if pct >= 100:
            status = "red"
        elif pct >= threshold:
            status = "amber"
        else:
            status = "green"
        projected = Fraction(actual_c) / elapsed if elapsed > 0 else Fraction(0)
        projected_pct = float(projected / budget_c * 100) if budget_c > 0 else 0.0  # money-ok: persentase (rasio proyeksi/anggaran)
        return {
            "budget": cents_to_float(budget_c),
            "actual": cents_to_float(actual_c),
            "remaining": cents_to_float(remaining),
            "pct_used": round(pct, 1),
            "status": status,
            "projected_eop": cents_to_float(round_sen(projected)),
            "projected_pct": round(projected_pct, 1),
        }

    out = {b: _cell(read_cents(budget_doc, f"{b}_budget"), _sen(actuals.get(b, 0))) for b in BUCKETS}
    # Always provide a "combined" cell for UI:
    # - In combined mode, this is the authoritative cell (driven by combined_budget vs total actual)
    # - In per_bucket mode, this is informational (sum of bucket budgets vs sum of actuals)
    if mode == "combined":
        combined_budget = read_cents(budget_doc, "combined_budget")
    else:
        combined_budget = sum(read_cents(budget_doc, f"{b}_budget") for b in BUCKETS)
    combined_actual = _sen(actuals.get("combined", actuals.get("total", 0)))
    out["combined"] = _cell(combined_budget, combined_actual)

    out["summary"] = {
        "days_elapsed": days_elapsed,
        "days_total": days_total,
        "time_elapsed_pct": round(time_elapsed * 100, 1),
        "days_remaining": max(0, (end - today).days),
        "period_start": str(start),
        "period_end": str(end),
        "alert_threshold_pct": threshold,
        "budget_mode": mode,
        "total_budget": cents_to_float(
            combined_budget if mode == "combined"
            else sum(read_cents(budget_doc, f"{b}_budget") for b in BUCKETS)
        ),
        "total_actual": cents_to_float(
            combined_actual if mode == "combined"
            else sum(_sen(actuals.get(b, 0)) for b in BUCKETS)
        ),
        # `any_red`/`any_amber` reflect the cells that ACTUALLY drive blocking:
        "any_red": (
            out["combined"]["status"] == "red" if mode == "combined"
            else any(out[b]["status"] == "red" for b in BUCKETS)
        ),
        "any_amber": (
            out["combined"]["status"] == "amber" if mode == "combined"
            else any(out[b]["status"] == "amber" for b in BUCKETS)
        ),
    }
    return out
