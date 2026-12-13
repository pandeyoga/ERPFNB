"""HR Dashboard summary."""
from __future__ import annotations

from core.db import get_db
from core.money import cents_to_float, read_cents
from services.hr_constants import _period_now


async def hr_dashboard(*, outlet_ids: list[str] | None = None) -> dict:
    """`outlet_ids` = lingkup toko pemanggil (None = Group). P1-16: akun berlingkup toko hanya menghitung tokonya."""
    db = get_db()
    period = _period_now()
    sc: dict = {} if outlet_ids is None else {"outlet_id": {"$in": list(outlet_ids)}}
    active_emp = await db.employees.count_documents({**sc, "deleted_at": None, "status": "active"})
    # "Open advances" = advances still in-flight (being approved OR being repaid).
    # This stays consistent with the "Tindakan Tertunda" card which also surfaces
    # pending (draft/awaiting) kasbon — previously only `repaying` was counted, so
    # a single draft kasbon made the KPI read 0 while the pending card showed 1.
    open_advances = await db.employee_advances.count_documents(
        {**sc, "deleted_at": None, "status": {"$in": ["awaiting_approval", "repaying"]}})
    pending_adv = await db.employee_advances.count_documents(
        {**sc, "deleted_at": None, "status": {"$in": ["draft", "awaiting_approval"]}})
    advances = await db.employee_advances.find(
        {**sc, "deleted_at": None, "status": {"$in": ["awaiting_approval", "repaying"]}}).to_list(None)
    outstanding = 0          # sen (P3/F5, ADR-0012)
    for a in advances:
        sched = a.get("schedule") or []
        if sched:
            # Sum unpaid scheduled installments (true remaining principal).
            for line in sched:
                if not line.get("paid"):
                    outstanding += read_cents(line, "amount")
        else:
            # No schedule yet (e.g. awaiting approval) → full principal is outstanding.
            outstanding += read_cents(a, "principal")
    sc_pending = await db.service_charge_periods.count_documents({**sc, "deleted_at": None, "period": period, "status": {"$in": ["calculated", "approved"]}})
    issued_unredeemed = await db.vouchers.count_documents({**sc, "deleted_at": None, "status": "issued"})
    voucher_liab_cursor = db.vouchers.aggregate([{"$match": {**sc, "deleted_at": None, "status": "issued"}}, {"$group": {"_id": None, "total": {"$sum": "$value"}}}])
    res = await voucher_liab_cursor.to_list(1)
    voucher_liability = float(res[0]["total"]) if res else 0.0
    cursor = db.lb_fund_ledger.aggregate([{"$match": {**sc, "deleted_at": None}}, {"$group": {"_id": None, "balance": {"$sum": {"$cond": [{"$eq": ["$direction", "in"]}, "$amount", {"$multiply": ["$amount", -1]}]}}}}])
    res2 = await cursor.to_list(1)
    lb_balance = float(res2[0]["balance"]) if res2 else 0.0
    inc_pending = await db.incentive_runs.count_documents({**sc, "deleted_at": None, "period": period, "status": {"$in": ["calculated", "approved"]}})
    return {
        "period": period, "active_employees": active_emp, "open_advances": open_advances,
        "pending_advance_approval": pending_adv, "advance_outstanding": cents_to_float(outstanding),
        "service_charge_pending": sc_pending, "incentive_pending": inc_pending,
        "voucher_unredeemed_count": issued_unredeemed, "voucher_liability": round(voucher_liability, 2),
        "lb_fund_balance": round(lb_balance, 2),
    }
