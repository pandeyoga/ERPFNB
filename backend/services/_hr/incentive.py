"""HR sub-module: Incentive Schemes + Runs.

Auto-extracted from former monolithic hr_service.py for maintainability.
"""
import uuid
from fractions import Fraction
from typing import Optional

from pymongo.errors import DuplicateKeyError

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.scope import and_outlet_scope
from core.exceptions import (
    ConflictError, NotFoundError, ValidationError,
)
from core.money import MoneyError, apply_rate, cents_to_float, dual, legacy_to_cents, round_sen, split_even
from services import journal_service, outlet_reads
from services._money.spec import mark as money_mark
from services.hr_constants import _now, _period_now


async def list_schemes(*, page: int = 1, per_page: int = 50):
    db = get_db()
    q = {"deleted_at": None}
    skip = (page - 1) * per_page
    items = await db.incentive_schemes.find(q).sort([("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.incentive_schemes.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


async def create_scheme(payload: dict, *, user: dict) -> dict:
    db = get_db()
    code = (payload.get("code") or "").strip().upper()
    name = (payload.get("name") or "").strip()
    if not code or not name:
        raise ValidationError("code dan name wajib")
    if await db.incentive_schemes.find_one({"code": code, "deleted_at": None}):
        raise ConflictError(f"Scheme code {code} sudah ada")
    doc = {
        "id": str(uuid.uuid4()),
        "code": code,
        "name": name,
        "scope_type": payload.get("scope_type", "outlet"),
        "scope_id": payload.get("scope_id"),
        "rule_type": payload.get("rule_type", "pct_of_sales"),
        "rule_data": payload.get("rule_data") or {},
        "employee_ids": payload.get("employee_ids") or [],
        "active": True,
        "notes": payload.get("notes"),
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"],
    }
    await db.incentive_schemes.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="incentive_scheme",
                    entity_id=doc["id"], action="create")
    return serialize(doc)


async def list_runs(*, scheme_id: Optional[str] = None, period: Optional[str] = None,
                     status: Optional[str] = None, page: int = 1, per_page: int = 20,
                     outlet_ids: Optional[list[str]] = None):
    db = get_db()
    q: dict = and_outlet_scope({"deleted_at": None}, outlet_ids)  # lingkup pembaca (S-09)
    if scheme_id:
        q["scheme_id"] = scheme_id
    if period:
        q["period"] = period
    if status:
        q["status"] = status
    skip = (page - 1) * per_page
    items = await db.incentive_runs.find(q).sort([("period", -1), ("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.incentive_runs.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


PENDING_STATUSES = ("calculated", "approved")   # run dihitung/disetujui, belum diposting


async def count_pending_runs(period: str, *, outlet_ids: Optional[list[str]] = None) -> int:
    """Fungsi baca resmi: run insentif menunggu posting (`outlet_ids` None = Group)."""
    q = {"deleted_at": None, "period": period, "status": {"$in": list(PENDING_STATUSES)}}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    return await get_db().incentive_runs.count_documents(q)


async def pending_runs(period: str) -> list[dict]:
    """Fungsi baca resmi: run insentif yang belum diposting (beserta `allocations`)."""
    return await get_db().incentive_runs.find(
        {"period": period, "status": {"$in": list(PENDING_STATUSES)}, "deleted_at": None}).to_list(None)


async def posted_runs(period: str) -> list[dict]:
    """Fungsi baca resmi: run insentif posted (beserta `allocations`) — sumber variabel payroll."""
    return await get_db().incentive_runs.find({"period": period, "status": "posted", "deleted_at": None}).to_list(None)


async def outlet_period_totals(*, period: str, outlet_ids: Optional[list[str]] = None,
                               statuses: Optional[list[str]] = None) -> dict[str, float]:
    """Fungsi baca resmi: total insentif per toko untuk satu periode (YYYY-MM) → {outlet_id: total}.

    Satu run = satu (skema, periode, toko); totalnya `total_amount` (= jumlah `allocations[].amount`) dan dibebankan
    ke `outlet_id` run — sama dengan dimensi toko jurnal insentif (journal_service.post_for_incentive). Run skema
    tanpa toko (cakupan brand/grup) tidak dihitung ke toko mana pun. `statuses` None = semua run yang tidak dihapus
    (calculated/approved/posted); isi mis. ["posted"] untuk angka yang sudah dijurnal.
    """
    db = get_db()
    match: dict = {"deleted_at": None, "period": period, "outlet_id": {"$nin": [None, ""]}}
    if outlet_ids is not None:
        match["outlet_id"] = {"$in": list(outlet_ids)}
    if statuses:
        match["status"] = {"$in": list(statuses)}
    out: dict[str, float] = {}
    async for r in db.incentive_runs.aggregate([
        {"$match": match},
        {"$group": {"_id": "$outlet_id", "total": {"$sum": {"$ifNull": ["$total_amount_sen", 0]}}}},
    ]):
        out[r["_id"]] = cents_to_float(int(r["total"] or 0))     # P3/F5: Σ sen (ADR-0012), API tetap rupiah
    return out


async def get_run(run_id: str) -> dict:
    db = get_db()
    d = await db.incentive_runs.find_one({"id": run_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Incentive run tidak ditemukan")
    return serialize(d)


async def calculate_incentive(payload: dict, *, user: dict) -> dict:
    """Run a scheme for a given period.
    Supported rule_types:
      - pct_of_sales: rule_data.pct (decimal). base = validated daily_sales for outlet+period.
      - flat_per_target: rule_data.target_sales, rule_data.flat_amount.
                          If base_sales >= target → flat_amount distributed.
      - tiered_sales: rule_data.tiers[{min_sales, max_sales, pct, flat}] → first match.
    Distribute equally across scheme.employee_ids.
    """
    db = get_db()
    scheme_id = payload.get("scheme_id")
    period = payload.get("period") or _period_now()
    if not scheme_id:
        raise ValidationError("scheme_id wajib")
    scheme = await db.incentive_schemes.find_one({"id": scheme_id, "deleted_at": None})
    if not scheme:
        raise ValidationError("Scheme tidak ditemukan")
    if not scheme.get("active"):
        raise ValidationError("Scheme tidak aktif")

    outlet_id = scheme.get("scope_id") if scheme.get("scope_type") == "outlet" else payload.get("outlet_id")
    # Compute base sales (validated daily_sales, penjualan tanpa service charge & pajak)
    # FIN-12: basis = net revenue (revenue buckets), excluding tax & service charge
    # F3: Σ basis dalam sen; P3/F5 (ADR-0012): nominal run dalam integer sen; insentif = basis × tarif (HALF_UP) + flat
    base_sen = await outlet_reads.sum_net_revenue_sen(status=outlet_reads.SALES_VALIDATED, month=period,
                                                      outlet=outlet_id or None)
    base_sales = cents_to_float(base_sen)

    rule_type = scheme.get("rule_type", "pct_of_sales")
    rule_data = scheme.get("rule_data") or {}
    try:
        if rule_type == "pct_of_sales":
            total_amount = apply_rate(base_sen, rule_data.get("pct", 0) or 0)
        elif rule_type == "flat_per_target":
            target = legacy_to_cents(rule_data.get("target_sales", 0) or 0)
            total_amount = (legacy_to_cents(rule_data.get("flat_amount", 0) or 0) or 0) if base_sen >= target else 0
        elif rule_type == "tiered_sales":
            total_amount = 0
            for tier in rule_data.get("tiers", []):
                mn = float(tier.get("min_sales", 0) or 0)
                mx = float(tier.get("max_sales", 9e18) or 9e18)
                if mn <= base_sales <= mx:
                    total_amount = apply_rate(base_sen, tier.get("pct", 0) or 0) + \
                        (legacy_to_cents(tier.get("flat", 0) or 0) or 0)
                    break
        else:
            total_amount = 0
    except MoneyError as e:
        raise ValidationError(f"Aturan skema insentif tidak valid: {e}")

    # Distribute equally among eligible scheme employees (terminated/deleted would never be paid by payroll)
    scheme_emp_ids = scheme.get("employee_ids") or []
    emp_map = {}
    async for e in db.employees.find({"id": {"$in": scheme_emp_ids}, "deleted_at": None,
                                      "status": {"$in": ["active", "leave"]}}):
        emp_map[e["id"]] = e.get("full_name", e["id"])
    emp_ids = [eid for eid in scheme_emp_ids if eid in emp_map]
    excluded = [eid for eid in scheme_emp_ids if eid not in emp_map]
    allocations: list[dict] = []
    if emp_ids and total_amount > 0:
        # bagi rata HALF_UP, karyawan terakhir menyerap selisih (aturan lama); Σ porsi = total tepat
        per_head = round_sen(Fraction(total_amount, len(emp_ids)))
        shares = [per_head] * (len(emp_ids) - 1) + [total_amount - per_head * (len(emp_ids) - 1)]
        if shares[-1] < 0:      # total amat kecil (mis. 2 sen untuk 4 orang): bagi rata tanpa porsi negatif
            shares = split_even(total_amount, len(emp_ids))
        for eid, share in zip(emp_ids, shares):
            allocations.append({
                "employee_id": eid,
                "employee_name": emp_map.get(eid, eid),
                **dual("base_amount", base_sen),
                "formula_detail": f"{rule_type}",
                **dual("amount", share),
            })

    # Upsert run for (scheme, period, outlet)
    existing = await db.incentive_runs.find_one({
        "scheme_id": scheme_id, "period": period,
        "outlet_id": outlet_id, "deleted_at": None,
    })
    common = {
        "scheme_id": scheme_id,
        "scheme_name": scheme.get("name"),
        "period": period,
        "outlet_id": outlet_id,
        "brand_id": payload.get("brand_id"),
        **dual("base_sales", base_sen),
        "allocations": allocations,
        **dual("total_amount", total_amount), **money_mark("incentive_runs"),
        "excluded_employee_ids": excluded,
        "status": "calculated",
        "calculated_at": _now(), "calculated_by": user["id"],
        "updated_at": _now(),
        "notes": payload.get("notes"),
    }
    # Audit data 2026-12-12 L-07 (insentif): sama dengan service charge — hitung ulang ber-CAS status, dokumen baru
    # dijaga index unik `inc_scheme_period_outlet_live_unique` (core/db.py); hitung bersamaan → 409, bukan run kembar.
    if existing:
        if existing["status"] in ("posted", "posting"):
            raise ConflictError("Run sudah posted; tidak bisa di-recalculate")
        res = await db.incentive_runs.update_one(
            {"id": existing["id"], "status": {"$in": ["calculated", "approved"]}, "deleted_at": None}, {"$set": common})
        if not res.matched_count:
            raise ConflictError("Insentif periode ini sedang diproses pengguna lain — muat ulang halaman")
        run_id = existing["id"]
    else:
        doc_no = f"INC-{period}-{(scheme.get('code') or 'GEN')}"
        doc = {
            "id": str(uuid.uuid4()), "doc_no": doc_no,
            **common,
            "approved_at": None, "approved_by": None,
            "posted_at": None, "posted_by": None,
            "journal_entry_id": None,
            "created_at": _now(), "deleted_at": None,
            "created_by": user["id"],
        }
        try:
            await db.incentive_runs.insert_one(doc)
        except DuplicateKeyError:
            raise ConflictError("Insentif skema & periode ini sedang dihitung pengguna lain — muat ulang halaman")
        run_id = doc["id"]
    await audit_log(user_id=user["id"], entity_type="incentive_run",
                    entity_id=run_id, action="calculate",
                    after={"scheme_id": scheme_id, "period": period})
    return await get_run(run_id)


async def approve_incentive(run_id: str, *, user: dict) -> dict:
    db = get_db()
    d = await db.incentive_runs.find_one({"id": run_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Incentive run tidak ditemukan")
    if d["status"] != "calculated":
        raise ValidationError(f"Status saat ini: {d['status']}")
    res = await db.incentive_runs.update_one(
        {"id": run_id, "status": "calculated"},
        {"$set": {"status": "approved",
                  "approved_at": _now(), "approved_by": user["id"],
                  "updated_at": _now()}},
    )
    if not res.modified_count:
        raise ConflictError("Incentive run sudah diproses oleh user lain")
    await audit_log(user_id=user["id"], entity_type="incentive_run",
                    entity_id=run_id, action="approve")
    return await get_run(run_id)


async def post_incentive(run_id: str, *, user: dict) -> dict:
    db = get_db()
    d = await db.incentive_runs.find_one({"id": run_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Incentive run tidak ditemukan")
    if d["status"] != "approved":
        raise ValidationError(f"Insentif harus di-approve dulu. Status saat ini: {d['status']}")
    from services._hr.service_charge import assert_payroll_open
    alloc_ids = [a["employee_id"] for a in d.get("allocations", []) if a.get("employee_id")]
    outlets = [e.get("outlet_id") async for e in db.employees.find({"id": {"$in": alloc_ids}}, {"outlet_id": 1})]
    if outlets:
        await assert_payroll_open(db, d["period"], outlets, "Insentif")
    if not await db.incentive_runs.find_one_and_update(
            {"id": run_id, "status": "approved"}, {"$set": {"status": "posting", "updated_at": _now()}}):
        raise ConflictError("Insentif sedang/sudah di-post oleh user lain")
    try:
        je = await journal_service.post_for_incentive(d, user_id=user["id"])
    except Exception:
        await db.incentive_runs.update_one({"id": run_id, "status": "posting"},
                                           {"$set": {"status": "approved", "updated_at": _now()}})
        raise
    update: dict = {
        "status": "posted",
        "posted_at": _now(), "posted_by": user["id"],
        "journal_entry_id": je["id"] if je else None,
        "journal_skipped": je is None,
        "journal_skip_reason": (
            None if je else "Incentive total is 0 (no validated sales / scheme produced no payout)"
        ),
        "updated_at": _now(),
    }
    await db.incentive_runs.update_one({"id": run_id}, {"$set": update})
    await audit_log(user_id=user["id"], entity_type="incentive_run",
                    entity_id=run_id, action="post")
    return await get_run(run_id)
