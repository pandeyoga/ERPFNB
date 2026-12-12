"""Tes kontrak harga & scorecard vendor (audit data 2026-12-11 §1A AK1/AK2).

Data dibuat lewat jalur produsen yang sebenarnya — `procurement_service.create_po/send_po/post_gr` (hook
`vendor_item_service.upsert_from_po/upsert_from_gr`) dan `vendor_item_service.upsert_vendor_item` (harga manual) —
lalu konsumen AI wajib melihat angka itu:
  - `ai_service.suggest_items`: item tanpa riwayat GR memakai harga terakhir dari domain vendor item
    (dulu membaca koleksi `item_price_history` yang tidak pernah ditulis → selalu kosong).
  - `ai_vendor_service.recommend_for_item`: skor scorecard vendor sama dengan Vendor Scorecard resmi
    (dulu membaca koleksi `vendor_scorecards` yang tidak pernah ditulis → selalu 0).
Tanpa jaringan (mongomock); LLM tidak pernah dipanggil."""
import asyncio
from datetime import date, timedelta

import mongomock_motor
import pytest

from core import db as core_db


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["vendorpricing"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    from services.ai import client as ai_client

    async def _unavailable():
        return False

    async def _no_llm(**_kw):
        raise AssertionError("LLM tidak boleh dipanggil di tes ini")

    monkeypatch.setattr(ai_client, "is_available", _unavailable)
    monkeypatch.setattr(ai_client, "ask", _no_llm)
    return mdb


BUYER = {"id": "u-buyer", "email": "buyer@contoh.com", "outlet_ids": ["*"], "role_ids": [],
         "permissions": ["procurement.po.create", "procurement.gr.create"]}


def _d(days_ago: int) -> str:
    from core.clock import today_str
    return (date.fromisoformat(today_str()) - timedelta(days=days_ago)).isoformat()


async def _setup(db):
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Rahasia#12345")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await db.outlets.insert_one({"id": "o-1", "name": "Toko Satu", "active": True, "deleted_at": None})
    await db.vendors.insert_many([
        {"id": "v-sayur", "code": "V-SYR", "name": "PT Sayur Segar", "active": True, "deleted_at": None},
        {"id": "v-susu", "code": "V-SUS", "name": "CV Susu Murni", "active": True, "deleted_at": None},
    ])
    await db.items.insert_many([
        {"id": "i-tepung", "code": "TPG", "name": "Tepung Terigu", "unit_default": "kg",
         "active": True, "deleted_at": None},
        {"id": "i-susu", "code": "SUS", "name": "Susu UHT 1L", "unit_default": "L",
         "active": True, "deleted_at": None},
        {"id": "i-gula", "code": "GUL", "name": "Gula Pasir", "unit_default": "kg",
         "active": True, "deleted_at": None},
    ])


async def _po_and_gr(*, vendor_id: str, item_id: str, unit: str, qty: float, unit_cost: float,
                     order_ago: int, expected_ago: int, receive_ago: int) -> tuple[dict, dict]:
    """PO → kirim → GR penuh lewat service procurement (jalur yang dipakai UI)."""
    from services import procurement_service as ps
    po = await ps.create_po({
        "vendor_id": vendor_id, "outlet_id": "o-1", "order_date": _d(order_ago),
        "expected_delivery_date": _d(expected_ago),
        "lines": [{"item_id": item_id, "item_name": item_id, "unit": unit, "qty": qty, "unit_cost": unit_cost}],
    }, user=BUYER)
    await ps.send_po(po["id"], user=BUYER)
    gr = await ps.post_gr({
        "po_id": po["id"], "vendor_id": vendor_id, "outlet_id": "o-1", "receive_date": _d(receive_ago),
        "lines": [{"po_line_index": 0, "item_id": item_id, "qty_received": qty}],
    }, user=BUYER)
    assert gr["status"] == "posted"
    return po, gr


def test_suggest_items_uses_vendor_item_price_when_no_gr(db):
    """Item tanpa GR posted: petunjuk harga terakhir datang dari domain vendor item (PO & harga manual)."""
    from services import ai_service, procurement_service as ps, vendor_item_service as vis

    async def go():
        await _setup(db)
        # Susu: dipesan lewat PO yang DIKIRIM (belum diterima) → hook upsert_from_po mencatat harga vendor.
        # L-47 (audit 2026-12-12): PO draft tidak lagi mengubah katalog — harga masuk saat PO dikirim.
        po = await ps.create_po({
            "vendor_id": "v-susu", "outlet_id": "o-1", "order_date": _d(3),
            "lines": [{"item_id": "i-susu", "item_name": "Susu UHT 1L", "unit": "L", "qty": 24,
                       "unit_cost": 18_500}],
        }, user=BUYER)
        await ps.send_po(po["id"], user=BUYER)
        # Gula: harga manual dari supplier, lalu diperbarui → yang terbaru dipakai
        await vis.upsert_vendor_item("v-sayur", "i-gula", "kg", 15_000, source="manual", date=_d(20),
                                     user_id=BUYER["id"])
        await vis.upsert_vendor_item("v-sayur", "i-gula", "kg", 16_250, source="manual", date=_d(2),
                                     user_id=BUYER["id"])
        assert await db.goods_receipts.count_documents({}) == 0

        susu = (await ai_service.suggest_items("Susu"))[0]
        assert susu["id"] == "i-susu"
        assert susu["last_price"] == 18_500 and susu["last_unit_cost"] == 18_500
        assert susu["last_vendor_id"] == "v-susu" and susu["last_vendor_name"] == "CV Susu Murni"
        assert susu["last_purchase_date"] == _d(3)

        gula = (await ai_service.suggest_items("Gula"))[0]
        assert gula["last_price"] == 16_250 and gula["last_vendor_id"] == "v-sayur"
        assert gula["last_purchase_date"] == _d(2)

        # fungsi baca resmi domain vendor item (satu angka, satu fungsi)
        latest = await vis.latest_prices(["i-susu", "i-gula", "i-tepung"])
        assert latest["i-susu"]["price"] == 18_500 and latest["i-susu"]["unit"] == "L"
        assert latest["i-gula"]["price"] == 16_250 and latest["i-gula"]["valid_from"] == _d(2)
        assert "i-tepung" not in latest
        assert await vis.latest_prices([]) == {}

    run(go())


def test_suggest_items_prefers_posted_gr_over_vendor_item_price(db):
    """Setelah GR posted, harga GR (yang benar-benar dibayar) tetap jadi sumber utama."""
    from services import ai_service

    async def go():
        await _setup(db)
        await _po_and_gr(vendor_id="v-sayur", item_id="i-tepung", unit="kg", qty=10, unit_cost=12_000,
                         order_ago=10, expected_ago=6, receive_ago=7)
        tepung = (await ai_service.suggest_items("Tepung"))[0]
        assert tepung["last_price"] == 12_000 and tepung["last_vendor_id"] == "v-sayur"
        assert tepung["last_purchase_date"] == _d(7) and tepung["last_purchase_days_ago"] is not None

    run(go())


def test_vendor_recommendation_uses_official_scorecard(db):
    """Vendor dengan PO + GR nyata punya scorecard (skala 0–5) = composite Vendor Scorecard resmi ÷ 20."""
    from services import ai_vendor_service as avs, reports_service

    async def go():
        await _setup(db)
        # Sayur Segar: tepat waktu; Susu Murni: terlambat 4 hari
        await _po_and_gr(vendor_id="v-sayur", item_id="i-tepung", unit="kg", qty=10, unit_cost=12_000,
                         order_ago=20, expected_ago=16, receive_ago=17)
        await _po_and_gr(vendor_id="v-susu", item_id="i-tepung", unit="kg", qty=5, unit_cost=11_500,
                         order_ago=12, expected_ago=9, receive_ago=5)

        cards = await avs._vendor_scorecards(["v-sayur", "v-susu"])
        assert cards and cards["v-sayur"] > 0 and cards["v-susu"] > 0
        assert all(0 <= v <= 5 for v in cards.values())
        assert cards["v-sayur"] > cards["v-susu"]            # tepat waktu > terlambat

        official = await reports_service.vendor_scorecard(vendor_id="v-sayur", date_from=_d(180))
        assert official["vendors"][0]["composite_score"] is not None
        assert cards["v-sayur"] == pytest.approx(official["vendors"][0]["composite_score"] / 20, abs=0.01)

        rec = await avs.recommend_for_item("i-tepung", generate_rationale=False)
        by_vendor = {c["vendor_id"]: c for c in rec["candidates"]}
        assert set(by_vendor) == {"v-sayur", "v-susu"}
        assert by_vendor["v-sayur"]["metrics"]["scorecard"] == cards["v-sayur"]
        assert by_vendor["v-susu"]["metrics"]["scorecard"] == cards["v-susu"]
        assert await avs._vendor_scorecards([]) == {}

    run(go())


def test_vendor_without_scorecard_is_not_scored_as_zero(db):
    """Vendor yang hanya punya GR langsung (tanpa PO) tidak punya scorecard: bobotnya dibagi ulang, bukan dihitung 0."""
    from services import ai_vendor_service as avs, procurement_service as ps

    async def go():
        await _setup(db)
        await _po_and_gr(vendor_id="v-sayur", item_id="i-tepung", unit="kg", qty=10, unit_cost=12_000,
                         order_ago=20, expected_ago=16, receive_ago=17)
        # GR langsung tanpa PO, harga dan recency sama persis → hanya beda ada/tidaknya scorecard
        await ps.post_gr({"vendor_id": "v-susu", "outlet_id": "o-1", "receive_date": _d(17),
                          "lines": [{"item_id": "i-tepung", "item_name": "Tepung Terigu", "unit": "kg",
                                     "qty_received": 10, "unit_cost": 12_000}]}, user=BUYER)
        rec = await avs.recommend_for_item("i-tepung", generate_rationale=False)
        by_vendor = {c["vendor_id"]: c for c in rec["candidates"]}
        assert by_vendor["v-susu"]["metrics"]["scorecard"] is None
        assert by_vendor["v-sayur"]["metrics"]["scorecard"] > 0
        # tanpa scorecard: skor = komponen lain yang dinormalisasi ulang (harga/lead/recency), bukan dipotong 30%
        assert by_vendor["v-susu"]["score"] > 0.5

    run(go())
