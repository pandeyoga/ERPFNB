"""P1-5 / L-18 (audit data 2026-12-12; A2-22, E-26, R2-19, C-25): DP reservasi = kewajiban (Uang Muka Pelanggan).

Keputusan pemilik: DP diterima → Dr kas/bank, Cr Uang Muka Pelanggan (`customer_deposit`, COA 2170); dilepas saat
dipakai di tagihan (Daily Sales, metode bayar ber-tipe `deposit`) atau dikembalikan; tidak ada pendapatan saat terima.
Dulu DP hanya status tanpa jurnal, nominal bebas (boleh negatif), batal → "refunded" otomatis tanpa uang keluar.

Tes kontrak: data dibuat lewat produsen asli (seed produksi, `create_reservation`, `update_deposit`, `update_status`),
konsumen = buku besar (`journal_entries`), resolver Daily Sales (`resolve_receipt_target`) & ringkasan DP keuangan.
Tanpa jaringan (mongomock).
"""
import asyncio
import uuid
from datetime import date, timedelta

import mongomock_motor
import pytest

from core import db as core_db
from core.clock import today_str
from core.exceptions import AuroraException, ConflictError, ValidationError
from tests.race import race, yield_db_ops


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1_resv_dp"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


FUTURE = (date.today() + timedelta(days=30)).isoformat()


async def _base(db) -> dict:
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=f"Uji-{uuid.uuid4().hex}")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.outlets.insert_one({"id": "o-1", "code": "CFS", "name": "Toko Satu", "brand_id": "b-1",
                                 "active": True, "deleted_at": None})
    return {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}


async def _resv(time="19:00", **dp) -> dict:
    from services._reservation.crud import create_reservation
    return await create_reservation({"outlet_id": "o-1", "reservation_date": FUTURE, "reservation_time": time,
                                     "pax": 4, "customer_name": "Tamu Uji", "customer_phone": f"0812{time[:2]}000111",
                                     **dp}, created_by="u-1", auto_link_member=False)


async def _lines(db, source_type: str) -> list:
    jes = await db.journal_entries.find({"source_type": source_type}, {"_id": 0}).to_list(None)
    return [(ln["coa_id"], ln.get("dr", 0), ln.get("cr", 0)) for je in jes for ln in je["lines"]], len(jes)


def test_receive_deposit_posts_liability_not_revenue(db):
    """L-18: DP diterima (transfer) → Dr Bank, Cr Uang Muka Pelanggan 2170; tidak ada akun pendapatan."""
    from services._reservation.status import update_deposit

    async def go():
        coa = await _base(db)
        r = await _resv(deposit_amount=500_000, deposit_status="pending")
        assert r["deposit_status"] == "pending"
        assert (await _lines(db, "reservation_deposit"))[1] == 0              # diminta ≠ diterima → belum ada jurnal
        out = await update_deposit(r["id"], user_id="u-1", deposit_status="paid", dp_payment_method="transfer_bank",
                                   dp_reference="TRF-1")
        assert out["deposit_status"] == "paid" and out["dp_journal_entry_id"]
        lines, n = await _lines(db, "reservation_deposit")
        assert n == 1
        assert (coa["2170"], 0, 500_000) in lines and (coa["1110"], 500_000, 0) in lines
        revenue = {c["id"] async for c in db.chart_of_accounts.find({"type": "revenue"}, {"id": 1})}
        assert not any(c in revenue for c, _, _ in lines)
    run(go())


def test_create_paid_reservation_posts_journal(db):
    """L-18: reservasi dibuat dengan DP lunas (tunai) → lewat jalur berjurnal (Dr Kas 1101, Cr 2170)."""
    async def go():
        coa = await _base(db)
        r = await _resv(deposit_amount=250_000, deposit_status="paid", dp_payment_method="cash")
        assert r["deposit_status"] == "paid"
        lines, n = await _lines(db, "reservation_deposit")
        assert n == 1 and (coa["1101"], 250_000, 0) in lines and (coa["2170"], 0, 250_000) in lines
    run(go())


@pytest.mark.parametrize("bad", [-500_000, 0, "abc", float("nan")])
def test_negative_or_zero_deposit_rejected(db, bad):
    """L-18 / E-26: nominal DP ≤ 0 / bukan angka ditolak di create, PATCH /deposit dan PUT umum."""
    from services._reservation.crud import update_reservation
    from services._reservation.status import update_deposit

    async def go():
        await _base(db)
        with pytest.raises(ValidationError):
            await _resv(deposit_amount=bad, deposit_status="pending")
        r = await _resv(time="12:00", deposit_amount=100_000, deposit_status="pending")
        with pytest.raises(ValidationError):
            await update_deposit(r["id"], user_id="u-1", deposit_status="paid", deposit_amount=bad)
        with pytest.raises(ValidationError):
            await update_reservation(r["id"], {"deposit_amount": bad, "deposit_status": "pending"}, user_id="u-1")
        cur = await db.reservations.find_one({"id": r["id"]})
        assert cur["deposit_status"] == "pending" and cur["deposit_amount"] == 100_000
        assert await db.journal_entries.count_documents({"source_type": "reservation_deposit"}) == 0
    run(go())


def test_apply_once_and_daily_sales_deposit_method_releases_liability(db):
    """L-18: DP dipakai di tagihan → status applied sekali (kedua 409); metode bayar 'DP Reservasi' (seed produksi,
    tipe deposit) di Daily Sales mendebit Uang Muka Pelanggan, bukan kas."""
    from services._journal._common import resolve_receipt_target
    from services._reservation.status import update_deposit, update_status

    async def go():
        coa = await _base(db)
        pm = await db.payment_methods.find_one({"type": "deposit", "deleted_at": None})
        assert pm and pm["code"] == "DPRSV"
        assert await resolve_receipt_target(pm, "o-1") == coa["2170"]
        r = await _resv(deposit_amount=300_000, deposit_status="pending")
        await update_deposit(r["id"], user_id="u-1", deposit_status="paid", dp_payment_method="cash")
        with pytest.raises(AuroraException):                              # belum dikonfirmasi → belum bisa dipakai
            await update_deposit(r["id"], user_id="u-1", deposit_status="applied")
        await update_status(r["id"], "confirmed", user_id="u-1")
        out = await update_deposit(r["id"], user_id="u-1", deposit_status="applied", sales_date=FUTURE)
        assert out["deposit_status"] == "applied" and out["dp_applied_sales_date"] == FUTURE
        again = await update_deposit(r["id"], user_id="u-1", deposit_status="applied", sales_date="2099-01-01")
        assert again["dp_applied_sales_date"] == FUTURE                   # simpan ulang status sama = tanpa efek
        from services._reservation.deposit import apply_deposit
        with pytest.raises(ConflictError):
            await apply_deposit(r["id"], user_id="u-1")
        with pytest.raises(AuroraException):                              # DP terpakai tidak bisa dikembalikan lagi
            await update_deposit(r["id"], user_id="u-1", deposit_status="refunded")
    run(go())


def test_cancel_paid_reservation_waits_for_real_refund(db):
    """L-18 / R2-19: batal saat DP lunas → refund_pending (dulu langsung 'refunded' tanpa uang keluar); refund nyata
    → jurnal Dr 2170, Cr Kas; ringkasan DP keuangan menampilkan kewajiban yang masih terbuka."""
    from services._reservation import reports
    from services._reservation.status import update_deposit, update_status

    async def go():
        coa = await _base(db)
        r = await _resv(deposit_amount=400_000, deposit_status="paid", dp_payment_method="cash")
        out = await update_status(r["id"], "cancelled", user_id="u-1", reason="Batal")
        assert out["status"] == "cancelled" and out["deposit_status"] == "refund_pending"
        assert await db.journal_entries.count_documents({"source_type": "reservation_deposit_refund"}) == 0
        summ = await reports.finance_deposit_summary()
        assert summ["liability_outstanding"] == 400_000
        out = await update_deposit(r["id"], user_id="u-1", deposit_status="refunded", dp_payment_method="cash",
                                   dp_reference="KAS-OUT-1", reason="Tamu batal")
        assert out["deposit_status"] == "refunded"
        lines, n = await _lines(db, "reservation_deposit_refund")
        assert n == 1 and (coa["2170"], 400_000, 0) in lines and (coa["1101"], 0, 400_000) in lines
        assert (await reports.finance_deposit_summary())["liability_outstanding"] == 0
    run(go())


def test_forfeit_only_for_no_show_and_books_other_revenue(db):
    """L-18: DP hangus hanya untuk reservasi no-show/batal (dulu no-show otomatis 'forfeited' tanpa jurnal);
    jurnal Dr 2170, Cr Pendapatan lain 4003."""
    from services._reservation.status import update_deposit, update_status

    async def go():
        coa = await _base(db)
        r = await _resv(deposit_amount=200_000, deposit_status="paid", dp_payment_method="cash")
        await update_status(r["id"], "confirmed", user_id="u-1")
        with pytest.raises(ValidationError):
            await update_deposit(r["id"], user_id="u-1", deposit_status="forfeited")
        await db.reservations.update_one({"id": r["id"]}, {"$set": {"reservation_date": today_str()}})   # harinya tiba
        out = await update_status(r["id"], "no_show", user_id="u-1")
        assert out["deposit_status"] == "paid"                            # tidak lagi hangus otomatis
        out = await update_deposit(r["id"], user_id="u-1", deposit_status="forfeited", reason="Tidak datang")
        assert out["deposit_status"] == "forfeited"
        lines, n = await _lines(db, "reservation_deposit_forfeit")
        assert n == 1 and (coa["2170"], 200_000, 0) in lines and (coa["4003"], 0, 200_000) in lines
    run(go())


def test_parallel_receive_posts_single_journal(db, monkeypatch):
    """L-18 / C-25: 5 penerimaan DP bersamaan → tepat 1 jurnal & status paid, sisanya 409."""
    from services._reservation.status import update_deposit

    async def go():
        await _base(db)
        r = await _resv(deposit_amount=150_000, deposit_status="pending")
        yield_db_ops(monkeypatch)
        ok, errs = await race(*[update_deposit(r["id"], user_id="u-1", deposit_status="paid",
                                               dp_payment_method="cash") for _ in range(5)])
        assert len(ok) == 1 and all(isinstance(e, ConflictError) for e in errs), errs
        assert await db.journal_entries.count_documents({"source_type": "reservation_deposit"}) == 1
        assert (await db.reservations.find_one({"id": r["id"]}))["deposit_status"] == "paid"
    run(go())


def test_put_cannot_change_received_deposit_and_delete_blocked(db):
    """L-18: PUT umum tidak bisa mengubah status/nominal DP yang sudah diterima; reservasi ber-DP lunas tidak bisa
    dihapus (uang muka pelanggan hilang dari catatan)."""
    from services._reservation.crud import delete_reservation, update_reservation

    async def go():
        await _base(db)
        r = await _resv(deposit_amount=100_000, deposit_status="pending")
        with pytest.raises(ValidationError):                              # status 'paid' hanya lewat jalur berjurnal
            await update_reservation(r["id"], {"deposit_status": "paid"}, user_id="u-1")
        await update_reservation(r["id"], {"deposit_amount": 120_000, "notes": "ubah"}, user_id="u-1")
        assert (await db.reservations.find_one({"id": r["id"]}))["deposit_amount"] == 120_000
        from services._reservation.status import update_deposit
        await update_deposit(r["id"], user_id="u-1", deposit_status="paid", dp_payment_method="cash")
        for body in ({"deposit_status": "refunded"}, {"deposit_amount": 1}, {"deposit_status": "none"}):
            with pytest.raises(ValidationError):
                await update_reservation(r["id"], body, user_id="u-1")
        # form edit mengirim ulang nilai DP yang sama → tidak dianggap perubahan
        out = await update_reservation(r["id"], {"deposit_status": "paid", "deposit_amount": 120_000, "pax": 5},
                                       user_id="u-1")
        assert out["pax"] == 5 and out["deposit_status"] == "paid"
        with pytest.raises(ConflictError):
            await delete_reservation(r["id"], user_id="u-1")
        assert (await db.reservations.find_one({"id": r["id"]}))["deleted_at"] is None
    run(go())


def test_old_install_migration_adds_customer_deposit_account(db):
    """P1-5: instalasi lama tanpa akun 2170 / kunci customer_deposit → ensure_default_accounts menambahkannya."""
    from services import gl_mapping

    async def go():
        await _base(db)
        await db.chart_of_accounts.delete_many({"code": "2170"})
        s = await db.system_settings.find_one({"key": "gl_mapping"})
        legacy = {k: v for k, v in s["value"].items() if k != "customer_deposit"}
        await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {"value": legacy},
                                                                    "$unset": {"defaults_applied": ""}})
        gl_mapping.invalidate_cache()
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        acc = await db.chart_of_accounts.find_one({"code": "2170", "deleted_at": None})
        assert acc and acc["type"] == "liability"
        assert await gl_mapping.resolve("customer_deposit") == acc["id"]
    run(go())
