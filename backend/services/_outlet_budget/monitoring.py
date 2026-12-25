"""Multi-outlet aggregation for Executive dashboards (overview + heatmap).

P3/F6 (ADR-0012): anggaran dibaca dalam sen (`read_cents`) dan dijumlah sebagai int; keluaran tetap rupiah.
P3/F7a: realisasi (`compute_actuals`, estimasi PR dibulatkan sekali ke sen) juga dijumlah sebagai int sen."""
from typing import Optional

from core.money import HALF_UP, cents_to_float, read_cents, to_cents
from services._outlet_budget._common import get_db, other_budget_sen, serialize
from services._outlet_budget.actuals import compute_actuals, compute_pace
from services._outlet_budget.purchases import SPENT_KEYS


async def monitor_overview(
    *, period_type: str, period_key: str,
    brand_id: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None,
) -> dict:
    """Aggregate budget vs actual across all outlets in a period. `outlet_ids` = lingkup pemanggil (None = Group)."""
    db = get_db()
    q: dict = {
        "period_type": period_type, "period_key": period_key,
        "deleted_at": None, "status": "active",
    }
    if brand_id:
        q["brand_id"] = brand_id
    if outlet_ids is not None:  # P1-16
        q["outlet_id"] = {"$in": list(outlet_ids)}
    docs = await db.outlet_budgets.find(q).to_list(None)
    items = []
    budget_sen = {"kdo": 0, "fdo": 0, "bdo": 0, "other": 0, "combined": 0, "total": 0}
    actual_sen = {f"actual_{k}": 0 for k in (*SPENT_KEYS, "total")}
    totals = {"per_bucket_count": 0, "combined_count": 0}
    for d in docs:
        actuals = await compute_actuals(d["outlet_id"], d["period_start"], d["period_end"])
        pace = compute_pace(serialize(d), actuals)
        items.append({**serialize(d), "actuals": actuals, "pace": pace})
        mode = (d.get("budget_mode") or "per_bucket").lower()
        if mode == "combined":
            budget_sen["combined"] += read_cents(d, "combined_budget")
            budget_sen["total"] += read_cents(d, "combined_budget")
            totals["combined_count"] += 1
        else:
            budget_sen["kdo"] += read_cents(d, "kdo_budget")
            budget_sen["fdo"] += read_cents(d, "fdo_budget")
            budget_sen["bdo"] += read_cents(d, "bdo_budget")
            budget_sen["other"] += other_budget_sen(d)
            budget_sen["total"] += read_cents(d, "total_budget")
            totals["per_bucket_count"] += 1
        for k in (*SPENT_KEYS, "total"):
            actual_sen[f"actual_{k}"] += to_cents(actuals.get(k, 0) or 0, rounding=HALF_UP)
    over_count = sum(1 for it in items if it.get("pace", {}).get("summary", {}).get("any_red"))
    warn_count = sum(1 for it in items if it.get("pace", {}).get("summary", {}).get("any_amber"))
    return {
        "period_type": period_type, "period_key": period_key,
        "items": items,
        "totals": {**{k: cents_to_float(v) for k, v in budget_sen.items()},
                   **{k: cents_to_float(v) for k, v in actual_sen.items()},
                   **{k: round(v, 2) for k, v in totals.items()}},
        "over_budget_count": over_count,
        "warning_count": warn_count,
        "total_outlets": len(items),
    }


async def heatmap(
    *, period_type: str, period_keys: list[str],
    outlet_ids: Optional[list[str]] = None,
) -> dict:
    """Heatmap data: outlet x period x pct_used."""
    db = get_db()
    q: dict = {
        "period_type": period_type, "period_key": {"$in": period_keys},
        "deleted_at": None, "status": "active",
    }
    if outlet_ids:
        q["outlet_id"] = {"$in": outlet_ids}
    docs = await db.outlet_budgets.find(q).to_list(None)
    matrix: dict = {}
    for d in docs:
        actuals = await compute_actuals(d["outlet_id"], d["period_start"], d["period_end"])
        pace = compute_pace(serialize(d), actuals)
        cell_key = d["outlet_id"]
        if cell_key not in matrix:
            matrix[cell_key] = {}
        # Overall pct_used (total)
        total_budget = cents_to_float(read_cents(d, "total_budget"))
        total_actual = cents_to_float(to_cents(actuals.get("total", 0) or 0, rounding=HALF_UP))
        pct = (total_actual / total_budget * 100.0) if total_budget > 0 else 0.0
        any_red = pace.get("summary", {}).get("any_red", False) if pace else False
        any_amber = pace.get("summary", {}).get("any_amber", False) if pace else False
        status = "red" if any_red else ("amber" if any_amber else "green")
        matrix[cell_key][d["period_key"]] = {
            "pct": round(pct, 1),
            "status": status,
            "budget": total_budget,
            "actual": total_actual,
            "budget_id": d["id"],
        }
    return {"matrix": matrix, "period_keys": period_keys}
