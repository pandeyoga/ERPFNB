"""P1-17 (bagian procurement) — siklus hidup PR/PO/GR (audit data 2026-12-12: L-34/L-35, L-47, R2-04, R2-06, R2-07,
R2-09).

- L-47: PO draft tidak mengubah katalog harga vendor; harga masuk saat PO dikirim.
- R2-06: PR approved → converted lewat klaim atomik; PO batal melepas PR; PR draft bisa diajukan.
- R2-07: PO yang sudah ada GR tidak bisa dibatalkan → "Tutup sisa PO" (partial → closed).
- Pembalikan GR: stok, hutang & jurnal dibalik dalam SATU transaksi, hanya bila hutang belum dibayar/dipotong.
- R2-09: three-way match PO–GR–invoice dengan toleransi; selisih memblokir pembayaran sampai disetujui.
- R2-04: vendor dengan hutang terbuka / PO aktif tidak bisa dihapus.

Data dibuat lewat produsen asli (seed produksi, `procurement_service`, `payment_service`, `inventory_service`);
konsumen = katalog vendor, buku besar, saldo stok, daftar hutang siap bayar. Tanpa jaringan (mongomock + `fake_tx`).
"""
import asyncio
import secrets

import mongomock_motor
import pytest

from core import db as core_db
from core import tx
from core.exceptions import AuroraException, ConflictError, ValidationError
from tests.fake_tx import TxDb
from tests.race import race, yield_db_ops

BUYER = {"id": "u-buyer", "email": "buyer@contoh.com", "outlet_ids": ["*"], "role_ids": [], "permissions": ["*"]}
FIN = {"id": "u-fin", "email": "fin@contoh.com", "outlet_ids": ["*"], "role_ids": ["r-fin"], "permissions": ["*"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    fake = TxDb(mongomock_motor.AsyncMongoMockClient()["p1proc"], supports_tx=True)
    monkeypatch.setattr(core_db, "_db", fake)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.setattr(tx, "_warned", False)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return fake


async def _setup(qty: float = 10, unit_cost: float = 12_000, send: bool = True) -> dict:
    from seed import seed_production as sp
    from services import gl_mapping, procurement_service as ps
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    db = core_db.get_db()
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "active": True, "deleted_at": None})
    await db.vendors.insert_one({"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True,
                                 "deleted_at": None})
    await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung Terigu", "unit_default": "kg",
                               "active": True, "deleted_at": None})
    # P2-3: Payment hanya boleh merujuk rekening bank yang ada & aktif (dulu "ba-x" fiktif diterima)
    # M-390 (UAT 2026-12): rekening wajib berakun buku besar
    kas_bank = await db.chart_of_accounts.find_one({"code": "1110", "deleted_at": None})
    await db.bank_accounts.insert_one({"id": "ba-x", "name": "Bank Uji", "gl_account_id": kas_bank["id"], "active": True,
                                       "deleted_at": None})
    po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
        {"item_id": "i-1", "item_name": "Tepung Terigu", "unit": "kg", "qty": qty, "unit_cost": unit_cost,
         "tax_rate": 0.11}]}, user=BUYER)
    if send:
        await ps.send_po(po["id"], user=BUYER)
    return po


def _gr(po: dict, qty: float, invoice_no: str = "INV-001", **line) -> dict:
    return {"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1", "invoice_no": invoice_no,
            "receive_date": "2026-12-01", "lines": [{"po_line_index": 0, "item_id": "i-1", "qty_received": qty, **line}]}


async def _on_hand(db) -> float:
    from services.inventory_service import _on_hand_qty
    return await _on_hand_qty(db, "o-1", "i-1")


# ─────────────────────────────── L-47 katalog vendor ───────────────────────────────

def test_l47_vendor_catalog_updated_on_send_not_draft(db):
    """L-47 / E-51: PO draft tidak menyentuh vendor_items; harga masuk katalog saat PO dikirim (sekali)."""
    from services import procurement_service as ps

    async def go():
        po = await _setup(send=False)
        assert await db.vendor_items.count_documents({}) == 0
        await ps.send_po(po["id"], user=BUYER)
        vi = await db.vendor_items.find_one({"vendor_id": "v-1", "item_id": "i-1"})
        assert vi and vi["current_price"] == 12_000
        with pytest.raises(AuroraException):         # kirim ulang ditolak, katalog tidak dicatat dua kali
            await ps.send_po(po["id"], user=BUYER)
        assert await db.vendor_item_price_history.count_documents({"source": "po"}) <= 1
    run(go())


# ─────────────────────────────── R2-06 PR ↔ PO ───────────────────────────────

def test_r206_pr_conversion_atomic_and_released_on_po_cancel(db, monkeypatch):
    """R2-06: PR draft bisa diajukan; dua PO paralel dari PR yang sama → satu menang; PO batal melepas PR."""
    from services import procurement_service as ps

    async def go():
        await _setup()
        # izin menyetujui dinilai server dari peran (SEC-4)
        await db.roles.insert_one({"id": "r-fin", "code": "UJI_FIN", "permissions": ["*"], "deleted_at": None})
        pr = await ps.create_pr({"outlet_id": "o-1", "status": "draft",
                                 "lines": [{"item_id": "i-1", "item_name": "Tepung", "qty": 5, "unit": "kg"}]},
                                user=BUYER)
        assert pr["status"] == "draft"
        pr = await ps.submit_pr(pr["id"], user=BUYER)
        assert pr["status"] == "submitted"
        pr = await ps.approve_pr(pr["id"], user=FIN)
        assert pr["status"] == "approved"
        body = {"vendor_id": "v-1", "outlet_id": "o-1", "pr_ids": [pr["id"]],
                "lines": [{"item_id": "i-1", "item_name": "Tepung", "qty": 5, "unit": "kg", "unit_cost": 12_000}]}
        yield_db_ops(monkeypatch)
        ok, errs = await race(ps.create_po(dict(body), user=BUYER), ps.create_po(dict(body), user=BUYER))
        assert len(ok) == 1 and len(errs) == 1 and isinstance(errs[0], AuroraException), errs
        assert await db.purchase_orders.count_documents({"pr_ids": pr["id"]}) == 1
        cur = await db.purchase_requests.find_one({"id": pr["id"]})
        assert cur["status"] == "converted" and cur["converted_to_po_ids"] == [ok[0]["id"]]
        await ps.cancel_po(ok[0]["id"], user=BUYER, reason="Batal pesan")
        cur = await db.purchase_requests.find_one({"id": pr["id"]})
        assert cur["status"] == "approved" and cur["converted_to_po_ids"] == []
    run(go())


# ─────────────────────────────── R2-07 batal vs tutup sisa ───────────────────────────────

def test_r207_partial_po_cannot_be_cancelled_close_remainder_instead(db):
    """R2-07: PO partial dulu bisa dibatalkan (GR posted + AP open tertinggal) → kini 409; Tutup sisa PO → closed,
    GR & hutang tetap, sisa qty tidak bisa diterima lagi."""
    from services import procurement_service as ps

    async def go():
        po = await _setup()
        await ps.post_gr(_gr(po, 4), user=BUYER)
        assert (await db.purchase_orders.find_one({"id": po["id"]}))["status"] == "partial"
        with pytest.raises(ConflictError):
            await ps.cancel_po(po["id"], user=BUYER, reason="x")
        with pytest.raises(ValidationError):
            await ps.close_po_remainder(po["id"], user=BUYER, reason="")
        out = await ps.close_po_remainder(po["id"], user=BUYER, reason="Vendor kehabisan stok")
        assert out["status"] == "closed" and out["closed_reason"] == "Vendor kehabisan stok"
        assert await db.ap_ledgers.count_documents({"status": "open"}) == 1
        with pytest.raises(ValidationError):
            await ps.post_gr(_gr(po, 2, invoice_no="INV-002"), user=BUYER)
    run(go())


# ─────────────────────────────── pembalikan GR ───────────────────────────────

def test_reverse_unpaid_gr_reverses_stock_ap_journal_atomically(db):
    """P1-17: batal GR belum dibayar → mutasi stok balik, AP cancelled, JE GR dibalik (seimbang), PO kembali sent;
    invoice yang sama bisa diterima ulang (indeks unik invoice hanya untuk GR/AP aktif)."""
    from services import payment_service, procurement_service as ps

    async def go():
        po = await _setup()
        gr = await ps.post_gr(_gr(po, 10), user=BUYER)
        assert await _on_hand(db) == 10
        out = await ps.reverse_gr(gr["id"], user=FIN, reason="Salah input qty", reverse_date="2026-12-02")
        assert out["status"] == "reversed" and out["reversal_journal_entry_id"]
        assert await _on_hand(db) == 0
        bal = await db.inventory_cost_balances.find_one({"id": "o-1:i-1"})      # satu pintu valuasi: nilai ikut kembali
        assert abs(bal["qty"]) < 1e-6 and abs(bal["value"]) < 0.01
        ap = await db.ap_ledgers.find_one({"gr_id": gr["id"]})
        assert ap["status"] == "cancelled" and ap["balance"] == 0
        orig = await db.journal_entries.find_one({"id": gr["journal_entry_id"]})
        rev = await db.journal_entries.find_one({"id": out["reversal_journal_entry_id"]})
        assert orig["reversed"] and rev["entry_date"] == "2026-12-02"
        net: dict = {}
        for je in (orig, rev):
            for ln in je["lines"]:
                net[ln["coa_id"]] = net.get(ln["coa_id"], 0) + ln.get("dr", 0) - ln.get("cr", 0)
        assert all(abs(v) < 0.01 for v in net.values())
        assert (await db.purchase_orders.find_one({"id": po["id"]}))["status"] == "sent"
        assert all(c["gr_id"] != gr["id"] for c in await payment_service.list_unpaid_grs())
        with pytest.raises(ValidationError):
            await ps.reverse_gr(gr["id"], user=FIN, reason="lagi")       # bukan posted lagi
        gr2 = await ps.post_gr(_gr(po, 10), user=BUYER)                   # invoice INV-001 diterima ulang
        assert gr2["status"] == "posted"
    run(go())


def test_reverse_gr_refused_when_paid_or_stock_used(db):
    """P1-17: GR dengan Payment Request terbuka / hutang sudah dibayar / stok sudah terpakai tidak bisa dibatalkan;
    klaim dikembalikan (GR tetap posted, tidak ada mutasi balik)."""
    from services import inventory_service, payment_service, procurement_service as ps
    from services import gl_mapping
    from services._finance.ap_settlement import apply_gr_payment

    async def go():
        po = await _setup()
        gr = await ps.post_gr(_gr(po, 10), user=BUYER)
        ba = await db.bank_accounts.find_one({}) or {}
        pay = await payment_service.create_payment({
            "payee_type": "vendor", "payee_id": "v-1", "amount": 10_000, "description": "Bayar GR",
            "gl_debit_id": await gl_mapping.resolve("accounts_payable"), "gr_id": gr["id"],
            "bank_account_id": ba.get("id") or "ba-x"}, user=FIN)
        with pytest.raises(ConflictError):
            await ps.reverse_gr(gr["id"], user=FIN, reason="x")
        await db.payment_requests.update_one({"id": pay["id"]}, {"$set": {"status": "cancelled"}})
        await apply_gr_payment(db, gr_id=gr["id"], amount=10_000, payment_id="p-1", payment_ref="TRF")
        with pytest.raises(ConflictError):
            await ps.reverse_gr(gr["id"], user=FIN, reason="x")
        cur = await db.goods_receipts.find_one({"id": gr["id"]})
        assert cur["status"] == "posted"

        po2 = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
            {"item_id": "i-1", "item_name": "Tepung", "unit": "kg", "qty": 5, "unit_cost": 12_000}]}, user=BUYER)
        await ps.send_po(po2["id"], user=BUYER)
        gr2 = await ps.post_gr(_gr(po2, 5, invoice_no="INV-009"), user=BUYER)
        await inventory_service.create_adjustment({"outlet_id": "o-1", "reason": "Pemakaian", "adjustment_date": "2026-12-03",
                                                   "lines": [{"item_id": "i-1", "item_name": "Tepung", "qty_delta": -12,
                                                              "unit": "kg"}]},
                                                  user=FIN, auto_approve=True)
        assert await _on_hand(db) == 3
        with pytest.raises(ValidationError, match="Stok tidak mencukupi"):
            await ps.reverse_gr(gr2["id"], user=FIN, reason="x")
        assert (await db.goods_receipts.find_one({"id": gr2["id"]}))["status"] == "posted"
        assert await db.inventory_movements.count_documents({"ref_type": "goods_receipt", "ref_id": gr2["id"],
                                                             "deleted_at": None}) == 1
    run(go())


def test_reverse_gr_failure_midway_leaves_nothing(db):
    """P1-17: galat setelah AP dibatalkan & stok dibalik (jurnal pembalik gagal) → transaksi batal utuh: AP open,
    tanpa mutasi balik, GR kembali posted."""
    from services import procurement_service as ps

    async def go():
        po = await _setup()
        gr = await ps.post_gr(_gr(po, 10), user=BUYER)
        db.fail_on("journal_entries", "insert_one", RuntimeError("galat disuntik saat jurnal pembalik"))
        with pytest.raises(RuntimeError):
            await ps.reverse_gr(gr["id"], user=FIN, reason="x")
        assert (await db.goods_receipts.find_one({"id": gr["id"]}))["status"] == "posted"
        assert (await db.ap_ledgers.find_one({"gr_id": gr["id"]}))["status"] == "open"
        assert await db.inventory_movements.count_documents({"ref_type": "goods_receipt", "ref_id": gr["id"],
                                                             "deleted_at": None}) == 1
        assert await _on_hand(db) == 10
        bal = await db.inventory_cost_balances.find_one({"id": "o-1:i-1"})
        assert bal["qty"] == 10 and abs(bal["value"] - 120_000) < 0.01
    run(go())


# ─────────────────────────────── R2-09 three-way match ───────────────────────────────

def test_three_way_match_variance_blocks_payment_until_approved(db):
    """R2-09: harga invoice 8 % di atas PO (toleransi 2 %) → GR & AP `variance`; Payment ditolak sampai selisih
    disetujui. Harga dalam toleransi → matched; total invoice beda → variance."""
    from services import gl_mapping, payment_service, procurement_service as ps
    from services._finance.ap_settlement import apply_gr_payment

    async def go():
        po = await _setup(qty=30)
        ap_coa = await gl_mapping.resolve("accounts_payable")
        ok = await ps.post_gr(_gr(po, 10, invoice_no="INV-A", unit_cost=12_100), user=BUYER)   # +0,8 %
        assert ok["match_status"] == "matched"
        bad = await ps.post_gr(_gr(po, 10, invoice_no="INV-B", unit_cost=13_000), user=BUYER)  # +8,3 %
        assert bad["match_status"] == "variance" and bad["match"]["lines"][0]["diff"] == 10_000
        ap = await db.ap_ledgers.find_one({"gr_id": bad["id"]})
        assert ap["match_status"] == "variance" and ap["amount"] == 133_200     # hutang tetap harga PO (+PPN)
        body = {"payee_type": "vendor", "payee_id": "v-1", "amount": 50_000, "description": "Bayar",
                "gl_debit_id": ap_coa, "gr_id": bad["id"], "bank_account_id": "ba-x"}
        with pytest.raises(ConflictError):
            await payment_service.create_payment(dict(body), user=FIN)
        with pytest.raises(ConflictError):
            await apply_gr_payment(db, gr_id=bad["id"], amount=50_000, payment_id="p-x")
        with pytest.raises(ValidationError):
            await ps.approve_match_variance(bad["id"], user=FIN, note="")
        out = await ps.approve_match_variance(bad["id"], user=FIN, note="Vendor konfirmasi harga PO berlaku")
        assert out["match_status"] == "variance_approved"
        assert (await db.ap_ledgers.find_one({"gr_id": bad["id"]}))["match_status"] == "variance_approved"
        with pytest.raises(AuroraException):
            await ps.approve_match_variance(bad["id"], user=FIN, note="lagi")
        pay = await payment_service.create_payment(dict(body), user=FIN)
        assert pay["gr_id"] == bad["id"]
        tot = await ps.post_gr({**_gr(po, 10, invoice_no="INV-C"), "invoice_total": 200_000}, user=BUYER)
        assert tot["match_status"] == "variance" and tot["match"]["total_variance"]
    run(go())


# ─────────────────────────────── R2-04 vendor RESTRICT ───────────────────────────────

def test_r204_vendor_with_open_ap_cannot_be_deleted(db):
    """R2-04: hapus vendor dengan hutang terbuka / PO aktif → 409 (dulu 200, hutang kehilangan pemilik)."""
    from routers import master
    from services import procurement_service as ps

    async def go():
        po = await _setup()
        await ps.post_gr(_gr(po, 10), user=BUYER)
        with pytest.raises(ConflictError):
            await master.delete_entity("vendors", "v-1", user=BUYER)
        assert (await db.vendors.find_one({"id": "v-1"}))["deleted_at"] is None
        await db.vendors.insert_one({"id": "v-2", "code": "V2", "name": "Vendor Baru", "deleted_at": None})
        await master.delete_entity("vendors", "v-2", user=BUYER)
        assert (await db.vendors.find_one({"id": "v-2"}))["deleted_at"]
    run(go())
