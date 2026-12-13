"""Idempotensi 4 alur uang (audit data 2026-12-12, P0-15 / L-09 / R4-18 / R1-04).

POST identik yang diulang (retry setelah timeout, klik ganda, agen AI) dengan kunci yang sama → 1 efek:
voucher kas `post_now`, penerimaan AR parsial, kas kecil, urgent purchase. Kunci: header `Idempotency-Key`
(dikirim agen AI & frontend) atau field body `idempotency_key`/`client_request_id`. Ulangan berurutan memutar ulang
hasil pertama; ulangan bersamaan → 409; kunci sama dengan isi berbeda → 422. Juga L-32 / E-29 (receipt parsial
bersamaan tidak lagi menimpa sisa tagihan dari snapshot). Tanpa jaringan (mongomock).
"""
import asyncio
import uuid

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import AuroraException, ConflictError
from tests.race import race, yield_db_ops


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["moneyidem"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def _user(code: str) -> dict:
    return {"id": f"u-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"]}


A, B = _user("a"), _user("b")


async def _base(db) -> dict:
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=f"Uji-{uuid.uuid4().hex}")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    # P2-5 / L-42: `*` tidak mencakup pengecualian SoD — peran uji "semua izin" (satu orang buat & posting) memegangnya
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*", "finance.sod.override"],
                               "deleted_at": None})
    for u in (A, B):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "CFS", "name": "Toko Satu", "brand_id": "b-1", "deleted_at": None})
    return {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}


async def _kas(coa) -> dict:
    from services import cash_bank_service as cb
    return await cb.save_account({"code": "KAS-1", "name": "Kas", "type": "cash", "gl_account_id": coa["1101"]}, user=A)


# ───────────────────────────── voucher kas post_now ─────────────────────────────

def test_l09_cash_voucher_post_now_retry_once(db):
    """R4-18 W04: voucher `post_now` dikirim ulang dengan kunci sama dulu → 2 voucher, 2 JE."""
    from services import cash_bank_service as cb

    async def go():
        coa = await _base(db)
        kas = await _kas(coa)
        body = {"direction": "out", "account_id": kas["id"], "date": "2026-12-05", "description": "Retry",
                "lines": [{"coa_id": coa["5101"], "amount": 155_000}], "post_now": True,
                "idempotency_key": "k-voucher-1"}
        v1 = await cb.create_voucher(dict(body), user=A)
        v2 = await cb.create_voucher(dict(body), user=A)
        n = await db.cash_vouchers.count_documents({"description": "Retry"})
        jes = await db.journal_entries.count_documents({"source_type": "cash_voucher"})
        other = await cb.create_voucher({**body, "idempotency_key": "k-voucher-2"}, user=A)   # kunci baru = aksi baru
        with pytest.raises(AuroraException) as e:                                              # kunci sama, isi beda
            await cb.create_voucher({**body, "lines": [{"coa_id": coa["5101"], "amount": 1}]}, user=A)
        return v1, v2, n, jes, other, e.value

    v1, v2, n, jes, other, err = run(go())
    assert v1["id"] == v2["id"] and v2["status"] == "posted" and n == 1 and jes == 1
    assert other["id"] != v1["id"]
    assert err.status_code == 422


def test_l09_cash_voucher_concurrent_same_key_one_effect(db, monkeypatch):
    from services import cash_bank_service as cb

    async def go():
        coa = await _base(db)
        kas = await _kas(coa)
        body = {"direction": "out", "account_id": kas["id"], "date": "2026-12-05", "description": "Klik ganda",
                "lines": [{"coa_id": coa["5101"], "amount": 155_000}], "post_now": True,
                "client_request_id": "k-klik"}
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(cb.create_voucher(dict(body), user=A) for _ in range(5)))
        return ok, errs, await db.cash_vouchers.count_documents({"description": "Klik ganda"})

    ok, errs, n = run(go())
    assert n == 1 and len(ok) >= 1 and len({r["id"] for r in ok}) == 1
    assert all(isinstance(e, ConflictError) for e in errs), errs


def test_l09_same_key_other_user_is_independent(db):
    """Kunci berlaku per pengguna — kunci sama dari pengguna lain bukan ulangan."""
    from services import cash_bank_service as cb

    async def go():
        coa = await _base(db)
        kas = await _kas(coa)
        body = {"direction": "out", "account_id": kas["id"], "date": "2026-12-05", "description": "Dua orang",
                "lines": [{"coa_id": coa["5101"], "amount": 10_000}], "idempotency_key": "k-sama"}
        await cb.create_voucher(dict(body), user=A)
        await cb.create_voucher(dict(body), user=B)
        return await db.cash_vouchers.count_documents({"description": "Dua orang"})

    assert run(go()) == 2


def test_l09_failed_attempt_can_be_retried_with_same_key(db, monkeypatch):
    """Percobaan yang gagal (galat) tidak "mengunci" kuncinya: ulangan dengan kunci sama dijalankan normal."""
    from services import cash_bank_service as cb

    async def go():
        coa = await _base(db)
        kas = await _kas(coa)
        body = {"direction": "out", "account_id": kas["id"], "date": "2026-12-05", "description": "Gagal dulu",
                "lines": [{"coa_id": coa["5101"], "amount": 10_000}], "post_now": True, "idempotency_key": "k-gagal"}
        real = cb._post_voucher

        async def boom(*a, **k):
            raise RuntimeError("jurnal gagal")
        monkeypatch.setattr(cb, "_post_voucher", boom)
        with pytest.raises(RuntimeError):
            await cb.create_voucher(dict(body), user=A)
        monkeypatch.setattr(cb, "_post_voucher", real)
        v = await cb.create_voucher(dict(body), user=A)
        return v

    assert run(go())["status"] == "posted"


# ───────────────────────────── receipt AR parsial ─────────────────────────────

async def _invoice(amount=1_000_000) -> dict:
    from services._ar.invoice import create_invoice
    return await create_invoice({"customer_name": "PT Retry", "invoice_date": "2026-12-01", "auto_post": True,
                                 "lines": [{"description": "Katering", "qty": 1, "unit_price": amount}]},
                                user_id=A["id"])


def test_l09_ar_receipt_retry_once(db):
    """R4-18 W04: receipt parsial 300.000 dikirim ulang → dulu 2 receipt, paid_amount 600.000."""
    from services._ar.receipt import record_receipt

    async def go():
        await _base(db)
        inv = await _invoice()
        r1 = await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"],
                                  idempotency_key="k-rcv")
        r2 = await record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"],
                                  idempotency_key="k-rcv")
        return r1, r2, await db.ar_invoices.find_one({"id": inv["id"]}), \
            await db.ar_receipts.count_documents({"invoice_id": inv["id"]})

    r1, r2, inv, n = run(go())
    assert r1["id"] == r2["id"] and n == 1
    assert inv["paid_amount"] == 300_000 and inv["outstanding"] == 700_000 and inv["status"] == "partial"


def test_l32_concurrent_partial_receipts_no_lost_update(db, monkeypatch):
    """L-32 / E-29 / R4-02: receipt 300.000 ∥ 700.000 dengan latensi asimetris — yang selesai terakhir dulu menimpa
    `outstanding` dari snapshot klaimnya (sisa palsu 700.000, status partial). Sekarang outstanding 0, paid."""
    from services import journal_service
    from services._ar.receipt import record_receipt

    async def go():
        await _base(db)
        inv = await _invoice()
        real = journal_service._post_journal
        calls = {"n": 0}

        async def lagged(**kw):
            calls["n"] += 1
            if calls["n"] == 1:          # receipt pertama lambat → selesai paling akhir
                for _ in range(30):
                    await asyncio.sleep(0)
            return await real(**kw)
        monkeypatch.setattr(journal_service, "_post_journal", lagged)
        yield_db_ops(monkeypatch)
        ok, errs = await race(
            record_receipt(inv["id"], receipt_date="2026-12-05", amount=300_000, user_id=A["id"]),
            record_receipt(inv["id"], receipt_date="2026-12-05", amount=700_000, user_id=B["id"]))
        return ok, errs, await db.ar_invoices.find_one({"id": inv["id"]})

    ok, errs, inv = run(go())
    assert len(ok) == 2 and not errs, errs
    assert inv["outstanding"] == 0 and inv["paid_amount"] == 1_000_000 and inv["status"] == "paid"


# ───────────────────────────── kas kecil & urgent purchase ─────────────────────────────

def test_l09_petty_cash_retry_once(db):
    from services import outlet_service

    async def go():
        coa = await _base(db)
        rep = await outlet_service.add_petty_cash({"outlet_id": "o-1", "type": "replenish", "amount": 500_000,
                                                   "txn_date": "2026-12-01", "description": "Isi"}, user=A)
        await outlet_service.approve_petty_cash(rep["id"], user=B)
        pc = {"outlet_id": "o-1", "type": "purchase", "txn_date": "2026-12-02", "amount": 45_000,
              "description": "Bensin", "gl_account_id": coa["5101"], "idempotency_key": "k-pc"}
        t1 = await outlet_service.add_petty_cash(dict(pc), user=A)
        t2 = await outlet_service.add_petty_cash(dict(pc), user=A)
        return t1, t2, await db.petty_cash_transactions.count_documents({"description": "Bensin"}), \
            await outlet_service.petty_cash_balance("o-1")

    t1, t2, n, bal = run(go())
    assert t1["id"] == t2["id"] and n == 1 and bal == 455_000


def test_l09_urgent_purchase_retry_once(db):
    from services import outlet_service

    async def go():
        coa = await _base(db)
        pm = await db.payment_methods.find_one({"code": "PETTY"})
        up = {"outlet_id": "o-1", "purchase_date": "2026-12-02", "payment_method_id": pm["id"],
              "items": [{"name": "Es batu", "qty": 1, "total": 30_000, "gl_account_id": coa["5101"]}],
              "idempotency_key": "k-up"}
        u1 = await outlet_service.create_urgent_purchase(dict(up), user=A)
        u2 = await outlet_service.create_urgent_purchase(dict(up), user=A)
        return u1, u2, await db.urgent_purchases.count_documents({"items.name": "Es batu"})

    u1, u2, n = run(go())
    assert u1["id"] == u2["id"] and u1["doc_no"] == u2["doc_no"] and n == 1


# ───────────────────────────── header Idempotency-Key lewat HTTP (agen AI) ─────────────────────────────

def test_r1_04_idempotency_header_from_ai_agent_is_honoured(db, monkeypatch):
    """R1-04: agen AI mengirim header `Idempotency-Key` (`services/ai/agent/executor.py`) tapi server dulu
    mengabaikannya. Dua panggilan HTTP dengan header sama ke 4 endpoint uang → 1 efek per endpoint."""
    import server
    from core.config import settings
    from services.ai.agent import catalog, executor
    executor.set_app(server.app)
    catalog.reset()
    catalog.catalog(server.app)
    monkeypatch.setattr(settings, "feature_ai_enabled", False)
    ops = {(o.method, o.path): o for o in catalog.catalog()}

    async def twice(method, path, body, pp=None):
        key = str(uuid.uuid4())
        out = [await executor.call(ops[(method, path)], A, path_params=pp, body=dict(body), idempotency_key=key)
               for _ in range(2)]
        assert all(o["status"] == 200 for o in out), out
        return out

    async def go():
        coa = await _base(db)
        kas = await _kas(coa)
        pm = await db.payment_methods.find_one({"code": "PETTY"})
        await twice("POST", "/api/finance/cash-bank/vouchers",
                    {"direction": "out", "account_id": kas["id"], "date": "2026-12-05", "description": "HTTP",
                     "lines": [{"coa_id": coa["5101"], "amount": 5_000}], "post_now": True})
        inv = await _invoice()
        await twice("POST", "/api/ar/invoices/{invoice_id}/receipt",
                    {"amount": 300_000, "receipt_date": "2026-12-05"}, pp={"invoice_id": inv["id"]})
        await twice("POST", "/api/outlet/petty-cash",
                    {"outlet_id": "o-1", "type": "replenish", "amount": 70_000, "txn_date": "2026-12-02",
                     "description": "HTTP isi"})
        await twice("POST", "/api/outlet/urgent-purchases",
                    {"outlet_id": "o-1", "purchase_date": "2026-12-02", "payment_method_id": pm["id"],
                     "items": [{"name": "HTTP es", "qty": 1, "total": 30_000, "gl_account_id": coa["5101"]}]})
        return (await db.cash_vouchers.count_documents({"description": "HTTP"}),
                await db.ar_receipts.count_documents({"invoice_id": inv["id"]}),
                await db.petty_cash_transactions.count_documents({"description": "HTTP isi"}),
                await db.urgent_purchases.count_documents({"items.name": "HTTP es"}))

    assert run(go()) == (1, 1, 1, 1)
