"""HR sub-module: Service Charge.

Auto-extracted from former monolithic hr_service.py for maintainability.
"""
import uuid
from typing import Optional

from pymongo.errors import DuplicateKeyError

from core.audit import log as audit_log
from core.scope import outlet_condition, and_outlet_scope
from core.db import get_db, serialize
from core.exceptions import (
    ConflictError, NotFoundError, ValidationError,
)
from core.money import allocate, apply_rate, cents_to_float, dual, read_cents
from services import journal_service, outlet_reads
from services._money.spec import mark as money_mark
from services.hr_constants import _now, _today, _period_now
from services._hr.lb_fund import _lb_ledger_add

# Status yang masih boleh dihitung ulang (sebelum posting) — dipakai CAS di calculate_service_charge
RECALCULABLE = ("calculated", "approved")


async def list_service_charge(
    *, period: Optional[str] = None, outlet_id: Optional[str] = None,
    status: Optional[str] = None,
    page: int = 1, per_page: int = 20, outlet_ids: Optional[list[str]] = None,
):
    db = get_db()
    q: dict = and_outlet_scope({"deleted_at": None}, outlet_ids)  # lingkup pembaca (S-09)
    if period:
        q["period"] = period
    if outlet_condition(outlet_id) is not None:  # konteks brand/toko (core/scope.py)
        q["outlet_id"] = outlet_condition(outlet_id)
    if status:
        q["status"] = status
    skip = (page - 1) * per_page
    items = await db.service_charge_periods.find(q).sort([("period", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.service_charge_periods.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


# Status service charge yang sudah dihitung/disetujui tetapi belum diposting (menunggu distribusi).
PENDING_STATUSES = ("calculated", "approved")


async def count_pending_service_charge(period: str, *, outlet_ids: Optional[list[str]] = None) -> int:
    """Fungsi baca resmi: periode service charge menunggu distribusi (`outlet_ids` None = Group)."""
    q = {"deleted_at": None, "period": period, "status": {"$in": list(PENDING_STATUSES)}}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    return await get_db().service_charge_periods.count_documents(q)


async def posted_service_charge(period: str, *, outlet_id: Optional[str] = None) -> list[dict]:
    """Fungsi baca resmi: periode service charge posted (beserta `allocations`) — sumber variabel payroll."""
    q: dict = {"period": period, "status": "posted", "deleted_at": None}
    if outlet_id:
        q["outlet_id"] = outlet_id
    return await get_db().service_charge_periods.find(q).to_list(None)


async def get_service_charge(sc_id: str) -> dict:
    db = get_db()
    d = await db.service_charge_periods.find_one({"id": sc_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Service charge period tidak ditemukan")
    s = serialize(d)
    # Enrich outlet name
    outlet = await db.outlets.find_one({"id": s.get("outlet_id")})
    s["outlet_name"] = outlet.get("name") if outlet else None
    return s


async def calculate_service_charge(payload: dict, *, user: dict) -> dict:
    """Calculate service charge for period/outlet:
    - Sum service_charge from validated daily_sales for outlet+period
    - Deduct LB% and LD% (defaults from `service_charge_policy` business rule
      resolved via outlet → brand → group hierarchy if not explicitly provided)
    - Distribute remainder by employee days_worked (default working-days from
      policy if not overridden in payload)
    """
    from services import business_rules_service  # local import to avoid cycle

    db = get_db()
    period = payload.get("period") or _period_now()
    outlet_id = payload.get("outlet_id")
    if not outlet_id:
        raise ValidationError("outlet_id wajib")
    outlet = await db.outlets.find_one({"id": outlet_id, "deleted_at": None})
    if not outlet:
        raise ValidationError("Outlet tidak ditemukan")

    # Resolve service_charge_policy if user did not override
    policy = await business_rules_service.resolve_rule(
        rule_type="service_charge_policy",
        outlet_id=outlet_id,
        brand_id=outlet.get("brand_id"),
        on_date=f"{period}-01",
    )
    policy_data = (policy or {}).get("rule_data") or {}

    lb_pct = float(
        payload.get("lb_pct") if payload.get("lb_pct") is not None else policy_data.get("lb_pct", 0.05)
    )
    ld_pct = float(
        payload.get("ld_pct") if payload.get("ld_pct") is not None else policy_data.get("ld_pct", 0)
    )
    default_days = int(payload.get("default_working_days") or policy_data.get("default_working_days") or 22)

    if lb_pct < 0 or lb_pct > 0.5:
        raise ValidationError("lb_pct di luar batas (0..0.5)")
    if ld_pct < 0 or ld_pct > 0.5:
        raise ValidationError("ld_pct di luar batas (0..0.5)")

    # Aggregate validated daily_sales service_charge for outlet+period
    # F3: Σ SC dalam sen; P3/F5 (ADR-0012): L&B/L&D = gross × tarif (HALF_UP), sisanya dibagikan
    gross_sen = await outlet_reads.sum_service_charge_sen(status=outlet_reads.SALES_VALIDATED, outlet=outlet_id,
                                                          month=period)
    lb_amount = apply_rate(gross_sen, lb_pct)
    ld_amount = apply_rate(gross_sen, ld_pct)
    distributable = gross_sen - lb_amount - ld_amount

    # Employees in outlet: assume 22 working days each by default; allow override via payload.allocations[]
    employees: list[dict] = []
    async for e in db.employees.find({"deleted_at": None, "outlet_id": outlet_id, "status": "active"}):
        employees.append(e)

    # Days worked override
    days_overrides = {a["employee_id"]: float(a.get("days_worked", default_days))
                      for a in payload.get("allocations", []) if a.get("employee_id")}
    total_days = sum(days_overrides.get(e["id"], default_days) for e in employees)
    allocations: list[dict] = []
    if total_days <= 0 or distributable <= 0 or not employees:
        for e in employees:
            allocations.append({
                "employee_id": e["id"],
                "employee_name": e.get("full_name"),
                "days_worked": days_overrides.get(e["id"], default_days),
                "share_pct": 0,
                **dual("amount", 0),
            })
    else:
        # P3/F5: porsi per karyawan sebanding hari kerja lewat `money.allocate` (sisa terbesar) → Σ porsi = distributable
        # tepat. Dulu tiap porsi dibulatkan sendiri (round(…, 2)) sehingga Σ bisa selisih beberapa sen dari jurnal.
        days = [days_overrides.get(e["id"], default_days) for e in employees]
        for e, d_w, amount in zip(employees, days, allocate(distributable, days)):
            share = d_w / total_days
            allocations.append({
                "employee_id": e["id"],
                "employee_name": e.get("full_name"),
                "days_worked": d_w,
                "share_pct": round(share * 100, 2),
                **dual("amount", amount),
            })

    # Upsert (one per period+outlet) — keep status flow safe
    existing = await db.service_charge_periods.find_one({
        "period": period, "outlet_id": outlet_id, "deleted_at": None,
    })
    common = {
        "period": period, "outlet_id": outlet_id,
        "brand_id": outlet.get("brand_id"),
        **dual("gross_service", gross_sen),
        "lb_pct": lb_pct, "ld_pct": ld_pct,
        **dual("lb_amount", lb_amount), **dual("ld_amount", ld_amount),
        **dual("distributable", distributable),
        "allocations": allocations, **money_mark("service_charge_periods"),
        "status": "calculated",
        "calculated_at": _now(), "calculated_by": user["id"],
        "updated_at": _now(),
        "notes": payload.get("notes"),
        "policy_id": (policy or {}).get("id"),
        "policy_version": (policy or {}).get("version"),
        "policy_scope": ((policy or {}).get("scope_type"), (policy or {}).get("scope_id"))
            if policy else None,
    }
    # Audit data 2026-12-12 L-07 / E-13 / R4-07: hitung bersamaan dulu membuat dokumen kembar (find lalu insert; index
    # unik memakai status yang tak pernah ditulis). Sekarang: hitung ulang = update ber-CAS status (dokumen yang sudah
    # posting/posted tak bisa ditimpa), dokumen baru dijaga index unik `sc_period_outlet_live_unique` (core/db.py).
    if existing:
        if existing["status"] in ("posted", "posting"):
            raise ConflictError("Period sudah posted; tidak bisa di-recalculate")
        res = await db.service_charge_periods.update_one(
            {"id": existing["id"], "status": {"$in": list(RECALCULABLE)}, "deleted_at": None}, {"$set": common})
        if not res.matched_count:
            raise ConflictError("Service charge periode ini sedang diproses pengguna lain — muat ulang halaman")
        sc_id = existing["id"]
    else:
        doc = {
            "id": str(uuid.uuid4()),
            "doc_no": f"SC-{period}-{outlet.get('code','')}",
            **common,
            "approved_at": None, "approved_by": None,
            "posted_at": None, "posted_by": None,
            "journal_entry_id": None,
            "created_at": _now(), "deleted_at": None,
            "created_by": user["id"],
        }
        try:
            await db.service_charge_periods.insert_one(doc)
        except DuplicateKeyError:
            raise ConflictError("Service charge periode & toko ini sedang dihitung pengguna lain — muat ulang halaman")
        sc_id = doc["id"]
    await audit_log(user_id=user["id"], entity_type="service_charge",
                    entity_id=sc_id, action="calculate",
                    after={"period": period, "outlet_id": outlet_id})
    return await get_service_charge(sc_id)


async def assert_payroll_open(db, period: str, outlet_ids: list, label: str) -> None:
    """Variable pay posted after payroll is approved/posted would be accrued but never paid out."""
    from services._hr_payroll.cycle import open_payroll_covering
    for oid in set(outlet_ids) or {None}:
        p = await open_payroll_covering(db, period, oid, ["approved", "posting", "posted"])
        if p:
            raise ValidationError(
                f"{label} tidak bisa di-post: payroll {p.get('doc_no')} periode {period} sudah {p.get('status')}. "
                "Batalkan payroll (jika belum posted) lalu generate ulang setelah posting.")


async def approve_service_charge(sc_id: str, *, user: dict) -> dict:
    db = get_db()
    d = await db.service_charge_periods.find_one({"id": sc_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Service charge tidak ditemukan")
    if d["status"] != "calculated":
        raise ValidationError(f"Status saat ini: {d['status']}, hanya calculated yang bisa di-approve")
    res = await db.service_charge_periods.update_one(
        {"id": sc_id, "status": "calculated"},
        {"$set": {"status": "approved",
                  "approved_at": _now(), "approved_by": user["id"],
                  "updated_at": _now()}},
    )
    if not res.modified_count:
        raise ConflictError("Service charge sudah diproses oleh user lain")
    await audit_log(user_id=user["id"], entity_type="service_charge",
                    entity_id=sc_id, action="approve")
    return await get_service_charge(sc_id)


async def post_service_charge(sc_id: str, *, user: dict) -> dict:
    db = get_db()
    d = await db.service_charge_periods.find_one({"id": sc_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Service charge tidak ditemukan")
    if d["status"] != "approved":
        raise ValidationError(f"Service charge harus di-approve dulu. Status saat ini: {d['status']}")
    await assert_payroll_open(db, d["period"], [d.get("outlet_id")], "Service charge")
    # atomic claim: a double click / concurrent post cannot write the LB ledger twice
    if not await db.service_charge_periods.find_one_and_update(
            {"id": sc_id, "status": "approved"}, {"$set": {"status": "posting", "updated_at": _now()}}):
        raise ConflictError("Service charge sedang/sudah di-post oleh user lain")
    try:
        je = await journal_service.post_for_service_charge(d, user_id=user["id"])
        # LB Fund ledger entry (in)
        if read_cents(d, "lb_amount") > 0 and not await db.lb_fund_ledger.find_one(
                {"source_type": "service_charge", "source_id": sc_id}, {"_id": 1}):
            await _lb_ledger_add(
                entry_date=_today(),
                direction="in",
                amount=cents_to_float(read_cents(d, "lb_amount")),
                source_type="service_charge",
                source_id=sc_id,
                outlet_id=d.get("outlet_id"),
                description=f"L&B deduction from service charge {d.get('period')}",
            )
    except Exception:
        await db.service_charge_periods.update_one({"id": sc_id, "status": "posting"},
                                                   {"$set": {"status": "approved", "updated_at": _now()}})
        raise
    update: dict = {
        "status": "posted",
        "posted_at": _now(), "posted_by": user["id"],
        "journal_entry_id": je["id"] if je else None,
        "journal_skipped": je is None,
        "journal_skip_reason": (
            None if je else "Service charge total is 0 (no validated daily_sales for period+outlet)"
        ),
        "updated_at": _now(),
    }
    await db.service_charge_periods.update_one({"id": sc_id}, {"$set": update})
    await audit_log(user_id=user["id"], entity_type="service_charge",
                    entity_id=sc_id, action="post")
    return await get_service_charge(sc_id)
