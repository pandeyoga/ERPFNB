"""Posting Goods Receipt dalam satu transaksi MongoDB (audit data 2026-12-12: L-19, R4-13, R1-10; P1-13 dimajukan).

Alur `procurement_service.post_gr` menulis jurnal (Dr Persediaan + PPN Masukan / Cr Hutang) → dokumen GR → mutasi stok →
hutang (AP) → status PO → jejak audit. Dulu tanpa transaksi: galat di tengah dikompensasi manual (hapus dokumen + JE
di-void), dan proses mati di tengah (`CancelledError`, nh3 T01) meninggalkan GR + stok + JE tanpa hutang; retry ditolak
"invoice sudah diterima" sehingga hutang tidak pernah terbentuk.

Data dibuat lewat produsen asli (`seed_production.init_production`, `gl_mapping.ensure_default_accounts`,
`procurement_service.create_po/send_po`), galat disuntik di tengah alur lewat `tests/fake_tx.py`:
- replica set (transaksi aktif): galat apa pun setelah langkah 1 → TIDAK ada GR, mutasi, AP, maupun JE (juga tidak ada JE
  void), status PO & nomor jurnal tidak berubah; retry berikutnya berhasil utuh;
- fallback standalone (instalasi lama sebelum replica set): perilaku lama didokumentasikan — galat biasa dikompensasi
  (JE tersisa berstatus void), proses mati di tengah tetap meninggalkan setengah jadi (alasan wajib replica set).
"""
import asyncio
import secrets

import mongomock_motor
import pytest

from core import db as core_db
from core import tx
from tests.fake_tx import TxDb

BUYER = {"id": "u-buyer", "email": "buyer@contoh.com", "outlet_ids": ["*"], "role_ids": [],
         "permissions": ["procurement.po.create", "procurement.gr.create"]}


def run(c):
    return asyncio.run(c)


def _db(monkeypatch, supports_tx: bool) -> TxDb:
    fake = TxDb(mongomock_motor.AsyncMongoMockClient()["txgr"], supports_tx=supports_tx)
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


async def _setup() -> dict:
    """COA/pemetaan produksi + vendor, item, outlet + PO terkirim (jalur UI)."""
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
    po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
        {"item_id": "i-1", "item_name": "Tepung Terigu", "unit": "kg", "qty": 10, "unit_cost": 12_000,
         "tax_rate": 0.11}]}, user=BUYER)
    await ps.send_po(po["id"], user=BUYER)
    return po


def _gr_payload(po: dict) -> dict:
    return {"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1", "invoice_no": "INV-001",
            "lines": [{"po_line_index": 0, "item_id": "i-1", "qty_received": 10}]}


async def _state(po_id: str) -> dict:
    db = core_db.get_db()
    jes = [d async for d in db.journal_entries.find({"source_type": "goods_receipt"})]
    jae = await db.number_series.find_one({"code": "JAE"})
    return {
        "gr": await db.goods_receipts.count_documents({}),
        "mov": await db.inventory_movements.count_documents({"ref_type": "goods_receipt"}),
        "ap": await db.ap_ledgers.count_documents({}),
        "je": [(j["status"], bool(j.get("deleted_at"))) for j in jes],
        "jae": (jae or {}).get("current_value"),
        "po": (await db.purchase_orders.find_one({"id": po_id}))["status"],
        "audit_post": await db.audit_log.count_documents({"entity_type": "goods_receipt", "action": "post"}),
        "locks": await db.stock_locks.count_documents({}),
    }


# ── replica set: tidak ada setengah jadi ────────────────────────────────────────────────────────────────────────

def test_gr_error_after_journal_leaves_nothing_with_transaction(rs):
    """L-19/R1-10: galat tepat setelah langkah 1 (JE terposting, insert GR gagal) → transaksi dibatalkan: tidak ada
    GR/mutasi/AP/JE (tidak juga JE void), PO & nomor jurnal tetap; retry berhasil utuh. Semua tulis memakai SATU sesi;
    kunci stok (stock_locks) sengaja di luar transaksi agar terlihat permintaan lain."""
    from services import procurement_service as ps

    async def go():
        po = await _setup()
        before = await _state(po["id"])
        rs.fail_on("goods_receipts", "insert_one", RuntimeError("galat disuntik setelah jurnal terposting"))
        with pytest.raises(RuntimeError, match="setelah jurnal"):
            await ps.post_gr(_gr_payload(po), user=BUYER)
        assert await _state(po["id"]) == before
        assert before["gr"] == before["mov"] == before["ap"] == 0 and before["je"] == [] and before["po"] == "sent"

        sess = rs.sessions[-1]
        assert rs.sessions_for("journal_entries", "insert_one") == [sess]
        assert rs.sessions_for("goods_receipts", "insert_one") == [sess]
        assert set(rs.sessions_for("stock_locks", "insert_one")) == {None}

        gr = await ps.post_gr(_gr_payload(po), user=BUYER)     # retry setelah galat → utuh
        after = await _state(po["id"])
        assert gr["status"] == "posted" and gr["grand_total"] == 133_200
        assert (after["gr"], after["mov"], after["ap"], after["je"]) == (1, 1, 1, [("posted", False)])
        assert after["po"] == "received" and after["audit_post"] == 1 and after["locks"] == 0
        assert after["jae"] == (before["jae"] or 0) + 1                   # nomor jurnal tanpa lompatan
        je = await core_db.get_db().journal_entries.find_one({"source_type": "goods_receipt"})
        ap = await core_db.get_db().ap_ledgers.find_one({})
        assert je["source_id"] == gr["id"] == ap["gr_id"] and ap["balance"] == 133_200

    run(go())
    assert rs.commits >= 1 and rs.aborts == 1


def test_gr_process_killed_mid_flow_leaves_nothing_with_transaction(rs):
    """R4-13 (nh3 T01): proses mati saat menulis hutang (CancelledError lolos dari `except Exception`) → dengan
    transaksi tidak ada GR/stok/JE tanpa hutang; retry dengan invoice yang sama tidak ditolak."""
    from services import procurement_service as ps

    async def go():
        po = await _setup()
        before = await _state(po["id"])
        rs.fail_on("ap_ledgers", "insert_one", asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await ps.post_gr(_gr_payload(po), user=BUYER)
        assert await _state(po["id"]) == before

        gr = await ps.post_gr(_gr_payload(po), user=BUYER)
        after = await _state(po["id"])
        assert gr["status"] == "posted" and (after["gr"], after["mov"], after["ap"]) == (1, 1, 1)

    run(go())


# ── fallback standalone: perilaku lama terdokumentasi ──────────────────────────────────────────────────────────

def test_gr_fallback_without_replica_set_keeps_old_compensation(standalone):
    """Tanpa replica set: tidak ada sesi sama sekali; galat setelah JE dikompensasi (GR/mutasi/AP dihapus). Sejak
    L-51 (P2-7) JE GR tidak lagi di-void diam-diam: tetap posted + `reversed`, dibalik jurnal pembalik (rinci di
    tests/test_p2_domain_hygiene.py)."""
    from services import procurement_service as ps

    async def go():
        po = await _setup()
        standalone.fail_on("ap_ledgers", "insert_one", RuntimeError("galat disuntik"))
        with pytest.raises(RuntimeError):
            await ps.post_gr(_gr_payload(po), user=BUYER)
        st = await _state(po["id"])
        assert (st["gr"], st["mov"], st["ap"], st["po"]) == (0, 0, 0, "sent")
        assert st["je"] == [("posted", False)]
        je = await core_db.get_db().journal_entries.find_one({"source_type": "goods_receipt"})
        assert je["reversed"] is True and await core_db.get_db().journal_entries.count_documents(
            {"source_type": "reversal", "source_id": je["id"]}) == 1

    run(go())
    assert standalone.sessions == [] and {s for _, _, s in standalone.calls} == {None}


def test_gr_fallback_process_killed_still_half_done(standalone):
    """Batas fallback (alasan replica set wajib): proses mati di tengah TANPA transaksi tetap meninggalkan GR + mutasi
    + JE tanpa hutang (R4-13). Bila tes ini gagal karena fallback diperbaiki, perbarui dokumentasi DEPLOY.md."""
    from services import procurement_service as ps

    async def go():
        po = await _setup()
        standalone.fail_on("ap_ledgers", "insert_one", asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await ps.post_gr(_gr_payload(po), user=BUYER)
        st = await _state(po["id"])
        assert (st["gr"], st["mov"], st["ap"], st["je"]) == (1, 1, 0, [("posted", False)])

    run(go())
