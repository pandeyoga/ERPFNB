"""Regresi data master & stok (T1): S-21/R6-03, L-34/R2-04, L-16/R4-28, L-35/R2-06."""
import pytest

from .conftest import run

ADMIN = {"id": "u-adm", "email": "adm@contoh.com", "full_name": "Adm", "outlet_ids": ["*"], "role_ids": [],
         "permissions": ["*"], "status": "active"}


@pytest.mark.xfail(strict=True, reason="S-21 / R6-03 (E-47) — PATCH /master/{entity}/{id} menerima field apa pun (mass assignment)")
def test_master_patch_menolak_field_tak_dikenal(db):
    from routers import master

    async def go():
        await db.items.insert_one({"id": "i1", "code": "I1", "name": "Beras", "unit_default": "kg", "deleted_at": None})
        try:
            await master.update_entity("items", "i1", {"name": "Beras 2", "is_super": True, "approved_by": "x"}, user=ADMIN)
        except Exception:  # noqa: BLE001 — penolakan eksplisit juga benar
            pass
        d = await db.items.find_one({"id": "i1"})
        assert "is_super" not in d and "approved_by" not in d
    run(go())


@pytest.mark.xfail(strict=True, reason="L-34 / A2-15 (R2-04) — master item bersaldo/bermutasi bisa dihapus tanpa cek referensi")
def test_hapus_item_bermutasi_ditolak(db):
    from core.exceptions import AuroraException
    from routers import master

    async def go():
        await db.items.insert_one({"id": "i1", "code": "I1", "name": "Beras", "unit_default": "kg", "deleted_at": None})
        await db.inventory_movements.insert_one({"id": "m1", "item_id": "i1", "outlet_id": "o1", "qty": 50.0,
                                                 "movement_date": "2026-12-01", "deleted_at": None})
        with pytest.raises(AuroraException):
            await master.delete_entity("items", "i1", user=ADMIN)
    run(go())


@pytest.mark.xfail(strict=True, reason="L-34 / A2-15 (R2-04) — unit_default item bisa diganti setelah ada mutasi stok (saldo lama salah tafsir)")
def test_ganti_unit_default_item_bermutasi_ditolak(db):
    from core.exceptions import AuroraException
    from routers import master

    async def go():
        await db.items.insert_one({"id": "i1", "code": "I1", "name": "Beras", "unit_default": "kg", "deleted_at": None})
        await db.inventory_movements.insert_one({"id": "m1", "item_id": "i1", "outlet_id": "o1", "qty": 50.0,
                                                 "movement_date": "2026-12-01", "deleted_at": None})
        with pytest.raises(AuroraException):
            await master.update_entity("items", "i1", {"unit_default": "g"}, user=ADMIN)
    run(go())


@pytest.mark.xfail(strict=True, reason="L-16 / R4-28 (E-23, A2-07) — PO/GR satuan 'g' untuk item 'kg' diterima apa adanya: stok +2000 kg (harusnya 2)")
def test_gr_satuan_beda_dikonversi_atau_ditolak(seeded, series):
    from core.exceptions import AuroraException
    from services import procurement_service as ps

    async def go():
        db = seeded
        await db.items.insert_one({"id": "i1", "name": "Gula", "unit_default": "kg", "deleted_at": None})
        await db.vendors.insert_one({"id": "v1", "name": "V", "deleted_at": None})
        await db.outlets.insert_one({"id": "o1", "name": "O", "deleted_at": None})
        try:
            po = await ps.create_po({"vendor_id": "v1", "outlet_id": "o1",
                                     "lines": [{"item_id": "i1", "qty": 2000, "unit": "g", "unit_cost": 50}]}, user=ADMIN)
            po = await ps.send_po(po["id"], user=ADMIN)
            await ps.post_gr({"po_id": po["id"], "vendor_id": "v1", "outlet_id": "o1", "receive_date": "2026-12-01",
                              "lines": [{"item_id": "i1", "qty_received": 2000, "unit": "g", "unit_cost": 50}]}, user=ADMIN)
        except AuroraException:
            return  # menolak = perilaku benar
        mv = [m async for m in db.inventory_movements.find({"item_id": "i1"})]
        assert sum(m["qty"] for m in mv) == pytest.approx(2.0), "stok harus 2 kg (konversi 2000 g)"
    run(go())
