"""Alur uang multi-dokumen dalam SATU transaksi MongoDB (audit data 2026-12-12: L-20 / R1-05 / R4-13; P1-13 dimajukan).

Pola sama dengan posting GR (`tests/test_tx_goods_receipt.py`, `core/tx.py`): validasi & klaim status
(`paying`/`posting`) di luar transaksi; seluruh tulisan uang di `run_in_transaction`; notifikasi SETELAH commit;
kompensasi lama hanya dijalankan di mode fallback (standalone). Empat alur:

1. `payment_service.mark_paid` — AP (GR) → PPh potong → JE → status paid → audit;
2. `_finance/payment_runs.post_payment_run` — AP semua PAY → PPh → JE batch + JE PPh → PAY paid → run posted → audit;
3. `_hr_payroll/cycle.post_payroll` — JE payroll → cicilan kasbon lunas → status posted → audit;
4. `_ar/receipt.record_receipt` — potong saldo invoice → JE → receipt → status invoice (catatan idempotensi di luar).

Data dibuat lewat produsen asli (seed produksi, PO → GR, create/submit/approve Payment, Payment Run, kasbon → payroll,
invoice AR auto-post); galat disuntik di tengah alur lewat `tests/fake_tx.py`:
- replica set: galat SETELAH jurnal terposting → tidak ada JE/PPh/receipt, saldo AP/invoice/kasbon & nomor jurnal tetap,
  status kembali ke asal, tanpa notifikasi; percobaan berikutnya utuh, semua tulisan alur memakai SATU sesi dan klaim
  status memakai tulisan biasa (tanpa sesi) agar terlihat permintaan lain;
- fallback standalone: kompensasi lama tetap jalan pada titik galat yang dulu dikompensasi (perilaku tidak berubah).
"""
import asyncio
import secrets

import mongomock_motor
import pytest
from pymongo.errors import DuplicateKeyError, OperationFailure

from core import db as core_db
from core import tx
from core.exceptions import ConflictError, ValidationError
from tests.fake_tx import TxDb
from tests.kasbon import pay_advance


def _user(code: str) -> dict:
    return {"id": f"u-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"]}


A, B = _user("a"), _user("b")          # A = pembuat, B = penyetuju/eksekutor (SoD)
GR_TOTAL = 133_200                     # 10 kg × 12.000 + PPN 11 %


def run(c):
    return asyncio.run(c)


def _today() -> str:
    from core.clock import today_str
    return today_str()


def _db(monkeypatch, supports_tx: bool) -> TxDb:
    fake = TxDb(mongomock_motor.AsyncMongoMockClient()["txmoney"], supports_tx=supports_tx)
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
    return _db(monkeypatch, True)


@pytest.fixture()
def standalone(monkeypatch):
    return _db(monkeypatch, False)


def _arm_after(monkeypatch, module, name: str, db: TxDb, coll: str, op: str, exc: BaseException) -> None:
    """Sekali: setelah `module.name` asli selesai (mis. jurnal terposting), operasi `coll.op` BERIKUTNYA gagal `exc`."""
    real = getattr(module, name)
    armed = [True]

    async def wrapped(*a, **k):
        out = await real(*a, **k)
        if armed[0]:
            armed[0] = False
            db.fail_on(coll, op, exc)
        return out
    monkeypatch.setattr(module, name, wrapped)


def _boom_once(monkeypatch, module, name: str, exc: BaseException) -> None:
    """Sekali: `module.name` gagal `exc` (pemanggilan berikutnya memakai fungsi asli)."""
    real = getattr(module, name)
    armed = [True]

    async def wrapped(*a, **k):
        if armed[0]:
            armed[0] = False
            raise exc
        return await real(*a, **k)
    monkeypatch.setattr(module, name, wrapped)


async def _base() -> dict:
    """COA/pemetaan produksi + peran uji + outlet, vendor, item + rekening bank (jalur UI)."""
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    db = core_db.get_db()
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*"], "deleted_at": None})
    for u in (A, B):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    await db.vendors.insert_many([
        {"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True, "deleted_at": None},
        {"id": "v-2", "code": "V2", "name": "CV Jasa Kebersihan", "active": True, "deleted_at": None}])
    await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung Terigu", "unit_default": "kg",
                               "active": True, "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=A)
    return {"coa": coa, "bank": bank, "ap_coa": await gl_mapping.resolve("accounts_payable")}


async def _gr() -> dict:
    """PO terkirim → GR terposting → hutang (AP) terbuka 133.200."""
    from services import procurement_service as ps
    po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
        {"item_id": "i-1", "item_name": "Tepung Terigu", "unit": "kg", "qty": 10, "unit_cost": 12_000,
         "tax_rate": 0.11}]}, user=A)
    await ps.send_po(po["id"], user=A)
    gr = await ps.post_gr({"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1", "invoice_no": "INV-001",
                           "lines": [{"po_line_index": 0, "item_id": "i-1", "qty_received": 10}]}, user=A)
    assert gr["grand_total"] == GR_TOTAL
    return gr


async def _approved_pay(payload: dict) -> dict:
    from services import approval_service, payment_service as ps
    p = await ps.create_payment(payload, user=A)
    p = await ps.submit_payment(p["id"], user=A)
    if p["status"] != "approved":
        await approval_service.approve("payment_request", p["id"], user=B)
    p = await ps.get_payment(p["id"])
    assert p["status"] == "approved"
    return p


def _gr_pay(ctx: dict, gr: dict, **wh) -> dict:
    return {"payee_type": "vendor", "payee_id": "v-1", "amount": GR_TOTAL, "description": f"Bayar {gr['doc_no']}",
            "gl_debit_id": ctx["ap_coa"], "bank_account_id": ctx["bank"]["id"], "gr_id": gr["id"], **wh}


def _wht_pay(ctx: dict) -> dict:
    return {"payee_type": "vendor", "payee_id": "v-2", "amount": 10_000_000, "description": "Jasa kebersihan Nov",
            "gl_debit_id": ctx["coa"]["5304"], "bank_account_id": ctx["bank"]["id"], "wh_type": "pph23", "wh_rate": 2}


async def _jae() -> int:
    return ((await core_db.get_db().number_series.find_one({"code": "JAE"})) or {}).get("current_value") or 0


async def _ap(gr_id: str) -> tuple:
    db = core_db.get_db()
    ap = await db.ap_ledgers.find_one({"gr_id": gr_id})
    gr = await db.goods_receipts.find_one({"id": gr_id})
    return (ap["balance"], ap["status"], len(ap.get("payments") or []), float(gr.get("paid_amount") or 0),
            gr.get("payment_status") or "unpaid")


AP_OPEN = (GR_TOTAL, "open", 0, 0.0, "unpaid")
AP_PAID = (0.0, "paid", 1, float(GR_TOTAL), "paid")


# ── 1. mark_paid ───────────────────────────────────────────────────────────────────────────────────────────────

async def _pay_state(pay_id: str, gr_id: str) -> dict:
    db = core_db.get_db()
    return {
        "pay": (await db.payment_requests.find_one({"id": pay_id}))["status"],
        "ap": await _ap(gr_id),
        "je": [j["status"] async for j in db.journal_entries.find({"source_type": "payment_request",
                                                                   "source_id": pay_id})],
        "wh": await db.withholding_transactions.count_documents({"source_id": pay_id}),
        "jae": await _jae(),
        "audit": await db.audit_log.count_documents({"entity_id": pay_id, "action": "mark_paid"}),
        "notif": await db.notifications.count_documents({"source_id": pay_id, "title": {"$regex": "^Payment paid"}}),
    }


def test_mark_paid_error_after_journal_leaves_nothing_with_transaction(rs, monkeypatch):
    """L-20: AP terlunasi + PPh tercatat + JE terposting, lalu update status `paid` gagal → transaksi dibatalkan: AP/GR
    utuh, tanpa JE/PPh (juga tanpa catatan sementara), nomor jurnal tetap, status kembali `approved`, tanpa notifikasi.
    Retry → utuh; klaim `paying` & notifikasi di luar transaksi, semua tulisan uang dalam satu sesi."""
    from services import payment_service as ps, tax_service

    async def go():
        ctx = await _base()
        gr = await _gr()
        pay = await _approved_pay(_gr_pay(ctx, gr, wh_type="pph23", wh_rate=2))
        before = await _pay_state(pay["id"], gr["id"])
        assert before["pay"] == "approved" and before["ap"] == AP_OPEN and before["je"] == [] and before["wh"] == 0

        _arm_after(monkeypatch, tax_service, "finalize_withholding", rs, "payment_requests", "update_one",
                   RuntimeError("galat disuntik setelah jurnal terposting"))
        with pytest.raises(RuntimeError, match="setelah jurnal"):
            await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
        assert await _pay_state(pay["id"], gr["id"]) == before

        paid = await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
        after = await _pay_state(pay["id"], gr["id"])
        assert paid["status"] == "paid" and after["pay"] == "paid" and after["ap"] == AP_PAID
        assert after["je"] == ["posted"] and after["wh"] == 1 and after["audit"] == 1 and after["notif"] == 1
        assert after["jae"] == before["jae"] + 1                          # nomor jurnal tanpa lompatan
        wh = await core_db.get_db().withholding_transactions.find_one({"source_id": pay["id"]})
        assert wh["deleted_at"] is None and wh["journal_entry_id"] == paid["journal_entry_id"]

        sess = rs.sessions[-1]
        assert rs.sessions_for("payment_requests", "update_one")[-2:] == [None, sess]   # klaim | status paid
        for coll, op in [("ap_ledgers", "update_one"), ("goods_receipts", "update_one"),
                         ("withholding_transactions", "insert_one"), ("journal_entries", "insert_one"),
                         ("audit_log", "insert_one")]:
            assert rs.sessions_for(coll, op)[-1] is sess, (coll, op)
        assert rs.sessions_for("notifications", "insert_one")[-1] is None             # setelah commit

    run(go())
    assert rs.aborts == 1


def test_mark_paid_fallback_without_replica_set_keeps_old_compensation(standalone, monkeypatch):
    """Tanpa replica set: tanpa sesi sama sekali; JE PPh gagal setelah AP terlunasi & PPh tercatat → kompensasi lama
    (AP dikembalikan, catatan PPh sementara dibuang, status `approved`); retry berhasil."""
    from services import journal_service, payment_service as ps

    async def go():
        ctx = await _base()
        gr = await _gr()
        pay = await _approved_pay(_gr_pay(ctx, gr, wh_type="pph23", wh_rate=2))
        _boom_once(monkeypatch, journal_service, "post_for_withholding_payment", RuntimeError("galat disuntik"))
        with pytest.raises(RuntimeError):
            await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
        st = await _pay_state(pay["id"], gr["id"])
        assert (st["pay"], st["ap"], st["je"], st["wh"], st["notif"]) == ("approved", AP_OPEN, [], 0, 0)

        await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
        st = await _pay_state(pay["id"], gr["id"])
        assert (st["pay"], st["ap"], st["je"], st["wh"], st["notif"]) == ("paid", AP_PAID, ["posted"], 1, 1)

    run(go())
    assert standalone.sessions == [] and {s for _, _, s in standalone.calls} == {None}


# ── 2. payment run ─────────────────────────────────────────────────────────────────────────────────────────────

async def _run_setup(ctx: dict) -> dict:
    from services._finance import payment_runs as pr
    gr = await _gr()
    p1 = await _approved_pay(_gr_pay(ctx, gr))           # PAY ber-GR tanpa PPh → JE batch
    p2 = await _approved_pay(_wht_pay(ctx))              # PAY ber-PPh → JE sendiri (bank neto + utang PPh)
    run_doc = await pr.create_payment_run({"payment_date": _today(), "bank_account_id": ctx["bank"]["id"],
                                           "pay_ids": [p1["id"], p2["id"]]}, user=A)
    await pr.confirm_payment_run(run_doc["id"], user=B)
    return {"gr": gr, "pays": [p1["id"], p2["id"]], "run": run_doc["id"]}


async def _run_state(s: dict) -> dict:
    db = core_db.get_db()
    pays = [p async for p in db.payment_requests.find({"id": {"$in": s["pays"]}})]
    return {
        "run": (await db.payment_runs.find_one({"id": s["run"]}))["status"],
        "pays": sorted((p["status"], p.get("payment_run_id")) for p in pays),
        "ap": await _ap(s["gr"]["id"]),
        "je": sorted([(j["source_type"], j["status"]) async for j in db.journal_entries.find(
            {"source_type": {"$in": ["payment_run", "payment_request"]}})]),
        "wh": await db.withholding_transactions.count_documents({"source_id": {"$in": s["pays"]}}),
        "jae": await _jae(),
        "audit": await db.audit_log.count_documents({"entity_id": s["run"], "action": "post"}),
        "notif": await db.notifications.count_documents({"source_id": s["run"],
                                                         "title": {"$regex": "^Payment Run dieksekusi"}}),
    }


def test_payment_run_error_mid_flow_leaves_nothing_with_transaction(rs, monkeypatch):
    """L-20: (1) JE PPh gagal setelah AP terlunasi + JE batch terposting → 400 seperti dulu, tetapi TIDAK ada JE void
    tersisa; (2) semua JE + PPh + PAY `paid` tertulis lalu update run `posted` gagal → semuanya batal, run kembali
    `confirmed`, PAY `approved` tanpa payment_run_id. Retry → utuh dalam satu sesi; notifikasi setelah commit."""
    from services import journal_service, tax_service
    from services._finance import payment_runs as pr

    async def go():
        ctx = await _base()
        s = await _run_setup(ctx)
        before = await _run_state(s)
        assert before["run"] == "confirmed" and before["pays"] == [("approved", None)] * 2
        assert before["ap"] == AP_OPEN and before["je"] == [] and before["wh"] == 0

        _boom_once(monkeypatch, journal_service, "post_for_withholding_payment", RuntimeError("galat disuntik"))
        with pytest.raises(ValidationError, match="Eksekusi payment run gagal"):
            await pr.post_payment_run(s["run"], {}, user=B)
        assert await _run_state(s) == before                     # fallback dulu menyisakan JE batch berstatus void

        _arm_after(monkeypatch, tax_service, "finalize_withholding", rs, "payment_runs", "update_one",
                   RuntimeError("galat disuntik setelah PAY ditandai paid"))
        with pytest.raises(RuntimeError, match="setelah PAY"):
            await pr.post_payment_run(s["run"], {}, user=B)
        assert await _run_state(s) == before

        out = await pr.post_payment_run(s["run"], {}, user=B)
        after = await _run_state(s)
        assert out["status"] == "posted" and out["total_wht"] == 200_000
        assert after["pays"] == [("paid", s["run"])] * 2 and after["ap"] == AP_PAID
        assert after["je"] == [("payment_request", "posted"), ("payment_run", "posted")]
        assert after["wh"] == 1 and after["audit"] == 1 and after["notif"] == 1 and after["jae"] == before["jae"] + 2

        sess = rs.sessions[-1]
        assert rs.sessions_for("payment_runs", "update_one")[-2:] == [None, sess]       # klaim | status posted
        assert rs.sessions_for("payment_requests", "update_many")[-1] is None           # klaim PAY `paying`
        assert rs.sessions_for("journal_entries", "insert_one")[-2:] == [sess, sess]
        assert rs.sessions_for("ap_ledgers", "update_one")[-1] is sess
        assert rs.sessions_for("notifications", "insert_one")[-1] is None

    run(go())
    assert rs.aborts == 2


def test_payment_run_fallback_without_replica_set_keeps_old_compensation(standalone, monkeypatch):
    """Tanpa replica set: JE PPh gagal → kompensasi lama: JE batch di-void, PPh sementara dibuang, AP dikembalikan,
    klaim dilepas (run `confirmed`, PAY `approved`), galat 400 yang sama; retry berhasil."""
    from services import journal_service
    from services._finance import payment_runs as pr

    async def go():
        ctx = await _base()
        s = await _run_setup(ctx)
        _boom_once(monkeypatch, journal_service, "post_for_withholding_payment", RuntimeError("galat disuntik"))
        with pytest.raises(ValidationError, match="Eksekusi payment run gagal"):
            await pr.post_payment_run(s["run"], {}, user=B)
        st = await _run_state(s)
        assert (st["run"], st["pays"], st["ap"], st["wh"]) == ("confirmed", [("approved", None)] * 2, AP_OPEN, 0)
        assert st["je"] == [("payment_run", "void")]

        await pr.post_payment_run(s["run"], {}, user=B)
        st = await _run_state(s)
        assert (st["run"], st["ap"], st["wh"], st["notif"]) == ("posted", AP_PAID, 1, 1)
        assert st["je"] == [("payment_request", "posted"), ("payment_run", "posted"), ("payment_run", "void")]

    run(go())
    assert standalone.sessions == []


# ── 3. payroll ─────────────────────────────────────────────────────────────────────────────────────────────────

async def _payroll_setup() -> dict:
    """Karyawan + Salary Master + kasbon disetujui (cicilan 2026-11) → payroll 2026-11 dibuat & disetujui."""
    from services._hr import advances
    from services._hr_payroll.cycle import approve_payroll, create_payroll
    from services._hr_payroll.salary_master import set_salary_master
    db = core_db.get_db()
    await db.employees.insert_one({"id": "e-1", "code": "E1", "full_name": "Karyawan Satu", "outlet_id": "o-1",
                                   "status": "active", "deleted_at": None})
    await set_salary_master("e-1", {"basic_salary": 4_000_000, "bpjs_enrolled": False}, user=A)
    adv = await advances.create_advance({"employee_id": "e-1", "principal": 600_000, "terms_months": 3,
                                         "advance_date": "2026-10-15", "reason": "Biaya sekolah"}, user=A)
    await advances.submit_advance_for_approval(adv["id"], user=A)
    await advances.approve_advance(adv["id"], user=B)
    adv = await pay_advance(db, adv["id"])
    assert adv["status"] == "repaying" and adv["schedule"][0]["period"] == "2026-11"
    p = await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)
    assert p["total_advance_repayment"] == 200_000
    await approve_payroll(p["id"], user=B)
    return {"payroll": p["id"], "advance": adv["id"]}


async def _payroll_state(s: dict) -> dict:
    db = core_db.get_db()
    adv = await db.employee_advances.find_one({"id": s["advance"]})
    return {
        "status": (await db.payroll_cycles.find_one({"id": s["payroll"]}))["status"],
        "je": [j["status"] async for j in db.journal_entries.find({"source_type": "payroll",
                                                                   "source_id": s["payroll"]})],
        "adv": [bool(x.get("paid")) for x in adv["schedule"]],
        "jae": await _jae(),
        "audit": await db.audit_log.count_documents({"entity_id": s["payroll"], "action": "post"}),
    }


def test_payroll_error_after_journal_leaves_nothing_with_transaction(rs):
    """L-20: JE payroll terposting + cicilan kasbon ditandai lunas, lalu update status `posted` gagal → semuanya
    batal (kasbon belum lunas, tanpa JE, nomor jurnal tetap), status kembali `approved`; retry utuh dalam satu sesi."""
    from services._hr_payroll.cycle import post_payroll

    async def go():
        await _base()
        s = await _payroll_setup()
        before = await _payroll_state(s)
        assert before == {"status": "approved", "je": [], "adv": [False, False, False], "jae": before["jae"],
                          "audit": 0}
        rs.fail_on("payroll_cycles", "update_one", RuntimeError("galat disuntik setelah jurnal payroll"))
        with pytest.raises(RuntimeError, match="setelah jurnal"):
            await post_payroll(s["payroll"], user=B)
        assert await _payroll_state(s) == before

        out = await post_payroll(s["payroll"], user=B)
        after = await _payroll_state(s)
        assert out["status"] == "posted" and out["journal_entry_id"]
        assert after == {"status": "posted", "je": ["posted"], "adv": [True, False, False],
                         "jae": before["jae"] + 1, "audit": 1}
        sess = rs.sessions[-1]
        assert rs.sessions_for("payroll_cycles", "find_one_and_update")[-1] is None     # klaim `posting`
        for coll, op in [("journal_entries", "insert_one"), ("employee_advances", "update_one"),
                         ("payroll_cycles", "update_one")]:
            assert rs.sessions_for(coll, op)[-1] is sess, (coll, op)

    run(go())
    assert rs.aborts == 1


def test_payroll_fallback_without_replica_set_keeps_old_behaviour(standalone):
    """Tanpa replica set (perilaku lama): cicilan kasbon gagal setelah JE → status kembali `approved`, JE tetap
    terposting (batas fallback) dan retry memakai JE yang sama (idempoten per sumber) — tidak ada jurnal ganda."""
    from services._hr_payroll.cycle import post_payroll

    async def go():
        await _base()
        s = await _payroll_setup()
        standalone.fail_on("employee_advances", "update_one", RuntimeError("galat disuntik"))
        with pytest.raises(RuntimeError):
            await post_payroll(s["payroll"], user=B)
        st = await _payroll_state(s)
        assert (st["status"], st["je"], st["adv"]) == ("approved", ["posted"], [False, False, False])

        await post_payroll(s["payroll"], user=B)
        st = await _payroll_state(s)
        assert (st["status"], st["je"], st["adv"], st["audit"]) == ("posted", ["posted"], [True, False, False], 1)

    run(go())
    assert standalone.sessions == []


def test_payroll_fallback_late_error_leaves_posting_as_before(standalone):
    """Fallback: galat SETELAH JE + kasbon tertulis (update status) → status tetap `posting` seperti dulu (payroll
    berjurnal tidak bisa dibatalkan/di-generate ulang diam-diam). Di replica set kasus ini dibatalkan utuh."""
    from services._hr_payroll.cycle import post_payroll

    async def go():
        await _base()
        s = await _payroll_setup()
        standalone.fail_on("payroll_cycles", "update_one", RuntimeError("galat disuntik"))
        with pytest.raises(RuntimeError):
            await post_payroll(s["payroll"], user=B)
        st = await _payroll_state(s)
        assert (st["status"], st["je"], st["adv"]) == ("posting", ["posted"], [True, False, False])

    run(go())


# ── 4. AR receipt ──────────────────────────────────────────────────────────────────────────────────────────────

async def _invoice(amount: int = 1_000_000) -> dict:
    """Invoice terbit (berjurnal): A membuat draft, B menerbitkan (SoD P2-5 / L-42)."""
    from services._ar.invoice import create_invoice, mark_sent
    draft = await create_invoice({"customer_name": "PT Katering", "invoice_date": "2026-12-01",
                                  "lines": [{"description": "Katering", "qty": 1, "unit_price": amount}]},
                                 user_id=A["id"])
    return await mark_sent(draft["id"], user_id=B["id"])


async def _ar_state(inv_id: str) -> dict:
    db = core_db.get_db()
    inv = await db.ar_invoices.find_one({"id": inv_id})
    return {
        "inv": (inv["status"], inv["paid_amount"], inv["outstanding"], len(inv.get("receipts") or [])),
        "receipts": await db.ar_receipts.count_documents({"invoice_id": inv_id}),
        "je": await db.journal_entries.count_documents({"source_type": "ar_receipt"}),
        "jae": await _jae(),
        "idem": await db.idempotency_keys.count_documents({}),
    }


def test_ar_receipt_error_after_journal_leaves_nothing_with_transaction(rs, monkeypatch):
    """L-20: saldo invoice terpotong + JE terposting, lalu insert receipt gagal → transaksi dibatalkan: saldo & status
    invoice utuh, tanpa JE (nomor jurnal tetap); catatan idempotensi (di luar transaksi) dihapus sehingga kunci yang
    sama bisa dipakai ulang. Potong saldo memakai sesi transaksi; catatan idempotensi tidak."""
    from services import journal_service
    from services._ar.receipt import record_receipt

    async def go():
        await _base()
        inv = await _invoice()
        before = await _ar_state(inv["id"])
        assert before["inv"] == ("sent", 0, 1_000_000, 0) and before["receipts"] == before["je"] == 0
        _arm_after(monkeypatch, journal_service, "_post_journal", rs, "ar_receipts", "insert_one",
                   RuntimeError("galat disuntik setelah jurnal terposting"))
        with pytest.raises(RuntimeError, match="setelah jurnal"):
            await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"],
                                 idempotency_key="k-rcv-1")
        assert await _ar_state(inv["id"]) == before

        r = await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"],
                                 idempotency_key="k-rcv-1")
        after = await _ar_state(inv["id"])
        assert r["je_id"] and after == {"inv": ("partial", 300_000, 700_000, 1), "receipts": 1, "je": 1,
                                        "jae": before["jae"] + 1, "idem": 1}
        sess = rs.sessions[-1]
        assert rs.sessions_for("ar_invoices", "find_one_and_update")[-1] is sess
        assert rs.sessions_for("ar_receipts", "insert_one")[-1] is sess
        assert set(rs.sessions_for("idempotency_keys", "insert_one")) == {None}
        assert set(rs.sessions_for("idempotency_keys", "delete_one")) == {None}

    run(go())
    assert rs.aborts == 1


def test_ar_receipt_idempotent_replay_with_transaction(rs):
    """P0-15 + L-20: dengan transaksi aktif, ulangan berkunci sama tetap SATU efek (hasil pertama diputar ulang), kunci
    sama dengan isi berbeda tetap 422, kunci baru = receipt baru; `DuplicateKeyError` catatan idempotensi tidak pernah
    terjadi di dalam transaksi."""
    from core.exceptions import AuroraException
    from services._ar.receipt import record_receipt

    async def go():
        await _base()
        inv = await _invoice()
        r1 = await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"],
                                  idempotency_key="k-rcv")
        r2 = await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"],
                                  idempotency_key="k-rcv")
        with pytest.raises(AuroraException) as ei:
            await record_receipt(inv["id"], receipt_date="2026-12-05", amount=1, user_id=A["id"],
                                 idempotency_key="k-rcv")
        st = await _ar_state(inv["id"])
        r3 = await record_receipt(inv["id"], receipt_date="2026-12-05", amount=700_000, user_id=A["id"],
                                  idempotency_key="k-rcv-2")
        return r1, r2, ei.value, st, r3, await _ar_state(inv["id"])

    r1, r2, err, st, r3, final = run(go())
    assert r1["id"] == r2["id"] and r2.get("idempotent_replay") is True and err.status_code == 422
    assert st["inv"] == ("partial", 300_000, 700_000, 1) and st["receipts"] == st["je"] == 1
    assert r3["id"] != r1["id"] and final["inv"] == ("paid", 1_000_000, 0.0, 2) and final["je"] == 2
    assert set(rs.sessions_for("idempotency_keys", "insert_one")) == {None}
    # invoice diterbitkan B lewat mark_sent (SoD P2-5, bukan auto_post); r1 & r3 dalam transaksi; ulangan & 422 tidak
    # membuka transaksi
    assert (rs.commits, rs.aborts) == (2, 0)


def test_ar_receipt_process_killed_mid_flow_leaves_nothing_with_transaction(rs):
    """R4-13 untuk receipt: proses mati setelah JE + receipt tertulis (CancelledError lolos dari `except Exception`
    kompensasi lama → dulu saldo invoice terpotong tanpa status/daftar receipt) → dengan transaksi tidak ada apa pun."""
    from services._ar.receipt import record_receipt

    async def go():
        await _base()
        inv = await _invoice()
        before = await _ar_state(inv["id"])
        rs.fail_on("ar_invoices", "update_one", asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"])
        assert await _ar_state(inv["id"]) == before
        await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"])
        assert (await _ar_state(inv["id"]))["inv"] == ("partial", 300_000, 700_000, 1)

    run(go())


def test_ar_receipt_fallback_without_replica_set_keeps_old_compensation(standalone, monkeypatch):
    """Tanpa replica set: JE gagal setelah saldo invoice dipotong → kompensasi lama mengembalikan saldo; catatan
    idempotensi dihapus; retry berkunci sama berhasil sekali."""
    from services import journal_service
    from services._ar.receipt import record_receipt

    async def go():
        await _base()
        inv = await _invoice()
        before = await _ar_state(inv["id"])
        _boom_once(monkeypatch, journal_service, "_post_journal", RuntimeError("galat disuntik"))
        with pytest.raises(RuntimeError):
            await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"],
                                 idempotency_key="k-rcv")
        assert await _ar_state(inv["id"]) == before
        r1 = await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"],
                                  idempotency_key="k-rcv")
        r2 = await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"],
                                  idempotency_key="k-rcv")
        assert r1["id"] == r2["id"]
        st = await _ar_state(inv["id"])
        assert st["inv"] == ("partial", 300_000, 700_000, 1) and st["receipts"] == st["je"] == 1

    run(go())
    assert standalone.sessions == []


# ── retry transaksi: fungsi tulis diulang utuh, efek tetap satu ────────────────────────────────────────────────

def _write_conflict() -> OperationFailure:
    return OperationFailure("WriteConflict (uji)", code=112,
                            details={"errorLabels": ["TransientTransactionError"], "code": 112})


@pytest.mark.parametrize("flow", ["mark_paid", "payment_run", "payroll", "ar_receipt"])
def test_write_conflict_retries_whole_flow_with_single_effect(rs, monkeypatch, flow):
    """WriteConflict (TransientTransactionError) di akhir alur → `run_in_transaction` mengulang seluruh fungsi tulis:
    hasil akhir tetap SATU efek (satu JE, satu PPh, AP/kasbon/invoice dipotong sekali, satu notifikasi). Untuk payment
    run, WriteConflict di tahap JE tidak boleh dibungkus jadi 400 (label transient hilang → tidak diulang)."""
    from services import journal_service, payment_service as ps, tax_service
    from services._ar.receipt import record_receipt
    from services._finance import payment_runs as pr
    from services._hr_payroll.cycle import post_payroll

    async def go():
        ctx = await _base()
        if flow == "mark_paid":
            gr = await _gr()
            pay = await _approved_pay(_gr_pay(ctx, gr, wh_type="pph23", wh_rate=2))
            _arm_after(monkeypatch, tax_service, "finalize_withholding", rs, "payment_requests", "update_one",
                       _write_conflict())
            await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
            st = await _pay_state(pay["id"], gr["id"])
            assert (st["pay"], st["ap"], st["je"], st["wh"], st["audit"], st["notif"]) == \
                ("paid", AP_PAID, ["posted"], 1, 1, 1)
        elif flow == "payment_run":
            s = await _run_setup(ctx)
            _boom_once(monkeypatch, journal_service, "post_for_withholding_payment", _write_conflict())
            await pr.post_payment_run(s["run"], {}, user=B)
            st = await _run_state(s)
            assert (st["run"], st["ap"], st["wh"], st["audit"], st["notif"]) == ("posted", AP_PAID, 1, 1, 1)
            assert st["je"] == [("payment_request", "posted"), ("payment_run", "posted")]   # tanpa JE void
        elif flow == "payroll":
            s = await _payroll_setup()
            rs.fail_on("payroll_cycles", "update_one", _write_conflict())
            await post_payroll(s["payroll"], user=B)
            st = await _payroll_state(s)
            assert (st["status"], st["je"], st["adv"], st["audit"]) == ("posted", ["posted"], [True, False, False], 1)
        else:
            inv = await _invoice()
            rs.fail_on("ar_invoices", "update_one", _write_conflict())   # setelah JE + insert receipt
            r = await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"],
                                     idempotency_key="k-wc")
            st = await _ar_state(inv["id"])
            assert st == {"inv": ("partial", 300_000, 700_000, 1), "receipts": 1, "je": 1, "jae": st["jae"],
                          "idem": 1}
            je = await core_db.get_db().journal_entries.find_one({"source_type": "ar_receipt"})
            assert je["source_id"] == r["id"] and je["id"] == r["je_id"]

    monkeypatch.setattr(tx, "_backoff", _no_backoff)
    run(go())
    assert rs.aborts == 1 and not rs.faults


async def _no_backoff(_attempt: int) -> None:
    return None


# ── jurnal idempoten di dalam transaksi (_journal/_common.py) ──────────────────────────────────────────────────

async def _post_test_je(coa: dict):
    from services import journal_service
    return await journal_service._post_journal(
        entry_date=_today(), description="Uji duplikat", source_type="uji_tx", source_id="src-1",
        lines=[{"coa_id": coa["5101"], "dr": 1_000, "cr": 0}, {"coa_id": coa["1110"], "dr": 0, "cr": 1_000}],
        user_id=A["id"])


def _je_reads_after_insert(db: TxDb) -> int:
    calls = [(c, o) for c, o, _ in db.calls]
    last = max(i for i, x in enumerate(calls) if x == ("journal_entries", "insert_one"))
    return sum(1 for x in calls[last + 1:] if x == ("journal_entries", "find_one"))


def test_journal_duplicate_inside_transaction_is_409_without_reading(rs):
    """L-20: `je_source_unique_partial` bentrok DI DALAM transaksi → 409 jelas, bukan `find_one` (transaksi sudah
    dibatalkan server; bacaan itu gagal NoSuchTransaction dan menutupi galat asli). Tanpa JE, nomor jurnal tetap."""
    async def go():
        ctx = await _base()
        jae = await _jae()
        rs.fail_on("journal_entries", "insert_one", DuplicateKeyError("E11000 je_source_unique_partial"))
        with pytest.raises(ConflictError) as ei:
            await tx.run_in_transaction(_post_test_je, ctx["coa"])
        assert ei.value.status_code == 409 and "sudah diposting" in ei.value.message
        assert _je_reads_after_insert(rs) == 0
        assert await core_db.get_db().journal_entries.count_documents({"source_type": "uji_tx"}) == 0
        assert await _jae() == jae

    run(go())


def test_journal_duplicate_without_transaction_keeps_idempotent_lookup(standalone):
    """Di luar transaksi (fallback / alur tanpa transaksi, mis. voucher kas): perilaku lama — entri pemenang dicari;
    bila tidak ada, galat duplikat asli diteruskan."""
    async def go():
        ctx = await _base()
        standalone.fail_on("journal_entries", "insert_one", DuplicateKeyError("E11000 je_source_unique_partial"))
        with pytest.raises(DuplicateKeyError):
            await _post_test_je(ctx["coa"])
        assert _je_reads_after_insert(standalone) == 1
        je = await _post_test_je(ctx["coa"])
        assert je["id"] and (await _post_test_je(ctx["coa"]))["id"] == je["id"]     # idempoten per sumber

    run(go())
