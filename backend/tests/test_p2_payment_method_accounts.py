"""P2-2 / L-41 (audit data 2026-12-12; E-62 / C-06 / A1-30) — metode bayar → akun jurnal eksplisit.

Dulu `resolve_receipt_target`/`resolve_payment_target` menebak: tipe `other`/tak dikenal jatuh ke Kas di Tangan diam-diam
(kas buku > laci), metode QRIS/kartu yang ditautkan ke rekening bank dibukukan BRUTO ke bank (MDR tidak pernah tercatat,
rekonsiliasi selisih), kartu sebagai pembayaran KELUAR mengkredit Piutang kartu, DP reservasi metode "other" = Kas, dan
master metode bayar menerima tipe bebas tanpa akun.

Tes kontrak: data lewat produsen asli (seed produksi, `cash_bank_service.save_account`, master `create_entity`/
`update_entity`, Daily Sales `upsert → submit → validate`, DP `update_deposit`); konsumen = buku besar. Tanpa jaringan.
"""
import asyncio
import uuid
from datetime import date, timedelta

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import AuroraException, ValidationError

USER = {"id": "u-fin", "email": "fin@contoh.com", "full_name": "Finance", "outlet_ids": ["*"], "role_ids": [],
        "permissions": ["*"]}
SALES_DATE = (date.today() - timedelta(days=1)).isoformat()


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p2_pm_accounts"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


async def _setup(db) -> dict:
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password=f"Uji-{uuid.uuid4().hex}")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await db.outlets.insert_one({"id": "o-1", "code": "CFS", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    for code, name, gl in (("BCA-1", "BCA Operasional", "1110"), ("MDR-1", "Mandiri Settlement", "1111")):
        ba = await cb.save_account({"code": code, "name": name, "type": "bank", "bank": code[:3],
                                    "account_number": code, "gl_account_id": coa[gl]}, user=USER)
        coa[code] = ba["id"]
    return coa


def _unmapped(exc) -> bool:
    return isinstance(exc, AuroraException) and exc.code == "PAYMENT_METHOD_UNMAPPED" and exc.status_code == 409


def test_other_or_unknown_type_without_account_is_rejected_not_cash(db):
    """L-41 / E-62: `other`/`voucher`/tipe tak dikenal tanpa akun → 409 PAYMENT_METHOD_UNMAPPED (dulu Kas 1101)."""
    from services._journal._common import resolve_payment_target, resolve_receipt_target

    async def go():
        await _setup(db)
        for pm in ({"name": "Lainnya", "type": "other"}, {"name": "Voucher", "type": "voucher"},
                   {"name": "Kripto", "type": "crypto"}, {"name": "Tanpa tipe"}):
            for resolver in (resolve_receipt_target, resolve_payment_target):
                with pytest.raises(AuroraException) as ei:
                    await resolver(pm, "o-1")
                assert _unmapped(ei.value), (pm, resolver.__name__)
    run(go())


def test_explicit_gl_account_wins(db):
    """L-41: akun GL eksplisit metode dipakai (dulu diabaikan → `other` tetap ke Kas)."""
    from services._journal._common import resolve_payment_target, resolve_receipt_target

    async def go():
        coa = await _setup(db)
        pm = {"name": "Kredit perusahaan", "type": "other", "gl_account_id": coa["1201"]}
        assert await resolve_receipt_target(pm, "o-1") == coa["1201"]
        assert await resolve_payment_target(pm, "o-1") == coa["1201"]
    run(go())


def test_settling_methods_never_booked_gross_to_bank(db):
    """L-41 / A1-30: QRIS/kartu/e-wallet (juga ejaan edc/e-wallet) → Piutang kartu walau ditautkan ke rekening bank
    (dulu Dr Bank bruto → MDR hilang); hanya tunai/transfer ke rekening metode."""
    from services import gl_mapping
    from services._journal._common import resolve_receipt_target

    async def go():
        coa = await _setup(db)
        cards = await gl_mapping.resolve("cards_receivable")
        for t in ("qris", "card", "ewallet", "edc", "e-wallet"):
            assert await resolve_receipt_target({"name": t, "type": t, "bank_account_id": coa["BCA-1"]}, "o-1") == cards, t
        assert await resolve_receipt_target({"name": "Trf", "type": "transfer", "bank_account_id": coa["MDR-1"]},
                                            "o-1") == coa["1111"]
        assert await resolve_receipt_target({"name": "Trf", "type": "transfer"}, "o-1") == \
            await gl_mapping.resolve("bank_default")
        assert await resolve_receipt_target({"name": "Tunai", "type": "cash"}, "o-1") == coa["1101"]
    run(go())


def test_outflow_by_card_or_qris_credits_bank_not_receivable_or_cash(db):
    """L-41: bayar KELUAR (urgent purchase/kasbon) pakai kartu/QRIS → rekening bank (dulu kartu mengkredit Piutang
    kartu, QRIS/e-wallet mengkredit Kas); metode khusus penerimaan (marketplace/DP) ditolak."""
    from services import gl_mapping
    from services._journal._common import resolve_payment_target

    async def go():
        coa = await _setup(db)
        bank = await gl_mapping.resolve("bank_default")
        assert await resolve_payment_target({"name": "Kartu", "type": "card"}, "o-1") == bank
        assert await resolve_payment_target({"name": "QRIS", "type": "qris"}, "o-1") == bank
        assert await resolve_payment_target({"name": "Kartu", "type": "card", "bank_account_id": coa["MDR-1"]},
                                            "o-1") == coa["1111"]
        assert await resolve_payment_target({"name": "Tunai", "type": "cash"}, "o-1") == coa["1101"]
        with pytest.raises(AuroraException) as ei:
            await resolve_payment_target({"name": "GoFood", "type": "marketplace"}, "o-1")
        assert _unmapped(ei.value)
    run(go())


def test_daily_sales_with_unmapped_other_is_rejected_then_posts_after_mapping(db):
    """L-41 kontrak: Daily Sales dibayar metode `other` tanpa akun → validasi 409, status kembali `submitted`, tanpa
    jurnal (dulu Dr Kas di Tangan). Setelah Akun GL diisi di master → jurnal ke akun itu."""
    from routers import master
    from services import outlet_service

    async def go():
        coa = await _setup(db)
        pm = (await master.create_entity("payment-methods", {"code": "CORP", "name": "Kredit perusahaan",
                                                             "type": "other", "gl_account_id": coa["1201"]},
                                         user=USER))["data"]
        await db.payment_methods.update_one({"id": pm["id"]}, {"$unset": {"gl_account_id": ""}})   # data lama
        ds = await outlet_service.upsert_daily_sales_draft({
            "outlet_id": "o-1", "sales_date": SALES_DATE, "transaction_count": 1, "service_charge": 0, "tax_amount": 0,
            "revenue_buckets": [{"bucket": "food", "amount": 300_000}],
            "payment_breakdown": [{"payment_method_id": pm["id"], "amount": 300_000}]}, user=USER)
        await outlet_service.submit_daily_sales(ds["id"], user=USER)
        with pytest.raises(AuroraException) as ei:
            await outlet_service.validate_daily_sales(ds["id"], user=USER)
        assert _unmapped(ei.value)
        assert (await db.daily_sales.find_one({"id": ds["id"]}))["status"] == "submitted"
        assert await db.journal_entries.count_documents({"source_type": "sales"}) == 0

        await master.update_entity("payment-methods", pm["id"], {"gl_account_id": coa["1201"]}, user=USER)
        await outlet_service.validate_daily_sales(ds["id"], user=USER)
        je = await db.journal_entries.find_one({"source_type": "sales", "source_id": ds["id"]})
        debits = {ln["coa_id"]: ln["dr"] for ln in je["lines"] if ln.get("dr")}
        assert debits == {coa["1201"]: 300_000} and coa["1101"] not in debits
    run(go())


def test_reservation_deposit_other_method_needs_account(db):
    """L-41 / E-62: DP reservasi metode "other" tanpa rekening/metode → ditolak (dulu Dr Kas); dengan rekening bank →
    Dr bank itu."""
    from services._reservation.crud import create_reservation
    from services._reservation.status import update_deposit

    async def go():
        coa = await _setup(db)
        future = (date.today() + timedelta(days=30)).isoformat()
        r = await create_reservation({"outlet_id": "o-1", "reservation_date": future, "reservation_time": "19:00",
                                      "pax": 2, "customer_name": "Tamu Uji", "customer_phone": "081200000111",
                                      "deposit_amount": 200_000, "deposit_status": "pending"},
                                     created_by="u-1", auto_link_member=False)
        with pytest.raises(ValidationError):
            await update_deposit(r["id"], user_id="u-1", deposit_status="paid", dp_payment_method="other")
        assert await db.journal_entries.count_documents({"source_type": "reservation_deposit"}) == 0
        out = await update_deposit(r["id"], user_id="u-1", deposit_status="paid", dp_payment_method="other",
                                   bank_account_id=coa["MDR-1"])
        je = await db.journal_entries.find_one({"id": out["dp_journal_entry_id"]})
        assert {ln["coa_id"] for ln in je["lines"] if ln.get("dr")} == {coa["1111"]}
    run(go())


def test_master_payment_method_validation(db):
    """L-41: master metode bayar — tipe dari kamus (alias dinormalkan), `other`/`voucher` wajib Akun GL posting,
    QRIS/kartu/e-wallet tidak boleh memakai akun GL rekening bank (dulu semua diterima apa adanya)."""
    from routers import master

    async def go():
        coa = await _setup(db)

        async def create(**body):
            return (await master.create_entity("payment-methods", {"name": body.get("code"), **body}, user=USER))["data"]

        with pytest.raises(ValidationError) as ei:
            await create(code="OTH", type="other")
        assert ei.value.field == "gl_account_id"
        with pytest.raises(ValidationError) as ei:
            await create(code="BTC", type="crypto")
        assert ei.value.field == "type"
        with pytest.raises(ValidationError):
            await create(code="OTH2", type="other", gl_account_id=coa["1100"])       # akun header
        with pytest.raises(ValidationError) as ei:
            await create(code="QR2", type="qris", gl_account_id=coa["1110"])          # GL rekening BCA → bruto
        assert ei.value.field == "gl_account_id"
        assert (await create(code="OVO", type="e-wallet", bank_account_id=coa["BCA-1"]))["type"] == "ewallet"
        oth = await create(code="OTH3", type="other", gl_account_id=coa["1201"])
        with pytest.raises(ValidationError):
            await master.update_entity("payment-methods", oth["id"], {"gl_account_id": None}, user=USER)
        # field akun tidak berubah (form menggemakan semua field) → nonaktifkan tetap bisa
        out = await master.update_entity("payment-methods", oth["id"], {"active": False, "type": "other",
                                                                        "gl_account_id": coa["1201"]}, user=USER)
        assert out["data"]["active"] is False
    run(go())
