"""P0-5 (audit data 2026-12-12; L-02 / E-06 / A1-05 / R4-16, L-32 / R4-15): write-off piutang wajib berjurnal.

Dulu: akun beban piutang tak tertagih (`bad_debt_expense` / kode 6500) tidak ada di konfigurasi produksi → JE dilewati
(`logger.warning`) atau galatnya ditelan, invoice tetap `written_off` + outstanding 0 (subledger 0, GL 1201 masih
terbawa). Draft juga bisa di-write-off, kunci periode tidak dicek, dan write-off tidak mengklaim saldo secara atomik
sehingga write-off ganda / write-off ∥ receipt mengkredit piutang dua kali.
Tes kontrak: invoice dibuat lewat `create_invoice` asli di COA/mapping installer produksi. Tanpa jaringan (mongomock).
Bagian akhir = adaptasi offline uji stateful `scripts/audit_data/properti/test_ar_writeoff_je.py` (urutan acak berbenih).
"""
import asyncio
import random

import mongomock_motor
import pytest

from core import db as core_db
from tests.race import race, yield_db_ops


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p0_ar_write_off"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def _today() -> str:
    from core.clock import today_str
    return today_str()


def _prev_period() -> str:
    from core.clock import today_local
    t = today_local()
    return f"{t.year - 1}-12" if t.month == 1 else f"{t.year}-{t.month - 1:02d}"


async def _setup(db):
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    return {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}


async def _invoice(amount=1_000_000, *, auto_post=True):
    """Invoice dibuat staf penjualan (`u-sales`); terbit (berjurnal) oleh finance — SoD P2-5 / L-42: pembuat invoice
    tidak menerbitkan / me-write-off invoicenya sendiri."""
    from services._ar.invoice import create_invoice, mark_sent
    inv = await create_invoice({"customer_name": "PT Katering", "invoice_date": _today(),
                                "lines": [{"description": "Katering", "qty": 1, "unit_price": amount,
                                           "include_ppn": False}]}, user_id="u-sales")
    return await mark_sent(inv["id"], user_id="u-fm") if auto_post else inv


async def _gl_ar(db, coa_ar, invoice_id) -> float:
    """Saldo akun piutang (Dr − Cr) dari semua JE posted milik invoice ini (invoice, receipt, write-off)."""
    receipts = [r["id"] async for r in db.ar_receipts.find({"invoice_id": invoice_id}, {"id": 1})]
    total = 0.0
    async for je in db.journal_entries.find({"status": "posted", "deleted_at": None,
                                             "source_id": {"$in": [invoice_id, *receipts]}}):
        for ln in je["lines"]:
            if ln["coa_id"] == coa_ar:
                total += float(ln.get("dr") or 0) - float(ln.get("cr") or 0)
    return round(total, 2)


def test_write_off_posts_je_and_gl_matches_subledger(db):
    from services._ar.write_off import write_off_invoice

    async def go():
        coa = await _setup(db)
        inv = await _invoice()
        out = await write_off_invoice(inv["id"], reason="Pelanggan tutup usaha", user_id="u-fm")
        assert out["je_id"] and out["written_off_amount"] == 1_000_000
        je = await db.journal_entries.find_one({"id": out["je_id"]})
        assert je["source_type"] == "ar_write_off" and je["source_id"] == inv["id"]
        dr = {ln["coa_id"]: ln["dr"] for ln in je["lines"] if ln["dr"]}
        cr = {ln["coa_id"]: ln["cr"] for ln in je["lines"] if ln["cr"]}
        assert dr == {coa["6500"]: 1_000_000} and cr == {coa["1201"]: 1_000_000}
        doc = await db.ar_invoices.find_one({"id": inv["id"]})
        assert doc["status"] == "written_off" and doc["outstanding"] == 0 and doc["write_off_je_id"] == je["id"]
        assert doc["written_off_amount"] == 1_000_000
        assert await _gl_ar(db, coa["1201"], inv["id"]) == 0              # subledger 0 = GL 0
    run(go())


def test_write_off_without_account_is_rejected_and_invoice_untouched(db):
    """Konfigurasi produksi lama (tanpa 6500 & bad_debt_expense) → dulu 200 + written_off tanpa JE; kini 4xx."""
    from core.exceptions import AuroraException
    from services import gl_mapping
    from services._ar.write_off import write_off_invoice

    async def go():
        coa = await _setup(db)
        inv = await _invoice()
        s = await db.system_settings.find_one({"key": "gl_mapping"})
        await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {
            "value": {k: v for k, v in s["value"].items() if k != "bad_debt_expense"}}})
        await db.chart_of_accounts.delete_one({"code": "6500"})
        gl_mapping.invalidate_cache()
        with pytest.raises(AuroraException) as ei:
            await write_off_invoice(inv["id"], reason="x", user_id="u-fm")
        assert 400 <= ei.value.status_code < 500
        doc = await db.ar_invoices.find_one({"id": inv["id"]})
        assert doc["status"] == "sent" and doc["outstanding"] == 1_000_000 and not doc.get("write_off_je_id")
        assert not await db.journal_entries.count_documents({"source_type": "ar_write_off"})
        assert await _gl_ar(db, coa["1201"], inv["id"]) == 1_000_000
    run(go())


def test_write_off_je_failure_rolls_back(db, monkeypatch):
    from services import journal_service
    from services._ar.write_off import write_off_invoice

    async def go():
        await _setup(db)
        inv = await _invoice()

        async def boom(**_kw):
            raise RuntimeError("koneksi DB putus")
        monkeypatch.setattr(journal_service, "_post_journal", boom)
        with pytest.raises(Exception):
            await write_off_invoice(inv["id"], reason="x", user_id="u-fm")
        doc = await db.ar_invoices.find_one({"id": inv["id"]})
        assert doc["status"] == "sent" and doc["outstanding"] == 1_000_000
        assert not doc.get("written_off_amount") and not doc.get("write_off_je_id")
    run(go())


def test_write_off_rejects_draft_paid_and_closed_period(db):
    from core.exceptions import AuroraException
    from services._ar.receipt import record_receipt
    from services._ar.write_off import write_off_invoice

    async def go():
        await _setup(db)
        draft = await _invoice(auto_post=False)
        assert draft["status"] == "draft"
        with pytest.raises(AuroraException) as ei:
            await write_off_invoice(draft["id"], reason="x", user_id="u-fm")
        assert 400 <= ei.value.status_code < 500
        assert (await db.ar_invoices.find_one({"id": draft["id"]}))["status"] == "draft"

        inv = await _invoice()
        await db.accounting_periods.insert_one({"id": "per-c", "period": _prev_period(), "status": "closed"})
        with pytest.raises(AuroraException) as ei:
            await write_off_invoice(inv["id"], reason="x", write_off_date=f"{_prev_period()}-28", user_id="u-fm")
        assert 400 <= ei.value.status_code < 500
        doc = await db.ar_invoices.find_one({"id": inv["id"]})
        assert doc["status"] == "sent" and doc["outstanding"] == 1_000_000

        # sisa tagihan setelah pembayaran sebagian (status partial) boleh di-write-off sebesar sisanya
        await record_receipt(inv["id"], receipt_date=_today(), amount=400_000, user_id="u-fm")
        out = await write_off_invoice(inv["id"], reason="sisa tak tertagih", user_id="u-fm")
        assert out["written_off_amount"] == 600_000
        with pytest.raises(AuroraException):
            await write_off_invoice(inv["id"], reason="lagi", user_id="u-fm")
    run(go())


def test_concurrent_write_offs_and_receipt_credit_ar_once(db, monkeypatch):
    """R4-15 / R4-16: write-off ×2 ∥ receipt penuh → tepat satu menang; piutang dikredit sekali."""
    from services._ar.receipt import record_receipt
    from services._ar.write_off import write_off_invoice

    async def go():
        coa = await _setup(db)
        inv = await _invoice()
        yield_db_ops(monkeypatch)
        ok, errs = await race(write_off_invoice(inv["id"], reason="a", user_id="u1"),
                              write_off_invoice(inv["id"], reason="b", user_id="u2"),
                              record_receipt(inv["id"], receipt_date=_today(), amount=1_000_000, user_id="u3"))
        assert len(ok) == 1 and len(errs) == 2
        assert all(getattr(e, "status_code", 500) < 500 for e in errs), errs
        doc = await db.ar_invoices.find_one({"id": inv["id"]})
        assert doc["outstanding"] == 0
        assert await db.journal_entries.count_documents({"source_type": "ar_write_off"}) <= 1
        assert await _gl_ar(db, coa["1201"], inv["id"]) == 0
    run(go())


def test_random_ar_sequences_keep_write_off_je_invariant(db):
    """Adaptasi offline uji Hypothesis R6 (`test_ar_writeoff_je`): urutan acak buat/kirim/receipt/write-off/ulang.
    Invarian: written_off ⇒ tepat satu JE ar_write_off; outstanding ≥ 0; GL piutang per invoice = outstanding."""
    from core.exceptions import AuroraException
    from services._ar.invoice import mark_sent
    from services._ar.receipt import record_receipt
    from services._ar.write_off import write_off_invoice

    async def go():
        coa = await _setup(db)
        rnd = random.Random(20261212)
        invs: list[str] = []
        for _step in range(60):
            act = rnd.choice(["create", "send", "receipt", "receipt", "writeoff", "writeoff"])
            try:
                if act == "create" or not invs:
                    inv = await _invoice(rnd.choice([1000, 100_000, 333_333]) * rnd.choice([1, 2, 3]),
                                         auto_post=rnd.random() < 0.7)
                    invs.append(inv["id"])
                elif act == "send":
                    await mark_sent(rnd.choice(invs), user_id="u")
                elif act == "receipt":
                    await record_receipt(rnd.choice(invs), receipt_date=_today(),
                                         amount=rnd.choice([0.01, 1, 1000, 50_000, 224_000, 500_000]), user_id="u")
                else:
                    await write_off_invoice(rnd.choice(invs), reason="uji", user_id="u")
            except AuroraException as e:
                assert e.status_code < 500, (act, e.message)
            except ValueError:                      # mark_sent untuk non-draft (router → 400)
                assert act == "send"
            for iid in invs:
                d = await db.ar_invoices.find_one({"id": iid})
                assert d["outstanding"] >= -0.005
                n_wo = await db.journal_entries.count_documents({"source_type": "ar_write_off", "source_id": iid})
                assert n_wo == (1 if d["status"] == "written_off" else 0), (d["status"], n_wo)
                if d["status"] != "draft":
                    assert abs(await _gl_ar(db, coa["1201"], iid) - d["outstanding"]) < 0.02
        assert await db.ar_invoices.count_documents({"status": "written_off"}) >= 1
    run(go())
