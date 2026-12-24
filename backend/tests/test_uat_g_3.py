"""Paket perbaikan G bagian 3 (uji pemilik): analisa pelanggan dan halaman Temuan. Tanpa jaringan, data dari produsen asli.

- M-297: belanja member lewat kasir masuk analisa pelanggan (total belanja, kunjungan, kunjungan terakhir), termasuk belanja
  yang terlalu kecil untuk mendapat poin; data lama diisi sekali dari buku poin.
"""
import asyncio

import pytest

from tests.inprocess_api import client, fresh_db, make_user

URL = "/api/outlet/loyalty/cashier/add-points"


def run(c):
    return asyncio.run(c)


@pytest.fixture
def db(monkeypatch):
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    return fresh_db(monkeypatch, "uat_g_3")


async def _outlet(db):
    await db.outlets.insert_one({"id": "o-1", "code": "CFS", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})


def _sale(ref: str, amount: float, phone: str = "0812 0000 0001", **extra) -> dict:
    return {"phone": phone, "amount_idr": amount, "order_ref": ref, "outlet_id": "o-1", "consent_membership": True, **extra}


# ─────────────────────────── M-297 ───────────────────────────
def test_m297_cashier_purchases_feed_customer_analytics(db):
    from services import crm_analytics_service as crm

    async def go():
        await _outlet(db)
        kasir = await make_user(db, ["loyalty.transaction.create"], outlet_ids=["o-1"])
        async with client() as c:
            for body in (_sale("S-1", 4_000_000), _sale("S-2", 6_440_000.50, note="Ulang tahun"), _sale("S-3", 5_000),
                         _sale("S-4", 9_000_000, "0812 0000 0002")):
                r = await c.post(URL, headers=kasir, json=body)
                assert r.status_code == 200, r.text
            assert (await c.post(URL, headers=kasir, json=_sale("S-3", 5_000))).status_code == 409    # struk sama
        top = await crm.top_customers(limit=5)
        assert [(t["total_spend"], t["visit_count"], bool(t["is_active"])) for t in top] == [
            (10_445_000, 3, True), (9_000_000, 1, True)], top
        ov = await crm.overview()
        assert ov["active_customers"] == 2 and ov["total_transactions"] == 4 and ov["repeat_purchase_rate"] == 50.0
        assert ov["total_lifetime_revenue"] == 19_445_000 and ov["avg_order_value"] == 4_861_250
        assert (await crm.trends(months=1))["timeline"][-1]["revenue"] == 19_445_000
        assert sum(t["customer_count"] for t in (await crm.clv())["by_tier"]) == 2
        # poin tidak berubah: Rp 10.000 = 1 poin × tier; belanja kecil 0 poin tetap tercatat sebagai kunjungan
        cust = await db.customers.find_one({"total_spend_sen": 1_044_500_050})
        rows = await db.loyalty_transactions.find({"customer_id": cust["id"]}).sort("created_at", 1).to_list(None)
        assert [(x["points"], x["amount_sen"]) for x in rows] == [(400, 400_000_000), (644, 644_000_050), (0, 500_000)]
        assert cust["total_points"] == cust["lifetime_points"] == 1_044

    run(go())


def test_m297_only_purchases_change_spend(db):
    """Penyesuaian poin dan penukaran bukan belanja: total belanja & kunjungan tidak berubah."""
    from services.loyalty_service import create_transaction

    async def go():
        await _outlet(db)
        kasir = await make_user(db, ["loyalty.transaction.create"], outlet_ids=["o-1"])
        async with client() as c:
            assert (await c.post(URL, headers=kasir, json=_sale("S-1", 1_000_000))).status_code == 200
        before = await db.customers.find_one({})
        await create_transaction(db, before["id"], "adjustment", 50, "Koreksi", reference_type="manual")
        await create_transaction(db, before["id"], "redeem", -20, "Tukar", reference_type="reward", reference_id="r-1")
        after = await db.customers.find_one({})
        assert after["total_points"] == 130
        for f in ("total_spend_sen", "visit_count", "last_transaction_at"):
            assert after[f] == before[f], f

    run(go())


def test_m297_backfill_from_old_cashier_rows(db):
    """Baris poin kasir lama tidak menyimpan nominal. Nominalnya dibaca dari keterangan otomatis "Kasir – Rp …"; bila kasir
    menulis catatan sendiri, kunjungannya tetap dihitung dan jumlahnya dilaporkan sebagai nominal tidak diketahui."""
    from services.customer_service import create_customer_from_phone
    from services.loyalty_service import backfill_purchase_stats, create_transaction

    async def go():
        a = await create_customer_from_phone(db, "0812 0000 0001")
        b = await create_customer_from_phone(db, "0812 0000 0002")
        for i, (cust, text) in enumerate([(a, "Kasir – Rp 10,440,000"), (a, "Meja 5"), (a, "Kasir – Rp 250,000")]):
            await create_transaction(db, cust.id, "earn", 10, text, reference_type="cashier_entry", reference_id=f"o-1:{i}")
        await create_transaction(db, b.id, "adjustment", 10, "Koreksi", reference_type="manual")
        r = await backfill_purchase_stats()
        assert r == {"transactions": 2, "customers": 1, "unparsed_amounts": 1}, r
        got = await db.customers.find_one({"id": a.id})
        last = await db.loyalty_transactions.find_one({"reference_id": "o-1:2"})
        assert (got["total_spend_sen"], got["visit_count"]) == (1_069_000_000, 3)
        assert got["last_transaction_at"] == last["created_at"] and got["total_points"] == 30
        assert "visit_count" not in await db.customers.find_one({"id": b.id})
        assert (await backfill_purchase_stats())["transactions"] == 0            # diulang: tidak menggandakan
        assert (await db.customers.find_one({"id": a.id}))["total_spend_sen"] == 1_069_000_000

    run(go())
