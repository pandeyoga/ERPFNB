"""PR hook — check budget compliance before PR creation.

P3/F6 (ADR-0012): anggaran dibaca dalam sen (`read_cents`) lalu dicerminkan ke rupiah.
P3/F7a: total PR (`pr_estimate_sen`, dijumlah eksak lalu dibulatkan sekali), realisasi, sisa & kekurangan dihitung dan
dibandingkan dalam integer sen; keluaran tetap rupiah."""
from core.money import HALF_UP, cents_to_float, read_cents, to_cents
from services._inventory.units import convert_price, load_items
from services._outlet_budget._common import get_db, serialize, BUCKETS, _today, pr_estimate_sen, pr_line_price
from services._outlet_budget.actuals import compute_actuals
from services._outlet_budget.lookup import find_active_budget
from utils.rupiah import rp


async def check_pr_against_budget(pr_payload: dict) -> dict:
    """Inspect a draft PR payload and return budget compliance verdict.

    Returns:
      {
        ok: bool,
        block: bool,  # if True → should reject PR submit
        reason: str?,
        bucket: "kdo|fdo|bdo",
        pr_total: float,
        budget: {kdo,fdo,bdo,...} or None,
        actuals: ... or None,
        remaining: float?,
        budget_id: str?
      }
    """
    source = pr_payload.get("source", "").lower()
    if source not in BUCKETS:
        # Not a cost-controlled PR (urgent_purchase, manual, etc.)
        return {"ok": True, "block": False, "applicable": False, "bucket": source}
    outlet_id = pr_payload.get("outlet_id")
    if not outlet_id:
        return {"ok": False, "block": True, "applicable": True, "bucket": source,
                "reason": "outlet_id missing"}

    db = get_db()
    lines = pr_payload.get("lines", []) or []

    # B9 fix: batch-lookup market_list_prices for all items missing unit_cost (was N+1)
    no_cost_item_ids = list({ln["item_id"] for ln in lines if pr_line_price(ln) == 0 and ln.get("item_id")})
    ml_price_map: dict[str, dict] = {}
    if no_cost_item_ids:
        # Aggregate latest ref_price per item_id (most recent created_at)
        ml_pipeline = [
            {"$match": {"item_id": {"$in": no_cost_item_ids}, "deleted_at": None}},
            {"$sort": {"created_at": -1}},
            {"$group": {"_id": "$item_id", "ref_price": {"$first": "$ref_price"}, "unit": {"$first": "$unit"}}},
        ]
        async for row in db.market_list_prices.aggregate(ml_pipeline):
            ml_price_map[row["_id"]] = row
    items = await load_items(ml_price_map)

    def reference_price(ln: dict) -> float:
        """Harga acuan terakhir, dikonversi ke satuan baris (acuan per kg untuk pesanan gram dulu dihitung 1.000×)."""
        ref = ml_price_map.get(ln.get("item_id") or "") or {}
        return convert_price(items.get(ln.get("item_id")), ref.get("ref_price") or 0, ref.get("unit"), ln.get("unit")) or 0.0

    # SSOT-07: harga baris (unit_cost / est_cost), cadangan harga acuan market list; Σ eksak → sen sekali
    pr_total_c = pr_estimate_sen(lines, fallback_price=reference_price)
    pr_total = cents_to_float(pr_total_c)

    # Use request_date to find the right active budget; fall back to today
    on_date = pr_payload.get("request_date") or _today().strftime("%Y-%m-%d")

    # Prefer monthly budget for spend (broader window); fall back to weekly
    budget = await find_active_budget(outlet_id, on_date=on_date, period_type="monthly")
    period_type = "monthly"
    if not budget:
        budget = await find_active_budget(outlet_id, on_date=on_date, period_type="weekly")
        period_type = "weekly" if budget else "monthly"

    if not budget:
        return {
            "ok": False, "block": True, "applicable": True,
            "bucket": source, "pr_total": pr_total,
            "reason": "NO_BUDGET",
            "message": f"Belum ada Outlet Operational Budget aktif untuk outlet ini. Hubungi Executive untuk set budget {source.upper()}.",
        }

    actuals = await compute_actuals(outlet_id, budget["period_start"], budget["period_end"])
    mode = (budget.get("budget_mode") or "per_bucket").lower()

    if mode == "combined":
        # Single pool — total of all KDO+FDO+BDO actuals against combined_budget
        pool_budget_c = read_cents(budget, "combined_budget")
        pool_used_c = to_cents(actuals.get("combined", actuals.get("total", 0)) or 0, rounding=HALF_UP)
        remaining_c = pool_budget_c - pool_used_c
        remaining = cents_to_float(remaining_c)

        if pool_budget_c <= 0:
            return {
                "ok": False, "block": True, "applicable": True,
                "bucket": source, "effective_bucket": "combined", "mode": "combined",
                "pr_total": pr_total,
                "budget": serialize(budget), "actuals": actuals, "remaining": 0,
                "budget_id": budget["id"], "period_type": period_type,
                "reason": "BUCKET_ZERO",
                "message": (
                    "Budget gabungan (KDO+FDO+BDO) untuk periode ini = 0. "
                    "Hubungi Executive untuk set budget."
                ),
            }
        if pr_total_c > remaining_c:
            return {
                "ok": False, "block": True, "applicable": True,
                "bucket": source, "effective_bucket": "combined", "mode": "combined",
                "pr_total": pr_total,
                "budget": serialize(budget), "actuals": actuals,
                "remaining": remaining,
                "shortfall": cents_to_float(pr_total_c - remaining_c),
                "budget_id": budget["id"], "period_type": period_type,
                "reason": "OVER_BUDGET",
                "message": (
                    f"Pesanan ini {rp(pr_total)}, melebihi sisa budget gabungan ({rp(remaining)}). "
                    "Ajukan tambahan budget dulu, atau kurangi pesanannya."
                ),
            }
        return {
            "ok": True, "block": False, "applicable": True,
            "bucket": source, "effective_bucket": "combined", "mode": "combined",
            "pr_total": pr_total,
            "budget": serialize(budget), "actuals": actuals,
            "remaining": remaining,
            "budget_id": budget["id"], "period_type": period_type,
        }

    # per_bucket (default) — check the specific source bucket
    bucket_budget_c = read_cents(budget, f"{source}_budget")
    bucket_used_c = to_cents(actuals.get(source, 0) or 0, rounding=HALF_UP)
    remaining_c = bucket_budget_c - bucket_used_c
    remaining = cents_to_float(remaining_c)

    if bucket_budget_c <= 0:
        return {
            "ok": False, "block": True, "applicable": True,
            "bucket": source, "effective_bucket": source, "mode": "per_bucket",
            "pr_total": pr_total,
            "budget": serialize(budget), "actuals": actuals, "remaining": 0,
            "budget_id": budget["id"], "period_type": period_type,
            "reason": "BUCKET_ZERO",
            "message": f"Budget {source.upper()} untuk periode ini = 0. Hubungi Executive untuk set budget.",
        }

    if pr_total_c > remaining_c:
        return {
            "ok": False, "block": True, "applicable": True,
            "bucket": source, "effective_bucket": source, "mode": "per_bucket",
            "pr_total": pr_total,
            "budget": serialize(budget), "actuals": actuals,
            "remaining": remaining,
            "shortfall": cents_to_float(pr_total_c - remaining_c),
            "budget_id": budget["id"], "period_type": period_type,
            "reason": "OVER_BUDGET",
            "message": (
                f"Pesanan ini {rp(pr_total)}, melebihi sisa budget {source.upper()} ({rp(remaining)}). "
                "Ajukan tambahan budget dulu, atau kurangi pesanannya."
            ),
        }

    return {
        "ok": True, "block": False, "applicable": True,
        "bucket": source, "effective_bucket": source, "mode": "per_bucket",
        "pr_total": pr_total,
        "budget": serialize(budget), "actuals": actuals,
        "remaining": remaining,
        "budget_id": budget["id"], "period_type": period_type,
    }
