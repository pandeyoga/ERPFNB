"""HR sub-module: Incentive Schemes + Runs.

Auto-extracted from former monolithic hr_service.py for maintainability.
"""
import uuid
from fractions import Fraction
from typing import Optional

from pymongo.errors import DuplicateKeyError

from core.audit import log as audit_log
from core.claims import short_lock
from core.clock import date_label, local_date_str, period_label, today_str
from core.db import get_db, serialize
from core.scope import and_outlet_scope
from core.exceptions import (
    ConflictError, NotFoundError, ValidationError,
)
from core.status_labels import moved_on
from core.money import MoneyError, apply_rate, cents_to_float, dual, legacy_to_cents, read_cents, round_sen, split_even
from services import journal_service, outlet_reads
from services._approval.permissions import enforce_sod
from services._hr import staff_pay_approval
from services._money.spec import mark as money_mark
from services.control_limits import get_limit
from services.hr_constants import _now, _period_now
from utils.rupiah import persen, rp

VOID_STATUSES = ("rejected", "cancelled")       # tidak dibayar: tidak ikut batas maupun total
NO_RECIPIENT = "belum punya penerima. Pilih paling sedikit satu karyawan"


def _pct(rate) -> str:
    return persen(float(rate or 0) * 100, 4)


async def _cap(on_date: Optional[str] = None, **scope) -> tuple[float, str]:
    """Batas pemilik pada tanggal itu, dan kalimatnya: angkanya serta sejak kapan berlaku."""
    cap, rule = await get_limit("incentive_max_pct", on_date=on_date, **scope)
    since = f"berlaku sejak {date_label(rule['effective_from'])}" if rule and rule.get("effective_from") else \
        "batas bawaan" if not rule else "tanpa tanggal mulai"
    return cap, f"batas {_pct(cap)} dari penjualan ({since})"


async def _assert_scheme_rate(payload: dict) -> None:
    """M-365: persen skema (termasuk tiap jenjang) tidak boleh di atas batas pemilik. Skema bernominal tetap baru bisa
    diperiksa saat dihitung, sebab bergantung penjualannya."""
    scope, sid, data = payload.get("scope_type", "outlet"), payload.get("scope_id"), payload.get("rule_data") or {}
    cap, shown = await _cap(outlet_id=sid if scope == "outlet" else None, brand_id=sid if scope == "brand" else None)
    rates = [data.get("pct")] if payload.get("rule_type", "pct_of_sales") == "pct_of_sales" else \
        [t.get("pct") for t in data.get("tiers") or []]
    top = max((float(r or 0) for r in rates), default=0)
    _assert_worth_something(payload.get("rule_type", "pct_of_sales"), data, top)
    if top > cap:
        raise ValidationError(f"Insentif {_pct(top)} melebihi {shown}. Turunkan persennya, atau minta pemilik mengganti batasnya "
                              "di Admin › Business Rules › Control limits.", field="rule_data.pct")


def _assert_worth_something(rule_type: str, data: dict, top: float) -> None:
    """Skema yang nilainya selalu Rp 0 hampir pasti salah isi, jadi tidak disimpan. `top` = persen tertingginya."""
    worth = lambda v: (legacy_to_cents(v or 0) or 0) > 0  # noqa: E731
    if rule_type == "pct_of_sales" and top <= 0:
        raise ValidationError("Persen dari penjualan harus lebih dari 0, mis. 2,5.", field="rule_data.pct")
    if rule_type == "flat_per_target" and not worth(data.get("flat_amount")):
        raise ValidationError("Nominal flat harus lebih dari Rp 0.", field="rule_data.flat_amount")
    if rule_type == "tiered_sales" and top <= 0 and not any(worth(t.get("flat")) for t in data.get("tiers") or []):
        raise ValidationError("Isi persen atau nominal di paling sedikit satu jenjang.", field="rule_data.tiers")


async def _assert_within_limit(run: dict) -> None:
    """M-365: total insentif satu bulan & toko (semua skema yang masih berlaku) ≤ batas × penjualannya. Bila ada skema
    tanpa toko (cakupan Group, dari penjualan semua toko), jumlah semua insentif bulan itu juga ≤ batas × semua penjualan.
    Batasnya yang berlaku pada tanggal insentif ini dihitung: mengganti batas berlaku untuk hitungan sesudahnya."""
    period, outlet_id = run["period"], run.get("outlet_id")
    on = local_date_str(run.get("calculated_at")) or today_str()
    rows = await get_db().incentive_runs.find({"period": period, "deleted_at": None, "status": {"$nin": list(VOID_STATUSES)},
                                               "id": {"$ne": run.get("id")}}).to_list(None)
    if outlet_id:
        _check_total(period, run["total_sen"], [r for r in rows if r.get("outlet_id") == outlet_id], run["base_sen"],
                     await _cap(on, outlet_id=outlet_id), on)
    if not outlet_id or any(not r.get("outlet_id") for r in rows):
        base = await outlet_reads.sum_net_revenue_sen(status=outlet_reads.SALES_VALIDATED, month=period)
        _check_total(period, run["total_sen"], rows, base, await _cap(on), on)


def _check_total(period: str, total: int, others_rows: list[dict], base: int, limit: tuple[float, str], on: str) -> None:
    cap, shown = limit
    others = sum(read_cents(r, "total_amount") for r in others_rows)
    top = apply_rate(base, cap)
    if total + others <= top + len(others_rows):        # tiap skema dibulatkan sendiri ke sen → selisih 1 sen per skema lain
        return
    amount = lambda sen: rp(cents_to_float(sen))  # noqa: E731
    also = f" ditambah insentif lain bulan itu {amount(others)}" if others else ""
    then = "" if on == today_str() else (f" Yang dipakai adalah batas pada {date_label(on)}, saat insentif ini dihitung. Bila "
                                         "batasnya sudah diganti, minta HR menghitung ulang.")
    raise ValidationError(f"Insentif {period_label(period)} sebesar {amount(total)}{also} melebihi {shown}, yaitu {amount(top)}. "
                          "Turunkan nilai skemanya, atau minta pemilik mengganti batasnya di Admin › Business Rules › Control "
                          f"limits.{then}", field="scheme_id")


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
    if not payload.get("employee_ids"):
        raise ValidationError(f"Skema ini {NO_RECIPIENT}.", field="employee_ids")
    await _assert_scheme_rate(payload)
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


async def update_scheme(scheme_id: str, payload: dict, *, user: dict) -> dict:
    """Ubah nilai, penerima, atau nama skema, atau matikan. Kode, cakupan, dan jenisnya tetap; hitungan yang sudah ada tidak
    berubah sampai dihitung ulang."""
    db = get_db()
    d = await db.incentive_schemes.find_one({"id": scheme_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Skema insentif tidak ditemukan")
    patch = {k: payload[k] for k in ("name", "rule_data", "employee_ids", "notes", "active") if payload.get(k) is not None}
    new = {**d, **patch}
    if not (new.get("name") or "").strip():
        raise ValidationError("Nama skema wajib diisi", field="name")
    if new.get("active"):       # yang dimatikan tidak diperiksa, supaya skema lama di atas batas tetap bisa dimatikan
        if not new.get("employee_ids"):
            raise ValidationError(f"Skema ini {NO_RECIPIENT}.", field="employee_ids")
        await _assert_scheme_rate(new)
    await db.incentive_schemes.update_one({"id": scheme_id}, {"$set": {**patch, "updated_at": _now(), "updated_by": user["id"]}})
    await audit_log(user_id=user["id"], entity_type="incentive_scheme", entity_id=scheme_id, action="update",
                    before={k: d.get(k) for k in patch}, after=patch)
    return serialize(await db.incentive_schemes.find_one({"id": scheme_id}))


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


PENDING_STATUSES = ("calculated", "approved", "rejected")   # run dihitung/disetujui/ditolak, belum diposting
HAS_VALUE = {"total_amount_sen": {"$ne": 0}}                # target tidak tercapai (Rp 0) = tidak ada yang diposting


async def count_pending_runs(period: str, *, outlet_ids: Optional[list[str]] = None) -> int:
    """Fungsi baca resmi: run insentif menunggu posting (`outlet_ids` None = Group)."""
    q: dict = {"deleted_at": None, "period": period, "status": {"$in": list(PENDING_STATUSES)}, **HAS_VALUE}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    return await get_db().incentive_runs.count_documents(q)


async def pending_runs(period: str) -> list[dict]:
    """Fungsi baca resmi: run insentif yang belum diposting (beserta `allocations`)."""
    return await get_db().incentive_runs.find(
        {"period": period, "status": {"$in": list(PENDING_STATUSES)}, "deleted_at": None, **HAS_VALUE}).to_list(None)


async def posted_runs(period: str) -> list[dict]:
    """Fungsi baca resmi: run insentif posted (beserta `allocations`) — sumber variabel payroll."""
    return await get_db().incentive_runs.find({"period": period, "status": "posted", "deleted_at": None}).to_list(None)


async def final_runs(period: str) -> list[dict]:
    """Fungsi baca resmi: run insentif yang sedang atau sudah diposting, jadi penjualan dasarnya tidak boleh berubah lagi."""
    return await get_db().incentive_runs.find(
        {"period": period, "status": {"$in": ["posting", "posted", "reversing"]}, "deleted_at": None}).to_list(None)


async def outlet_period_totals(*, period: str, outlet_ids: Optional[list[str]] = None,
                               statuses: Optional[list[str]] = None) -> dict[str, float]:
    """Fungsi baca resmi: total insentif per toko untuk satu periode (YYYY-MM) → {outlet_id: total}.

    Satu run = satu (skema, periode, toko); totalnya `total_amount` (= jumlah `allocations[].amount`) dan dibebankan
    ke `outlet_id` run — sama dengan dimensi toko jurnal insentif (journal_service.post_for_incentive). Run skema
    tanpa toko (cakupan brand/grup) tidak dihitung ke toko mana pun. `statuses` None = semua run yang masih berlaku
    (calculated/approved/posted, tanpa yang ditolak atau dibatalkan); isi mis. ["posted"] untuk angka yang sudah dijurnal.
    """
    db = get_db()
    match: dict = {"deleted_at": None, "period": period, "outlet_id": {"$nin": [None, ""]},
                   "status": {"$nin": list(VOID_STATUSES)}}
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
    outlet = await db.outlets.find_one({"id": d.get("outlet_id")}, {"_id": 0, "name": 1})
    held = await _sales_block(d) if d.get("status") in ("calculated", "approved") else None
    ahead = d.get("status") in PENDING_STATUSES and d.get("allocations")       # masih akan diposting: apa yang menunggu di depan
    return {**serialize(d), "outlet_name": (outlet or {}).get("name"), "approve_blocked": held,
            "post_warnings": await staff_pay_approval.incomplete_month(d["period"], d.get("outlet_id")) if ahead else [],
            "post_blocked": await _payroll_block(d) if ahead else None}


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
    if not emp_ids:
        raise ValidationError(f"Skema {scheme.get('name')} {NO_RECIPIENT} yang masih bekerja, dengan membuat skema baru.",
                              field="scheme_id")
    allocations: list[dict] = []
    if total_amount > 0:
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

    # Batasnya untuk semua skema satu toko & bulan: dua skema yang dihitung bersamaan tidak boleh sama-sama lolos.
    async with short_lock(f"incentive:{period}", message="Insentif bulan ini sedang dihitung orang lain. Coba lagi sebentar."):
        run_id = await _save_run(scheme, {
            "period": period, "outlet_id": outlet_id, "brand_id": payload.get("brand_id"), "base_sen": base_sen,
            "total_sen": total_amount, "allocations": allocations, "excluded": excluded, "notes": payload.get("notes")}, user=user)
    await audit_log(user_id=user["id"], entity_type="incentive_run",
                    entity_id=run_id, action="calculate",
                    after={"scheme_id": scheme_id, "period": period})
    run = await get_run(run_id)
    if total_amount > 0:
        await staff_pay_approval.tell_finance(
            "incentive_run", run, actor=user, body=f"{run.get('scheme_name')}, {period_label(period)}: {rp(run['total_amount'])} "
                                                   f"untuk {len(allocations)} orang.")
    return run


async def _save_run(scheme: dict, calc: dict, *, user: dict) -> str:
    """Simpan hasil hitungan (perbarui yang belum dibukukan, atau dokumen baru) sesudah lolos batas → id run."""
    db = get_db()
    scheme_id, period, outlet_id = scheme["id"], calc["period"], calc["outlet_id"]
    mine = {"scheme_id": scheme_id, "period": period, "outlet_id": outlet_id, "deleted_at": None}
    existing = await db.incentive_runs.find_one({**mine, "status": {"$ne": "cancelled"}})
    if existing and existing["status"] in ("posted", "posting"):
        raise ConflictError("Insentif ini sudah diposting. Untuk menghitung ulang, batalkan dulu di Keuangan › Uang Karyawan "
                            "(selama belum ikut payroll yang disetujui).")
    await _assert_within_limit({**calc, "id": (existing or {}).get("id")})
    common = {
        "scheme_id": scheme_id,
        "scheme_name": scheme.get("name"),
        "period": period,
        "outlet_id": outlet_id,
        "brand_id": calc["brand_id"],
        **dual("base_sales", calc["base_sen"]),
        "allocations": calc["allocations"],
        **dual("total_amount", calc["total_sen"]), **money_mark("incentive_runs"),
        "excluded_employee_ids": calc["excluded"],
        "status": "calculated",
        "calculated_at": _now(), "calculated_by": user["id"],
        "updated_at": _now(),
        "notes": calc["notes"],
    }
    # Audit data 2026-12-12 L-07 (insentif): sama dengan service charge — hitung ulang ber-CAS status, dokumen baru
    # dijaga index unik `inc_scheme_period_outlet_live_unique` (core/db.py); hitung bersamaan → 409, bukan run kembar.
    if existing:
        res = await db.incentive_runs.update_one(
            {"id": existing["id"], "status": {"$in": ["calculated", "approved", "rejected"]}, "deleted_at": None},
            {"$set": common, "$unset": staff_pay_approval.CLEAR})
        if not res.matched_count:
            raise ConflictError("Insentif periode ini sedang diproses pengguna lain — muat ulang halaman")
        run_id = existing["id"]
    else:
        cancelled = await db.incentive_runs.count_documents({**mine, "status": "cancelled"})
        doc_no = f"INC-{period}-{(scheme.get('code') or 'GEN')}" + (f"-R{cancelled + 1}" if cancelled else "")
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
    return run_id


async def _sales_block(d: dict) -> Optional[str]:
    """Mengapa insentif ini harus dihitung ulang dulu (None = penjualan dasarnya masih sama dengan saat dihitung)."""
    outlet_id = d.get("outlet_id") or None
    return await staff_pay_approval.sales_changed(
        d["period"], outlet_id=outlet_id, label="penjualan", then_sen=read_cents(d, "base_sales"),
        now_sen=await outlet_reads.sum_net_revenue_sen(status=outlet_reads.SALES_VALIDATED, month=d["period"], outlet=outlet_id))


async def _payroll_block(d: dict) -> Optional[str]:
    """Mengapa insentif ini tidak bisa lagi ikut payroll: payroll toko penerimanya sudah disetujui atau diposting."""
    from services._hr.service_charge import payroll_block_reason
    ids = [a["employee_id"] for a in d.get("allocations") or [] if a.get("employee_id")]
    outlets = [e.get("outlet_id") async for e in get_db().employees.find({"id": {"$in": ids}}, {"outlet_id": 1})]
    return await payroll_block_reason(get_db(), d["period"], outlets, "Insentif") if outlets else None


async def _assert_payable(d: dict) -> None:
    """Diperiksa lagi saat disetujui & dibukukan: penjualan yang berubah (M-462), hitungan lama (sebelum ada batas), dan batas
    yang sudah diturunkan."""
    if not d.get("allocations"):
        raise ValidationError("Insentif ini tidak punya nilai atau penerima, jadi tidak ada yang bisa dibayar.")
    held = await _sales_block(d)
    if held:
        raise ConflictError(held, code="SALES_BASIS_CHANGED")
    await _assert_within_limit({**d, "base_sen": read_cents(d, "base_sales"), "total_sen": read_cents(d, "total_amount")})


async def approve_incentive(run_id: str, *, user: dict) -> dict:
    """Disetujui manajer keuangan, bukan penghitungnya (M-365)."""
    d = await staff_pay_approval.load("incentive_run", run_id)
    async with staff_pay_approval.sales_basis_lock(d["period"]):
        if d["status"] == "calculated":
            await _assert_payable(d)
        await staff_pay_approval.approve("incentive_run", d, user=user)
    return await get_run(run_id)


async def reject_incentive(run_id: str, *, user: dict, reason: Optional[str]) -> dict:
    await staff_pay_approval.reject("incentive_run", await staff_pay_approval.load("incentive_run", run_id), user=user,
                                    reason=reason)
    return await get_run(run_id)


async def post_incentive(run_id: str, *, user: dict, confirm_incomplete: bool = False) -> dict:
    db = get_db()
    d = await db.incentive_runs.find_one({"id": run_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Incentive run tidak ditemukan")
    if d["status"] != "approved":
        raise ValidationError(moved_on("Insentif ini", staff_pay_approval.on_screen(d["status"]), "tidak bisa diposting"))
    await enforce_sod("incentive_run", d, user, action="post")
    async with staff_pay_approval.sales_basis_lock(d["period"]):
        blocked = await _payroll_block(d)
        if blocked:
            raise ValidationError(blocked)
        await _assert_payable(d)            # sebelum pertanyaan "belum lengkap": yang ini tidak punya pilihan lanjut
        warnings = await staff_pay_approval.incomplete_month(d["period"], d.get("outlet_id"))
        sure = staff_pay_approval.confirm_incomplete("incentive_run", warnings, confirm_incomplete, user=user)
        if not await db.incentive_runs.find_one_and_update(
                {"id": run_id, "status": "approved", "calculated_at": d.get("calculated_at")},
                {"$set": {"status": "posting", "updated_at": _now()}}):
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
    if sure:
        update["incomplete_confirm"] = sure
    await db.incentive_runs.update_one({"id": run_id}, {"$set": update})
    await audit_log(user_id=user["id"], entity_type="incentive_run", entity_id=run_id, action="post",
                    reason=f"Tetap diposting: {' '.join(warnings)}" if warnings else None)
    return await get_run(run_id)


async def cancel_incentive(run_id: str, *, user: dict, reason: Optional[str]) -> dict:
    """Batalkan insentif yang sudah diposting: jurnal dibalik di tanggal yang sama, lalu penjualannya bisa dibuka kembali
    (M-462) dan insentifnya dihitung ulang (`staff_pay_approval.cancel`)."""
    from services._hr_payroll.cycle import locked_payroll_paying
    d = await staff_pay_approval.load("incentive_run", run_id)
    staff = [a["employee_id"] for a in d.get("allocations") or []]
    await staff_pay_approval.cancel(
        "incentive_run", d, user=user, reason=reason,
        paid_by=lambda: locked_payroll_paying(get_db(), d["period"], staff),
        reverse=lambda why: staff_pay_approval.reverse_entry("incentive_run", d, user=user, reason=why))
    return await get_run(run_id)
