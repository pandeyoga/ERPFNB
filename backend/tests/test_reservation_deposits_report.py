"""Regression: Finance › Reservation Deposits report — tanpa jaringan (aplikasi in-process di atas mongomock).

Reservasi lama/demo tidak punya deposit_status/deposit_amount; kunci $group lalu tanpa `deposit_status` dan laporan
dulu KeyError (HTTP 500) begitu ada baris di periode itu. Reservasi dibuat lewat produsen asli
(`services/_reservation/crud.create_reservation`); bentuk "lama" = field DP dihapus dari dokumen itu.
"""
from datetime import timedelta

from core.clock import today_local
from tests.inprocess_api import client, fresh_db, make_user, run


def test_deposits_report_handles_rows_without_deposit_fields(monkeypatch):
    db = fresh_db(monkeypatch, "resv_deposit_report")
    day = (today_local() + timedelta(days=7)).isoformat()

    async def go():
        from services._reservation.crud import create_reservation
        await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                     "deleted_at": None})
        base = {"outlet_id": "o-1", "reservation_date": day, "pax": 2}
        legacy = await create_reservation({**base, "reservation_time": "18:00", "customer_name": "Tamu Lama",
                                           "customer_phone": "081311110001"}, auto_link_member=False)
        await create_reservation({**base, "reservation_time": "19:00", "customer_name": "Tamu DP",
                                  "customer_phone": "081311110002", "deposit_amount": 100_000,
                                  "deposit_status": "pending"}, auto_link_member=False)
        await db.reservations.update_one({"id": legacy["id"]}, {"$unset": {
            "deposit_status": "", "deposit_amount": "", "deposit_amount_sen": ""}})
        hdr = await make_user(db, ["reservations.read"])
        async with client() as c:
            r = await c.get(f"/api/reservations/reports/deposits?period={day[:7]}", headers=hdr)
            assert r.status_code == 200, r.text
            data = r.json()["data"]
            assert set(data["totals"]) >= {"paid", "pending", "refunded", "forfeited", "none"}
            assert None not in data["totals"]
            assert data["totals"]["pending"] == 100_000 and data["totals"]["none"] == 0
            assert data["by_outlet"] and all(row["count"] >= 1 for row in data["by_outlet"])
            assert sum(row["count"] for row in data["by_outlet"]) == 2   # baris lama ikut dihitung (bucket "none")

            r = await c.get("/api/reservations?per_page=20", headers=hdr)
            assert r.status_code == 200, r.text
            items = r.json()["data"]["items"]
            assert len(items) == 2
            for row in items:
                assert "guest_name" not in row and "date" not in row
                assert row.get("reservation_date") == day

    run(go())
