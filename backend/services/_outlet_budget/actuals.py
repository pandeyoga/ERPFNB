"""Actuals + pace computation (per-outlet, per-period)."""
from datetime import datetime
from fractions import Fraction

from core.money import HALF_UP, cents_to_float, read_cents, round_sen, to_cents
from services._outlet_budget._common import BUCKETS, _today, budget_total_sen, other_budget_sen
from services._outlet_budget.purchases import purchases_sen


def _sen(v) -> int:
    """Nominal rupiah keluaran `compute_actuals` (sudah tepat 2 desimal) → integer sen."""
    return to_cents(v or 0, rounding=HALF_UP)


async def compute_actuals(outlet_id: str, period_start: str, period_end: str) -> dict:
    """Terpakai toko ini pada `period_start`..`period_end` (inklusif): SEMUA pembelian, tiap belanja sekali (M-082,
    `purchases.purchases_sen`). Rupiah.

    → {kdo, fdo, bdo, other (permintaan lain & PO langsung), urgent (belanja mendadak), total, combined (= total), count}.
    """
    spent, count = await purchases_sen(outlet_id, period_start, period_end)
    total = cents_to_float(sum(spent.values()))
    return {**{k: cents_to_float(v) for k, v in spent.items()}, "total": total, "combined": total, "count": count}


def compute_pace(budget_doc: dict, actuals: dict) -> dict:
    """Compute pace metrics for UI.

    Returns dict with per-bucket pct_used, status (green|amber|red),
    days_elapsed/total, time_elapsed_pct, and run-rate projections.

    Mode-aware:
      - per_bucket: returns kdo/fdo/bdo cells + `other` (permintaan lain + belanja mendadak) + "combined".
      - combined:   returns a single "combined" cell (kdo/fdo/bdo cells still
                    present for visibility, but their `budget` will be 0 and pct=0).
    M-082: sel "combined" di kedua mode = batas total toko terhadap SEMUA pembelian, dan ikut menahan pengajuan.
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
    out["other"] = _cell(other_budget_sen(budget_doc), _sen(actuals.get("other", 0)) + _sen(actuals.get("urgent", 0)))
    out["combined"] = _cell(budget_total_sen(budget_doc), _sen(actuals.get("combined", actuals.get("total", 0))))
    limiting = ["combined"] if mode == "combined" else [*BUCKETS, "combined"]

    out["summary"] = {
        "days_elapsed": days_elapsed,
        "days_total": days_total,
        "time_elapsed_pct": round(time_elapsed * 100, 1),
        "days_remaining": max(0, (end - today).days),
        "period_start": str(start),
        "period_end": str(end),
        "alert_threshold_pct": threshold,
        "budget_mode": mode,
        "total_budget": out["combined"]["budget"],
        "total_actual": out["combined"]["actual"],
        # `any_red`/`any_amber` reflect the cells that ACTUALLY drive blocking:
        "any_red": any(out[b]["status"] == "red" for b in limiting),
        "any_amber": any(out[b]["status"] == "amber" for b in limiting),
    }
    return out
