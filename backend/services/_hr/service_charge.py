"""HR sub-module: Service Charge.

Auto-extracted from former monolithic hr_service.py for maintainability.
"""
import calendar
import uuid
from typing import Optional

from pymongo.errors import DuplicateKeyError

from core.audit import log as audit_log
from core.claims import claim_transition, release_claim
from core.clock import period_label, today_str
from core.scope import outlet_condition, and_outlet_scope
from core.db import get_db, serialize
from core.exceptions import (
    ConflictError, NotFoundError, ValidationError,
)
from core.money import allocate, apply_rate, cents_to_float, dual, read_cents
from core.tx import run_in_transaction
from services import journal_service, outlet_reads
from services._approval.permissions import enforce_sod
from services._hr import staff_pay_approval, workdays
from services._money.spec import mark as money_mark
from services.hr_constants import _now, _today, _period_now
from services._hr.lb_fund import _lb_ledger_add
from utils.rupiah import rp

# Status yang masih boleh dihitung ulang (sebelum posting) — dipakai CAS di calculate_service_charge
RECALCULABLE = ("calculated", "approved", "rejected")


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


# Status service charge yang sudah dihitung tetapi belum diposting (menunggu distribusi); ditolak = menunggu HR lagi.
PENDING_STATUSES = RECALCULABLE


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


async def live_service_charge(period: str, *, outlet_id: Optional[str] = None) -> list[dict]:
    """Fungsi baca resmi: service charge periode ini yang tidak dibatalkan (`outlet_id` None = semua toko)."""
    q: dict = {"period": period, "status": {"$ne": "cancelled"}, "deleted_at": None}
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
    if s.get("status") in PENDING_STATUSES:
        s["approve_blocked"] = await _approval_block(d)
        s["post_warnings"] = await _post_warnings(d)
        s["post_blocked"] = await payroll_block_reason(db, d["period"], [d.get("outlet_id")], "Service charge")
    return s


_BULAN = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")


def _tgl(iso: str) -> str:
    return f"{int(iso[8:10])} {_BULAN[int(iso[5:7]) - 1]} {iso[:4]}"


async def _post_warnings(d: dict) -> list[str]:
    """M-363: alasan service charge ini kemungkinan belum lengkap bila diposting sekarang (kosong = aman). Penjualan
    yang masuk sesudah posting tidak ikut dibagi ke karyawan."""
    period, crit = d["period"], {"outlet": d.get("outlet_id"), "month": d["period"]}
    last_day = calendar.monthrange(int(period[:4]), int(period[5:7]))[1]
    out: list[str] = []
    if today_str() <= f"{period}-{last_day:02d}":
        days = await outlet_reads.find_sales(status=outlet_reads.SALES_VALIDATED, projection={"_id": 0, "sales_date": 1},
                                             **crit)
        dates = sorted({x["sales_date"] for x in days if x.get("sales_date")})
        seen = f"penjualan tervalidasi baru {len(dates)} dari {last_day} hari"
        out.append(f"Bulan {period} belum selesai: {seen}{f', terakhir {_tgl(dates[-1])}' if dates else ''}. "
                   "Penjualan sesudahnya tidak ikut dibagi.")
    waiting = await outlet_reads.count_awaiting_validation(**crit)
    if waiting:
        out.append(f"{waiting} laporan penjualan bulan ini masih menunggu validasi Finance dan belum ikut dihitung.")
    changed = await staff_pay_approval.sales_changed(
        period, outlet_id=d.get("outlet_id"), label="service charge", then_sen=read_cents(d, "gross_service"),
        now_sen=await outlet_reads.sum_service_charge_sen(status=outlet_reads.SALES_VALIDATED, **crit))
    return out + ([changed] if changed else [])


async def _approval_block(d: dict) -> Optional[str]:
    """Mengapa hitungan ini belum bisa disetujui maupun dibukukan (None = bisa): toko tanpa karyawan ditahan (M-364), dan
    hari kerjanya harus masih sama dengan yang tercatat (M-362 — juga menangkap hitungan lama yang memakai 22 hari)."""
    if not d.get("allocations"):
        o = await get_db().outlets.find_one({"id": d.get("outlet_id")}, {"_id": 0, "name": 1}) or {}
        return (f"{o.get('name') or 'Toko ini'} belum punya karyawan, jadi service charge {period_label(d['period'])} ditahan: "
                "belum ada penerimanya. Isi Karyawan toko itu di portal HR, isi hari kerjanya, lalu hitung ulang.")
    return await workdays.recount_reason(d)


async def _assert_payable(d: dict) -> None:
    blocked = await _approval_block(d)
    if blocked:
        raise ConflictError(blocked, code="SERVICE_CHARGE_HELD")


async def service_charge_policy(outlet_id: str, period: str, *, outlet: Optional[dict] = None) -> dict:
    """M-383: potongan yang berlaku untuk toko & periode ini dari aturan admin, digabung per isian (toko → brand → Group → bawaan),
    dan asalnya: `sources` per isian, `source` = yang paling khusus di antaranya (outlet | brand | group | default). Dipakai
    hitungan maupun isian awal formulir."""
    from services import business_rules_service  # local import to avoid cycle
    outlet = outlet or await get_db().outlets.find_one({"id": outlet_id, "deleted_at": None})
    if not outlet:
        raise ValidationError("Outlet tidak ditemukan")
    eff = await business_rules_service.resolve("service_charge_policy", outlet_id=outlet_id, brand_id=outlet.get("brand_id"),
                                               on_date=f"{period}-01")
    sources = {k: (r or {}).get("scope_type") or "default" for k, r in eff.sources.items()}
    return {"lb_pct": float(eff.values["lb_pct"]), "ld_pct": float(eff.values["ld_pct"]), "sources": sources,
            "source": min(sources.values(), key=("outlet", "brand", "group", "default").index),
            "effective_from": (eff.rule or {}).get("effective_from"), "rule": eff.rule}


async def calculate_service_charge(payload: dict, *, user: dict) -> dict:
    """Calculate service charge for period/outlet:
    - Sum service_charge from validated daily_sales for outlet+period
    - Deduct LB% and LD% (defaults from `service_charge_policy` business rule
      resolved via outlet → brand → group hierarchy if not explicitly provided)
    - Distribute the remainder by the working days the store manager filled in and sent to HR (M-362)
    """
    db = get_db()
    period = payload.get("period") or _period_now()
    outlet_id = payload.get("outlet_id")
    if not outlet_id:
        raise ValidationError("outlet_id wajib")
    outlet = await db.outlets.find_one({"id": outlet_id, "deleted_at": None})
    if not outlet:
        raise ValidationError("Outlet tidak ditemukan")

    # M-383: persen yang tidak dikirim mengikuti aturan admin; yang diisi tangan dicatat (`pct_manual`)
    rates = await service_charge_policy(outlet_id, period, outlet=outlet)
    policy = rates["rule"]
    manual = any(payload.get(k) is not None and float(payload[k]) != rates[k] for k in ("lb_pct", "ld_pct"))
    lb_pct = float(payload["lb_pct"]) if payload.get("lb_pct") is not None else rates["lb_pct"]
    ld_pct = float(payload["ld_pct"]) if payload.get("ld_pct") is not None else rates["ld_pct"]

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

    # M-362: hari kerja dari manajer toko; belum lengkap → ditolak menyebut namanya. Tidak ada angka bawaan.
    staff = (await workdays.ready_sheet(period, outlet_id))["rows"]
    days = [r["days"] for r in staff]
    total_days = sum(days)
    if staff and total_days <= 0 and distributable > 0:
        raise ConflictError(f"Hari kerja {period_label(period)} di {outlet.get('name')} semuanya 0, jadi tidak ada yang bisa "
                            "menerima service charge. Betulkan dulu lewat tombol Hari kerja.", code="WORKDAYS_NOT_READY")
    # P3/F5: porsi per karyawan sebanding hari kerja lewat `money.allocate` (sisa terbesar) → Σ porsi = distributable
    # tepat. Dulu tiap porsi dibulatkan sendiri (round(…, 2)) sehingga Σ bisa selisih beberapa sen dari jurnal.
    shares = allocate(distributable, days) if distributable > 0 and total_days > 0 else [0] * len(staff)
    allocations = [{"employee_id": r["employee_id"], "employee_name": r["employee_name"], "days_worked": r["days"],
                    "share_pct": round(r["days"] / total_days * 100, 2) if distributable > 0 and total_days else 0,
                    **dual("amount", amount)}
                   for r, amount in zip(staff, shares)]

    # Upsert (one per period+outlet) — keep status flow safe
    # M-363: yang sudah dibatalkan tetap tersimpan; hitung lagi = dokumen baru (jurnalnya unik per id dokumen)
    mine = {"period": period, "outlet_id": outlet_id, "deleted_at": None}
    existing = await db.service_charge_periods.find_one({**mine, "status": {"$ne": "cancelled"}})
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
        **({"pct_manual": True} if manual else {}),
    }
    # Audit data 2026-12-12 L-07 / E-13 / R4-07: hitung bersamaan dulu membuat dokumen kembar (find lalu insert; index
    # unik memakai status yang tak pernah ditulis). Sekarang: hitung ulang = update ber-CAS status (dokumen yang sudah
    # posting/posted tak bisa ditimpa), dokumen baru dijaga index unik `sc_period_outlet_live_unique` (core/db.py).
    if existing:
        if existing["status"] in ("posted", "posting"):
            raise ConflictError("Service charge periode ini sudah diposting. Untuk menghitung ulang, buka detailnya lalu "
                                "pilih Batalkan (selama belum ikut payroll yang disetujui).")
        res = await db.service_charge_periods.update_one(
            {"id": existing["id"], "status": {"$in": list(RECALCULABLE)}, "deleted_at": None},
            {"$set": common, "$unset": {**staff_pay_approval.CLEAR, **({} if manual else {"pct_manual": ""})}})
        if not res.matched_count:
            raise ConflictError("Service charge periode ini sedang diproses pengguna lain — muat ulang halaman")
        sc_id = existing["id"]
    else:
        cancelled = await db.service_charge_periods.count_documents({**mine, "status": "cancelled"})
        doc = {
            "id": str(uuid.uuid4()),
            "doc_no": f"SC-{period}-{outlet.get('code','')}" + (f"-R{cancelled + 1}" if cancelled else ""),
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
    res = await get_service_charge(sc_id)
    if not res["approve_blocked"]:
        await staff_pay_approval.tell_finance(
            "service_charge", res, actor=user,
            body=f"{res['outlet_name']}, {period_label(period)}: {rp(res['distributable'])} untuk {len(staff)} orang.")
    return res


async def payroll_block_reason(db, period: str, outlet_ids: list, label: str) -> Optional[str]:
    """Kenapa service charge/insentif ini tidak bisa lagi ikut payroll, beserta jalan keluarnya (None = masih bisa).
    Yang diposting sesudah payroll disetujui akan diakru tetapi tidak pernah dibayarkan."""
    from services._hr_payroll.cycle import open_payroll_covering
    for oid in set(outlet_ids) or {None}:
        p = await open_payroll_covering(db, period, oid, ["approved", "posting", "posted"])
        if not p:
            continue
        head = f"{label} tidak bisa diposting: payroll {p.get('doc_no')} periode {period} sudah "
        if p.get("status") == "approved":
            return head + (f"disetujui tanpa nilai ini. Batalkan payroll itu, posting {label.lower()} ini, lalu buat "
                           "ulang payroll-nya.")
        account = "kewajiban service charge" if label == "Service charge" else "beban insentif"
        return head + ("diposting tanpa nilai ini, dan sistem belum bisa memindahkannya ke payroll bulan berikutnya. "
                       "Minta Finance membayar bagian karyawan lewat Payment (penerima: karyawan, akun debit: "
                       f"{account}). Biarkan dokumen ini sebagai dasar pembagiannya.")
    return None


async def assert_payroll_open(db, period: str, outlet_ids: list, label: str) -> None:
    """Variable pay posted after payroll is approved/posted would be accrued but never paid out."""
    blocked = await payroll_block_reason(db, period, outlet_ids, label)
    if blocked:
        raise ValidationError(blocked)


async def approve_service_charge(sc_id: str, *, user: dict) -> dict:
    """Disetujui manajer keuangan, bukan penghitungnya; toko tanpa karyawan & hari kerja yang berubah ditolak."""
    d = await staff_pay_approval.load("service_charge", sc_id)
    if d["status"] == "calculated":
        await _assert_payable(d)
    await staff_pay_approval.approve("service_charge", d, user=user)
    return await get_service_charge(sc_id)


async def reject_service_charge(sc_id: str, *, user: dict, reason: Optional[str]) -> dict:
    await staff_pay_approval.reject("service_charge", await staff_pay_approval.load("service_charge", sc_id), user=user,
                                    reason=reason)
    return await get_service_charge(sc_id)


async def post_service_charge(sc_id: str, *, user: dict, confirm_incomplete: bool = False) -> dict:
    db = get_db()
    d = await db.service_charge_periods.find_one({"id": sc_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Service charge tidak ditemukan")
    if d["status"] != "approved":
        raise ValidationError(f"Service charge harus di-approve dulu. Status saat ini: {d['status']}")
    await enforce_sod("service_charge", d, user, action="post")
    await assert_payroll_open(db, d["period"], [d.get("outlet_id")], "Service charge")
    # atomic claim: a double click / concurrent post cannot write the LB ledger twice. Penjualan dan hari kerja diperiksa sambil
    # dikunci: penjualan yang dibuka kembali atau pembetulan HR yang bersamaan tidak lolos di antara pemeriksaan dan klaim.
    async with staff_pay_approval.sales_basis_lock(d["period"]), workdays.lock(d["period"], d["outlet_id"]):
        warnings = await _post_warnings(d)
        if warnings and not confirm_incomplete:
            raise ConflictError(" ".join(warnings), code="SERVICE_CHARGE_INCOMPLETE")
        await _assert_payable(d)
        if not await db.service_charge_periods.find_one_and_update(
                {"id": sc_id, "status": "approved", "calculated_at": d.get("calculated_at")},
                {"$set": {"status": "posting", "updated_at": _now()}}):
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
    if warnings:   # keputusan sadar: siapa, kapan, apa yang sudah diperingatkan
        update["incomplete_confirm"] = {"by": user["id"], "at": _now(), "reasons": warnings}
    await db.service_charge_periods.update_one({"id": sc_id}, {"$set": update})
    await audit_log(user_id=user["id"], entity_type="service_charge", entity_id=sc_id, action="post",
                    reason=f"Tetap diposting: {' '.join(warnings)}" if warnings else None)
    return await get_service_charge(sc_id)


async def cancel_service_charge(sc_id: str, *, user: dict, reason: Optional[str]) -> dict:
    """M-363: batalkan service charge yang sudah diposting — jurnal dibalik di tanggal yang sama, dana L&B keluar lagi —
    selama belum ikut payroll yang disetujui/diposting. Dokumennya tetap terlihat ("cancelled"); hitung lagi = dokumen
    baru. Klaim `posted → reversing` dulu, lalu semua tulisan dalam satu transaksi."""
    from services._hr_payroll.cycle import open_payroll_covering
    db = get_db()
    d = await db.service_charge_periods.find_one({"id": sc_id, "deleted_at": None})
    if not d:
        raise NotFoundError("Service charge tidak ditemukan")
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValidationError("Alasan pembatalan wajib diisi (minimal 5 huruf)", field="reason")
    if d["status"] in RECALCULABLE:
        raise ConflictError("Service charge ini belum diposting — cukup hitung ulang, tidak perlu dibatalkan")
    await claim_transition("service_charge_periods", sc_id, "posted", "reversing",
                           set_fields={"claimed_at": _now(), "claim_from": "posted"},
                           message="Service charge sudah/sedang dibatalkan pengguna lain — muat ulang halaman")

    async def _write() -> None:
        rev_id = await _reverse_posting(d, user=user, reason=reason)
        await claim_transition("service_charge_periods", sc_id, "reversing", "cancelled",
                               set_fields={"cancelled_at": _now(), "cancelled_by": user["id"], "cancel_reason": reason,
                                           "reversal_je_id": rev_id}, unset=["claimed_at", "claim_from"])

    try:
        # dicek SESUDAH klaim: payroll yang disetujui bersamaan melihat sumbernya berubah (`_assert_sources_unchanged`)
        p = await open_payroll_covering(db, d["period"], d.get("outlet_id"), ["approved", "posting", "posted"])
        if p:
            raise ConflictError(
                f"Tidak bisa dibatalkan: payroll {p.get('doc_no')} periode {d['period']} sudah {p.get('status')} dan "
                "memuat pembagian ini. Batalkan payroll itu dulu selama belum diposting.")
        await run_in_transaction(_write)
    except BaseException:
        # aman diulang: `_reverse_posting` melewati langkah yang sudah tertulis (mode tanpa transaksi)
        await release_claim("service_charge_periods", sc_id, "reversing", "posted", unset=["claimed_at", "claim_from"])
        raise
    await audit_log(user_id=user["id"], entity_type="service_charge", entity_id=sc_id, action="cancel", reason=reason)
    return await get_service_charge(sc_id)


async def _reverse_posting(d: dict, *, user: dict, reason: str) -> Optional[str]:
    """Balik jurnal & mutasi L&B satu service charge; langkah yang sudah pernah tertulis dilewati. → id jurnal pembalik."""
    from services._finance.journals import get_journal, reverse_journal
    lb = read_cents(d, "lb_amount")
    ref = {"source_type": "service_charge_cancel", "source_id": d["id"]}
    rev_id = None
    if d.get("journal_entry_id"):
        je = await get_journal(d["journal_entry_id"])
        rev_id = je.get("reversal_je_id") or (await reverse_journal(
            je["id"], user=user, reason=f"Pembatalan service charge {d.get('doc_no')}: {reason}",
            allow_sources=("service_charge",), entry_date=je.get("entry_date")))["id"]
    if lb > 0 and not await get_db().lb_fund_ledger.find_one(ref, {"_id": 1}):
        await _lb_ledger_add(entry_date=_today(), direction="out", amount=cents_to_float(lb), **ref,
                             outlet_id=d.get("outlet_id"),
                             description=f"Pembatalan potongan L&B service charge {d.get('period')}")
    return rev_id
