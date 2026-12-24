"""Uji lapangan paket H — persediaan: batas minimum, cek stok toko, opname, penyesuaian. Tanpa jaringan (mongomock).

M-172 stok menipis dihitung atas semua baris; M-173/M-174 cek stok toko memakai batas minimum yang sama dan menampilkan
barang habis; M-182 koreksi salah ketik bukan pemakaian; M-189 hitungan opname yang jauh dari stok sistem wajib
dikonfirmasi per barang; M-193 bahan terbuang selalu mengurangi stok.

Data dibuat lewat produsen asli (`record_movements`, `create_adjustment`, `start_opname` … `submit_opname`,
`send_transfer`/`cancel_transfer`), lalu konsumen harus menampilkan angka yang sama.
"""
import asyncio
import secrets

import mongomock_motor
import pytest

from core import db as core_db
from core.clock import days_ago_str
from core.exceptions import AuroraException, ConflictError, ValidationError

A = {"id": "u-a", "email": "a@contoh.com", "full_name": "A", "outlet_ids": ["*"], "role_ids": [], "permissions": ["*"],
     "status": "active"}
OUTLETS = ("o1", "o2")


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["uat_h"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()

    async def seed():
        from seed import seed_production as sp
        await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        for c in ("OPN", "TRF", "ADJ"):
            if not await mdb.number_series.find_one({"code": c}):
                await mdb.number_series.insert_one({"id": "ns-" + c, "code": c, "format": c + "-{0000}", "padding": 4,
                                                    "current_value": 0, "reset": "never", "deleted_at": None})
        await mdb.outlets.delete_many({})
        await mdb.items.delete_many({})
        for o in OUTLETS:
            await mdb.outlets.insert_one({"id": o, "code": o.upper(), "name": f"Toko {o}", "active": True,
                                          "deleted_at": None})
        await mdb.items.insert_many([
            {"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True, "deleted_at": None},
            {"id": "susu", "code": "SUS", "name": "Susu UHT", "unit_default": "liter", "active": True, "deleted_at": None},
            {"id": "bawang", "code": "BWG", "name": "Bawang Putih", "unit_default": "kg", "active": True,
             "deleted_at": None, "par_levels": {"o1": 33.02}},
        ])
    run(seed())
    return mdb


async def _move(kind, outlet, item, qty, *, cost=None, days=3, ref="t"):
    from services._inventory.valuation import record_movements
    return (await record_movements([{
        "outlet_id": outlet, "item_id": item, "movement_type": kind, "movement_date": days_ago_str(days), "qty": qty,
        **({"total_cost": abs(qty) * cost} if cost is not None else {}), "ref_type": "test", "ref_id": ref}]))[0]


async def _receive(outlet, item, qty, cost, **kw):
    from services._inventory import movement_types as MT
    return await _move(MT.RECEIPT, outlet, item, qty, cost=cost, **kw)


async def _count(outlet, counts, *, confirm=True):
    """Satu putaran opname lewat produsen asli."""
    from services import inventory_service as inv
    s = await inv.start_opname({"outlet_id": outlet}, user=A)
    await inv.update_opname_lines(s["id"], [{"item_id": i, "counted_qty": q} for i, q in counts.items()], user=A)
    return await inv.submit_opname(s["id"], user=A, confirmed_item_ids=list(counts) if confirm else [])


def _row(rows, item, outlet="o1"):
    return next(r for r in rows if r["item_id"] == item and r["outlet_id"] == outlet)


# ───────────────────────────── M-193: arah penyesuaian ─────────────────────────────

@pytest.mark.parametrize("reason", ["waste", "damage", "expired", "Waste"])
def test_m193_bahan_terbuang_tidak_bisa_menambah_stok(db, reason):
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "susu", 7.6, 23_860)
        with pytest.raises(ValidationError) as e:
            await inv.create_adjustment({"outlet_id": "o1", "reason": reason, "lines": [
                {"item_id": "susu", "qty_delta": 2}]}, user=A)
        assert "mengurangi stok" in e.value.message and "-2" in e.value.message
        assert await db.adjustments.count_documents({}) == 0
        adj = await inv.create_adjustment({"outlet_id": "o1", "reason": reason, "lines": [
            {"item_id": "susu", "qty_delta": -2}]}, user=A, auto_approve=True)
        assert adj["loss_value"] == 47_720 and adj["gain_value"] == 0
        up = await inv.create_adjustment({"outlet_id": "o1", "reason": "correction", "lines": [
            {"item_id": "susu", "qty_delta": 2}]}, user=A, auto_approve=True)
        assert up["gain_value"] == 47_720
    run(go())


def test_m193_arah_yang_dipilih_harus_sama_dengan_tanda_jumlah(db):
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "susu", 7.6, 20_000)
        for direction, qty in (("out", 1), ("in", -1)):
            with pytest.raises(ValidationError):
                await inv.create_adjustment({"outlet_id": "o1", "reason": "correction", "direction": direction,
                                             "lines": [{"item_id": "susu", "qty_delta": qty}]}, user=A)
        with pytest.raises(ValidationError):
            await inv.create_adjustment({"outlet_id": "o1", "reason": "waste", "direction": "in",
                                         "lines": [{"item_id": "susu", "qty_delta": -1}]}, user=A)
        ok = await inv.create_adjustment({"outlet_id": "o1", "reason": "correction", "direction": "in",
                                          "lines": [{"item_id": "susu", "qty_delta": 1}]}, user=A)
        assert ok["status"] == "submitted" and "direction" not in ok
    run(go())


def test_m193_antrean_persetujuan_menyebut_barang_dan_arah(db):
    from services import approval_service
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "susu", 7.6, 20_000)
        await _receive("o1", "beras", 7.6, 20_000)
        await inv.create_adjustment({"outlet_id": "o1", "reason": "waste", "lines": [
            {"item_id": "susu", "qty_delta": -2.5}]}, user={**A, "id": "u-b"})
        await inv.create_adjustment({"outlet_id": "o1", "reason": "correction", "lines": [
            {"item_id": "beras", "qty_delta": 1}, {"item_id": "susu", "qty_delta": 1}, {"item_id": "bawang", "qty_delta": 1}]},
            user={**A, "id": "u-b"})
        got = {q["summary"] for q in await approval_service.build_queue(None, entity_types=["stock_adjustment"])}
        assert got == {"Terbuang: Susu UHT −2,5 liter", "Koreksi: Beras +1 kg, Susu UHT +1 liter, dan 1 barang lain"}
    run(go())


def test_m193_pengajuan_lama_yang_terbalik_tidak_bisa_disetujui(db):
    """Pengajuan sebelum perbaikan: "waste" berjumlah plus masih menunggu persetujuan → ditolak dengan jalan keluarnya."""
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "susu", 7.6, 20_000)
        old = await inv.create_adjustment({"outlet_id": "o1", "reason": "correction", "lines": [
            {"item_id": "susu", "qty_delta": 2}]}, user={**A, "id": "u-b"})
        await db.adjustments.update_one({"id": old["id"]}, {"$set": {"reason": "waste"}})
        with pytest.raises(ValidationError) as e:
            await inv.approve_adjustment(old["id"], user=A)
        assert "Tolak" in e.value.message and "Susu UHT" in e.value.message
        assert (await db.adjustments.find_one({"id": old["id"]}))["status"] == "submitted"
        assert await db.inventory_movements.count_documents({"ref_type": "adjustment"}) == 0
        assert (await inv.reject_adjustment(old["id"], user=A, reason="arah terbalik"))["status"] == "rejected"
    run(go())
