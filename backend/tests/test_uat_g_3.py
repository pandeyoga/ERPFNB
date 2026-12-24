"""Paket perbaikan G bagian 3 (uji pemilik): analisa pelanggan dan halaman Temuan. Tanpa jaringan, data dari produsen asli.

- M-297: belanja member lewat kasir masuk analisa pelanggan (total belanja, kunjungan, kunjungan terakhir), termasuk belanja
  yang terlalu kecil untuk mendapat poin; data lama diisi sekali dari buku poin.
- M-066: daftar Temuan menyebut jumlah sebenarnya, yang berat lebih dulu, dan bisa dibuka sampai habis.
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
        assert last["description"] == "Kasir – Rp 250.000"                       # GKM-19: titik ribuan
        assert (got["total_spend_sen"], got["visit_count"]) == (1_069_000_000, 3)
        assert got["last_transaction_at"] == last["created_at"] and got["total_points"] == 30
        assert "visit_count" not in await db.customers.find_one({"id": b.id})
        assert (await backfill_purchase_stats())["transactions"] == 0            # diulang: tidak menggandakan
        assert (await db.customers.find_one({"id": a.id}))["total_spend_sen"] == 1_069_000_000

    run(go())


# ─────────────────────────── M-066 ───────────────────────────
async def _findings(db, *, severe: int = 7, mild: int = 78) -> list[str]:
    """Temuan berat dibuat LEBIH DULU, jadi di urutan "terbaru" semuanya berada di halaman terakhir (seperti buktinya)."""
    from services._anomaly.storage_notif import upsert_event
    ids = []
    for i in range(severe + mild):
        sev = "severe" if i < severe else "mild"
        ev = await upsert_event({"type": "sales_deviation", "severity": sev, "source_type": "daily_sales",
                                 "source_id": f"ds-{i}", "outlet_id": "o-1", "observed_value": 1_000 + i,
                                 "title": f"Penjualan turun #{i}", "message": f"Toko Satu ({sev})"})
        ids.append(ev["id"])
    return ids


def test_m066_findings_list_is_complete_and_severe_first(db):
    async def go():
        await _outlet(db)
        ids = await _findings(db)
        hdr = await make_user(db, ["*"])
        async with client() as c:
            async def page(**params):
                r = await c.get("/api/anomalies", headers=hdr, params=params)
                assert r.status_code == 200, r.text
                return r.json()["data"], r.json()["meta"]

            assert (await c.post(f"/api/anomalies/{ids[-1]}/triage", headers=hdr,
                                 json={"status": "acknowledged"})).status_code == 200
            assert (await c.post(f"/api/anomalies/{ids[-2]}/triage", headers=hdr,
                                 json={"status": "resolved"})).status_code == 200
            # "unresolved" = open + acknowledged + investigating, sama dengan angka Beranda/ringkasan
            rows, meta = await page(status="unresolved", per_page=50)
            assert (meta["total"], meta["total_pages"], len(rows)) == (84, 2, 50)
            assert [x["severity"] for x in rows[:8]] == ["severe"] * 7 + ["mild"]        # kode lama: 0 berat di halaman 1
            assert meta["severity_counts"] == {"severe": 7, "mild": 77} and meta["unresolved"] == 84
            home = (await c.get("/api/anomalies/summary", headers=hdr)).json()["data"]["counts"]
            assert home["open"] == meta["unresolved"]
            rest, _ = await page(status="unresolved", per_page=50, page=2)
            assert len({x["id"] for x in rows + rest}) == 84                              # sampai habis, tanpa kembar
            # jumlah per tingkat tidak ikut hilang saat disaring per tingkat
            rows, meta = await page(status="unresolved", severity="severe")
            assert (meta["total"], len(rows), meta["severity_counts"]["mild"]) == (7, 7, 77)
            assert (await page(status="open"))[1]["total"] == 83 and (await page())[1]["total"] == 85

    run(go())


def test_m066_sort_search_and_days_are_applied_on_the_server(db):
    async def go():
        await _outlet(db)
        ids = await _findings(db, severe=2, mild=8)
        await db.anomaly_events.update_one({"id": ids[0]}, {"$set": {"created_at": "2020-01-01T00:00:00+00:00"}})
        hdr = await make_user(db, ["*"])
        async with client() as c:
            async def got(**params):
                r = await c.get("/api/anomalies", headers=hdr, params=params)
                assert r.status_code == 200, r.text
                return [x["id"] for x in r.json()["data"]], r.json()["meta"]["total"]

            assert (await got(sort="newest", per_page=1))[0] == [ids[9]]
            assert (await got(sort="oldest", per_page=1))[0] == [ids[0]]
            assert (await got(sort="amount", per_page=2))[0] == [ids[9], ids[8]]
            assert await got(q="TURUN #3") == ([ids[3]], 1)
            assert await got(q="(severe)", sort="newest") == ([ids[1], ids[0]], 2)         # teks biasa, bukan regex
            assert (await got(days=7))[1] == 9
            assert (await c.get("/api/anomalies", headers=hdr, params={"sort": "acak"})).status_code == 422
            # ekspor memakai saringan yang sama dengan layarnya
            r = await c.get("/api/anomalies/export/csv", headers=hdr, params={"status": "unresolved", "q": "turun #3"})
            assert r.status_code == 200 and r.text.count("Penjualan turun") == 1
        from io import BytesIO

        from openpyxl import load_workbook

        from services.excel_reports_service import generate_anomaly_xlsx
        wb = load_workbook(BytesIO(await generate_anomaly_xlsx(status="unresolved", limit=4)))
        cells = [str(c.value) for row in wb.active.iter_rows() for c in row if c.value is not None]
        assert sum(x == "SEVERE" for x in cells) == 2 and sum(x.startswith("Penjualan turun") for x in cells) == 4
        assert any("4 dari 10" in x for x in cells), cells                                  # potongan disebutkan

    run(go())
