"""Amount computation + tier selection + state evaluation.

P3/F7a (ADR-0012): nominal dokumen & batas tier dibandingkan dalam integer sen (`compute_amount_sen`); keluaran rupiah."""
from typing import Optional

from core.money import HALF_UP, cents_to_float, legacy_to_cents, read_cents, require_cents, to_cents
from services._approval.workflow import get_workflow
from services._outlet_budget._common import pr_estimate_sen, pr_line_price
from services._procurement.line_prices import UNKNOWN

# PR yang persetujuannya sudah selesai: dokumen lama tanpa tanda harga dibaca seperti saat diputuskan
_PR_DECIDED = ("approved", "converted", "converted_to_po", "rejected", "cancelled")
_PO_OPEN = ("draft", "awaiting_approval")


def compute_amount_sen(entity_type: str, entity: dict, amount_field: Optional[str] = None) -> int:
    """Nominal dokumen untuk pemilihan tier (integer sen). Try amount_field first; fallback to standard field per
    entity type (field `_sen` dibaca lebih dulu, dokumen lama lewat `legacy_to_cents`)."""
    if amount_field and entity.get(amount_field) is not None:
        try:
            if amount_field.endswith("_sen"):
                return require_cents(entity[amount_field])
            return read_cents(entity, amount_field)
        except Exception:  # noqa: BLE001
            pass
    if entity_type == "purchase_request":
        # SSOT-07: same line price as budget guard (unit_cost, est_cost legacy) — Σ eksak, dibulatkan sekali ke sen
        return pr_estimate_sen(entity.get("lines"))
    if entity_type == "purchase_order":
        return read_cents(entity, "grand_total")
    if entity_type == "stock_adjustment":
        return abs(read_cents(entity, "total_value"))
    if entity_type == "payment_request":
        return read_cents(entity, "amount")
    if entity_type == "employee_advance":
        # L-45 / A3-09 (E-28): kasbon menyimpan nominal di `principal` (`amount` tidak pernah diisi) → dulu tier
        # persetujuan selalu tier terendah. `amount` hanya cadangan untuk dokumen lama.
        return read_cents(entity, "principal") or read_cents(entity, "amount")
    return 0


def compute_amount(entity_type: str, entity: dict, amount_field: Optional[str] = None) -> float:
    """Nominal dokumen (rupiah) — cermin `compute_amount_sen`."""
    return cents_to_float(compute_amount_sen(entity_type, entity, amount_field))


def unknown_prices(entity_type: str, entity: dict) -> list[str]:
    """M-126: nama barang PR/PO yang harganya belum diketahui. Bila ada, nilai dokumennya TIDAK diketahui (bukan Rp 0).
    PO baru selalu berharga (`line_prices.require_po_prices`); yang ini PO Rp 0 lama yang masih menunggu persetujuan."""
    if entity_type == "purchase_order":
        decided = entity.get("status") not in _PO_OPEN
    elif entity_type == "purchase_request":
        decided = entity.get("status") in _PR_DECIDED
    else:
        return []
    return [ln.get("item_name") or ln.get("name") or "barang" for ln in entity.get("lines") or [] if isinstance(ln, dict)
            and pr_line_price(ln) == 0 and (ln.get("price_source") == UNKNOWN or not decided)]


def _tier_for_amount(workflow: dict, amount: float, *, entity: Optional[dict] = None) -> Optional[dict]:
    """Find best-matching tier for amount (rupiah; dibandingkan dalam sen), optionally filtering by entity conditions."""
    return _tier_for_sen(workflow, to_cents(amount or 0, rounding=HALF_UP), entity=entity)


def _tier_for_sen(workflow: dict, amount_c: int, *, entity: Optional[dict] = None, highest: bool = False) -> Optional[dict]:
    """Tier yang cocok untuk nominal integer sen: `min_amount ≤ nominal < max_amount` (batas tier rupiah → sen).
    `highest` (M-126: nilai tidak diketahui; PO bertotal Rp 0) = jenjang tertinggi yang berlaku untuk toko/brand dokumen ini."""
    tiers = (workflow.get("rule_data") or {}).get("tiers") or []
    if highest:
        floors = [legacy_to_cents(t.get("min_amount", 0) or 0) or 0 for t in tiers if _applies(t, entity or {})]
        amount_c = max([amount_c, *floors])
    candidates = []  # list of (specificity, tier)
    for t in tiers:
        lo_c = legacy_to_cents(t.get("min_amount", 0) or 0) or 0
        hi = t.get("max_amount")
        hi_c = legacy_to_cents(hi) if hi is not None else None
        if not (amount_c >= lo_c and (hi_c is None or amount_c < hi_c)):
            continue
        # Check optional outlet/brand conditions
        cond_outlets = t.get("condition_outlet_ids") or []
        cond_brands = t.get("condition_brand_ids") or []
        if cond_outlets and entity:
            if entity.get("outlet_id") not in cond_outlets:
                continue
        if cond_brands and entity:
            if entity.get("brand_id") not in cond_brands:
                continue
        # Specificity: 2 = has both filters, 1 = has one, 0 = generic
        specificity = (1 if cond_outlets else 0) + (1 if cond_brands else 0)
        candidates.append((specificity, t))
    if not candidates:
        return tiers[-1] if tiers else None
    # Highest specificity wins; in tie, first added (preserve document order)
    candidates.sort(key=lambda x: -x[0])
    return candidates[0][1]


def _applies(tier: dict, entity: dict) -> bool:
    """Syarat toko/brand tier ini cocok dengan dokumennya (tanpa syarat = berlaku untuk semua)."""
    return all(not tier.get(cond) or entity.get(field) in tier[cond]
               for cond, field in (("condition_outlet_ids", "outlet_id"), ("condition_brand_ids", "brand_id")))


async def evaluate(entity_type: str, entity: dict) -> dict:
    """Inspect entity.approval_chain vs workflow tier; return state for UI/engine."""
    wf = await get_workflow(entity_type)
    chain: list[dict] = entity.get("approval_chain") or []
    # Pre-existing rejection terminates flow
    if any(s.get("action") == "rejected" for s in chain):
        return {
            "has_workflow": bool(wf), "tier": None, "amount": 0.0,
            "steps": [], "current_step_idx": None,
            "is_complete": False, "is_rejected": True,
            "executed_steps": chain,
        }
    if not wf:
        # No workflow configured → single-step (legacy single approve)
        executed = [s for s in chain if s.get("action") == "approved"]
        return {
            "has_workflow": False, "tier": None, "amount": 0.0,
            "steps": [{"label": "Approve", "any_of_perms": []}],
            "current_step_idx": 0 if not executed else None,
            "is_complete": bool(executed),
            "is_rejected": False,
            "executed_steps": chain,
        }
    amount_field = (wf.get("rule_data") or {}).get("amount_field")
    amount_c = compute_amount_sen(entity_type, entity, amount_field)
    unknown = unknown_prices(entity_type, entity)
    # PO bertotal Rp 0 (diskon 100%) tidak wajar walau harganya diketahui → diputuskan jenjang tertinggi juga
    free_po = entity_type == "purchase_order" and amount_c <= 0 and entity.get("status") in _PO_OPEN
    tier = _tier_for_sen(wf, amount_c, entity=entity, highest=bool(unknown) or free_po)
    steps = (tier or {}).get("steps") or []
    executed_count = sum(1 for s in chain if s.get("action") == "approved")
    is_complete = executed_count >= len(steps) and len(steps) > 0
    current_step_idx = None if is_complete else executed_count if executed_count < len(steps) else None
    return {
        "has_workflow": True,
        "workflow_id": wf.get("id"),
        "tier": tier,
        "amount": cents_to_float(amount_c),         # M-126: bila `unknown_prices` terisi, ini hanya bagian yang sudah diketahui
        "unknown_prices": unknown,
        "highest_reason": f"{'Harganya belum lengkap' if unknown else 'Totalnya Rp 0'}, jadi memakai jenjang persetujuan tertinggi."
                          if unknown or free_po else None,
        "steps": steps,
        "current_step_idx": current_step_idx,
        "is_complete": is_complete,
        "is_rejected": False,
        "executed_steps": chain,
    }
