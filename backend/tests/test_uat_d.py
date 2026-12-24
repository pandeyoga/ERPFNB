"""UAT Desember 2026, paket D (Pembelian): RFQ, PR → PO, satuan, penerimaan barang.

- M-147/M-148/M-149: tiap baris RFQ punya kunci sendiri (`line_id`); harga kosong = tidak menawar; toko tujuan wajib.
- M-133/M-135: PO mencatat baris PR yang dipesan (`po_allocations`); PR yang belum habis tetap terbuka; PO satu toko.
- M-162: satuan yang tidak bisa dikonversi ditolak di PR/PO/RFQ; M-161: baris GR 0 = belum datang.
- M-163: pemegang izin setujui selisih bisa membaca daftar GR dan diberi tahu.

Data dibuat lewat produsen asli (`rfq_service`, `procurement_service`). Tanpa jaringan (mongomock + `fake_tx`).
"""
import asyncio
import secrets

import mongomock_motor
import pytest

from core import db as core_db
from core import tx
from core.exceptions import AuroraException, ConflictError, ValidationError
from tests.fake_tx import TxDb

BUYER = {"id": "u-buyer", "email": "buyer@contoh.com", "outlet_ids": ["*"], "role_ids": [], "permissions": ["*"]}
FIN = {"id": "u-fin", "email": "fin@contoh.com", "outlet_ids": ["*"], "role_ids": [], "permissions": ["*"]}
SATU_TOKO = {**BUYER, "id": "u-satu", "outlet_ids": ["o-1"]}
DUA_TOKO = {**BUYER, "id": "u-dua", "outlet_ids": ["o-1", "o-2"]}

DAGING = {"item_name": "Daging sapi", "qty": 50, "uom": "kg"}
AYAM = {"item_name": "Ayam", "qty": 40, "uom": "kg"}
BERAS = {"item_name": "Beras premium", "qty": 200, "uom": "kg"}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    fake = TxDb(mongomock_motor.AsyncMongoMockClient()["uat_d"], supports_tx=True)
    monkeypatch.setattr(core_db, "_db", fake)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.setattr(tx, "_warned", False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()

    async def seed():
        from seed import seed_production as sp
        await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        for o, name in (("o-1", "Toko Satu"), ("o-2", "Toko Dua")):
            await fake.outlets.insert_one({"id": o, "code": o.upper(), "name": name, "active": True, "deleted_at": None})
        for v in ("v-1", "v-2"):
            await fake.vendors.insert_one({"id": v, "code": v.upper(), "name": f"Supplier {v}", "active": True,
                                           "pkp": "non_pkp", "deleted_at": None})
        await fake.items.insert_many([
            {"id": "susu", "code": "SSU", "name": "Susu", "unit_default": "l", "active": True, "deleted_at": None},
            {"id": "gula", "code": "GLA", "name": "Gula", "unit_default": "kg", "active": True, "deleted_at": None,
             "conversion_units": [{"unit": "karung", "factor": 25}]},
            {"id": "keju", "code": "KJU", "name": "Keju", "unit_default": "kg", "active": True, "deleted_at": None},
            {"id": "telur", "code": "TLR", "name": "Telur", "unit_default": "butir", "active": True, "deleted_at": None},
        ])
    run(seed())
    return fake


def _err(exc) -> str:
    return str(getattr(exc.value, "message", "") or exc.value)


# ─────────────────────────────── M-147 / M-148 / M-149 RFQ ───────────────────────────────

def _harga(rfq: dict, *prices) -> dict:
    """Penawaran seperti dikirim layar: satu baris per barang RFQ, urutannya sengaja dibalik."""
    lines = [{"line_id": it.get("line_id"), "item_name": it["item_name"], "unit_price": p, "lead_time_days": 2}
             for it, p in zip(rfq["items"], prices)]
    return {"lines": lines[::-1]}


async def _rfq(**kw) -> dict:
    from services import rfq_service as rs
    return await rs.create_rfq({"title": "Bahan minggu ini", "outlet_id": "o-1", "vendor_ids": ["v-1", "v-2"],
                                "items": [dict(DAGING), dict(AYAM), dict(BERAS)], **kw}, BUYER)


def test_m147_free_text_rows_keep_their_own_price_and_qty(db):
    """RFQ-26-0002: tiga barang diketik bebas (tanpa item_id) — harga & jumlah tidak boleh tertukar antar baris."""
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        assert len({it["line_id"] for it in rfq["items"]}) == 3
        await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, 120_000, 55_000, 14_000))
        await rs.upsert_quote(rfq["id"], "v-2", _harga(rfq, 118_000, 57_000, 11_000))
        m = await rs.get_compare_matrix(rfq["id"])
        assert [r["quotes"]["v-1"]["unit_price"] for r in m["items"]] == [120_000, 55_000, 14_000]
        assert [r["quotes"]["v-2"]["unit_price"] for r in m["items"]] == [118_000, 57_000, 11_000]
        assert [[v for v, q in r["quotes"].items() if q["is_cheapest"]] for r in m["items"]] == [["v-2"], ["v-1"], ["v-2"]]
        tot = {v["vendor_id"]: v["total_est"] for v in m["vendors"]}
        assert tot == {"v-1": 50 * 120_000 + 40 * 55_000 + 200 * 14_000,
                       "v-2": 50 * 118_000 + 40 * 57_000 + 200 * 11_000}
        # baca ulang untuk "Ubah penawaran": baris penawaran urut sesuai barang, dengan harganya sendiri
        cur = await rs.get_rfq(rfq["id"])
        q1 = next(q for q in cur["quotes"] if q["vendor_id"] == "v-1")
        assert [ln["line_id"] for ln in q1["lines"]] == [it["line_id"] for it in rfq["items"]]
        assert [ln["unit_price"] for ln in q1["lines"]] == [120_000, 55_000, 14_000]
        po = (await rs.accept_quote(rfq["id"], "v-2", BUYER))["po"]
        assert [(ln["item_name"], ln["qty"], ln["unit"], ln["unit_cost"]) for ln in po["lines"]] == [
            ("Daging sapi", 50, "kg", 118_000), ("Ayam", 40, "kg", 57_000), ("Beras premium", 200, "kg", 11_000)]
        assert po["grand_total"] == tot["v-2"]
    run(go())


def test_m147_same_item_twice_stays_two_rows(db):
    """Barang yang sama di dua baris (mis. dua ukuran kemasan) tidak saling menimpa."""
    from services import rfq_service as rs, sourcing_service as ss

    async def go():
        rfq = await _rfq(items=[{"item_id": "gula", "item_name": "Gula", "qty": 10, "uom": "kg"},
                                {"item_id": "gula", "item_name": "Gula", "qty": 4, "uom": "karung"},
                                {"item_id": "susu", "item_name": "Susu", "qty": 12, "uom": "l"}])
        saved = await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, 15_000, 350_000, 20_000))
        quote = saved["quotes"][0]
        assert await ss.offers_from_rfq_quote(saved, quote, user=BUYER) == 3
        offers = {(o["item_id"], o["unit"]): o["price"] async for o in db.supplier_prices.find({"deleted_at": None})}
        assert offers == {("gula", "kg"): 15_000, ("gula", "karung"): 350_000, ("susu", "l"): 20_000}
        po = (await rs.accept_quote(rfq["id"], "v-1", BUYER))["po"]
        assert [(ln["item_id"], ln["qty"], ln["unit"], ln["unit_cost"]) for ln in po["lines"]] == [
            ("gula", 10, "kg", 15_000), ("gula", 4, "karung", 350_000), ("susu", 12, "l", 20_000)]
    run(go())


def test_m147_old_rfq_without_line_id_is_read_by_row_order(db):
    """RFQ lama (tanpa `line_id`, item_id kosong): penawaran dibaca menurut urutan barang, PO memakai jumlah barisnya."""
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, 118_000, 57_000, 11_000))
        # bentuk yang ditulis versi lama: tanpa kunci baris, harga kosong = 0
        cur = await db.rfqs.find_one({"id": rfq["id"]})
        old_items = [{k: v for k, v in it.items() if k != "line_id"} for it in cur["items"]]
        old_lines = [{"item_id": None, "item_name": it["item_name"], "unit_price": p, "moq": 1.0, "lead_time_days": 3,
                      "validity_date": None, "notes": ""} for it, p in zip(old_items, (120_000.0, 0.0, 14_000.0))]
        await db.rfqs.update_one({"id": rfq["id"]}, {"$set": {"items": old_items, "quotes": [
            {"vendor_id": "v-1", "vendor_name": "Supplier v-1", "lines": old_lines, "total_est": 38_860_000.0, "notes": ""}]}})
        m = await rs.get_compare_matrix(rfq["id"])
        assert [r["quotes"]["v-1"]["unit_price"] for r in m["items"]] == [120_000, None, 14_000]
        v = m["vendors"][0]
        assert v["total_est"] == 50 * 120_000 + 200 * 14_000 and v["complete"] is False
        got = await rs.get_rfq(rfq["id"])
        assert len({it["line_id"] for it in got["items"]}) == 3
        await rs.upsert_quote(rfq["id"], "v-1", _harga(got, 120_000, 55_000, 14_000))
        po = (await rs.accept_quote(rfq["id"], "v-1", BUYER))["po"]
        assert [(ln["qty"], ln["unit_cost"]) for ln in po["lines"]] == [(50, 120_000), (40, 55_000), (200, 14_000)]
    run(go())


def test_m147_quote_line_outside_rfq_is_rejected(db):
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        with pytest.raises(ValidationError) as e:
            await rs.upsert_quote(rfq["id"], "v-1", {"lines": [{"item_name": "Garam", "unit_price": 5_000}]})
        assert "Garam" in _err(e)
    run(go())


@pytest.mark.parametrize("kosong", [None, 0])
def test_m148_empty_price_means_not_offered(db, kosong):
    """Harga kosong = tidak menawar: bukan Rp 0, bukan termurah, dan supplier itu tidak bisa menang diam-diam."""
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, 120_000, kosong, 14_000))
        await rs.upsert_quote(rfq["id"], "v-2", _harga(rfq, 118_000, 57_000, 15_000))
        m = await rs.get_compare_matrix(rfq["id"])
        ayam = m["items"][1]["quotes"]
        assert ayam["v-1"]["unit_price"] is None and ayam["v-1"]["is_cheapest"] is False and ayam["v-2"]["is_cheapest"]
        v1, v2 = m["vendors"]
        assert v1["total_est"] < v2["total_est"]                       # angkanya lebih kecil …
        assert not v1["is_lowest_total"] and v2["is_lowest_total"]     # … tetapi bukan yang termurah: belum lengkap
        assert (v1["quoted_items"], v1["item_count"], v1["missing_items"]) == (2, 3, ["Ayam"])
        with pytest.raises(ConflictError) as e:
            await rs.accept_quote(rfq["id"], "v-1", BUYER)
        assert e.value.code == "QUOTE_INCOMPLETE" and "Ayam" in _err(e)
        assert (await db.rfqs.find_one({"id": rfq["id"]}))["status"] == "quotes_received"
        po = (await rs.accept_quote(rfq["id"], "v-1", BUYER, allow_incomplete=True))["po"]
        assert [(ln["item_name"], ln["qty"]) for ln in po["lines"]] == [("Daging sapi", 50), ("Beras premium", 200)]
    run(go())


def test_m148_quote_without_any_price_cannot_win(db):
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, None, None, None))
        with pytest.raises(ValidationError) as e:
            await rs.accept_quote(rfq["id"], "v-1", BUYER, allow_incomplete=True)
        assert "harga" in _err(e).lower()
        assert await db.purchase_orders.count_documents({}) == 0
        assert (await db.rfqs.find_one({"id": rfq["id"]}))["status"] == "quotes_received"
    run(go())


def test_m149_store_must_be_chosen(db):
    """Toko tujuan tidak lagi ditebak dari toko pertama pengguna."""
    from services import rfq_service as rs

    async def go():
        body = {"title": "T", "vendor_ids": ["v-1"], "items": [dict(DAGING)]}
        for user in (BUYER, DUA_TOKO):
            with pytest.raises(ValidationError) as e:
                await rs.create_rfq(dict(body), user)
            assert e.value.field == "outlet_id" and "toko" in _err(e).lower()
        with pytest.raises(ValidationError):
            await rs.create_rfq({**body, "outlet_id": "*"}, BUYER)
        assert (await rs.create_rfq(dict(body), SATU_TOKO))["outlet_id"] == "o-1"      # hanya satu toko: tidak ambigu
        assert (await rs.create_rfq({**body, "outlet_id": "o-2"}, DUA_TOKO))["outlet_id"] == "o-2"
    run(go())


def test_m149_old_rfq_without_store_can_be_corrected_before_accept(db):
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, 120_000, 55_000, 14_000))
        await db.rfqs.update_one({"id": rfq["id"]}, {"$set": {"outlet_id": "*"}})   # hasil versi lama, pengguna semua toko
        with pytest.raises(ValidationError) as e:
            await rs.accept_quote(rfq["id"], "v-1", BUYER)
        assert e.value.field == "outlet_id"
        with pytest.raises(ValidationError):
            await rs.update_rfq(rfq["id"], {"outlet_id": "tidak-ada"})
        assert (await rs.update_rfq(rfq["id"], {"outlet_id": "o-2"}))["outlet_id"] == "o-2"
        po = (await rs.accept_quote(rfq["id"], "v-1", BUYER))["po"]
        assert po["outlet_id"] == "o-2"
    run(go())
