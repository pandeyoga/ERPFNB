"""P1-5 / L-10 & L-11 (audit data 2026-12-12; R2-02, R2-05, R4-35, R4-36, R4-37): impor aman diulang, gagal, dan dibatalkan.

- kunci batch: file sama (sha256) untuk target sama ditolak SAAT COMMIT, walau kedua batch dibuat sebelum salah satunya
  di-commit (dulu hanya dicek saat batch dibuat → dua jurnal saldo awal);
- satu commit per target sekaligus (index unik `import_commit_lock_unique`) — commit paralel file penjualan yang
  tumpang-tindih tidak menggandakan transaksi (R2-02);
- kunci alami per baris: saldo awal piutang TANPA no. invoice (pihak + tanggal + nominal) dan saldo awal stok
  (toko + item + tanggal) tidak bisa diimpor dua kali (R4-37);
- saldo awal hutang/piutang + jurnalnya satu transaksi — galat di tengah tidak meninggalkan hutang tanpa jurnal (R4-35);
- rollback ditolak bila sudah ada dokumen turunan (pembayaran/penerimaan) atau Daily Sales sudah diajukan — sebelum
  menghapus apa pun (R4-36, R2-05);
- L-11: hutang saldo awal (tanpa GR) bisa dilunasi lewat Payment — muncul di kandidat Payment, saldo berkurang, lebih
  bayar ditolak.

Data dibuat lewat produsen asli (Impor Cerdas, seed produksi, Payment, penerimaan AR, Daily Sales). Tanpa jaringan."""
import asyncio
import secrets

import mongomock_motor
import pytest
from pymongo.errors import OperationFailure

from core import db as core_db
from core import tx
from core.exceptions import AuroraException, ConflictError, ValidationError
from tests import smart_import_samples as smp
from tests.fake_tx import TxDb
from tests.race import race, yield_db_ops

SUPER = {"id": "u-super", "email": "s@contoh.com", "full_name": "Super", "role_ids": ["r-super"], "permissions": ["*"],
         "outlet_ids": ["*"]}
APPROVER = {"id": "u-appr", "email": "b@contoh.com", "full_name": "Penyetuju", "role_ids": ["r-super"], "permissions": ["*"],
            "outlet_ids": ["*"]}


def run(c):
    return asyncio.run(c)


def _env(monkeypatch, tmp_path, mdb) -> None:
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()


@pytest.fixture()
def sales(monkeypatch, tmp_path):
    """Impor penjualan: toko + metode bayar (sama dengan tests/test_smart_import.py)."""
    mdb = mongomock_motor.AsyncMongoMockClient()["p1_import_sales"]
    _env(monkeypatch, tmp_path, mdb)

    async def seed():
        await core_db.ensure_indexes()
        await mdb.roles.insert_one({"id": "r-super", "permissions": ["*"]})
        await mdb.users.insert_one({**SUPER, "status": "active", "deleted_at": None})
        await mdb.outlets.insert_many([
            {"id": "o-lounge", "name": "The Lounge", "code": "LNG", "brand_id": "b1", "deleted_at": None},
            {"id": "o-bistro", "name": "The Bistro", "code": "BST", "brand_id": "b1", "deleted_at": None}])
        await mdb.payment_methods.insert_many([
            {"id": "pm-cash", "code": "CASH", "name": "Tunai", "type": "cash", "deleted_at": None},
            {"id": "pm-qris", "code": "QRIS", "name": "QRIS", "type": "qris", "deleted_at": None},
            {"id": "pm-card", "code": "CARD", "name": "Debit/Kredit", "type": "card", "deleted_at": None}])
    run(seed())
    return mdb


@pytest.fixture()
def prod(monkeypatch, tmp_path):
    """COA & pemetaan produksi (seed asli), transaksi tersimulasi (replica set), vendor/pelanggan/toko/rekening bank."""
    mdb = TxDb(mongomock_motor.AsyncMongoMockClient()["p1_import_prod"], supports_tx=True)
    _env(monkeypatch, tmp_path, mdb)

    async def seed():
        from seed import seed_production as sp
        from services import cash_bank_service as cb, gl_mapping
        await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        await mdb.roles.insert_one({"id": "r-super", "code": "UJI_SEMUA", "permissions": ["*"], "deleted_at": None})
        for u in (SUPER, APPROVER):
            await mdb.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
        await mdb.outlets.insert_one({"id": "o-1", "code": "T1", "name": "The Lounge", "brand_id": "b-1", "active": True,
                                      "deleted_at": None})
        await mdb.vendors.insert_one({"id": "v-1", "code": "V1", "name": "CV Sumber Segar", "active": True, "deleted_at": None})
        await mdb.ar_customers.insert_one({"id": "c-1", "code": "C1", "name": "PT Mitra Boga", "deleted_at": None})
        await mdb.items.insert_one({"id": "i-1", "code": "ITM-001", "name": "Bawang Putih", "unit_default": "kg",
                                    "active": True, "deleted_at": None})
        coa = {c["code"]: c["id"] async for c in mdb.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
        await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                               "account_number": "123", "gl_account_id": coa["1110"]}, user=SUPER)
    run(seed())
    return mdb


async def _batch(name: str, text: str, target=None, **opts) -> dict:
    from services import upload_service
    from services.smart_import import service
    att = await upload_service.save_upload(file_bytes=text.encode(), filename=name, content_type="text/csv", user=SUPER,
                                           category="import")
    b = await service.create_batch(SUPER, attachment_id=att["id"], target=target, use_ai=False)
    if opts:
        b = await service.update_batch(b["id"], SUPER, options=opts)
    return b


async def _sales_batch(data: bytes, name: str) -> dict:
    from services import upload_service
    from services.smart_import import service
    att = await upload_service.save_upload(file_bytes=data, filename=name, content_type="text/csv", user=SUPER,
                                           category="import")
    return await service.create_batch(SUPER, attachment_id=att["id"], use_ai=False)


async def _opening_jes(db) -> int:
    return await db.journal_entries.count_documents({"deleted_at": None, "reference.source": "opening_import",
                                                     "reversed": {"$ne": True}})


# ── kunci batch & commit paralel ─────────────────────────────────────────────────────────────────────────────────

def test_l10_file_sama_ditolak_saat_commit_walau_batch_dibuat_bersamaan(prod):
    """L-10: dua batch dari file yang sama dibuat sebelum salah satunya di-commit → commit kedua ditolak (dulu kunci
    file hanya dicek saat batch dibuat → neraca saldo awal terjurnal dua kali)."""
    from services.smart_import import service
    csv = "Kode Akun;Nama Akun;Debit;Kredit\n1101;Kas;10.000.000;\n1110;Bank;;10.000.000\n"

    async def go():
        b1 = await _batch("neraca.csv", csv, target="opening_gl", opening_date="2026-10-31")
        b2 = await _batch("neraca.csv", csv, target="opening_gl", opening_date="2026-10-31")
        assert not b2.get("duplicate_file_of")          # b1 belum di-commit saat b2 dibuat
        await service.commit(b1["id"], SUPER)
        with pytest.raises(ValidationError, match="File yang sama"):
            await service.commit(b2["id"], SUPER)
        assert await prod.manual_journal_requests.count_documents({"status": "submitted"}) == 1     # SEC-3: diajukan
        assert (await prod.import_batches.find_one({"id": b2["id"]}))["status"] == "draft"
        assert "commit_lock" not in await prod.import_batches.find_one({"id": b1["id"]})
    run(go())


def test_r202_commit_paralel_penjualan_tumpang_tindih_tidak_menggandakan(sales, monkeypatch):
    """R2-02: dua file penjualan yang tumpang-tindih di-commit bersamaan → satu ditolak 409 (satu commit per target),
    transaksi & omzet tidak berlipat; commit ulang sesudahnya melewati semua transaksi sebagai duplikat."""
    from services.smart_import import service
    name, data, _ = smp.moka_transactions()

    async def go():
        b1 = await _sales_batch(data, name)
        b2 = await _sales_batch(data + b"\n", "moka_ulang.csv")     # isi sama, sha berbeda
        yield_db_ops(monkeypatch)
        ok, errs = await race(service.commit(b1["id"], SUPER), service.commit(b2["id"], SUPER))
        assert len(ok) == 1 and len(errs) == 1
        assert isinstance(errs[0], ConflictError) and errs[0].code == "IMPORT_COMMIT_BUSY"
        assert await sales.sales_transactions.count_documents({"deleted_at": None}) == 4
        loser = b2 if ok[0]["id"] == b1["id"] else b1
        assert (await sales.import_batches.find_one({"id": loser["id"]}))["status"] == "draft"
        await service.commit(loser["id"], SUPER)                     # berurutan: semua transaksi terdeteksi duplikat
        assert await sales.sales_transactions.count_documents({"deleted_at": None}) == 4
        ds = await sales.daily_sales.find_one({"outlet_id": "o-lounge", "sales_date": "2026-11-20", "deleted_at": None})
        assert ds["grand_total"] == 173250 + 79200 + 462000
    run(go())


def test_r205_rollback_penjualan_ditolak_sebelum_menghapus_bila_daily_sales_diajukan(sales):
    """R2-05: rollback impor penjualan setelah Daily Sales diajukan → ditolak SEBELUM detail transaksi dihapus (dulu
    detail dihapus dulu, lalu hari terkunci dilewati → angka resmi tanpa rincian pendukung)."""
    from services import outlet_service
    from services.smart_import import service
    name, data, _ = smp.moka_transactions()

    async def go():
        b = await _sales_batch(data, name)
        await service.commit(b["id"], SUPER)
        ds = await sales.daily_sales.find_one({"outlet_id": "o-lounge", "sales_date": "2026-11-20", "deleted_at": None})
        await outlet_service.submit_daily_sales(ds["id"], user=SUPER)
        with pytest.raises(ValidationError, match="tidak bisa dibatalkan"):
            await service.rollback(b["id"], SUPER)
        assert await sales.sales_transactions.count_documents({"deleted_at": None}) == 4
        assert (await sales.import_batches.find_one({"id": b["id"]}))["status"] == "committed"
    run(go())


# ── kunci alami per baris ────────────────────────────────────────────────────────────────────────────────────────

def test_r437_saldo_awal_piutang_tanpa_no_invoice_tidak_bisa_diimpor_dua_kali(prod):
    """R4-37: piutang saldo awal tanpa no. invoice diunggah ulang (file berbeda, isi sama) → ditandai duplikat dan tidak
    dibuat lagi (dulu nomor acak OB-xxxx → 2 invoice 750.000 + 2 jurnal)."""
    from services.smart_import import service

    async def go():
        a = await _batch("piutang_awal.csv", "Pelanggan;Tanggal;Sisa Piutang\nPT Mitra Boga;2026-10-01;750.000\n",
                         target="opening_ar", opening_date="2026-10-31")
        await service.commit(a["id"], SUPER)
        b = await _batch("piutang_awal_revisi.csv", "Nama Pelanggan;Tanggal;Sisa Piutang\nPT Mitra Boga;01/10/2026;750.000\n",
                         target="opening_ar", opening_date="2026-10-31")
        assert [r["status"] for r in b["records_preview"]] == ["duplikat"]
        with pytest.raises(ValidationError):
            await service.commit(b["id"], SUPER)
        assert await prod.ar_invoices.count_documents({"customer_id": "c-1", "deleted_at": None}) == 1
        assert await _opening_jes(prod) == 1
    run(go())


def test_l10_saldo_awal_stok_tidak_bisa_diimpor_dua_kali(prod):
    """L-10: saldo awal stok item yang sama (toko + item + tanggal) diunggah ulang → duplikat (dulu stok & jurnal ganda)."""
    from services.smart_import import service

    async def go():
        a = await _batch("stok_awal.csv", "Outlet;Kode;Nama Barang;Qty;Satuan;Harga Pokok\nThe Lounge;ITM-001;Bawang Putih;8;kg;35.000\n",
                         target="opening_stock", opening_date="2026-10-31")
        await service.commit(a["id"], SUPER)
        b = await _batch("stok_awal_2.csv", "Toko;Kode Item;Nama Item;Jumlah;Satuan;HPP\nThe Lounge;ITM-001;Bawang Putih;8;kg;35.000\n",
                         target="opening_stock", opening_date="2026-10-31")
        assert [r["status"] for r in b["records_preview"]] == ["duplikat"]
        with pytest.raises(ValidationError):
            await service.commit(b["id"], SUPER)
        assert await prod.inventory_movements.count_documents({"movement_type": "opening", "deleted_at": None}) == 1
    run(go())


def test_r435_saldo_awal_hutang_dan_jurnal_satu_transaksi(prod):
    """R4-35: jurnal saldo awal gagal setelah hutang tersisip → tidak ada hutang tersimpan, batch kembali draf; commit
    ulang utuh (dulu hutang tersimpan tanpa jurnal: subledger > GL)."""
    from services.smart_import import service
    csv = ("Supplier;No Invoice;Tgl Invoice;Sisa Hutang\nCV Sumber Segar;INV-77;2026-10-10;500.000\n"
           "CV Sumber Segar;INV-78;2026-10-12;300.000\n")

    async def go():
        b = await _batch("hutang_awal.csv", csv, target="opening_ap", opening_date="2026-10-31")
        prod.fail_on("journal_entries", "insert_one", OperationFailure("jaringan putus"))
        with pytest.raises(OperationFailure):
            await service.commit(b["id"], SUPER)
        assert await prod.ap_ledgers.count_documents({"deleted_at": None}) == 0
        assert await _opening_jes(prod) == 0
        assert (await prod.import_batches.find_one({"id": b["id"]}))["status"] == "draft"
        res = await service.commit(b["id"], SUPER)
        assert res["result"]["dokumen"] == 2 and await _opening_jes(prod) == 1
        assert await prod.ap_ledgers.count_documents({"deleted_at": None, "opening": True}) == 2
    run(go())


# ── rollback & dokumen turunan ───────────────────────────────────────────────────────────────────────────────────

def test_r436_rollback_ditolak_setelah_penerimaan_piutang(prod):
    """R4-36: piutang saldo awal sudah menerima pembayaran → rollback ditolak; jurnal saldo awal TIDAK dibalik
    (dulu jurnal dibalik penuh, invoice yang sudah dibayar tertinggal tanpa jurnal)."""
    from services._ar.receipt import record_receipt
    from services.smart_import import service

    async def go():
        b = await _batch("piutang_awal.csv", "Pelanggan;No Invoice;Tanggal;Sisa Piutang\nPT Mitra Boga;RB-1;2026-10-01;300.000\n"
                                             "PT Mitra Boga;RB-2;2026-10-02;200.000\n", target="opening_ar", opening_date="2026-10-31")
        await service.commit(b["id"], SUPER)
        inv = await prod.ar_invoices.find_one({"invoice_no": "RB-2"})
        await record_receipt(inv["id"], receipt_date="2026-11-05", amount=100_000, user_id=SUPER["id"])
        with pytest.raises(ValidationError, match="piutang saldo awal sudah dibayar"):
            await service.rollback(b["id"], SUPER)
        assert await _opening_jes(prod) == 1
        assert await prod.ar_invoices.count_documents({"import_batch_id": b["id"], "deleted_at": None}) == 2
        assert (await prod.import_batches.find_one({"id": b["id"]}))["status"] == "committed"
    run(go())


# ── L-11: hutang saldo awal dilunasi lewat Payment ──────────────────────────────────────────────────────────────

def test_l11_hutang_saldo_awal_dibayar_lewat_payment_dan_rollback_ditolak(prod):
    """L-11: hutang saldo awal (tanpa GR) muncul sebagai kandidat Payment, dilunasi lewat Payment (saldo AP berkurang,
    status paid), lebih bayar & gabungan gr_id+ap_ledger_id ditolak; setelah dibayar rollback impornya ditolak."""
    from services import approval_service, gl_mapping, payment_service as ps
    from services.smart_import import service

    async def go():
        b = await _batch("hutang_awal.csv", "Supplier;No Invoice;Tgl Invoice;Sisa Hutang\nCV Sumber Segar;INV-90;2026-10-10;750.000\n",
                         target="opening_ap", opening_date="2026-10-31")
        await service.commit(b["id"], SUPER)
        led = await prod.ap_ledgers.find_one({"invoice_no": "INV-90"})
        cand = [c for c in await ps.list_unpaid_grs() if c.get("ap_ledger_id") == led["id"]]
        assert len(cand) == 1 and cand[0]["gr_id"] is None
        bank = await prod.bank_accounts.find_one({"code": "BCA-1"})
        base = {"payee_type": "vendor", "payee_id": "v-1", "description": "Pelunasan saldo awal INV-90",
                "gl_debit_id": await gl_mapping.resolve("accounts_payable"), "bank_account_id": bank["id"],
                "ap_ledger_id": led["id"]}
        with pytest.raises(AuroraException):
            await ps.create_payment({**base, "amount": 750_001}, user=SUPER)
        with pytest.raises(AuroraException):
            await ps.create_payment({**base, "amount": 100_000, "gr_id": "gr-lain"}, user=SUPER)
        pay = await ps.create_payment({**base, "amount": 750_000}, user=SUPER)
        pay = await ps.submit_payment(pay["id"], user=SUPER)
        if pay["status"] != "approved":
            await approval_service.approve("payment_request", pay["id"], user=APPROVER)
        from core.clock import today_str
        await ps.mark_paid(pay["id"], {"payment_date": today_str()}, user=APPROVER)
        led = await prod.ap_ledgers.find_one({"id": led["id"]})
        assert led["balance"] == 0 and led["status"] == "paid" and led["payments"][0]["payment_id"] == pay["id"]
        assert not [c for c in await ps.list_unpaid_grs() if c.get("ap_ledger_id") == led["id"]]
        with pytest.raises(ValidationError, match="hutang saldo awal sudah dibayar"):
            await service.rollback(b["id"], SUPER)
        assert await _opening_jes(prod) == 1
    run(go())


# ── Impor Excel master (upsert) ─────────────────────────────────────────────────────────────────────────────────

def test_l10_impor_excel_upsert_pada_baris_aktif(sales):
    """L-10: impor Excel master meng-upsert baris AKTIF berdasarkan kode (dulu update_one tanpa `deleted_at` bisa
    menimpa baris terhapus, sementara baris aktif tetap lama); baris baru mendapat id & dihitung dibuat."""
    from services import excel_import_service as xi

    async def go():
        await sales.items.insert_many([
            {"id": "i-lama", "code": "ITM-9", "name": "Minyak (dihapus)", "deleted_at": "2026-01-01T00:00:00+00:00"},
            {"id": "i-aktif", "code": "ITM-9", "name": "Minyak", "deleted_at": None}])
        res = await xi.commit_import("items", [{"code": "ITM-9", "name": "Minyak Goreng 1L", "unit": "pcs"},
                                               {"code": "ITM-10", "name": "Gula Pasir", "unit": "kg"}], SUPER["id"])
        assert (res["created"], res["updated"], res["skipped"]) == (1, 1, 0)
        assert (await sales.items.find_one({"id": "i-aktif"}))["name"] == "Minyak Goreng 1L"
        assert (await sales.items.find_one({"id": "i-lama"}))["name"] == "Minyak (dihapus)"
        new = await sales.items.find_one({"code": "ITM-10"})
        assert new["id"] and new["created_at"] and new["deleted_at"] is None
        res = await xi.commit_import("items", [{"code": "ITM-10", "name": "Gula Pasir", "unit": "kg"}], SUPER["id"])
        assert (res["created"], res["updated"]) == (0, 1)
        assert await sales.items.count_documents({"code": "ITM-10", "deleted_at": None}) == 1
    run(go())
