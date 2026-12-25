"""Klaim transisi uang atomik (audit data 2026-12-12, P0-7): N permintaan bersamaan → tepat 1 efek, sisanya 409.

Setiap tes membuat data lewat produsen asli (seed produksi, service create) lalu menjalankan aksi yang sama secara
paralel dengan `tests/race.yield_db_ops` (operasi DB berselang-seling seperti di produksi). Tanpa jaringan (mongomock).

Temuan: L-05 (credit note), L-06 (urgent purchase), L-07 (service charge & insentif), L-08 (payroll), L-28 (voucher
HR), R2-01 (batal payment saat `paying`), A2-02/R1-03 (mesin approval), L-27 sebagian (voucher kas & reimburse).
"""
import asyncio
import uuid

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import ConflictError
from tests.race import race, yield_db_ops
from tests.staff_days import fill_days


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["moneyclaims"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def _user(code: str) -> dict:
    return {"id": f"u-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"]}


A, B, C, D = (_user(x) for x in "abcd")


def _is409(e) -> bool:
    return isinstance(e, ConflictError) and e.status_code == 409


async def _base(db) -> dict:
    """Seed produksi asli + akun default + index (core/db) + satu peran uji ber-izin penuh."""
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=f"Uji-{uuid.uuid4().hex}")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    # P2-5 / L-42: `*` tidak mencakup pengecualian SoD — peran uji "semua izin" (satu orang buat & posting) memegangnya
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*", "finance.sod.override"],
                               "deleted_at": None})
    for u in (A, B, C, D):
        await db.users.insert_one({**u, "status": "active", "deleted_at": None})
    await db.outlets.insert_many([
        {"id": "o-1", "code": "CFS", "name": "Toko Satu", "brand_id": "b-1", "deleted_at": None},
        {"id": "o-2", "code": "RST", "name": "Toko Dua", "brand_id": "b-1", "deleted_at": None},
    ])
    return {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}


# ───────────────────────────── L-05 credit note ─────────────────────────────

def test_l05_credit_note_approve_race_applies_once(db, monkeypatch):
    """L-05 / E-10 / R4-03: 5 approve bersamaan dulu memotong sisa tagihan 5× (JE tetap 1)."""
    from services import credit_note_service as cn
    from services._ar.invoice import create_invoice

    async def go():
        await _base(db)
        inv = await create_invoice({"customer_name": "PT Uji", "invoice_date": "2026-12-01", "auto_post": True,
                                    "lines": [{"description": "Katering", "qty": 1, "unit_price": 1_000_000}]},
                                   user_id=A["id"])
        note = await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 100_000,
                                     "reason": "Porsi kurang", "date": "2026-12-05"}, user=A)
        assert note["status"] == "submitted"
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(cn.approve_note(note["id"], user=B) for _ in range(5)))
        fresh = await db.ar_invoices.find_one({"id": inv["id"]})
        jes = await db.journal_entries.count_documents({"source_type": "credit_note", "source_id": note["id"]})
        doc = await db.credit_notes.find_one({"id": note["id"]})
        return inv, ok, errs, fresh, jes, doc

    inv, ok, errs, fresh, jes, doc = run(go())
    assert len(ok) == 1 and len(errs) == 4 and all(_is409(e) for e in errs), errs
    assert round(fresh["outstanding"], 2) == round(inv["total_amount"] - 100_000, 2)
    assert fresh["credited_amount"] == 100_000 and jes == 1
    assert doc["status"] == "posted" and "claim_from" not in doc


def test_l05_credit_note_void_race_restores_once(db, monkeypatch):
    """L-05: 3 batal bersamaan atas nota terposting dulu mengembalikan saldo 3× (outstanding > total invoice)."""
    from services import credit_note_service as cn
    from services._ar.invoice import create_invoice

    async def go():
        await _base(db)
        inv = await create_invoice({"customer_name": "PT Uji", "invoice_date": "2026-12-01", "auto_post": True,
                                    "lines": [{"description": "Katering", "qty": 1, "unit_price": 1_000_000}]},
                                   user_id=A["id"])
        note = await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 100_000,
                                     "reason": "Porsi kurang", "date": "2026-12-05", "post_now": True}, user=B)
        assert note["status"] == "posted"
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(cn.void_note(note["id"], user=B, reason="Salah input") for _ in range(3)))
        fresh = await db.ar_invoices.find_one({"id": inv["id"]})
        revs = await db.journal_entries.count_documents({"reversal_of": note["journal_entry_id"]})
        return inv, ok, errs, fresh, revs

    inv, ok, errs, fresh, revs = run(go())
    assert len(ok) == 1 and all(_is409(e) for e in errs), errs
    assert round(fresh["outstanding"], 2) == round(inv["total_amount"], 2)
    assert fresh["credited_amount"] == 0


# ───────────────────────────── L-06 urgent purchase ─────────────────────────────

async def _petty_outlet(db, coa) -> None:
    from services import outlet_service
    rep = await outlet_service.add_petty_cash({"outlet_id": "o-1", "type": "replenish", "amount": 500_000,
                                               "txn_date": "2026-12-01", "description": "Isi kas kecil"}, user=A)
    await outlet_service.approve_petty_cash(rep["id"], user=B)


def test_l06_urgent_purchase_approve_race_cuts_petty_cash_once(db, monkeypatch):
    """L-06 / E-11 / R4-04: 5 approve bersamaan dulu membuat 5 baris kas kecil (saldo terpotong 5×)."""
    from services import outlet_service

    async def go():
        coa = await _base(db)
        await _petty_outlet(db, coa)
        pm = await db.payment_methods.find_one({"code": "PETTY"})
        up = await outlet_service.create_urgent_purchase({
            "outlet_id": "o-1", "purchase_date": "2026-12-02", "payment_method_id": pm["id"],
            "items": [{"name": "Es batu", "qty": 1, "total": 50_000, "gl_account_id": coa["5101"]}]}, user=A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(outlet_service.approve_urgent_purchase(up["id"], user=B) for _ in range(5)))
        lines = await db.petty_cash_transactions.count_documents({"ref_type": "urgent_purchase", "ref_id": up["id"]})
        jes = await db.journal_entries.count_documents({"source_type": "urgent_purchase", "source_id": up["id"]})
        bal = await outlet_service.petty_cash_balance("o-1")
        doc = await db.urgent_purchases.find_one({"id": up["id"]})
        return ok, errs, lines, jes, bal, doc

    ok, errs, lines, jes, bal, doc = run(go())
    assert len(ok) == 1 and len(errs) == 4 and all(_is409(e) for e in errs), errs
    assert lines == 1 and jes == 1 and bal == 450_000
    assert doc["status"] == "approved" and doc["approved_by"] == B["id"]


def test_l06_urgent_purchase_failed_journal_releases_claim(db, monkeypatch):
    """Efek gagal (jurnal) → status kembali `submitted`, tidak ada baris kas kecil yatim."""
    from services import journal_service, outlet_service

    async def go():
        coa = await _base(db)
        await _petty_outlet(db, coa)
        pm = await db.payment_methods.find_one({"code": "PETTY"})
        up = await outlet_service.create_urgent_purchase({
            "outlet_id": "o-1", "purchase_date": "2026-12-02", "payment_method_id": pm["id"],
            "items": [{"name": "Es batu", "qty": 1, "total": 50_000, "gl_account_id": coa["5101"]}]}, user=A)

        async def boom(*a, **k):
            raise RuntimeError("jurnal gagal")
        monkeypatch.setattr(journal_service, "post_for_urgent_purchase", boom)
        with pytest.raises(RuntimeError):
            await outlet_service.approve_urgent_purchase(up["id"], user=B)
        return (await db.urgent_purchases.find_one({"id": up["id"]}),
                await db.petty_cash_transactions.count_documents({"ref_id": up["id"]}))

    doc, lines = run(go())
    assert doc["status"] == "submitted" and lines == 0


def test_l06_petty_cash_approve_race_one_journal_losers_409(db, monkeypatch):
    """L-06 (kas kecil): setujui isi ulang bersamaan → satu jurnal; yang kalah dulu dapat 400 "sedang diproses",
    sekarang 409 seperti semua klaim lain (klien bisa membedakan "kalah balapan" dari "input salah")."""
    from services import outlet_service

    async def go():
        await _base(db)
        rep = await outlet_service.add_petty_cash({"outlet_id": "o-1", "type": "replenish", "amount": 300_000,
                                                   "txn_date": "2026-12-01", "description": "Isi"}, user=A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(outlet_service.approve_petty_cash(rep["id"], user=B) for _ in range(5)))
        jes = await db.journal_entries.count_documents({"source_type": "petty_cash", "source_id": rep["id"]})
        return ok, errs, jes, await db.petty_cash_transactions.find_one({"id": rep["id"]})

    ok, errs, jes, doc = run(go())
    assert len(ok) == 1 and len(errs) == 4 and all(_is409(e) for e in errs), errs
    assert jes == 1 and doc["status"] == "posted" and doc["approved_by"] == B["id"] and "claim_from" not in doc


# ───────────────────────────── L-07 service charge & insentif ─────────────────────────────

async def _employees(db, rows) -> None:
    from services._hr_payroll.salary_master import set_salary_master
    for eid, outlet in rows:
        await db.employees.insert_one({"id": eid, "code": eid.upper(), "full_name": f"Karyawan {eid}",
                                       "outlet_id": outlet, "status": "active", "deleted_at": None})
        await set_salary_master(eid, {"basic_salary": 4_000_000, "bpjs_enrolled": False}, user=A)


def test_l07_service_charge_calculate_race_one_document(db, monkeypatch):
    """L-07 / E-13 / R4-07: 5 hitung bersamaan dulu membuat 5 dokumen SC (index parsial memakai status yang tak
    pernah ditulis) → dua bisa diposting → payroll membayar `service_share` 2×."""
    from services._hr.service_charge import calculate_service_charge

    async def go():
        await _base(db)
        await _employees(db, [("e-1", "o-1"), ("e-2", "o-1")])
        await fill_days("2026-11")
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(calculate_service_charge({"period": "2026-11", "outlet_id": "o-1"}, user=A)
                                for _ in range(5)))
        n = await db.service_charge_periods.count_documents({"period": "2026-11", "outlet_id": "o-1",
                                                             "deleted_at": None})
        return ok, errs, n

    ok, errs, n = run(go())
    assert n == 1 and ok and all(_is409(e) for e in errs), errs


def test_l07_service_charge_index_on_real_statuses(db):
    """Index lama `sc_period_outlet_inprogress_unique` (status in_progress/draft — tak pernah ditulis) dibuang dan
    diganti index pada status nyata; dokumen kedua untuk periode+toko yang sama ditolak DB."""
    from pymongo.errors import DuplicateKeyError

    async def go():
        await db.service_charge_periods.create_index(
            [("period", 1), ("outlet_id", 1)], unique=True, name="sc_period_outlet_inprogress_unique",
            partialFilterExpression={"status": {"$in": ["in_progress", "draft"]}, "deleted_at": None})
        await core_db.ensure_indexes()
        info = await db.service_charge_periods.index_information()
        await db.service_charge_periods.insert_one({"id": "sc-1", "period": "2026-11", "outlet_id": "o-1",
                                                    "status": "posted", "deleted_at": None})
        with pytest.raises(DuplicateKeyError):
            await db.service_charge_periods.insert_one({"id": "sc-2", "period": "2026-11", "outlet_id": "o-1",
                                                        "status": "calculated", "deleted_at": None})
        await db.service_charge_periods.insert_one({"id": "sc-3", "period": "2026-11", "outlet_id": "o-1",
                                                    "status": "calculated", "deleted_at": "2026-12-01"})
        return info

    info = run(go())
    assert "sc_period_outlet_inprogress_unique" not in info
    live = [v for v in info.values() if list(v["key"]) == [("period", 1), ("outlet_id", 1)]]
    assert live and set(live[0]["partialFilterExpression"]["status"]["$in"]) >= {"calculated", "approved", "posted"}


def test_l07_service_charge_recalculate_blocked_once_posting(db):
    """Hitung ulang memakai CAS status: dokumen yang sudah `posting`/`posted` tidak bisa ditimpa kembali ke
    `calculated` (dulu update tanpa filter status)."""
    from services._hr.service_charge import approve_service_charge, calculate_service_charge

    async def go():
        await _base(db)
        await _employees(db, [("e-1", "o-1")])
        await fill_days("2026-11")
        sc = await calculate_service_charge({"period": "2026-11", "outlet_id": "o-1"}, user=A)
        await approve_service_charge(sc["id"], user=B)
        await db.service_charge_periods.update_one({"id": sc["id"]}, {"$set": {"status": "posting"}})
        with pytest.raises(ConflictError):
            await calculate_service_charge({"period": "2026-11", "outlet_id": "o-1"}, user=A)
        return await db.service_charge_periods.find_one({"id": sc["id"]})

    assert run(go())["status"] == "posting"


def test_l07_incentive_calculate_race_one_run(db, monkeypatch):
    """L-07 (insentif): pola sama — 5 hitung bersamaan → 1 run per (skema, periode, toko)."""
    from services._hr.incentive import calculate_incentive, create_scheme

    async def go():
        await _base(db)
        await _employees(db, [("e-1", "o-1")])
        sch = await create_scheme({"code": "SALES5", "name": "Bonus penjualan", "scope_type": "outlet",
                                   "scope_id": "o-1", "rule_type": "pct_of_sales", "rule_data": {"pct": 0.01},
                                   "employee_ids": ["e-1"]}, user=A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(calculate_incentive({"scheme_id": sch["id"], "period": "2026-11"}, user=A)
                                for _ in range(5)))
        n = await db.incentive_runs.count_documents({"scheme_id": sch["id"], "period": "2026-11", "deleted_at": None})
        return ok, errs, n

    ok, errs, n = run(go())
    assert n == 1 and ok and all(_is409(e) for e in errs), errs


# ───────────────────────────── L-08 payroll ─────────────────────────────

def _emp_ids(cycle) -> set:
    return {e["employee_id"] for e in cycle.get("employees", [])}


def test_l08_payroll_all_vs_outlet_race_one_cycle_per_employee(db, monkeypatch):
    """L-08 / E-25 / R4-08: payroll "semua outlet" ∥ per-outlet dulu sama-sama lolos cek duplikat → karyawan o-1
    digaji 2×. Sekarang tiap karyawan maksimal satu siklus aktif per periode."""
    from services._hr_payroll.cycle import create_payroll

    async def go():
        await _base(db)
        await _employees(db, [("e-1", "o-1"), ("e-2", "o-1"), ("e-3", "o-2")])
        yield_db_ops(monkeypatch)
        ok, errs = await race(create_payroll({"period": "2026-11"}, user=A),
                              create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A))
        live = [c async for c in db.payroll_cycles.find({"period": "2026-11", "deleted_at": None,
                                                         "status": {"$ne": "cancelled"}})]
        return ok, errs, live

    ok, errs, live = run(go())
    assert len(ok) == 1 and len(errs) == 1 and _is409(errs[0]), errs
    seen: list = []
    for c in live:
        seen += list(_emp_ids(c))
    assert len(seen) == len(set(seen)), f"karyawan di >1 payroll aktif: {seen}"


def test_l08_moved_employee_not_paid_twice(db):
    """L-08 varian tanpa kebetulan waktu: payroll toko lama diposting → karyawan dimutasi → payroll toko baru dulu
    ikut menggaji karyawan itu lagi. Sekarang karyawan dikecualikan (peringatan), dan pembatalan melepas kuncinya."""
    from services._hr_payroll.cycle import approve_payroll, cancel_payroll, create_payroll, post_payroll

    async def go():
        await _base(db)
        await _employees(db, [("e-1", "o-1"), ("e-2", "o-1"), ("e-3", "o-2")])
        p1 = await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)
        await approve_payroll(p1["id"], user=B)
        await post_payroll(p1["id"], user=B)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"outlet_id": "o-2"}})   # mutasi
        p2 = await create_payroll({"period": "2026-11", "outlet_id": "o-2"}, user=A)
        await cancel_payroll(p2["id"], "Generate ulang setelah koreksi", user=B)
        p3 = await create_payroll({"period": "2026-11", "outlet_id": "o-2"}, user=A)
        return p1, p2, p3

    p1, p2, p3 = run(go())
    assert _emp_ids(p1) == {"e-1", "e-2"}
    assert _emp_ids(p2) == {"e-3"} and any("e-1" in w or "Karyawan e-1" in w for w in p2["warnings"])
    assert _emp_ids(p3) == {"e-3"}                                      # batal → kunci e-3 dilepas, bisa dibuat ulang


def test_l08_post_payroll_race_posts_once(db, monkeypatch):
    """Post payroll idempoten: 3 post bersamaan → 1 jurnal, 2× 409."""
    from services._hr_payroll.cycle import approve_payroll, create_payroll, post_payroll

    async def go():
        await _base(db)
        await _employees(db, [("e-1", "o-1")])
        p = await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)
        await approve_payroll(p["id"], user=B)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(post_payroll(p["id"], user=B) for _ in range(3)))
        jes = await db.journal_entries.count_documents({"source_type": "payroll", "source_id": p["id"]})
        return ok, errs, jes

    ok, errs, jes = run(go())
    assert len(ok) == 1 and all(_is409(e) for e in errs) and jes == 1, errs


# ───────────────────────────── L-28 voucher HR ─────────────────────────────

def test_l28_hr_voucher_redeem_race_once(db, monkeypatch):
    """L-28 / E-14 / B-02 / R4-06: `services/_hr/voucher.py redeem_voucher` cek status lalu update tanpa CAS →
    10 redeem bersamaan = 10× 200 dan 10 audit. Sekarang 1 OK, 9× 409."""
    from services._hr.voucher import issue_vouchers, redeem_voucher

    async def go():
        await _base(db)
        batch = await issue_vouchers({"value": 50_000, "qty": 1, "purpose": "marketing"}, user=A)
        code = batch["vouchers"][0]["code"]
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(redeem_voucher(code, {"outlet_id": "o-1"}, user=B) for _ in range(10)))
        audits = await db.audit_log.count_documents({"entity_type": "voucher", "action": "redeem"})
        jes = await db.journal_entries.count_documents({"source_type": "voucher_redeem"})
        return ok, errs, audits, jes

    ok, errs, audits, jes = run(go())
    assert len(ok) == 1 and len(errs) == 9 and all(_is409(e) for e in errs), errs
    assert audits == 1 and jes == 1


# ───────────────────────────── R2-01 payment & mesin approval ─────────────────────────────

async def _approved_payment(db, coa) -> dict:
    from services import approval_service, cash_bank_service as cb, payment_service
    from services._approval.workflow import seed_defaults
    await seed_defaults()
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA", "type": "bank", "account_number": "1",
                                  "gl_account_id": coa["1110"]}, user=A)
    p = await payment_service.create_payment({"payee_type": "other", "payee_text": "PLN", "amount": 250_000,
                                              "description": "Listrik", "gl_debit_id": coa["5101"],
                                              "bank_account_id": bank["id"]}, user=A)
    p = await payment_service.submit_payment(p["id"], user=A)
    assert p["status"] in ("awaiting_approval", "submitted")
    return {"payment": p, "bank": bank, "approval": approval_service}


def test_r2_01_cancel_blocked_while_paying(db, monkeypatch):
    """R2-01: batal payment hanya memblokir paid/cancelled → payment yang sedang `paying` (jurnal bank sedang
    dibuat) bisa dibatalkan, lalu tetap ditandai paid/jurnal terposting. Sekarang batal saat `paying` → 409."""
    from services import payment_service

    async def go():
        coa = await _base(db)
        ctx = await _approved_payment(db, coa)
        pid = ctx["payment"]["id"]
        await ctx["approval"].approve("payment_request", pid, user=B)
        gate = asyncio.Event()
        real = payment_service._finish_mark_paid

        async def slow(*a, **k):
            await gate.wait()
            return await real(*a, **k)
        monkeypatch.setattr(payment_service, "_finish_mark_paid", slow)
        paying = asyncio.create_task(payment_service.mark_paid(pid, {"payment_date": "2026-12-05"}, user=B))
        for _ in range(50):
            await asyncio.sleep(0)
            if (await db.payment_requests.find_one({"id": pid}))["status"] == "paying":
                break
        with pytest.raises(ConflictError):
            await payment_service.cancel_payment(pid, user=A, reason="Batal saja")
        gate.set()
        await paying
        return await db.payment_requests.find_one({"id": pid})

    assert run(go())["status"] == "paid"


def test_r2_01_cancel_and_mark_paid_race_consistent(db, monkeypatch):
    """Batal ∥ bayar: tepat satu menang; tidak ada payment `cancelled` yang jurnal bayarnya terposting."""
    from services import payment_service

    async def go():
        coa = await _base(db)
        ctx = await _approved_payment(db, coa)
        pid = ctx["payment"]["id"]
        await ctx["approval"].approve("payment_request", pid, user=B)
        yield_db_ops(monkeypatch)
        ok, errs = await race(payment_service.cancel_payment(pid, user=A, reason="Batal saja"),
                              payment_service.mark_paid(pid, {"payment_date": "2026-12-05"}, user=B))
        doc = await db.payment_requests.find_one({"id": pid})
        jes = await db.journal_entries.count_documents({"source_type": "payment_request", "source_id": pid})
        return ok, errs, doc, jes

    ok, errs, doc, jes = run(go())
    assert len(ok) == 1 and len(errs) == 1 and _is409(errs[0]), errs
    assert (doc["status"], jes) in (("paid", 1), ("cancelled", 0))


def test_a2_02_approval_engine_concurrent_approve_one_step(db, monkeypatch):
    """A2-02 / R1-03: `_approval/runtime.py` menulis status tanpa CAS → 3 penyetuju bersamaan atas satu langkah
    sama-sama "berhasil" (audit 3×, `completed` dikembalikan 3× ke pemanggil yang menjalankan efek samping)."""
    async def go():
        coa = await _base(db)
        ctx = await _approved_payment(db, coa)
        pid = ctx["payment"]["id"]
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(ctx["approval"].approve("payment_request", pid, user=u) for u in (B, C, D)))
        doc = await db.payment_requests.find_one({"id": pid})
        audits = await db.audit_log.count_documents({"entity_id": pid, "action": "approve_step"})
        return ok, errs, doc, audits

    ok, errs, doc, audits = run(go())
    assert len(ok) == 1 and len(errs) == 2 and all(_is409(e) for e in errs), errs
    assert doc["status"] == "approved" and len(doc["approval_chain"]) == 1 and audits == 1


def test_a2_02_approve_vs_reject_one_wins(db, monkeypatch):
    async def go():
        coa = await _base(db)
        ctx = await _approved_payment(db, coa)
        pid = ctx["payment"]["id"]
        yield_db_ops(monkeypatch)
        ok, errs = await race(ctx["approval"].approve("payment_request", pid, user=B),
                              ctx["approval"].reject("payment_request", pid, user=C, reason="Tidak perlu"))
        return ok, errs, await db.payment_requests.find_one({"id": pid})

    ok, errs, doc = run(go())
    assert len(ok) == 1 and len(errs) == 1 and _is409(errs[0]), errs
    assert len(doc["approval_chain"]) == 1 and doc["status"] == {"approved": "approved", "rejected": "rejected"}[
        doc["approval_chain"][0]["action"]]


# ───────────────────────────── L-27 sebagian: voucher kas & reimburse ─────────────────────────────

def test_l27_cash_voucher_void_vs_approve_never_posted_without_reversal(db, monkeypatch):
    """R4-09: batal ∥ setujui voucher dulu 200 + 200 → status `posted`, jurnal tanpa pembalik. Sekarang satu menang."""
    from services import cash_bank_service as cb

    async def go():
        coa = await _base(db)
        kas = await cb.save_account({"code": "KAS-1", "name": "Kas", "type": "cash", "gl_account_id": coa["1101"]},
                                    user=A)
        v = await cb.create_voucher({"direction": "out", "account_id": kas["id"], "date": "2026-12-05",
                                     "lines": [{"coa_id": coa["5101"], "amount": 425_000}]}, user=A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(cb.void_voucher(v["id"], user=A, reason="Salah"), cb.approve_voucher(v["id"], user=B))
        doc = await db.cash_vouchers.find_one({"id": v["id"]})
        posted = await db.journal_entries.find_one({"source_type": "cash_voucher", "source_id": v["id"]})
        return ok, errs, doc, posted

    ok, errs, doc, posted = run(go())
    assert len(ok) == 1 and len(errs) == 1 and _is409(errs[0]), errs
    assert (doc["status"] == "posted" and posted) or (doc["status"] == "void" and not posted)


def test_l27_reimbursement_paid_once(db, monkeypatch):
    """R4-01: dua voucher bayar reimburse dibuat bersamaan dulu sama-sama lolos cek → karyawan dibayar 2×."""
    from services import cash_bank_service as cb, self_service

    async def go():
        coa = await _base(db)
        await db.employees.insert_one({"id": "e-9", "code": "E9", "full_name": "Budi", "user_id": C["id"],
                                       "outlet_id": "o-1", "status": "active", "deleted_at": None})
        rb = await self_service.request_reimbursement(C, date="2026-12-01", category=next(iter(
            self_service.REIMBURSE_CATEGORIES)), amount=120_000, description="Bensin")
        await self_service.decide_reimbursement(rb["id"], user=B, approve=True)
        kas = await cb.save_account({"code": "KAS-1", "name": "Kas", "type": "cash", "gl_account_id": coa["1101"]},
                                    user=A)
        body = {"direction": "out", "account_id": kas["id"], "date": "2026-12-05",
                "lines": [{"coa_id": coa["5101"], "amount": 120_000}], "source": {"type": "reimbursement", "id": rb["id"]}}
        yield_db_ops(monkeypatch)
        ok, errs = await race(cb.create_voucher(body, user=A), cb.create_voucher(body, user=B))
        n = await db.cash_vouchers.count_documents({"source.id": rb["id"], "status": {"$nin": ["void", "rejected"]}})
        return ok, errs, n

    ok, errs, n = run(go())
    assert len(ok) == 1 and len(errs) == 1 and _is409(errs[0]) and n == 1, errs


def test_l27_fund_transfer_approve_and_void_once(db, monkeypatch):
    """L-27 (pemindahan dana): setujui bersamaan → satu jurnal; batal bersamaan atas yang terposting → satu pembalik."""
    from services import cash_bank_service as cb

    async def go():
        coa = await _base(db)
        kas = await cb.save_account({"code": "KAS-1", "name": "Kas", "type": "cash", "gl_account_id": coa["1101"]},
                                    user=A)
        bank = await cb.save_account({"code": "BCA-1", "name": "BCA", "type": "bank", "account_number": "1",
                                      "gl_account_id": coa["1110"]}, user=A)
        t = await cb.create_transfer({"from_account_id": bank["id"], "to_account_id": kas["id"], "amount": 750_000,
                                      "date": "2026-12-06"}, user=A)
        yield_db_ops(monkeypatch)
        ok1, errs1 = await race(*(cb.approve_transfer(t["id"], user=B) for _ in range(3)))
        ok2, errs2 = await race(*(cb.void_transfer(t["id"], user=B, reason="Salah") for _ in range(3)))
        je = await db.journal_entries.find_one({"source_type": "fund_transfer", "source_id": t["id"]})
        jes = await db.journal_entries.count_documents({"source_type": "fund_transfer", "source_id": t["id"]})
        revs = await db.journal_entries.count_documents({"source_type": "reversal", "source_id": je["id"]})
        return ok1, errs1, ok2, errs2, jes, revs, await db.fund_transfers.find_one({"id": t["id"]})

    ok1, errs1, ok2, errs2, jes, revs, doc = run(go())
    assert len(ok1) == 1 and len(errs1) == 2 and all(_is409(e) for e in errs1), errs1
    assert len(ok2) == 1 and len(errs2) == 2, errs2
    assert jes == 1 and revs == 1 and doc["status"] == "void" and doc["reversal_je_id"]
