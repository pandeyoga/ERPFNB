"""P0-8 / L-12 / E-15: nomor invoice vendor ternormalisasi + unik per vendor (GR & AP), backfill data lama sebelum index.

Data dibuat lewat produsen asli (`procurement_service.create_po/send_po/post_gr`); tanpa jaringan (mongomock)."""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["vinvoice"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


BUYER = {"id": "u-buyer", "email": "buyer@contoh.com", "outlet_ids": ["*"], "role_ids": [],
         "permissions": ["procurement.po.create", "procurement.gr.create"]}


async def _setup(db):
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Rahasia#12345")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await db.outlets.insert_one({"id": "o-1", "name": "Toko Satu", "active": True, "deleted_at": None})
    await db.vendors.insert_many([{"id": "v-1", "code": "V1", "name": "PT A", "active": True, "deleted_at": None},
                                  {"id": "v-2", "code": "V2", "name": "PT B", "active": True, "deleted_at": None}])
    await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung", "unit_default": "kg", "active": True,
                               "deleted_at": None})


async def _gr(vendor_id: str, invoice_no: str | None):
    """PO baru → kirim → GR (PO berbeda tiap kali: kasus 'PO berbeda bersamaan' pada L-12)."""
    from services import procurement_service as ps
    po = await ps.create_po({"vendor_id": vendor_id, "outlet_id": "o-1", "order_date": "2026-12-01",
                             "lines": [{"item_id": "i-1", "item_name": "Tepung", "unit": "kg", "qty": 10,
                                        "unit_cost": 10_000}]}, user=BUYER)
    await ps.send_po(po["id"], user=BUYER)
    return await ps.post_gr({"po_id": po["id"], "vendor_id": vendor_id, "outlet_id": "o-1", "receive_date": "2026-12-02",
                             "invoice_no": invoice_no,
                             "lines": [{"po_line_index": 0, "item_id": "i-1", "qty_received": 10}]}, user=BUYER)


def test_normalize_function():
    from utils.invoice_no import normalize_invoice_no as n
    assert n("INV/001") == n(" inv-001 ") == n("I​NV 001") == n("﻿Inv.001") == "inv001"
    assert n("") is None and n(None) is None and n(" -/. ") is None
    assert n("INV-001") != n("INV-0010")


def test_variants_rejected_409_with_reference(db):
    from core.exceptions import ConflictError

    async def go():
        await _setup(db)
        first = await _gr("v-1", "INV/2026-001")
        assert first["invoice_no_norm"] == "inv2026001"
        ap = await db.ap_ledgers.find_one({"gr_id": first["id"]})
        assert ap["invoice_no_norm"] == "inv2026001"
        for variant in ("inv/2026-001", " INV 2026 001 ", "INV​2026-001", "Inv.2026.001"):
            with pytest.raises(ConflictError) as e:
                await _gr("v-1", variant)
            assert first["doc_no"] in str(e.value)
        assert await db.goods_receipts.count_documents({"vendor_id": "v-1", "status": "posted"}) == 1
        assert await db.ap_ledgers.count_documents({"vendor_id": "v-1"}) == 1
        await _gr("v-2", "INV/2026-001")          # vendor lain: sah
        await _gr("v-1", None)                    # tanpa nomor: tidak dibatasi
        await _gr("v-1", "")

    run(go())


def test_unique_index_blocks_race_and_is_partial(db):
    """Balapan melewati cek aplikasi: index unik parsial menolak; dokumen void/terhapus/tanpa nomor tidak ikut."""
    from pymongo.errors import DuplicateKeyError

    async def go():
        await _setup(db)
        await core_db.ensure_indexes()
        assert core_db.INDEX_FAILURES == []
        first = await _gr("v-1", "A-1")
        base = {"vendor_id": "v-1", "invoice_no": "a1", "invoice_no_norm": "a1", "status": "posted", "deleted_at": None}
        with pytest.raises(DuplicateKeyError):
            await db.goods_receipts.insert_one({**base, "id": "dup-gr", "doc_no": "GR-X"})
        await db.goods_receipts.insert_one({**base, "id": "r1", "doc_no": "GR-R", "status": "rejected"})
        await db.goods_receipts.insert_one({**base, "id": "r2", "doc_no": "GR-D", "deleted_at": "2026-12-03"})
        await db.goods_receipts.insert_one({"vendor_id": "v-1", "id": "r3", "doc_no": "GR-N", "status": "posted", "deleted_at": None})
        await db.goods_receipts.insert_one({"vendor_id": "v-1", "id": "r4", "doc_no": "GR-N2", "status": "posted", "deleted_at": None})
        with pytest.raises(DuplicateKeyError):
            await db.ap_ledgers.insert_one({"id": "ap-dup", "vendor_id": "v-1", "invoice_no_norm": "a1",
                                            "status": "open", "deleted_at": None, "gr_id": "x"})
        assert first["id"]

    run(go())


def test_backfill_before_index_and_duplicates_reported_not_fatal(db):
    """Data lama tanpa field norm: backfill idempoten; duplikat lama dilaporkan (index gagal, startup lanjut)."""
    from services import data_migrations as mig
    from utils import invoice_no as inv

    async def go():
        await db.goods_receipts.insert_many([
            {"id": "g1", "doc_no": "GR-1", "vendor_id": "v-1", "invoice_no": "INV 1", "status": "posted", "deleted_at": None},
            {"id": "g2", "doc_no": "GR-2", "vendor_id": "v-1", "invoice_no": "inv-1", "status": "posted", "deleted_at": None},
            {"id": "g3", "doc_no": "GR-3", "vendor_id": "v-1", "invoice_no": "ZZ-9", "status": "posted", "deleted_at": None},
        ])
        await db.ap_ledgers.insert_one({"id": "a1", "vendor_id": "v-1", "invoice_no": "ZZ 9", "status": "open",
                                        "deleted_at": None})
        r1 = await mig.backfill_invoice_no_norm(db)
        assert r1 == {"goods_receipts": 3, "ap_ledgers": 1}
        assert await mig.backfill_invoice_no_norm(db) == {"goods_receipts": 0, "ap_ledgers": 0}      # idempoten
        groups = await mig.duplicate_groups(db, "goods_receipts", inv.GR_ACTIVE_STATUSES)
        assert len(groups) == 1 and set(groups[0]["ids"]) == {"g1", "g2"}
        await core_db.ensure_indexes()                                                              # tidak melempar
        assert any(f["index"] == inv.INDEX_GR for f in core_db.INDEX_FAILURES)
        assert (await db.ap_ledgers.index_information()).get(inv.INDEX_AP)

    run(go())
