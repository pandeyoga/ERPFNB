"""P1-2 payroll: lembur → payroll (S-08 / A3-08 / E-17), cicilan kasbon (L-45 / A3-09 / A3-14 / E-28 / E-54),
`post_payroll` idempoten & atomik (L-19 / A3-15 / E-55 / R2-16). Audit data 2026-12-12.

Tes kontrak lewat produsen asli: karyawan tertaut akun → `self_service.request_overtime` → `decide_overtime`
(manajer toko berlingkup) → `create_payroll`/`approve_payroll`/`post_payroll`; kasbon lewat `advances.create_advance`
→ submit → approve; alur kerja persetujuan lewat `approval_service` (`create_workflow` + `evaluate`). Injeksi galat
memakai `tests/fake_tx.py` (replica set & fallback standalone) seperti `tests/test_tx_money_flows.py`.
Upah lembur: PP 35/2021 (sumber sekunder — perlu konsultan ketenagakerjaan).
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db
from core import tx
from core.exceptions import ConflictError, ValidationError
from tests.fake_tx import TxDb
from tests.kasbon import no_advance_cap, pay_advance
from tests.race import race, yield_db_ops


def run(c):
    return asyncio.run(c)


def _user(code: str, **kw) -> dict:
    return {"id": f"u-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"], **kw}


A, B = _user("a"), _user("b")                  # A = HR pembuat payroll, B = penyetuju/eksekutor (SoD)
MGR1 = _user("m1", outlet_ids=["o-1"], permissions=["hr.overtime.approve"])   # manajer toko o-1 (berlingkup)
STAFF = _user("s1", permissions=[])            # karyawan e-1 (tertaut user_id)
NIK = "3201010101900009"                       # NIK sintetis
UPAH = 3_460_000                               # → upah sejam tepat 20.000 (1/173)


def _mk(monkeypatch, supports_tx: bool) -> TxDb:
    fake = TxDb(mongomock_motor.AsyncMongoMockClient()["p1_payroll_ot"], supports_tx=supports_tx)
    monkeypatch.setattr(core_db, "_db", fake)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.setattr(tx, "_warned", False)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return fake


@pytest.fixture()
def rs(monkeypatch):
    return _mk(monkeypatch, True)


@pytest.fixture()
def standalone(monkeypatch):
    return _mk(monkeypatch, False)


async def _base() -> None:
    from seed import seed_production as sp
    from services import gl_mapping
    db = core_db.get_db()
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*"], "deleted_at": None})
    for u in (A, B, MGR1, STAFF):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.outlets.insert_many([
        {"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True, "deleted_at": None},
        {"id": "o-2", "code": "T2", "name": "Toko Dua", "brand_id": "b-1", "active": True, "deleted_at": None}])
    from services._hr_payroll.salary_master import set_salary_master
    await db.employees.insert_one({"id": "e-1", "code": "E1", "full_name": "Karyawan Satu", "outlet_id": "o-1",
                                   "status": "active", "user_id": STAFF["id"], "nik": NIK, "deleted_at": None,
                                   "join_date": "2026-11-01"})          # M-369: tidak ada payroll sebelum November
    await set_salary_master("e-1", {"basic_salary": UPAH, "bpjs_enrolled": False, "ptkp_status": "TK/0",
                                    "prior_income": "none"}, user=A)
    await no_advance_cap()


async def _overtime(date: str, start: str, end: str, *, approve: bool | None = True) -> dict:
    from services import self_service as ss
    ot = await ss.request_overtime(STAFF, date=date, start_time=start, end_time=end, reason="Stok opname")
    if approve is None:
        return ot
    return await ss.decide_overtime(ot["id"], user=MGR1, approve=approve, note=None if approve else "Tidak perlu")


def _line(c: dict) -> dict:
    return next(x for x in c["employees"] if x["employee_id"] == "e-1")


async def _ot_state() -> list:
    db = core_db.get_db()
    return sorted([(o["date"], o["status"], o.get("payroll_cycle_id") is not None, bool(o.get("paid_in_payroll")))
                   async for o in db.overtime_requests.find({})])


# ── lembur ────────────────────────────────────────────────────────────────────────────────────────────────────

def test_approved_overtime_paid_once_through_payroll(standalone):
    """S-08 / E-17: lembur disetujui manajer toko → masuk payroll (1,5× jam pertama, 2× berikutnya, 1/173 upah),
    dikunci ke siklus, dilepas saat batal, ditandai dibayar saat posting, TIDAK dibayar lagi bulan berikutnya.
    Pengajuan ditolak/belum diputus tidak ikut. Lembur bulan lalu yang baru disetujui ikut payroll berikutnya."""
    from services._hr_payroll.cycle import approve_payroll, cancel_payroll, create_payroll, post_payroll

    async def go():
        await _base()
        await _overtime("2026-11-03", "18:00", "21:00")              # 3 jam → (1,5 + 2 + 2) × 20.000 = 110.000
        await _overtime("2026-11-10", "18:00", "20:00")              # 2 jam → (1,5 + 2) × 20.000 = 70.000
        await _overtime("2026-11-12", "18:00", "20:00", approve=False)
        late = await _overtime("2026-11-20", "18:00", "19:00", approve=None)
        p1 = await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)
        st1 = await _ot_state()
        await cancel_payroll(p1["id"], "Generate ulang setelah koreksi", user=A)
        st_cancel = await _ot_state()
        p2 = await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)
        await approve_payroll(p2["id"], user=B)
        await post_payroll(p2["id"], user=B)
        from services import self_service as ss
        await ss.decide_overtime(late["id"], user=MGR1, approve=True)  # disetujui setelah payroll Nov diposting
        p3 = await create_payroll({"period": "2026-12", "outlet_id": "o-1"}, user=A)
        return p1, st1, st_cancel, p2, p3, await _ot_state()

    p1, st1, st_cancel, p2, p3, st_end = run(go())
    l1 = _line(p1)
    assert (l1["overtime_hours"], l1["overtime_pay"]) == (5.0, 180_000) and len(l1["overtime_ids"]) == 2
    assert l1["gross"] == UPAH + 180_000 and l1["pph21_bruto"] == UPAH + 180_000
    assert l1["pph21_components"]["lembur"] == 180_000 and p1["total_overtime"] == 180_000
    assert [s[2] for s in st1 if s[1] == "approved"] == [True, True]          # terkunci ke p1
    assert [s[2] for s in st_cancel if s[1] == "approved"] == [False, False]  # dilepas saat batal
    assert _line(p2)["overtime_pay"] == 180_000
    l3 = _line(p3)                                                             # hanya lembur 20 Nov (catch-up 1 jam)
    assert (l3["overtime_hours"], l3["overtime_pay"]) == (1.0, 30_000)
    paid = {s[0]: s[3] for s in st_end}
    assert paid == {"2026-11-03": True, "2026-11-10": True, "2026-11-12": False, "2026-11-20": False}


def test_overtime_limits_warn_and_decision_is_atomic(standalone, monkeypatch):
    """PP 35/2021 Pasal 26: > 4 jam/hari → peringatan di payroll. Dua manajer memutus bersamaan → satu keputusan
    (claim_transition), yang lain 409."""
    from services import self_service as ss
    from services._hr_payroll.cycle import create_payroll

    async def go():
        await _base()
        await _overtime("2026-11-03", "17:00", "23:00")                       # 6 jam
        ot = await _overtime("2026-11-04", "18:00", "19:00", approve=None)
        yield_db_ops(monkeypatch)
        ok, errs = await race(ss.decide_overtime(ot["id"], user=MGR1, approve=True),
                              ss.decide_overtime(ot["id"], user=B, approve=False, note="Tolak"))
        return ok, errs, await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)

    ok, errs, p = run(go())
    assert len(ok) == 1 and len(errs) == 1 and isinstance(errs[0], (ConflictError, ValidationError))
    assert any("> 4 jam/hari" in w for w in p["warnings"])


def test_manager_cannot_decide_other_store_overtime(standalone):
    """S-08 (lingkup): manajer toko o-2 tidak bisa memutus lembur karyawan toko o-1 (404)."""
    from core.exceptions import NotFoundError
    from services import self_service as ss

    async def go():
        await _base()
        ot = await _overtime("2026-11-03", "18:00", "19:00", approve=None)
        with pytest.raises((NotFoundError, ConflictError)):
            await ss.decide_overtime(ot["id"], user=_user("m2", outlet_ids=["o-2"], permissions=["hr.overtime.approve"]),
                                     approve=True)
    run(go())


# ── kasbon ────────────────────────────────────────────────────────────────────────────────────────────────────

async def _advance(principal: float, terms: int, advance_date: str) -> dict:
    from services._hr import advances
    adv = await advances.create_advance({"employee_id": "e-1", "principal": principal, "terms_months": terms,
                                         "advance_date": advance_date, "reason": "Biaya sekolah"}, user=A)
    await advances.submit_advance_for_approval(adv["id"], user=A)
    await advances.approve_advance(adv["id"], user=B)
    return await pay_advance(core_db.get_db(), adv["id"])


def test_overdue_installments_caught_up_oldest_first(standalone):
    """A3-14 / E-54: kasbon dengan jadwal mulai Sep, payroll pertama baru Nov → Sep+Okt+Nov dipotong (dulu hanya Nov,
    Sep/Okt menggantung selamanya). Sisa gaji tidak cukup → tertua dulu; cicilan terakhir dipotong sebesar sisa gaji, sisanya
    peringatan & dipotong bulan depan."""
    from services._hr_payroll.cycle import approve_payroll, create_payroll, post_payroll

    async def go():
        await _base()
        adv = await _advance(900_000, 3, "2026-08-10")                       # 300 rb × Sep/Okt/Nov
        big = await _advance(9_000_000, 3, "2026-08-11")                     # 3 jt × Sep/Okt/Nov (melebihi gaji)
        p = await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)
        await approve_payroll(p["id"], user=B)
        await post_payroll(p["id"], user=B)
        db = core_db.get_db()
        a1 = await db.employee_advances.find_one({"id": adv["id"]})
        a2 = await db.employee_advances.find_one({"id": big["id"]})
        # kueri E-54 (scripts/audit_impact.py) dengan batas "bulan berjalan" = Desember 2026
        e54 = [1 async for x in db.employee_advances.aggregate([
            {"$match": {"deleted_at": None, "status": "repaying"}}, {"$unwind": "$schedule"},
            {"$match": {"schedule.paid": {"$ne": True}, "schedule.period": {"$lt": "2026-12"}}}])]
        return p, a1, a2, len(e54)

    p, a1, a2, e54 = run(go())
    lines = _line(p)["advance_lines"]
    assert [(x["period"], x["amount"]) for x in lines] == [("2026-09", 300_000), ("2026-09", 3_000_000), ("2026-10", 160_000)]
    assert _line(p)["take_home"] == 0
    assert a1["status"] == "repaying" and [(s["period"], s["amount"], s["paid"]) for s in a1["schedule"]] == [
        ("2026-09", 300_000, True), ("2026-10", 160_000, True), ("2026-11", 300_000, False), ("2026-12", 140_000, False)]
    assert any("tetap terutang" in w for w in p["warnings"])
    assert any("jatuh tempo bulan sebelumnya" in w for w in p["warnings"])
    assert [s.get("paid", False) for s in a2["schedule"]] == [True, False, False]
    assert e54 == 3          # sisa jatuh tempo yang tidak muat gaji (Nov; Okt/Nov) — dilaporkan, bukan hilang


def test_overdue_installments_all_deducted_when_salary_allows(standalone):
    from services._hr_payroll.cycle import approve_payroll, create_payroll, post_payroll

    async def go():
        await _base()
        adv = await _advance(900_000, 3, "2026-08-10")
        p = await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)
        await approve_payroll(p["id"], user=B)
        await post_payroll(p["id"], user=B)
        return p, await core_db.get_db().employee_advances.find_one({"id": adv["id"]})

    p, adv = run(go())
    assert _line(p)["advance_repayment"] == 900_000 and adv["status"] == "settled"


def test_l45_advance_approval_tier_uses_principal(standalone):
    """L-45 / A3-09 / E-28: tier persetujuan kasbon membaca `principal` (dulu `amount` kosong → tier terendah)."""
    from services import approval_service
    from services._approval.workflow import create_workflow
    from services._hr import advances

    async def go():
        await _base()
        await create_workflow({"rule_data": {"entity_type": "employee_advance", "tiers": [
            {"min_amount": 0, "max_amount": 5_000_000, "label": "Kecil",
             "steps": [{"label": "HR", "any_of_perms": ["hr.advance.approve"]}]},
            {"min_amount": 5_000_000, "max_amount": None, "label": "Besar",
             "steps": [{"label": "HR", "any_of_perms": ["hr.advance.approve"]},
                       {"label": "Finance", "any_of_perms": ["finance.payment.approve"]}]}]}}, user=A)
        adv = await advances.create_advance({"employee_id": "e-1", "principal": 7_500_000, "terms_months": 3,
                                             "advance_date": "2026-11-01", "reason": "Renovasi"}, user=A)
        return await approval_service.evaluate("employee_advance", adv)

    st = run(go())
    assert st["amount"] == 7_500_000 and st["tier"]["label"] == "Besar" and len(st["steps"]) == 2


def test_manual_installment_cas_no_double_collection(standalone, monkeypatch):
    """A3-14: bayar tunai cicilan yang sama 2× bersamaan → satu JE & satu lunas, lainnya 409/400 (dulu array jadwal
    ditimpa tanpa CAS). Cicilan yang sudah dipotong payroll tidak bisa dibayar tunai."""
    from services._hr import advances

    async def go():
        await _base()
        adv = await _advance(600_000, 3, "2026-10-15")
        yield_db_ops(monkeypatch)
        ok, errs = await race(advances.mark_advance_installment_paid(adv["id"], "2026-11", user=B),
                              advances.mark_advance_installment_paid(adv["id"], "2026-11", user=B))
        db = core_db.get_db()
        jes = await db.journal_entries.count_documents({"source_type": "employee_advance_repayment"})
        a = await db.employee_advances.find_one({"id": adv["id"]})
        return ok, errs, jes, a

    ok, errs, jes, a = run(go())
    assert len(ok) == 1 and len(errs) == 1 and isinstance(errs[0], (ConflictError, ValidationError))
    assert jes == 1 and [s["paid"] for s in a["schedule"]] == [True, False, False]
    assert a["schedule"][0]["journal_entry_id"]


# ── posting idempoten & atomik ────────────────────────────────────────────────────────────────────────────────

async def _ready_payroll() -> dict:
    from services._hr_payroll.cycle import approve_payroll, create_payroll
    await _overtime("2026-11-03", "18:00", "21:00")
    adv = await _advance(600_000, 3, "2026-10-15")
    p = await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)
    await approve_payroll(p["id"], user=B)
    return {"payroll": p["id"], "advance": adv["id"]}


async def _state(s: dict) -> dict:
    db = core_db.get_db()
    adv = await db.employee_advances.find_one({"id": s["advance"]})
    cyc = await db.payroll_cycles.find_one({"id": s["payroll"]})
    return {"status": cyc["status"], "je": await db.journal_entries.count_documents(
                {"source_type": "payroll", "source_id": s["payroll"]}),
            "adv": [bool(x.get("paid")) for x in adv["schedule"]],
            "ot_paid": [bool(o.get("paid_in_payroll")) async for o in db.overtime_requests.find({})]}


def test_post_failure_mid_flow_with_transaction_leaves_nothing(rs):
    """L-19 / A3-15: galat saat menandai lembur dibayar (setelah JE + kasbon) → semua batal (tanpa JE, kasbon belum
    lunas, lembur belum dibayar), status kembali approved; posting ulang utuh dengan SATU JE."""
    from services._hr_payroll.cycle import post_payroll

    async def go():
        await _base()
        s = await _ready_payroll()
        rs.fail_on("overtime_requests", "update_many", RuntimeError("galat disuntik di tengah posting"))
        with pytest.raises(RuntimeError):
            await post_payroll(s["payroll"], user=B)
        mid = await _state(s)
        out = await post_payroll(s["payroll"], user=B)
        return mid, out, await _state(s)

    mid, out, end = run(go())
    assert mid == {"status": "approved", "je": 0, "adv": [False, False, False], "ot_paid": [False]}
    assert out["status"] == "posted" and out["journal_entry_id"] and "claimed_at" not in out
    assert end == {"status": "posted", "je": 1, "adv": [True, False, False], "ot_paid": [True]}


def test_post_failure_fallback_resumes_same_journal_and_cannot_cancel(standalone, monkeypatch):
    """Tanpa replica set: JE + cicilan sudah tertulis lalu galat (sebelum status maju) → status approved, berjurnal.
    Batal DITOLAK (PAYROLL_HAS_JOURNAL — dulu batal → generate ulang → JE gaji kedua, R2-16); posting ulang melanjutkan
    memakai JE yang sama (preflight menerima cicilan yang dilunasi payroll ini sendiri — dulu diblok "sudah dibayar di
    luar payroll" sehingga satu-satunya jalan = batal & generate ulang). Kueri E-55 (posted tanpa JE) & R2-16
    (siklus approved berjurnal; >1 JE gaji per periode/outlet) = 0."""
    from services._hr_payroll import cycle
    from services._hr_payroll.cycle import cancel_payroll, post_payroll

    real, armed = cycle._settle_advances, [True]

    async def settle_then_boom(*a, **k):
        await real(*a, **k)
        if armed[0]:
            armed[0] = False
            raise RuntimeError("galat disuntik setelah cicilan lunas")

    async def go():
        await _base()
        s = await _ready_payroll()
        monkeypatch.setattr(cycle, "_settle_advances", settle_then_boom)
        with pytest.raises(RuntimeError):
            await post_payroll(s["payroll"], user=B)
        mid = await _state(s)
        with pytest.raises(ConflictError) as ce:
            await cancel_payroll(s["payroll"], "Generate ulang saja", user=A)
        await post_payroll(s["payroll"], user=B)
        with pytest.raises(ConflictError):
            await post_payroll(s["payroll"], user=B)             # posting ulang siklus posted → 409, tanpa JE baru
        db = core_db.get_db()
        e55 = await db.payroll_cycles.count_documents({"deleted_at": None, "status": "posted",
                                                       "$or": [{"journal_entry_id": None}, {"journal_entry_id": ""}]})
        r216 = [g async for g in db.journal_entries.aggregate([
            {"$match": {"deleted_at": None, "source_type": "payroll", "status": "posted"}},
            {"$group": {"_id": {"p": "$period", "o": "$outlet_id"}, "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}}])]
        approved_with_je = await db.payroll_cycles.count_documents(
            {"deleted_at": None, "status": "approved", "journal_entry_id": {"$type": "string"}})
        return mid, ce.value, await _state(s), e55, r216, approved_with_je

    mid, ce, end, e55, r216, approved_with_je = run(go())
    assert mid == {"status": "approved", "je": 1, "adv": [True, False, False], "ot_paid": [False]}
    assert ce.code == "PAYROLL_HAS_JOURNAL"
    assert end == {"status": "posted", "je": 1, "adv": [True, False, False], "ot_paid": [True]}
    assert e55 == 0 and r216 == [] and approved_with_je == 0


def test_zero_gross_payroll_rejected(standalone):
    """E-55: payroll bruto 0 dulu bisa "posted" tanpa jurnal (journal_entry_id kosong)."""
    from services._hr_payroll.cycle import create_payroll
    from services._hr_payroll.salary_master import set_salary_master

    async def go():
        await _base()
        await set_salary_master("e-1", {"basic_salary": 0, "bpjs_enrolled": False}, user=A)
        with pytest.raises(ValidationError, match="bruto payroll 0"):
            await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)
    run(go())


# ── verifikasi: kueri audit E-54 / E-55 / R2-16 / E-28 = 0 pada data kode baru ────────────────────────────────────

def _audit_query(qid: str, docs_by_coll: dict):
    import importlib.util
    import os
    import time
    import mongomock
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "audit_impact.py")
    spec = importlib.util.spec_from_file_location("audit_impact_p1_payroll", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.NUM = lambda p: "$" + p        # mongomock tidak punya $convert; data kode baru sudah numerik
    sync = mongomock.MongoClient()["p1_audit_payroll"]
    for name, docs in docs_by_coll.items():
        if docs:
            sync[name].insert_many([{k: v for k, v in d.items() if k != "_id"} for d in docs])
    ctx = mod.Ctx(mod.ReadOnlyDB(sync), max_time_ms=10_000, heavy_max_time_ms=10_000, skip_heavy=False,
                  examples=False, upload_dir=None, fs=False, deadline=time.monotonic() + 60)
    return mod.QUERIES[qid].fn(ctx)


def test_audit_queries_zero_after_failed_then_resumed_posting(standalone, monkeypatch):
    """Data dari kode yang diperbaiki — kasbon catch-up + lembur + posting yang gagal di tengah lalu dilanjutkan
    (mode fallback, paling rawan): E-54 (cicilan lewat jatuh tempo belum dipotong), E-55 (posted tanpa JE), R2-16
    (approved berjurnal / JE gaji kembar) dan E-28 (kasbon tanpa amount → tier salah) semuanya 0 pada data yang benar
    (E-28 tidak lagi relevan: tier membaca `principal`, kueri tetap menghitung bentuk data lama)."""
    from services._hr_payroll import cycle
    from services._hr_payroll.cycle import approve_payroll, create_payroll, post_payroll

    real, armed = cycle._settle_advances, [True]

    async def settle_then_boom(*a, **k):
        await real(*a, **k)
        if armed[0]:
            armed[0] = False
            raise RuntimeError("galat disuntik")

    async def go():
        await _base()
        await _overtime("2026-11-03", "18:00", "21:00")
        await _advance(900_000, 3, "2026-08-10")                 # Sep/Okt/Nov — semua jatuh tempo, dipotong Nov
        p = await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)
        await approve_payroll(p["id"], user=B)
        monkeypatch.setattr(cycle, "_settle_advances", settle_then_boom)
        with pytest.raises(RuntimeError):
            await post_payroll(p["id"], user=B)
        await post_payroll(p["id"], user=B)
        db = core_db.get_db()
        return {c: await db[c].find({}).to_list(None)
                for c in ("payroll_cycles", "journal_entries", "employee_advances", "overtime_requests")}

    data = run(go())
    res = {q: _audit_query(q, data) for q in ("E-54", "E-55", "R2-16")}
    assert {q: r.jumlah for q, r in res.items()} == {"E-54": 0, "E-55": 0, "R2-16": 0}, res
    assert data["employee_advances"][0]["status"] == "settled"
    assert [o.get("paid_in_payroll") for o in data["overtime_requests"]] == [True]
