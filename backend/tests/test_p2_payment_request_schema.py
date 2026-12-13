"""P2-2 / L-40 (audit data 2026-12-12; E-40 / A1-24) — satu skema `payment_requests`.

Dulu koleksi berisi dua bentuk tanpa diskriminator: PR mingguan lama (`items[]`, `period_week`, `total_amount`) dan Payment
(`amount`, `gl_debit_id`, `payee_*`). Payment dari template payment run juga berbentuk lain dari Payment form (tanpa
`ap_ledger_id`/`invoice_date`/`notes`/`attachments`/`tax_detail_id`). Daftar Payment, KPI, antrean approval, dan payment
run tidak membedakan — PR mingguan `approved` lolos validasi payment run lalu gagal di jurnal.

Tes kontrak: dokumen dibuat lewat produsen asli (form Payment `create_payment`, template `apply_template`, model PR
mingguan lama `models.payment_request.payment_request_doc`), konsumen dicek: daftar/detail/KPI Payment, antrean &
mesin approval, payment run, endpoint PR lama, migrasi idempoten. Tanpa jaringan (mongomock).
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db

USER = {"id": "u-fin", "email": "fin@contoh.com", "full_name": "Finance", "outlet_ids": ["*"], "role_ids": [],
        "permissions": ["*"]}
APPROVER = {"id": "u-mgr", "email": "mgr@contoh.com", "full_name": "Manajer", "outlet_ids": ["*"], "role_ids": [],
            "permissions": ["*"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p2_payment_request_schema"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def _today() -> str:
    from core.clock import today_str
    return today_str()


async def _setup(db):
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    await db.vendors.insert_one({"id": "v-1", "name": "CV Jasa Kebersihan", "deleted_at": None})
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=USER)
    return coa, bank


async def _form_payment(coa, bank, **extra) -> dict:
    from services import payment_service as ps
    return await ps.create_payment({"payee_type": "vendor", "payee_id": "v-1", "amount": 1_000_000,
                                    "description": "Jasa kebersihan", "gl_debit_id": coa["5304"],
                                    "bank_account_id": bank["id"], "request_date": _today(), **extra}, user=USER)


async def _template_payment(coa, bank) -> str:
    from services._finance import payment_run_templates as prt
    tmpl = await prt.create_template({"name": "Sewa bulanan", "bank_account_id": bank["id"], "schedule_day": 5,
                                      "items": [{"payee_type": "vendor", "payee_id": "v-1", "amount": 2_000_000,
                                                 "description": "Sewa ruko", "gl_debit_id": coa["5304"]}]}, user=USER)
    out = await prt.apply_template(tmpl["id"], {"payment_date": _today()}, user=USER)
    return out["pr_ids"][0]


async def _legacy_weekly(db, *, status: str) -> dict:
    """PR mingguan lama lewat produsen aslinya (model yang dipakai modul lama sebelum dipensiunkan)."""
    from models.payment_request import generate_pr_no, payment_request_doc
    doc = payment_request_doc(doc_no=generate_pr_no("PR") + status[:3], request_date=_today(), period_week="2026-49",
                              items=[{"vendor_id": "v-1", "vendor_name": "CV Jasa Kebersihan", "amount": 5_000_000,
                                      "invoice_no": "INV-9"}],
                              requested_by=USER["id"], status=status, created_by=USER["id"])
    await db.payment_requests.insert_one(dict(doc))
    return doc


# P3/F2 (ADR-0012): cermin integer sen + tanda versi — internal (core/db.serialize tidak mengirimnya ke API)
_SEN_KEYS = ("amount_sen", "wh_amount_sen", "_money_v")


def test_both_producers_write_one_canonical_shape(db):
    """E-40: Payment dari form dan dari template payment run = bentuk dokumen yang sama (`kind="payment"`)."""
    from core.enums import PayKind, PayStatus
    from services.payment_service import PAY_DEFAULTS

    async def go():
        coa, bank = await _setup(db)
        form = await _form_payment(coa, bank)
        tmpl_id = await _template_payment(coa, bank)
        a = await db.payment_requests.find_one({"id": form["id"]}, {"_id": 0})
        b = await db.payment_requests.find_one({"id": tmpl_id}, {"_id": 0})
        canonical = {"id", "doc_no", *PAY_DEFAULTS, *_SEN_KEYS}
        assert set(a) == canonical and set(b) == canonical
        assert a["kind"] == b["kind"] == PayKind.PAYMENT
        assert a["status"] == PayStatus.DRAFT and b["status"] == PayStatus.SUBMITTED
        assert b["submitted_by"] == USER["id"] and b["attachments"] == [] and b["ap_ledger_id"] is None
        # submit Payment form → submitted_by juga terisi (dulu hanya template yang menulisnya)
        from services import payment_service as ps
        await ps.submit_payment(form["id"], user=USER)
        assert (await db.payment_requests.find_one({"id": form["id"]}))["submitted_by"] == USER["id"]
    run(go())


def test_builder_rejects_fields_outside_shape():
    from services.payment_service import new_payment_doc
    with pytest.raises(ValueError):
        new_payment_doc(doc_no="PAY-1", created_by="u", items=[{"amount": 1}])       # bentuk mingguan lama
    with pytest.raises(ValueError):
        new_payment_doc(doc_no="PAY-1", created_by="u", status="pending_approval")    # ejaan status basi


@pytest.mark.parametrize("migrated", [False, True])
def test_legacy_weekly_pr_never_enters_payment_flows(db, migrated):
    """A1-24: PR mingguan lama (approved/submitted) tidak muncul di daftar/KPI/antrean Payment, tidak bisa di-approve
    sebagai Payment, dan payment run menolaknya dengan pesan jelas (dulu lolos validasi lalu gagal di jurnal). Berlaku
    sebelum migrasi (pembaca toleran bentuk lama) maupun sesudahnya."""
    from core.exceptions import NotFoundError, ValidationError
    from services import approval_service, payment_request_service as prs, payment_service as ps
    from services._approval.queue import build_queue
    from services._finance import payment_runs

    async def go():
        coa, bank = await _setup(db)
        old_ok = await _legacy_weekly(db, status="approved")
        old_wait = await _legacy_weekly(db, status="submitted")
        pay = await _form_payment(coa, bank)
        await ps.submit_payment(pay["id"], user=USER)
        if migrated:
            from services.data_migrations import payment_request_schema
            await payment_request_schema()

        items, meta = await ps.list_payments()
        assert [p["id"] for p in items] == [pay["id"]] and meta["total"] == 1
        kpi = await ps.payments_kpi()
        assert kpi["approved"] == 0 and kpi["awaiting_approval"] == 1
        with pytest.raises(NotFoundError):
            await ps.get_payment(old_ok["id"])

        queue = await build_queue(None, entity_types=["payment_request"])
        assert [q["entity_id"] for q in queue] == [pay["id"]]
        with pytest.raises(NotFoundError):
            await approval_service.approve("payment_request", old_wait["id"], user=APPROVER)
        assert (await db.payment_requests.find_one({"id": old_wait["id"]}))["status"] == "submitted"

        with pytest.raises(ValidationError) as e:
            await payment_runs.create_payment_run({"payment_date": _today(), "bank_account_id": bank["id"],
                                                   "pay_ids": [old_ok["id"]]}, user=USER)
        assert "mingguan lama" in str(e.value.message if hasattr(e.value, "message") else e.value)
        assert await db.payment_runs.count_documents({}) == 0

        # endpoint lama (hanya-baca) = hanya dokumen mingguan; Payment dibaca di /api/finance/payments
        legacy_items, _ = await prs.list_payment_requests()
        assert {d["id"] for d in legacy_items} == {old_ok["id"], old_wait["id"]}
        assert (await prs.get_payment_request(old_ok["id"]))["items"][0]["amount"] == 5_000_000
        with pytest.raises(NotFoundError):
            await prs.get_payment_request(pay["id"])
    run(go())


def test_schema_migration_is_idempotent(db):
    """Migrasi: Payment lama tanpa `kind` (bentuk template sebelum P2-2) dilengkapi field kanonis tanpa mengubah nilai &
    status; PR mingguan ditandai `legacy_weekly_pr` (tidak dikonversi). Jalan kedua tidak mengubah apa pun."""
    from core.enums import PayKind
    from services.data_migrations import payment_request_schema
    from services.payment_service import PAY_DEFAULTS

    async def go():
        coa, bank = await _setup(db)
        tmpl_id = await _template_payment(coa, bank)
        # bentuk dokumen template SEBELUM P2-2: tanpa kind & tanpa field berikut (lihat git log payment_run_templates)
        await db.payment_requests.update_one({"id": tmpl_id}, {"$unset": {
            "kind": "", "ap_ledger_id": "", "invoice_date": "", "tax_detail_id": "", "notes": "", "attachments": ""}})
        before = await db.payment_requests.find_one({"id": tmpl_id}, {"_id": 0})
        old = await _legacy_weekly(db, status="paid")

        first = await payment_request_schema()
        assert first == {"legacy_weekly_marked": 1, "payments_normalized": 1}
        after = await db.payment_requests.find_one({"id": tmpl_id}, {"_id": 0})
        assert set(after) == {"id", "doc_no", *PAY_DEFAULTS, *_SEN_KEYS} and after["kind"] == PayKind.PAYMENT
        assert all(after[k] == v for k, v in before.items())                 # nilai lama & status tidak berubah
        leg = await db.payment_requests.find_one({"id": old["id"]}, {"_id": 0})
        assert leg["kind"] == PayKind.LEGACY_WEEKLY and leg["status"] == "paid" and "amount" not in leg

        assert await payment_request_schema() == {"legacy_weekly_marked": 0, "payments_normalized": 0}
    run(go())
