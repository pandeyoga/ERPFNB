"""Higiene domain P2-4 / P2-7 (audit data 2026-12-12): L-51, L-52, L-54, L-55, L-57, L-59. Tanpa jaringan (mongomock).

- L-51 / E-66 / A1-32: kompensasi GR (mode tanpa replica set) membalik jurnal GR dengan jurnal pembalik, bukan void.
- L-52 / E-71 / B-15: AR `auto_post` gagal → tidak ada invoice/nomor tersisa (prasyarat dicek dulu; tulisan satu
  transaksi; fallback menghapus draft yang gagal terbit).
- L-54 / E-75: `voucher_service.consume_voucher` (kode mati tanpa CAS) dihapus.
- L-55 / R2-18: job harian `voucher_expiry_check` menandai voucher kedaluwarsa (HR & reward loyalty), tanpa jurnal.
- L-57 / R4-38: reservasi bersamaan tidak melebihi kapasitas & tidak kembar (kunci toko+tanggal; `tests/race.py`).
- L-59 / E-67 / A2-23 / E-69 / A3-21: nama brand toko di daftar Daily Sales, cari karyawan per `code`.

Data dibuat lewat produsen asli (installer produksi, PO → GR, `create_invoice`, `issue_vouchers`, `redeem_reward`,
`create_reservation`, `upsert_daily_sales_draft`); galat disuntik lewat `tests/fake_tx.py`.
"""
import asyncio
import secrets
from datetime import datetime, timedelta, timezone

import mongomock_motor
import pytest

from core import db as core_db
from core import tx
from tests.fake_tx import TxDb
from tests.race import race, yield_db_ops

A = {"id": "u-a", "email": "a@contoh.com", "full_name": "Pengguna A", "outlet_ids": ["*"], "role_ids": ["r-uji"],
     "permissions": ["*"]}


def run(c):
    return asyncio.run(c)


def _db(monkeypatch, supports_tx: bool) -> TxDb:
    fake = TxDb(mongomock_motor.AsyncMongoMockClient()["p2hyg"], supports_tx=supports_tx)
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


async def _prod() -> None:
    """COA & pemetaan akun installer produksi + peran uji + pengguna A + toko/vendor/item (master)."""
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    db = core_db.get_db()
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*", "finance.sod.override"],
                               "deleted_at": None})   # SoD P2-5: terbit sendiri butuh izin eksplisit
    await db.users.insert_one({**A, "status": "active", "is_active": True, "deleted_at": None})
    await db.brands.insert_one({"id": "b-1", "code": "KOP", "name": "Kopi Senja", "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    await db.vendors.insert_one({"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True,
                                 "deleted_at": None})
    await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung Terigu", "unit_default": "kg",
                               "active": True, "deleted_at": None})


# ── L-51: kompensasi GR = jurnal pembalik ────────────────────────────────────────────────────────────────────────

def test_l51_gr_compensation_reverses_journal_instead_of_void(standalone):
    """Tanpa replica set, galat setelah jurnal GR terposting: GR/mutasi/AP dihapus seperti dulu, tetapi JE GR tetap
    posted (tidak hilang dari laporan, nomor tidak terlompati) dan dibalik jurnal pembalik bertanggal sama → saldo
    akun bersih nol. Dulu: JE di-void (`status: void` + `deleted_at`) tanpa pembalik."""
    from services import procurement_service as ps
    from services._finance.balances import gl_net

    async def go():
        await _prod()
        db = core_db.get_db()
        po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
            {"item_id": "i-1", "item_name": "Tepung Terigu", "unit": "kg", "qty": 10, "unit_cost": 12_000,
             "tax_rate": 0.11}]}, user=A)
        await ps.send_po(po["id"], user=A)
        standalone.fail_on("ap_ledgers", "insert_one", RuntimeError("galat disuntik"))
        with pytest.raises(RuntimeError):
            await ps.post_gr({"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1", "invoice_no": "INV-9",
                              "lines": [{"po_line_index": 0, "item_id": "i-1", "qty_received": 10}]}, user=A)
        assert await db.goods_receipts.count_documents({}) == 0 and await db.ap_ledgers.count_documents({}) == 0
        assert await db.journal_entries.count_documents({"status": "void"}) == 0
        orig = await db.journal_entries.find_one({"source_type": "goods_receipt"})
        assert orig["status"] == "posted" and orig["deleted_at"] is None and orig["reversed"] is True
        rev = await db.journal_entries.find_one({"id": orig["reversal_je_id"]})
        assert rev["source_type"] == "reversal" and rev["source_id"] == orig["id"] and rev["status"] == "posted"
        assert rev["entry_date"] == orig["entry_date"] and rev["total_dr"] == orig["total_cr"]
        for ln in orig["lines"]:
            assert await gl_net([ln["coa_id"]]) == 0      # Dr/Cr saling meniadakan per akun
        # retry setelah galat → utuh (JE baru untuk GR baru)
        gr = await ps.post_gr({"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1", "invoice_no": "INV-9",
                               "lines": [{"po_line_index": 0, "item_id": "i-1", "qty_received": 10}]}, user=A)
        assert gr["status"] == "posted" and await db.ap_ledgers.count_documents({"gr_id": gr["id"]}) == 1

    run(go())


# ── L-52: AR auto_post gagal = tidak ada invoice / nomor ────────────────────────────────────────────────────────

def _inv(date: str, **kw) -> dict:
    return {"customer_name": "PT Katering", "invoice_date": date, "auto_post": True,
            "lines": [{"description": "Katering", "qty": 1, "unit_price": 1_000_000}], **kw}


async def _ar_seq(year: str) -> int:
    doc = await core_db.get_db().system_settings.find_one({"key": f"AR_INV_SEQ_{year}"})
    return (doc or {}).get("seq") or 0


def test_l52_auto_post_into_closed_period_leaves_no_invoice_nor_number(rs):
    """B-15: periode terkunci/tertutup → ditolak SEBELUM nomor diambil: tidak ada draft, nomor seri tidak terpakai.
    Dulu: draft INV-…-00001 tersimpan, lalu 409 PERIOD_LOCKED (klien mengulang → draft yatim menumpuk)."""
    from core.clock import today_local
    from core.exceptions import AuroraException
    from services._ar.invoice import create_invoice
    from services._period import close_period

    async def go():
        await _prod()
        db = core_db.get_db()
        year = str(today_local().year)
        old = f"{int(year) - 1}-01"
        await close_period(old, user=A, reason="uji L-52")
        seq0 = await _ar_seq(year)
        with pytest.raises(AuroraException) as ei:
            await create_invoice(_inv(f"{old}-15"), user_id=A["id"])
        assert ei.value.code in ("PERIOD_LOCKED", "PERIOD_CLOSED")
        assert await db.ar_invoices.count_documents({}) == 0 and await _ar_seq(year) == seq0
        assert await db.journal_entries.count_documents({"source_type": "ar_invoice"}) == 0

    run(go())


def test_l52_failure_after_journal_rolls_back_invoice_number_and_journal(rs):
    """Replica set: galat setelah jurnal AR terposting (status `sent` gagal ditulis) → transaksi dibatalkan: tidak ada
    invoice, JE, maupun nomor terpakai; percobaan berikutnya memakai nomor yang sama dan terbit utuh."""
    from core.clock import today_str
    from services._ar.invoice import create_invoice

    async def go():
        await _prod()
        db = core_db.get_db()
        today = today_str()
        year = today[:4]
        seq0, jae0 = await _ar_seq(year), ((await db.number_series.find_one({"code": "JAE"})) or {}).get(
            "current_value")
        rs.fail_on("ar_invoices", "update_one", RuntimeError("galat disuntik setelah jurnal"))
        with pytest.raises(RuntimeError):
            await create_invoice(_inv(today), user_id=A["id"])
        assert await db.ar_invoices.count_documents({}) == 0
        assert await db.journal_entries.count_documents({}) == 0 and await _ar_seq(year) == seq0
        assert ((await db.number_series.find_one({"code": "JAE"})) or {}).get("current_value") == jae0
        inv = await create_invoice(_inv(today), user_id=A["id"])
        assert inv["status"] == "sent" and inv["invoice_no"] == f"INV-{year}-{seq0 + 1:05d}"
        assert await db.journal_entries.count_documents({"source_type": "ar_invoice", "source_id": inv["id"]}) == 1

    run(go())
    assert rs.aborts == 1


def test_l52_fallback_failed_issue_removes_draft(standalone):
    """Tanpa replica set: jurnal gagal (mis. galat DB) → draft yang baru dibuat dihapus lagi; tidak ada invoice draft
    yatim (nomor seri tetap terpakai — batas fallback, butuh replica set)."""
    from core.clock import today_str
    from services._ar.invoice import create_invoice

    async def go():
        await _prod()
        db = core_db.get_db()
        standalone.fail_on("journal_entries", "insert_one", RuntimeError("galat disuntik saat jurnal"))
        with pytest.raises(RuntimeError):
            await create_invoice(_inv(today_str()), user_id=A["id"])
        assert await db.ar_invoices.count_documents({}) == 0

    run(go())


# ── L-54: kode mati voucher ──────────────────────────────────────────────────────────────────────────────────────

def test_l54_dead_consume_voucher_removed():
    """E-75: `consume_voucher` tanpa pemanggil (pola baca-cek-tulis) dihapus; klaim voucher Daily Sales tetap lewat
    `outlet_service._claim_voucher` (CAS `pending → claimed`)."""
    from services import outlet_service, voucher_service
    assert not hasattr(voucher_service, "consume_voucher")
    assert callable(outlet_service._claim_voucher) and callable(voucher_service.validate_voucher)


# ── L-55: voucher kedaluwarsa ditandai job harian ───────────────────────────────────────────────────────────────

def test_l55_daily_job_marks_expired_vouchers_without_journal(standalone):
    """Voucher HR `issued` lewat `expire_date` → `expired` oleh job terjadwal (bukan baru saat redeem); voucher masih
    berlaku & yang sudah di-redeem tidak tersentuh; tanpa jurnal baru (voucher gratis — tidak ada breakage)."""
    from core.clock import today_local
    from services._hr.voucher import issue_vouchers, redeem_voucher
    from services._scheduler.jobs import job_voucher_expiry_check

    async def go():
        await _prod()
        db = core_db.get_db()
        t = today_local()
        old = await issue_vouchers({"value": 50_000, "qty": 2, "purpose": "marketing",
                                    "issue_date": (t - timedelta(days=10)).isoformat(),
                                    "expire_date": (t - timedelta(days=1)).isoformat()}, user=A)
        live = await issue_vouchers({"value": 50_000, "qty": 1, "purpose": "marketing",
                                     "expire_date": (t + timedelta(days=3)).isoformat()}, user=A)
        used = await issue_vouchers({"value": 50_000, "qty": 1, "purpose": "customer_comp",
                                     "expire_date": (t + timedelta(days=30)).isoformat()}, user=A)
        await redeem_voucher(used["vouchers"][0]["code"], {"outlet_id": "o-1"}, user=A)
        je0 = await db.journal_entries.count_documents({})
        await job_voucher_expiry_check()
        st = {v["code"]: v["status"] async for v in db.vouchers.find({}, {"_id": 0, "code": 1, "status": 1})}
        assert [st[v["code"]] for v in old["vouchers"]] == ["expired", "expired"]
        assert st[live["vouchers"][0]["code"]] == "issued" and st[used["vouchers"][0]["code"]] == "redeemed"
        assert await db.journal_entries.count_documents({}) == je0
        await job_voucher_expiry_check()                   # idempoten
        assert await db.vouchers.count_documents({"status": "expired"}) == 2

    run(go())


def test_l55_loyalty_reward_voucher_expires_by_job(standalone):
    """Voucher reward loyalty (`redemptions`, ditukar poin) `pending` lewat `expires_at` → `expired`; yang sudah diklaim
    kasir tidak berubah."""
    from models.reward import RewardCreate
    from services import customer_service, loyalty_service, reward_service

    async def go():
        db = core_db.get_db()
        cust = await customer_service.create_customer_from_phone(db, "081234567890")
        await loyalty_service.create_transaction(db, cust.id, "earn", 1_000, description="uji")
        rw = await reward_service.create_reward(db, RewardCreate(name="Diskon 20rb", description="Voucher diskon",
                                                                 points_required=100, category="voucher",
                                                                 discount_type="fixed", discount_value=20_000))
        a = await reward_service.redeem_reward(db, cust.id, rw.id)
        b = await reward_service.redeem_reward(db, cust.id, rw.id)
        code_b = (await db.redemptions.find_one({"id": b.id}))["voucher_code"]
        await db.redemptions.update_one({"voucher_code": code_b, "status": "pending"}, {"$set": {"status": "claimed"}})
        later = datetime.now(timezone.utc) + timedelta(days=31)        # 30 hari masa berlaku terlewati
        res = await reward_service.expire_due_redemptions(db, now=later)
        assert res["expired"] == 1
        assert (await db.redemptions.find_one({"id": a.id}))["status"] == "expired"
        assert (await db.redemptions.find_one({"id": b.id}))["status"] == "claimed"
        assert (await reward_service.expire_due_redemptions(db))["expired"] == 0   # belum lewat → tidak berubah

    run(go())


# ── L-57: reservasi bersamaan ────────────────────────────────────────────────────────────────────────────────────

def _rsv(phone: str, pax: int = 8) -> dict:
    return {"outlet_id": "o-1", "reservation_date": "2099-12-20", "reservation_time": "19:00", "pax": pax,
            "customer_name": "Tamu", "customer_phone": phone, "source": "phone"}


def test_l57_concurrent_reservations_respect_capacity_and_no_duplicates(standalone, monkeypatch):
    """R4-38 (nh1b K25): `max_pax` 20, 5 × 8 pax bersamaan → dulu 5 × sukses (40 pax). Kini maksimal 16 pax tersimpan
    (2 sukses), sisanya 400 kapasitas penuh. Klik ganda 5× nomor sama → 1 reservasi. Kunci dilepas setelah selesai."""
    from core.exceptions import AuroraException
    from services._reservation.crud import create_reservation
    from services._reservation.outlet_config import save_settings   # G8 (P3): dulu query di router

    async def go():
        db = core_db.get_db()
        await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1",
                                     "active": True, "deleted_at": None})
        await save_settings("o-1", {"max_pax": 20}, user_id=A["id"])
        yield_db_ops(monkeypatch)
        ok, errs = await race(*[create_reservation(_rsv(f"0812000000{i}"), created_by=A["id"],
                                                   auto_link_member=False) for i in range(5)])
        pax = sum([r["pax"] async for r in db.reservations.find({"status": {"$in": ["pending", "confirmed"]}})])
        assert len(ok) == 2 and pax == 16
        assert len(errs) == 3 and all(isinstance(e, AuroraException) and "Kapasitas" in str(e) for e in errs)

        ok2, errs2 = await race(*[create_reservation({**_rsv("081299990000", pax=2), "reservation_time": "11:00"},
                                                     created_by=A["id"], auto_link_member=False) for _ in range(5)])
        assert len(ok2) == 1 and len(errs2) == 4 and all("Duplicate" in str(e) for e in errs2)
        assert await db.reservations.count_documents({"customer_phone": "081299990000"}) == 1
        assert await db.reservation_locks.count_documents({}) == 0

    run(go())


def test_l57_stale_lock_is_taken_over(standalone):
    """Kunci yatim (proses mati saat memegang kunci) kedaluwarsa sendiri — reservasi berikutnya tidak macet."""
    from services._reservation.crud import create_reservation

    async def go():
        db = core_db.get_db()
        await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "active": True,
                                     "deleted_at": None})
        await db.reservation_locks.insert_one({"_id": "o-1|2099-12-20", "token": "mati",
                                               "expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)})
        r = await create_reservation(_rsv("081277770000", pax=2), created_by=A["id"], auto_link_member=False)
        assert r["status"] == "pending" and await db.reservation_locks.count_documents({}) == 0

    run(go())


# ── L-59: nama field baca/tulis ─────────────────────────────────────────────────────────────────────────────────

def test_l59_daily_sales_list_shows_brand_name_from_brand_id(standalone):
    """E-67 / A2-23: outlet menyimpan `brand_id`; daftar Daily Sales dulu membaca `outlets.brand` (tak pernah ditulis)
    → kolom brand selalu kosong."""
    from core.clock import today_local
    from services import outlet_service

    async def go():
        await _prod()
        cash = await core_db.get_db().payment_methods.find_one({"code": "CASH"})
        sales_date = (today_local() - timedelta(days=1)).isoformat()
        await outlet_service.upsert_daily_sales_draft({
            "outlet_id": "o-1", "sales_date": sales_date, "transaction_count": 10,
            "revenue_buckets": [{"bucket": "food", "amount": 500_000}],
            "payment_breakdown": [{"payment_method_id": cash["id"], "amount": 500_000}]}, user=A)
        items, _ = await outlet_service.list_daily_sales(outlet_ids=None)
        assert items and items[0]["outlet_brand"] == "Kopi Senja" and items[0]["outlet_name"] == "Toko Satu"

    run(go())


def test_l59_employee_search_matches_stored_code_field(standalone):
    """A3-21: pencarian karyawan dulu memakai field `employee_code` (tak ada) — kode tersimpan di `code`."""
    from routers.hr import list_employees

    async def go():
        db = core_db.get_db()
        await db.employees.insert_one({"id": "e-1", "code": "EMP-0042", "full_name": "Sari", "outlet_id": "o-1",
                                       "status": "active", "deleted_at": None})
        res = await list_employees(q="EMP-0042", status=None, page=1, per_page=20, user=A)
        body = res.body if hasattr(res, "body") else res
        import json
        data = json.loads(body)["data"] if isinstance(body, (bytes, str)) else body["data"]
        items = data["items"] if isinstance(data, dict) else data
        assert [e["id"] for e in items] == ["e-1"]

    run(go())
