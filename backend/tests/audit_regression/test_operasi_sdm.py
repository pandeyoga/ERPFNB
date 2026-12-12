"""Regresi operasi & SDM (T1): L-17, L-39, L-45, L-47, L-29, L-18, L-16, L-36 (ID asal di alasan xfail)."""
import asyncio

import pytest

from .conftest import run

ADMIN = {"id": "u-adm", "email": "adm@contoh.com", "full_name": "Adm", "outlet_ids": ["*"], "role_ids": [],
         "permissions": ["*"], "status": "active"}


@pytest.mark.xfail(strict=True, reason="L-45 / A3-09 (E-28) — tier persetujuan kasbon membaca `amount` (tidak ada), bukan `principal` → nominal 0")
def test_nominal_kasbon_untuk_tier_persetujuan_memakai_principal():
    from services._approval.evaluator import compute_amount
    assert compute_amount("employee_advance", {"principal": 7_500_000, "amount": None}) == 7_500_000


@pytest.mark.xfail(strict=True, reason="L-17 / A3-07 (E-24) — days_count dari klien dipercaya (cuti 5 hari dicatat 1 hari)")
def test_cuti_days_count_dihitung_server(db):
    from services import leave_service

    async def go():
        await db.employees.insert_one({"id": "e1", "full_name": "Budi", "outlet_id": "o1", "deleted_at": None})
        r = await leave_service.create_leave_request(
            {"employee_id": "e1", "leave_type": "annual", "start_date": "2026-12-01", "end_date": "2026-12-05",
             "days_count": 1, "allow_over_quota": True}, user_id="u1")
        assert float(r["days_count"]) == 5
    run(go())


@pytest.mark.xfail(strict=True, reason="L-17 / A3-07 (E-24) — cuti disimpan dengan users.id sebagai employee_id (bukan employees.id)")
def test_cuti_employee_id_harus_karyawan_nyata(db):
    from core.exceptions import AuroraException
    from services import leave_service

    async def go():
        await db.users.insert_one({"id": "u1", "full_name": "Staf", "deleted_at": None})
        with pytest.raises(AuroraException):
            await leave_service.create_leave_request(
                {"employee_id": "u1", "leave_type": "annual", "start_date": "2026-12-01"}, user_id="u1")
    run(go())


@pytest.mark.xfail(strict=True, reason="L-39 / A2-12 (E-44) — opname menerima hitungan fisik negatif")
def test_opname_counted_qty_negatif_ditolak(db, series):
    from core.exceptions import AuroraException
    from services import inventory_service as inv

    async def go():
        await db.items.insert_one({"id": "i1", "name": "Beras", "unit_default": "kg", "deleted_at": None})
        s = await inv.start_opname({"outlet_id": "o1"}, user=ADMIN)
        with pytest.raises(AuroraException):
            await inv.update_opname_lines(s["id"], [{"item_id": "i1", "counted_qty": -5}], user=ADMIN)
    run(go())


@pytest.mark.xfail(strict=True, reason="L-39 / A2-14 (E-46) — urgent purchase menerima total negatif")
def test_urgent_purchase_total_negatif_ditolak(db):
    from core.exceptions import AuroraException
    from services import outlet_service

    async def go():
        with pytest.raises(AuroraException):
            await outlet_service.create_urgent_purchase(
                {"outlet_id": "o1", "purchase_date": "2026-12-01", "items": [{"name": "Gas", "total": -75000}]},
                user=ADMIN)
    run(go())


@pytest.mark.xfail(strict=True, reason="L-39 / A2-14 (E-46) — urgent purchase tanpa purchase_date → KeyError (500), harusnya ValidationError 400")
def test_urgent_purchase_tanpa_tanggal_validation_error(db):
    from core.exceptions import AuroraException
    from services import outlet_service

    async def go():
        with pytest.raises(AuroraException):
            await outlet_service.create_urgent_purchase(
                {"outlet_id": "o1", "items": [{"name": "Gas", "total": 75000}]}, user=ADMIN)
    run(go())


@pytest.mark.xfail(strict=True, reason="L-29 / A2-13 (E-45) — petty cash: dua pembelian paralel masing-masing ≤ saldo membuat saldo negatif")
def test_petty_cash_tidak_overdraw_paralel(db, monkeypatch):
    from services import outlet_service
    from tests.race import yield_db_ops
    yield_db_ops(monkeypatch)

    async def noop(*a, **k):
        return None
    monkeypatch.setattr(outlet_service.journal_service, "post_for_petty_cash", noop)

    async def go():
        await db.petty_cash_transactions.insert_one({
            "id": "t0", "outlet_id": "o1", "type": "replenish", "amount": 100_000, "status": "posted", "deleted_at": None})
        mk = lambda: outlet_service.add_petty_cash(
            {"outlet_id": "o1", "type": "purchase", "amount": 80_000, "txn_date": "2026-12-01",
             "gl_account_id": "coa-x", "description": "x"}, user=ADMIN)
        await asyncio.gather(mk(), mk(), return_exceptions=True)
        assert await outlet_service.petty_cash_balance("o1") >= 0
    run(go())


@pytest.mark.xfail(strict=True, reason="L-18 / A2-22 (E-26) — update_deposit menerima nominal DP negatif")
def test_deposit_reservasi_nominal_negatif_ditolak(db):
    from core.exceptions import AuroraException
    from services._reservation import status as rs

    async def go():
        await db.reservations.insert_one({"id": "r1", "status": "confirmed", "deposit_status": "pending",
                                          "deposit_amount": 100000, "deleted_at": None})
        with pytest.raises(AuroraException):
            await rs.update_deposit("r1", user_id="u1", deposit_status="paid", deposit_amount=-500000)
    run(go())


@pytest.mark.xfail(strict=True, reason="L-47 / A2-21 (E-51) — katalog harga vendor (vendor_items) diubah oleh PO berstatus draft")
def test_po_draft_tidak_mengubah_katalog_vendor(db, series):
    from services import procurement_service as ps

    async def go():
        await ps.create_po({"vendor_id": "v1", "outlet_id": "o1",
                            "lines": [{"item_id": "i1", "qty": 1, "unit": "kg", "unit_cost": 999999}]}, user=ADMIN)
        assert await db.vendor_items.count_documents({}) == 0
    run(go())


@pytest.mark.xfail(strict=True, reason="L-36 / A1-23 (E-39) — invoice_no dari klien tidak diperiksa unik: dua invoice dengan nomor sama diterima")
def test_nomor_invoice_ar_unik(seeded):
    from core.exceptions import AuroraException
    from services._ar.invoice import create_invoice

    async def go():
        p = {"customer_name": "PT A", "invoice_date": "2026-12-01", "invoice_no": "INV-MANUAL-1",
             "lines": [{"description": "x", "qty": 1, "unit_price": 1000}]}
        await create_invoice(dict(p), user_id="u1")
        with pytest.raises(AuroraException):
            await create_invoice(dict(p), user_id="u1")
    run(go())
