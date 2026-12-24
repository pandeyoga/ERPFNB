"""UAT 2026-12 paket E — kas & bank. Data lewat produsen asli (tanpa jaringan, mongomock):

- M-001 ramalan kas memotong hutang yang sudah lewat jatuh tempo di hari pertama; beban harian = N hari, bukan N + 1.
"""
import pytest

from tests import test_p3_money_f2 as f2
from tests.test_p3_money_f2 import A, B, run
from tests.test_p3_money_f3 import FROZEN, _d, db, frozen  # noqa: F401 — fixture dipakai bersama (dunia F2/F3)


async def _gr(vendor: str, *, days_ago: int, terms: int, price: float, inv: str) -> dict:
    """Hutang lewat penerimaan barang asli: jatuh tempo = tanggal terima + termin."""
    from services import procurement_service as ps
    return await ps.post_gr({"vendor_id": vendor, "outlet_id": "o-1", "receive_date": _d(days_ago), "invoice_no": inv,
                             "payment_terms_days": terms, "lines": [
                                 {"item_id": "beras", "item_name": "Beras", "unit": "kg", "qty_received": 1,
                                  "unit_cost": price}]}, user=A)


async def _world(db) -> dict:
    ctx = await f2._base(db)
    await db.items.insert_one({"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True,
                               "deleted_at": None})
    return ctx


# ───────────────────────────── M-001 ─────────────────────────────

def test_m001_projection_deducts_overdue_ap_on_day_one(db, frozen):
    """Dulu hutang telat ikut "Total AP" tetapi tidak pernah memotong garis; beban harian dipotong N + 1 kali."""
    from services import cash_bank_service as cb, cash_position_service as cps

    async def go():
        ctx = await _world(db)
        await _gr("v-1", days_ago=40, terms=10, price=1_550_000.5, inv="INV-TELAT")      # jatuh tempo 30 hari lalu
        await _gr("v-1", days_ago=2, terms=7, price=400_000, inv="INV-NANTI")            # jatuh tempo 5 hari lagi
        await cps.create_account({"code": "KAS-PUSAT", "name": "Kas Pusat", "type": "bank", "outlet_id": None,
                                  "current_balance": 10_000_000, "opening_balance": 10_000_000}, user=A)
        v = await cb.create_voucher({"direction": "out", "account_id": ctx["bank"]["id"], "date": _d(3),
                                     "description": "Listrik", "outlet_id": "o-1",
                                     "lines": [{"coa_id": ctx["coa"]["5304"], "amount": 300_000}]}, user=A)
        await cb.approve_voucher(v["id"], user=B)
        return await cps.project_position(days=30)

    p = run(go())
    assert p["ap_total"] == 1_950_000.5 and p["ap_overdue"] == 1_550_000.5 and p["ap_overdue_count"] == 1
    assert p["daily_burn"] == 10_000 and len(p["series"]) == 31
    first, due, last = p["series"][0], p["series"][5], p["series"][-1]
    assert first["date"] == FROZEN.date().isoformat() and first["ap_outflow"] == 1_550_000.5
    assert first["balance"] == 10_000_000 - 1_550_000.5                       # hari ini: hutang telat, belum ada beban
    assert due["ap_outflow"] == 400_000
    assert sum(s["ap_outflow"] for s in p["series"]) == p["ap_total"]          # yang tertulis = yang dipotong
    assert last["balance"] == p["end_balance"] == 10_000_000 - 1_950_000.5 - 300_000   # 30 hari × 10.000


def test_m001_projection_does_not_drop_ap_without_due_date(db, frozen):
    """Hutang tanpa tanggal jatuh tempo (data impor lama) dulu hilang dari total maupun garis."""
    from services import cash_position_service as cps

    async def go():
        await _world(db)
        await _gr("v-1", days_ago=1, terms=7, price=250_000, inv="INV-1")
        await db.ap_ledgers.update_one({"invoice_no": "INV-1"}, {"$set": {"due_date": None}})
        return await cps.project_position(days=30)

    p = run(go())
    assert p["ap_total"] == 250_000 and p["series"][0]["ap_outflow"] == 250_000
