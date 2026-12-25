"""P3 / G12 — balapan route uang HR, kasbon karyawan & voucher kasir lewat HTTP (app FastAPI asli).

N permintaan identik bersamaan (klik ganda, dua tab, dua penyetuju) → tepat SATU efek (dokumen/jurnal/audit), sisanya
409 (klaim atomik `core/claims.py` / CAS status / index unik) atau — untuk pembuatan dokumen tanpa kunci alami — respons
yang sama lewat `Idempotency-Key` (`core/idempotency.py`: satu dijalankan, sisanya 409 `IDEMPOTENCY_IN_PROGRESS`).
Lewat route asli: model body P3 (`models/hr_in.py`), lingkup outlet, izin, middleware, lalu `hr_service` /
`self_service` / `voucher_service`. Data dibuat lewat produsen asli (installer produksi, `hr_service.create_advance`,
`hr_service.set_salary_master`, `hr_service.create_scheme`, `reward_service.redeem_reward`). Operasi DB berselang-seling
lewat `tests/race.yield_db_ops`. Tanpa jaringan (mongomock + httpx ASGITransport).
"""
import asyncio

import httpx
import mongomock_motor
import pytest

from core import db as core_db
from core import idempotency, tx
from tests.kasbon import pay_advance
from tests.race import race, yield_db_ops
from tests.staff_days import fill_days, validated_sales

N = 4


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_hr_races"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def _user(code: str, **kw) -> dict:
    return {"id": f"u-p3-{code}", "email": f"p3{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"], **kw}


A, B = _user("a"), _user("b")                     # A = HR pembuat, B = penyetuju/eksekutor (SoD)
STAFF = _user("s", role_ids=[], permissions=[])   # karyawan e-1 (tertaut user_id) — portal Saya


async def _base(db) -> None:
    from seed import seed_production as sp
    from services import gl_mapping, hr_service
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*"], "deleted_at": None})
    for u in (A, B, STAFF):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    await db.employees.insert_one({"id": "e-1", "code": "E1", "full_name": "Karyawan Satu", "outlet_id": "o-1",
                                   "status": "active", "user_id": STAFF["id"], "deleted_at": None})
    await hr_service.set_salary_master("e-1", {"basic_salary": 4_000_000, "bpjs_enrolled": False,
                                               "ptkp_status": "TK/0"}, user=A)


def _token(user: dict) -> str:
    from core.security import create_access_token
    return create_access_token(user["id"], {"email": user["email"], "tv": 0})


async def call(app, method: str, path: str, body=None, *, user=A, key=None):
    h = {"Authorization": f"Bearer {_token(user)}"}
    if key:
        h[idempotency.HEADER] = key
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        return await c.request(method, path, headers=h, json=body)


def _code(r) -> str:
    try:
        return ((r.json().get("errors") or [{}])[0]).get("code") or ""
    except ValueError:
        return ""


def _show(rs) -> list:
    return [(r.status_code, r.text[:160]) for r in rs]


def _one_winner(ok, errs) -> dict:
    """Tepat satu 200, sisanya 409 (klaim/CAS) — tidak ada 5xx/galat transport. Mengembalikan data pemenang."""
    assert not errs, errs
    st = [r.status_code for r in ok]
    assert st.count(200) == 1 and all(s == 409 for s in st if s != 200), _show(ok)
    return next(r for r in ok if r.status_code == 200).json()["data"]


def _same_key(ok, errs) -> None:
    """Kunci sama: ≥ 1 sukses, sisanya 409 IDEMPOTENCY_IN_PROGRESS atau putar ulang respons yang sama."""
    assert not errs, errs
    codes = [(r.status_code, _code(r)) for r in ok]
    assert any(c[0] == 200 for c in codes), _show(ok)
    assert all(c in ((200, ""), (409, "IDEMPOTENCY_IN_PROGRESS")) for c in codes), _show(ok)
    bodies = {r.text for r in ok if r.status_code == 200}
    assert len(bodies) == 1, _show(ok)


async def _audits(db, entity_type: str, action: str, entity_id=None) -> int:
    q = {"entity_type": entity_type, "action": action}
    if entity_id:
        q["entity_id"] = entity_id
    return await db.audit_log.count_documents(q)


# ───────────────────────────── kasbon (hr_service advances) ─────────────────────────────

async def _advance(*, submit: bool = False, approve: bool = False) -> dict:
    from services import hr_service
    adv = await hr_service.create_advance({"employee_id": "e-1", "principal": 1_200_000, "terms_months": 3,
                                           "advance_date": "2026-11-15", "reason": "Biaya berobat"}, user=A)
    if submit or approve:
        await hr_service.submit_advance_for_approval(adv["id"], user=A)
    if approve:
        await hr_service.approve_advance(adv["id"], user=B)
        await pay_advance(core_db.get_db(), adv["id"])
    return await hr_service.get_advance(adv["id"])


def test_advance_create_same_key_one_document(app, db, monkeypatch):
    """POST /api/hr/advances ×N dengan Idempotency-Key sama (klik ganda) → 1 kasbon draft."""
    body = {"employee_id": "e-1", "principal": 1_500_000, "terms_months": 3, "reason": "Biaya sekolah"}

    async def go():
        await _base(db)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(call(app, "POST", "/api/hr/advances", body, key="k-adv-1") for _ in range(N)))
        return ok, errs, await db.employee_advances.count_documents({"employee_id": "e-1"})

    ok, errs, n = run(go())
    _same_key(ok, errs)
    assert n == 1


def test_advance_submit_race_once(app, db, monkeypatch):
    """POST /api/hr/advances/{id}/submit ×N → 1 transisi draft → awaiting_approval (1 audit/notifikasi)."""
    async def go():
        await _base(db)
        adv = await _advance()
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(call(app, "POST", f"/api/hr/advances/{adv['id']}/submit") for _ in range(N)))
        doc = await db.employee_advances.find_one({"id": adv["id"]})
        return ok, errs, doc["status"], await _audits(db, "employee_advance", "submit", adv["id"])

    ok, errs, status, audits = run(go())
    assert _one_winner(ok, errs)["status"] == "awaiting_approval"
    assert status == "awaiting_approval" and audits == 1


def test_advance_approve_race_once_without_money(app, db, monkeypatch):
    """POST /api/hr/advances/{id}/approve ×N (penyetuju B) → 1 persetujuan, tanpa jurnal: uangnya menunggu keuangan (M-357)."""
    async def go():
        await _base(db)
        adv = await _advance(submit=True)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(call(app, "POST", f"/api/hr/advances/{adv['id']}/approve", {"note": "OK"}, user=B)
                                for _ in range(N)))
        doc = await db.employee_advances.find_one({"id": adv["id"]})
        jes = await db.journal_entries.count_documents({"source_id": adv["id"], "deleted_at": None})
        return ok, errs, doc, jes, await _audits(db, "employee_advance", "approve", adv["id"])

    ok, errs, doc, jes, audits = run(go())
    _one_winner(ok, errs)
    assert doc["status"] == "approved" and doc["approved_by"] == B["id"]
    assert jes == 0 and audits == 1


def test_advance_reject_race_once(app, db, monkeypatch):
    """POST /api/hr/advances/{id}/reject ×N → 1 keputusan tolak di approval_chain (mesin persetujuan, CAS)."""
    async def go():
        await _base(db)
        adv = await _advance(submit=True)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(call(app, "POST", f"/api/hr/advances/{adv['id']}/reject",
                                     {"reason": "Melebihi plafon"}, user=B) for _ in range(N)))
        return ok, errs, await db.employee_advances.find_one({"id": adv["id"]})

    ok, errs, doc = run(go())
    _one_winner(ok, errs)
    assert doc["status"] == "rejected"
    assert [c["action"] for c in doc.get("approval_chain") or []] == ["rejected"]


def test_advance_installment_mark_paid_race_once(app, db, monkeypatch):
    """POST /api/hr/advances/{id}/installments/{period}/mark-paid ×N → cicilan dibayar tunai 1× (1 jurnal)."""
    async def go():
        await _base(db)
        adv = await _advance(approve=True)
        period = adv["schedule"][0]["period"]
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(call(app, "POST", f"/api/hr/advances/{adv['id']}/installments/{period}/mark-paid",
                                     user=B) for _ in range(N)))
        jes = await db.journal_entries.count_documents({"source_type": "employee_advance_repayment",
                                                        "source_id": f"{adv['id']}:{period}", "deleted_at": None})
        doc = await db.employee_advances.find_one({"id": adv["id"]})
        return ok, errs, jes, doc["schedule"][0]

    ok, errs, jes, line = run(go())
    _one_winner(ok, errs)
    assert jes == 1 and line["paid"] is True and line["paid_via"] == "manual"


def test_me_advance_same_key_one_request(app, db, monkeypatch):
    """POST /api/me/advances (self_service.request_advance) ×N kunci sama → 1 kasbon, langsung menunggu persetujuan."""
    body = {"principal": 900_000, "terms_months": 3, "reason": "Biaya sekolah anak"}

    async def go():
        await _base(db)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(call(app, "POST", "/api/me/advances", body, user=STAFF, key="k-me-adv")
                                for _ in range(N)))
        docs = await db.employee_advances.find({"employee_id": "e-1"}).to_list(None)
        return ok, errs, docs

    ok, errs, docs = run(go())
    _same_key(ok, errs)
    assert [d["status"] for d in docs] == ["awaiting_approval"]


# ───────────────────────────── service charge ─────────────────────────────

def test_service_charge_calculate_approve_post_races(app, db, monkeypatch):
    """POST /api/hr/service-charges/calculate ×N → 1 dokumen periode+toko (index unik → 409 / hitung ulang 200);
    /{id}/approve ×N → 1 persetujuan; /{id}/post ×N → 1 posting (1 audit, tak ada ledger L&B ganda)."""
    body = {"period": "2026-11", "outlet_id": "o-1", "lb_pct": 0.05}

    async def go():
        await _base(db)
        await fill_days("2026-11")
        yield_db_ops(monkeypatch)
        calc = await race(*(call(app, "POST", "/api/hr/service-charges/calculate", body) for _ in range(N)))
        n = await db.service_charge_periods.count_documents({"period": "2026-11", "outlet_id": "o-1",
                                                             "deleted_at": None})
        sc = await db.service_charge_periods.find_one({"period": "2026-11", "outlet_id": "o-1"})
        appr = await race(*(call(app, "POST", f"/api/hr/service-charges/{sc['id']}/approve", user=B)
                            for _ in range(N)))
        post = await race(*(call(app, "POST", f"/api/hr/service-charges/{sc['id']}/post", user=B)
                            for _ in range(N)))
        doc = await db.service_charge_periods.find_one({"id": sc["id"]})
        lb = await db.lb_fund_ledger.count_documents({"source_type": "service_charge", "source_id": sc["id"]})
        return calc, n, appr, post, doc, lb, (await _audits(db, "service_charge", "approve", sc["id"]),
                                             await _audits(db, "service_charge", "post", sc["id"]))

    (ok, errs), n, appr, post, doc, lb, audits = run(go())
    assert not errs and n == 1
    assert any(r.status_code == 200 for r in ok) and all(r.status_code in (200, 409) for r in ok), _show(ok)
    assert _one_winner(*appr)["status"] == "approved"
    _one_winner(*post)
    assert doc["status"] == "posted" and lb <= 1 and audits == (1, 1)


# ───────────────────────────── insentif ─────────────────────────────

def test_incentive_calculate_approve_post_races(app, db, monkeypatch):
    """POST /api/hr/incentive-runs/calculate ×N → 1 run per (skema, periode); /{id}/approve ×N → 1;
    /{id}/post ×N → 1 posting."""
    from services import hr_service

    async def go():
        await _base(db)
        await validated_sales(db, "2026-11-10", 10_000_000, maker=A, validator=B)
        sch = await hr_service.create_scheme({"code": "SALES1", "name": "Bonus penjualan", "scope_type": "outlet",
                                              "scope_id": "o-1", "rule_type": "pct_of_sales",
                                              "rule_data": {"pct": 0.01}, "employee_ids": ["e-1"]}, user=A)
        body = {"scheme_id": sch["id"], "period": "2026-11"}
        yield_db_ops(monkeypatch)
        calc = await race(*(call(app, "POST", "/api/hr/incentive-runs/calculate", body) for _ in range(N)))
        n = await db.incentive_runs.count_documents({"scheme_id": sch["id"], "period": "2026-11",
                                                     "deleted_at": None})
        rn = await db.incentive_runs.find_one({"scheme_id": sch["id"], "period": "2026-11"})
        appr = await race(*(call(app, "POST", f"/api/hr/incentive-runs/{rn['id']}/approve", user=B)
                            for _ in range(N)))
        post = await race(*(call(app, "POST", f"/api/hr/incentive-runs/{rn['id']}/post", user=B)
                            for _ in range(N)))
        doc = await db.incentive_runs.find_one({"id": rn["id"]})
        return calc, n, appr, post, doc, (await _audits(db, "incentive_run", "approve", rn["id"]),
                                          await _audits(db, "incentive_run", "post", rn["id"]))

    (ok, errs), n, appr, post, doc, audits = run(go())
    assert not errs and n == 1
    assert any(r.status_code == 200 for r in ok) and all(r.status_code in (200, 409) for r in ok), _show(ok)
    _one_winner(*appr)
    _one_winner(*post)
    assert doc["status"] == "posted" and audits == (1, 1)


# ───────────────────────────── payroll ─────────────────────────────

def test_payroll_create_approve_post_races(app, db, monkeypatch):
    """POST /api/hr/payroll ×N → 1 siklus (periode, toko); /{id}/approve ×N → 1; /{id}/post ×N → 1 jurnal gaji."""
    async def go():
        await _base(db)
        yield_db_ops(monkeypatch)
        create = await race(*(call(app, "POST", "/api/hr/payroll", {"period": "2026-11", "outlet_id": "o-1"})
                              for _ in range(N)))
        cycles = await db.payroll_cycles.find({"period": "2026-11", "deleted_at": None}).to_list(None)
        p_id = cycles[0]["id"]
        appr = await race(*(call(app, "POST", f"/api/hr/payroll/{p_id}/approve", user=B) for _ in range(N)))
        post = await race(*(call(app, "POST", f"/api/hr/payroll/{p_id}/post", user=B) for _ in range(N)))
        jes = await db.journal_entries.count_documents({"source_type": "payroll", "source_id": p_id,
                                                        "deleted_at": None})
        doc = await db.payroll_cycles.find_one({"id": p_id})
        return create, len(cycles), appr, post, jes, doc

    create, n, appr, post, jes, doc = run(go())
    assert n == 1
    _one_winner(*create)
    assert _one_winner(*appr)["status"] == "approved"
    assert _one_winner(*post)["status"] == "posted"
    assert jes == 1 and doc["status"] == "posted" and doc["journal_entry_id"]


def test_payroll_cancel_race_once(app, db, monkeypatch):
    """POST /api/hr/payroll/{id}/cancel ×N → 1 pembatalan (1 audit, karyawan dilepas 1×); sisanya 409."""
    from services import hr_service

    async def go():
        await _base(db)
        p = await hr_service.create_payroll({"period": "2026-10", "outlet_id": "o-1"}, user=A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(call(app, "POST", f"/api/hr/payroll/{p['id']}/cancel",
                                     {"reason": "Generate ulang setelah koreksi"}) for _ in range(N)))
        doc = await db.payroll_cycles.find_one({"id": p["id"]})
        return ok, errs, doc, await _audits(db, "payroll_cycle", "cancel", p["id"])

    ok, errs, doc, audits = run(go())
    assert _one_winner(ok, errs)["status"] == "cancelled"
    assert doc["status"] == "cancelled" and audits == 1


# ───────────────────────────── voucher HR & FOC ─────────────────────────────

def test_voucher_issue_same_key_and_redeem_race(app, db, monkeypatch):
    """POST /api/hr/vouchers/issue ×N kunci sama → 1 batch; POST /api/hr/vouchers/{code}/redeem ×N → 1 redeem
    (1 jurnal voucher_redeem)."""
    body = {"qty": 2, "value": 50_000, "purpose": "marketing"}

    async def go():
        await _base(db)
        yield_db_ops(monkeypatch)
        issue = await race(*(call(app, "POST", "/api/hr/vouchers/issue", body, key="k-voc") for _ in range(N)))
        vouchers = await db.vouchers.find({}).to_list(None)
        code = vouchers[0]["code"]
        red = await race(*(call(app, "POST", f"/api/hr/vouchers/{code}/redeem", {"outlet_id": "o-1"}, user=B)
                           for _ in range(N)))
        jes = await db.journal_entries.count_documents({"source_type": "voucher_redeem", "deleted_at": None})
        return issue, len(vouchers), len({v["batch_id"] for v in vouchers}), red, jes

    issue, n, batches, red, jes = run(go())
    _same_key(*issue)
    assert (n, batches) == (2, 1)
    _one_winner(*red)
    assert jes == 1


def test_foc_same_key_one_entry(app, db, monkeypatch):
    """POST /api/hr/foc ×N kunci sama → 1 FOC (1 jurnal)."""
    body = {"outlet_id": "o-1", "foc_type": "staff_meal", "amount": 75_000, "foc_date": "2026-11-20",
            "notes": "Makan staf lembur"}

    async def go():
        await _base(db)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(call(app, "POST", "/api/hr/foc", body, key="k-foc") for _ in range(N)))
        focs = await db.foc_entries.find({}).to_list(None)
        jes = await db.journal_entries.count_documents({"source_id": focs[0]["id"], "deleted_at": None}) if focs else 0
        return ok, errs, len(focs), jes

    ok, errs, n, jes = run(go())
    _same_key(ok, errs)
    assert n == 1 and jes <= 1


# ───────────────────────────── voucher loyalty di kasir (voucher_service) ─────────────────────────────

def test_outlet_voucher_claim_race_once(app, db, monkeypatch):
    """POST /api/outlet/vouchers/claim ×N (voucher_service.claim_at_outlet) → 1 klaim pending → claimed (CAS);
    sisanya 200 `already_claimed` tanpa menimpa referensi klaim pemenang."""
    from models.reward import RewardCreate
    from services import customer_service, loyalty_service, reward_service

    async def go():
        await _base(db)
        cust = await customer_service.create_customer_from_phone(db, "081234567890")
        await loyalty_service.create_transaction(db, cust.id, "earn", 1_000, description="uji")
        rw = await reward_service.create_reward(db, RewardCreate(name="Diskon 20rb", description="Voucher diskon",
                                                                 points_required=100, category="voucher",
                                                                 discount_type="fixed", discount_value=20_000))
        red = await reward_service.redeem_reward(db, cust.id, rw.id)
        code = (await db.redemptions.find_one({"id": red.id}))["voucher_code"]
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(call(app, "POST", "/api/outlet/vouchers/claim", {"code": code, "outlet_id": "o-1"})
                                for _ in range(N)))
        return ok, errs, await db.redemptions.find_one({"id": red.id})

    ok, errs, doc = run(go())
    assert not errs and all(r.status_code == 200 for r in ok), _show(ok)
    data = [r.json()["data"] for r in ok]
    wins = [d for d in data if d.get("success")]
    assert len(wins) == 1 and all(d.get("status") == "already_claimed" for d in data if not d.get("success"))
    assert doc["status"] == "claimed" and doc["claimed_reference_id"] == wins[0]["reference_id"]
