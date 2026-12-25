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
        {**sc, "deleted_at": None, "status": {"$in": ["awaiting_approval", "approved", "repaying"]}})
    pending_adv = await db.employee_advances.count_documents(
        {**sc, "deleted_at": None, "status": {"$in": ["draft", "awaiting_approval"]}})
    advances = await db.employee_advances.find(
        {**sc, "deleted_at": None, "status": {"$in": ["awaiting_approval", "approved", "repaying"]}}).to_list(None)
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
    from services._hr.incentive import count_pending_runs
    from services._hr.service_charge import count_pending_service_charge
    sc_pending = await count_pending_service_charge(period, outlet_ids=outlet_ids)
    # P3/F6: voucher & LB Fund dibaca lewat modul pemiliknya (services/_hr/, Σ integer sen) — satu angka, satu fungsi
    from services._hr.lb_fund import lb_fund_balance
    from services._hr.voucher import issued_voucher_summary
    vouchers = await issued_voucher_summary(outlet_ids=outlet_ids)
    issued_unredeemed, voucher_liability = vouchers["count"], vouchers["liability"]
    lb_balance = await lb_fund_balance(outlet_ids=outlet_ids)
    inc_pending = await count_pending_runs(period, outlet_ids=outlet_ids)
    return {
        "period": period, "active_employees": active_emp, "open_advances": open_advances,
        "pending_advance_approval": pending_adv, "advance_outstanding": cents_to_float(outstanding),
        "service_charge_pending": sc_pending, "incentive_pending": inc_pending,
        # rupiah tepat dari Σ sen modul pemiliknya (services/_hr) — tidak dibulatkan ulang
        "voucher_unredeemed_count": issued_unredeemed, "voucher_liability": voucher_liability,
        "lb_fund_balance": lb_balance,
    }
