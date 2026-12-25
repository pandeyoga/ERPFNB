"""P1-3 valuasi persediaan + sisi inventory P1-17 (audit data 2026-12-12). Tanpa jaringan/DB nyata (mongomock).

Temuan: L-15 (E-21, E-22; A2-03 E3/E8, A2-04 E9), L-16 (E-23, R4-28; A2-07), L-40 (E-43; A2-09), L-34 (A2-15),
L-35 (R2-15 transfer in-transit), S-21 (R6-03 PATCH master), L-39/A2-12 (opname).
Keputusan pemilik: metode biaya = rata-rata tertimbang bergerak per (toko, item).

Gaya kontrak: data dibuat lewat produsen asli (`seed_production`, `procurement_service.create_po/send_po/post_gr`,
`inventory_service.*`, `_inventory.valuation.record_movements`), lalu konsumen (valuasi, matrix, Excel, eksekutif, HPP
resep, rekonsiliasi stok vs GL) harus menampilkan angka yang sama.
"""
import asyncio
import re
import secrets
from pathlib import Path

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import AuroraException, ConflictError, ValidationError
from tests.race import race, yield_db_ops

A = {"id": "u-a", "email": "a@contoh.com", "full_name": "A", "outlet_ids": ["*"], "role_ids": [], "permissions": ["*"],
     "status": "active"}
B = {**A, "id": "u-b", "email": "b@contoh.com", "full_name": "B"}   # penyetuju langkah 1 (SoD: bukan pembuat)
C = {**A, "id": "u-c", "email": "c@contoh.com", "full_name": "C"}   # penyetuju langkah 2 (SoD: bukan penyetuju 1)
TODAY = "2026-12-05"


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1_inventory"]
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
        for c in ("PO", "GR", "OPN", "PR", "TRF", "ADJ"):
            if not await mdb.number_series.find_one({"code": c}):
                await mdb.number_series.insert_one({"id": "ns-" + c, "code": c, "format": c + "-{0000}", "padding": 4,
                                                    "current_value": 0, "reset": "never", "deleted_at": None})
        for o in ("o1", "o2", "o3"):
            await mdb.outlets.insert_one({"id": o, "code": o.upper(), "name": f"Toko {o}", "active": True,
                                          "deleted_at": None})
        await mdb.vendors.insert_one({"id": "v1", "code": "V1", "name": "PT Pemasok", "active": True, "deleted_at": None})
        await mdb.items.insert_many([
            {"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True, "deleted_at": None},
            {"id": "gula", "code": "GUL", "name": "Gula", "unit_default": "kg", "active": True, "deleted_at": None},
            {"id": "telur", "code": "TLR", "name": "Telur", "unit_default": "pcs", "active": True, "deleted_at": None,
             "conversion_units": [{"unit": "tray", "factor": 30}]},
        ])
    run(seed())
    return mdb


async def _receive(outlet, item, qty, cost, *, date=TODAY):
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements
    return (await record_movements([{"outlet_id": outlet, "item_id": item, "movement_type": MT.RECEIPT,
                                     "movement_date": date, "qty": qty, "total_cost": qty * cost,
                                     "ref_type": "test", "ref_id": "t"}]))[0]


async def _bal(db, outlet, item):
    return await db.inventory_cost_balances.find_one({"id": f"{outlet}:{item}"})


async def _ledger(db, outlet, item):
    q = v = 0.0
    async for m in db.inventory_movements.find({"outlet_id": outlet, "item_id": item, "deleted_at": None}):
        q += m["qty"]
        v += m["total_cost"]
    return round(q, 6), round(v, 2)


# ───────────────────────────── L-15: satu fungsi biaya ─────────────────────────────

def test_l15_rata_rata_tertimbang_bergerak(db):
    """L-15 / E-21: masuk 10 @10.000 + 10 @12.000 → rata-rata 11.000; keluar 5 dinilai 11.000 (bukan biaya terakhir);
    nilai = Σ total_cost = qty × rata-rata = saldo biaya."""
    from services import inventory_service as inv
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements, unit_cost

    async def go():
        await _receive("o1", "beras", 10, 10_000)
        await _receive("o1", "beras", 10, 12_000)
        assert await unit_cost("o1", "beras") == 11_000
        out = await record_movements([{"outlet_id": "o1", "item_id": "beras", "movement_type": MT.ISSUE,
                                       "movement_date": TODAY, "qty": -5, "unit_cost": 1, "total_cost": -5}])
        assert out[0]["unit_cost"] == 11_000 and out[0]["total_cost"] == -55_000      # harga klien diabaikan
        rows, _ = await inv.stock_balance(outlet_id="o1")
        r = next(x for x in rows if x["item_id"] == "beras")
        assert (r["qty"], r["total_value"], r["avg_cost"], r["unit"]) == (15, 165_000, 11_000, "kg")
        b = await _bal(db, "o1", "beras")
        assert (b["qty"], b["value"]) == (15, 165_000) == await _ledger(db, "o1", "beras")
        val = await inv.valuation(outlet_id="o1")
        assert val["total_value"] == 165_000 and val["method"] == "moving_weighted_average"
        # keluar habis → nilai tepat 0 (tanpa sisa pembulatan)
        await record_movements([{"outlet_id": "o1", "item_id": "beras", "movement_type": MT.ISSUE,
                                 "movement_date": TODAY, "qty": -15}])
        assert (await _bal(db, "o1", "beras"))["value"] == 0 and await unit_cost("o1", "beras") == 11_000
    run(go())


def test_e3_e8_adjustment_rp1_atau_rp0_tidak_menjatuhkan_nilai(db):
    """A2-03 E3/E8: dulu adjustment +0,01 @Rp1 (atau +1 @Rp0 harga default UI) membuat nilai item = qty × Rp1 / 0.
    Sekarang harga klien diabaikan: baris dinilai rata-rata toko, nilai naik tepat qty × rata-rata, dan berjurnal."""
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "beras", 10, 20_000)
        a1 = await inv.create_adjustment({"outlet_id": "o1", "reason": "correction", "adjustment_date": TODAY,
                                          "lines": [{"item_id": "beras", "qty_delta": 0.01, "unit_cost": 1}]},
                                         user=A, auto_approve=True)
        a2 = await inv.create_adjustment({"outlet_id": "o1", "reason": "correction", "adjustment_date": TODAY,
                                          "lines": [{"item_id": "beras", "qty_delta": 1, "unit_cost": 0}]},
                                         user=A, auto_approve=True)
        val = await inv.valuation(outlet_id="o1")
        assert val["total_value"] == pytest.approx(200_000 + 0.01 * 20_000 + 20_000)
        rows, _ = await inv.stock_balance(outlet_id="o1")
        assert rows[0]["avg_cost"] == 20_000
        for a in (a1, a2):
            assert a["journal_entry_id"] and a["posted_at"]
        je = await db.journal_entries.find_one({"id": a2["journal_entry_id"]})
        assert sum(ln["dr"] for ln in je["lines"]) == 20_000
    run(go())


def test_e9_adjustment_netting_tier2_dan_jurnal_rugi(db):
    """A2-04 E9: baris −5 kg @200.000 & +5 kg @200.000 (nilai bersih 0) dulu Tier 1 dan JE Σdr = 0 (rugi 1 jt lenyap).
    Sekarang tier memakai Σ|nilai baris| (2 jt → Tier 2, 2 langkah) dan JE per arah mencatat Dr rugi 1.000.000."""
    from services import approval_service, gl_mapping
    from services import inventory_service as inv
    from services._approval.workflow import seed_defaults

    async def go():
        await seed_defaults()
        # izin penyetuju diturunkan dari peran (core.security.get_user_permissions) — peran bawaan seed produksi
        role = (await db.roles.find_one({"code": "SUPER_ADMIN"}))["id"]
        b, c = {**B, "role_ids": [role]}, {**C, "role_ids": [role]}
        await _receive("o1", "beras", 10, 200_000)
        await _receive("o1", "gula", 10, 200_000)
        adj = await inv.create_adjustment({"outlet_id": "o1", "reason": "correction", "adjustment_date": TODAY, "lines": [
            {"item_id": "beras", "qty_delta": -5, "unit_cost": 200_000},
            {"item_id": "gula", "qty_delta": 5, "unit_cost": 200_000}]}, user=A)
        assert adj["total_value"] == 2_000_000 and adj["net_value"] == 0
        st = await approval_service.evaluate("stock_adjustment", adj)
        assert st["tier"]["label"].startswith("Tier 2") and len(st["steps"]) == 2
        await inv.approve_adjustment(adj["id"], user=b)
        done = await inv.approve_adjustment(adj["id"], user=c)
        assert done["status"] == "approved" and done["journal_entry_id"]
        je = await db.journal_entries.find_one({"id": done["journal_entry_id"]})
        loss = await gl_mapping.resolve("loss_breakage")
        assert sum(ln["dr"] for ln in je["lines"] if ln["coa_id"] == loss) == 1_000_000
        assert sum(ln["dr"] for ln in je["lines"]) == sum(ln["cr"] for ln in je["lines"]) == 2_000_000
        # mutasi stok sekali saja & tertaut jurnal
        mv = [m async for m in db.inventory_movements.find({"ref_type": "adjustment", "ref_id": adj["id"]})]
        assert len(mv) == 2 and all(m["journal_entry_id"] == je["id"] for m in mv)
    run(go())


def test_l15_satu_angka_valuasi_matrix_excel_eksekutif_hpp(db):
    """L-15 (A2-03 "nilai yang sama di /valuation, matrix dan Excel"; E-21 eksekutif tanpa filter >1 toko; HPP resep
    dari rata-rata GR 90 hari): semua konsumen memanggil satu fungsi."""
    from services import inventory_matrix_service, inventory_service as inv, menu_recipe_service
    from services.reports_excel_inventory_service import (generate_inventory_valuation_excel,
                                                          generate_stock_balance_excel)

    def total_of(wb, label_col, value_col):
        for row in wb.active.iter_rows(values_only=True):
            if len(row) > value_col and row[label_col] == "TOTAL":
                return round(float(row[value_col]), 2)
        return 0.0

    async def go():
        await _receive("o1", "beras", 10, 10_000)
        await _receive("o1", "beras", 10, 13_000)
        await _receive("o1", "beras", 0.5, 1)          # mutasi Rp kecil: tidak boleh menjatuhkan nilai
        await _receive("o2", "gula", 4, 15_000)
        await _receive("o3", "gula", 100, 15_000)
        want = round(230_000.5 + 60_000, 2)
        val = await inv.valuation(outlet_ids=["o1", "o2"])
        mx = await inventory_matrix_service.stock_balance_matrix(outlet_ids=["o1", "o2"])
        xl = total_of(await generate_stock_balance_excel(outlet_ids=["o1", "o2"]), 4, 7)
        xv = total_of(await generate_inventory_valuation_excel(outlet_ids=["o1", "o2"]), 0, 3)
        assert val["total_value"] == mx["totals"]["grand_total_value"] == xl == xv == want
        cell = next(c for r in mx["rows"] if r["item_id"] == "beras" for c in r["cells"] if c["outlet_id"] == "o1")
        assert cell["last_unit_cost"] == pytest.approx(230_000.5 / 20.5, abs=0.01)
        # eksekutif: lingkup >1 toko tidak lagi = seluruh grup (o3 tidak ikut)
        assert (await inv.valuation(outlet_ids=["o1", "o2"]))["total_value"] != (await inv.valuation())["total_value"]
        # HPP resep: rata-rata persediaan per satuan dasar
        costs = await menu_recipe_service.item_costs(["beras"])
        assert costs["beras"]["source"] == "rata-rata persediaan" and costs["beras"]["unit"] == "kg"
        assert costs["beras"]["cost"] == pytest.approx(230_000.5 / 20.5, abs=0.01)
    run(go())


def test_executive_nilai_persediaan_sesuai_lingkup_toko(db, monkeypatch):
    """E-21 / A2-03: executive_service memanggil valuation() TANPA filter bila lingkup > 1 toko → nilai seluruh grup."""
    from services import executive_service, inventory_service as inv

    seen = {}
    real = inv.valuation

    async def spy(**kw):
        seen.update(kw)
        return await real(**kw)
    monkeypatch.setattr(inv, "valuation", spy)

    async def go():
        await _receive("o1", "beras", 1, 1_000)
        await _receive("o3", "beras", 5, 1_000)
        k = await executive_service.kpis(outlet_ids=["o1", "o2"])
        assert sorted(seen.get("outlet_ids") or []) == ["o1", "o2"]
        assert k["inventory_value"] == 1_000
    run(go())


def test_l15_saldo_biaya_atomik_saat_balapan(db, monkeypatch):
    """L-15 (P0-13 pola): penerimaan & pemakaian bersamaan memperbarui saldo biaya dengan update berversi — tidak ada
    pembaruan yang hilang; saldo biaya = buku besar mutasi (Σ qty, Σ total_cost)."""
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements

    async def go():
        await _receive("o1", "beras", 100, 10_000)
        yield_db_ops(monkeypatch)
        ins = [_receive("o1", "beras", 1, 10_000 + 1_000 * k) for k in range(8)]
        outs = [record_movements([{"outlet_id": "o1", "item_id": "beras", "movement_type": MT.ISSUE,
                                   "movement_date": TODAY, "qty": -3}]) for _ in range(8)]
        ok, errs = await race(*ins, *outs)
        assert not errs and len(ok) == 16
        b = await _bal(db, "o1", "beras")
        q, v = await _ledger(db, "o1", "beras")
        assert b["qty"] == q == 100 + 8 - 24
        assert b["value"] == pytest.approx(v, abs=0.05)
        assert b["version"] >= 17
    run(go())


# ───────────────────────────── L-16: satuan dasar ─────────────────────────────

async def _po_gr(unit, qty, unit_cost, *, item="beras", invoice="INV-1"):
    from services import procurement_service as ps
    po = await ps.create_po({"vendor_id": "v1", "outlet_id": "o1", "lines": [
        {"item_id": item, "item_name": item, "unit": unit, "qty": qty, "unit_cost": unit_cost}]}, user=A)
    po = await ps.send_po(po["id"], user=A)
    return await ps.post_gr({"po_id": po["id"], "vendor_id": "v1", "outlet_id": "o1", "receive_date": TODAY,
                             "invoice_no": invoice, "lines": [{"po_line_index": 0, "item_id": item, "qty_received": qty}]},
                            user=A)


def test_l16_gr_satuan_beda_dikonversi_ke_satuan_dasar(db):
    """L-16 / R4-28 (E-23, A2-07): GR 2.000 g @Rp50 untuk item kg → stok +2 kg @Rp50.000/kg (dulu +2.000 kg);
    GR 2 tray telur (1 tray = 30 pcs terdaftar) → +60 pcs. Jejak satuan input disimpan."""
    from services import inventory_service as inv

    async def go():
        gr = await _po_gr("g", 2000, 50)
        mv = await db.inventory_movements.find_one({"ref_type": "goods_receipt", "ref_id": gr["id"]})
        assert (mv["qty"], mv["unit"], mv["unit_cost"], mv["total_cost"]) == (2, "kg", 50_000, 100_000)
        assert (mv["qty_input"], mv["unit_input"], mv["unit_factor"]) == (2000, "g", 0.001)
        assert mv["movement_type"] == "receipt" and mv["journal_entry_id"] == gr["journal_entry_id"]
        gr2 = await _po_gr("tray", 2, 45_000, item="telur", invoice="INV-2")
        mv2 = await db.inventory_movements.find_one({"ref_type": "goods_receipt", "ref_id": gr2["id"]})
        assert (mv2["qty"], mv2["unit"], mv2["unit_cost"]) == (60, "pcs", 1_500)
        rows, _ = await inv.stock_balance(outlet_id="o1")
        assert {r["item_id"]: (r["qty"], r["unit"]) for r in rows} == {"beras": (2, "kg"), "telur": (60, "pcs")}
    run(go())


def test_l16_gr_satuan_tak_terkonversi_ditolak_tanpa_efek(db):
    """L-16: 'dus' untuk item kg tanpa konversi terdaftar → 400 sebelum jurnal/stok/hutang ditulis."""
    async def go():
        with pytest.raises(ValidationError) as ei:
            await _po_gr("dus", 3, 100_000)
        assert ei.value.field == "unit"
        assert await db.inventory_movements.count_documents({}) == 0
        assert await db.goods_receipts.count_documents({}) == 0
        assert await db.journal_entries.count_documents({"source_type": "goods_receipt"}) == 0
    run(go())


def test_l16_transfer_dan_adjustment_dalam_satuan_dasar(db):
    """L-16: baris transfer/adjustment dikonversi ke satuan dasar; satuan tak terkonversi ditolak."""
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "telur", 90, 1_500)
        t = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2", "transfer_date": TODAY,
                                       "lines": [{"item_id": "telur", "qty": 1, "unit": "tray"}]}, user=A)
        assert (t["lines"][0]["qty"], t["lines"][0]["unit"]) == (30, "pcs")
        with pytest.raises(ValidationError):
            await inv.create_adjustment({"outlet_id": "o1", "reason": "waste", "lines": [
                {"item_id": "beras", "qty_delta": -1, "unit": "dus"}]}, user=A)
    run(go())


# ───────────────────────────── L-35: transfer in-transit ─────────────────────────────

def test_l35_transfer_kirim_dalam_perjalanan_terima_dengan_selisih(db):
    """L-35 / R2-15: kirim → in_transit (stok asal turun, Dr transit / Cr persediaan pada rata-rata); terima 3 dari 4 →
    stok tujuan +3 @rata-rata asal, selisih 1 dicatat & dijurnal Dr loss_breakage; terima kedua kali → 409."""
    from services import gl_mapping, inventory_service as inv

    async def go():
        await _receive("o1", "beras", 10, 10_000)
        await _receive("o1", "beras", 10, 14_000)              # rata-rata 12.000
        t = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2", "transfer_date": TODAY,
                                       "lines": [{"item_id": "beras", "qty": 4, "unit_cost": 1}]}, user=A)
        t = await inv.send_transfer(t["id"], user=A)
        assert t["status"] == "in_transit" and t["total_value"] == 48_000
        assert (await _bal(db, "o1", "beras"))["value"] == 192_000
        with pytest.raises(ValidationError):                       # terima lebih dari kirim
            await inv.receive_transfer(t["id"], user=B, lines=[{"line_index": 0, "qty_received": 5}])
        r = await inv.receive_transfer(t["id"], user=B, lines=[{"line_index": 0, "qty_received": 3}], reason="pecah di jalan")
        ln = r["lines"][0]
        assert r["status"] == "received" and (ln["qty_received"], ln["qty_short"], ln["short_value"]) == (3, 1, 12_000)
        assert r["shortage_value"] == 12_000
        assert (await _bal(db, "o2", "beras"))["value"] == 36_000 and await _ledger(db, "o2", "beras") == (3, 36_000)
        je = await db.journal_entries.find_one({"id": r["journal_entry_receive_id"]})
        transit = await gl_mapping.resolve("inventory_in_transit")
        loss = await gl_mapping.resolve("loss_breakage")
        assert sum(x["cr"] for x in je["lines"] if x["coa_id"] == transit) == 48_000
        assert sum(x["dr"] for x in je["lines"] if x["coa_id"] == loss) == 12_000
        with pytest.raises(ConflictError):
            await inv.receive_transfer(t["id"], user=B)
    run(go())


def test_l35_batal_transfer_dalam_perjalanan_kembali_ke_asal(db):
    """L-35: batal in_transit → barang kembali ke toko asal pada nilai kirim (Dr persediaan / Cr transit); tanpa
    alasan → 400; transfer yang sudah batal tidak bisa diterima."""
    from services import gl_mapping, inventory_service as inv

    async def go():
        await _receive("o1", "gula", 5, 8_000)
        t = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2", "transfer_date": TODAY,
                                       "lines": [{"item_id": "gula", "qty": 5}]}, user=A)
        await inv.send_transfer(t["id"], user=A)
        assert await _ledger(db, "o1", "gula") == (0, 0)
        with pytest.raises(ValidationError):
            await inv.cancel_transfer(t["id"], user=A, reason="  ")
        c = await inv.cancel_transfer(t["id"], user=A, reason="Salah toko tujuan")
        assert c["status"] == "cancelled" and await _ledger(db, "o1", "gula") == (5, 40_000)
        transit = await gl_mapping.resolve("inventory_in_transit")
        net = 0.0
        async for je in db.journal_entries.find({"source_type": "transfer", "deleted_at": None}):
            net += sum(x["dr"] - x["cr"] for x in je["lines"] if x["coa_id"] == transit)
        assert net == 0
        with pytest.raises(ConflictError):
            await inv.receive_transfer(t["id"], user=B)
    run(go())


def test_l35_terima_transfer_bersamaan_hanya_sekali(db, monkeypatch):
    """L-35 / A2-02 pola: dua penerimaan bersamaan → satu sukses (klaim atomik), stok tujuan masuk sekali."""
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "beras", 10, 10_000)
        t = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2", "transfer_date": TODAY,
                                       "lines": [{"item_id": "beras", "qty": 2}]}, user=A)
        await inv.send_transfer(t["id"], user=A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(inv.receive_transfer(t["id"], user=B) for _ in range(4)))
        assert len(ok) == 1 and len(errs) == 3
        assert await _ledger(db, "o2", "beras") == (2, 20_000)
    run(go())


# ───────────────────────────── opname (A2-12) ─────────────────────────────

def test_opname_selisih_dinilai_rata_rata_saat_submit_dan_sekali(db, monkeypatch):
    """A2-12 / L-15: selisih opname dinilai rata-rata berjalan saat submit (bukan biaya snapshot/klien), JE per arah,
    submit bersamaan → sekali; hitungan negatif ditolak tanpa menulis."""
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "beras", 10, 10_000)
        s = await inv.start_opname({"outlet_id": "o1"}, user=A)
        assert s["lines"][0]["unit"] == "kg" and s["lines"][0]["unit_cost"] == 10_000
        await _receive("o1", "beras", 10, 20_000)               # rata-rata jadi 15.000 saat hitung berlangsung
        with pytest.raises(AuroraException):
            await inv.update_opname_lines(s["id"], [{"item_id": "beras", "counted_qty": -1}], user=A)
        await inv.update_opname_lines(s["id"], [{"item_id": "beras", "counted_qty": 18}], user=A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(inv.submit_opname(s["id"], user=A) for _ in range(3)))
        assert len(ok) == 1 and len(errs) == 2
        done = ok[0]
        assert done["variance_loss_value"] == 30_000 and done["total_variance_value"] == -30_000
        assert await _ledger(db, "o1", "beras") == (18, 270_000)
        mv = await db.inventory_movements.find_one({"ref_type": "opname", "ref_id": s["id"]})
        assert mv["movement_type"] == "opname_diff" and mv["journal_entry_id"] == done["journal_entry_id"]
    run(go())


# ───────────────────────────── L-40: kosakata movement_type ─────────────────────────────

_LIT = re.compile(r"""["']movement_type["']\s*:\s*["']([A-Za-z_]+)["']""")


def test_l40_literal_movement_type_di_kode_kanonis():
    """L-40 / E-43 (A2-09): setiap literal `"movement_type": "<x>"` di services/routers/seed memakai kosakata tunggal
    `services/_inventory/movement_types.MOVEMENT_TYPES` (nilai lama hanya di LEGACY_MAP modul itu)."""
    from services._inventory import movement_types as MT
    root = Path(__file__).resolve().parents[1]
    bad = []
    for sub in ("services", "routers", "seed", "core"):
        for p in (root / sub).rglob("*.py"):
            if p.name == "movement_types.py":
                continue
            for m in _LIT.finditer(p.read_text(encoding="utf-8")):
                if m.group(1) not in MT.MOVEMENT_TYPES:
                    bad.append(f"{p.relative_to(root)}: {m.group(1)}")
    assert not bad, bad


def test_l40_record_movements_menolak_jenis_tak_dikenal_dan_arah_salah(db):
    from services._inventory.valuation import record_movements

    async def go():
        with pytest.raises(ValidationError):
            await record_movements([{"outlet_id": "o1", "item_id": "beras", "movement_type": "teleport",
                                     "movement_date": TODAY, "qty": 1}])
        with pytest.raises(ValidationError):
            await record_movements([{"outlet_id": "o1", "item_id": "beras", "movement_type": "receipt",
                                     "movement_date": TODAY, "qty": -1, "total_cost": 100}])
        assert await db.inventory_movements.count_documents({}) == 0
    run(go())


def test_l40_migrasi_data_lama_idempoten(db):
    """L-40/L-15/L-35: migrasi startup memetakan jenis lama (sale/wastage/purchase_receive), mengisi total_cost bertanda,
    transfer `sent` → `in_transit`, membangun saldo biaya; dijalankan dua kali hasilnya sama."""
    from services import inventory_service as inv
    from services._inventory.valuation import migrate_inventory_ledger

    async def go():
        await db.inventory_movements.insert_many([
            {"id": "m1", "outlet_id": "o1", "item_id": "beras", "movement_type": "purchase_receive", "qty": 10,
             "unit_cost": 10_000, "total_value": 100_000, "movement_date": "2026-11-01", "deleted_at": None},
            {"id": "m2", "outlet_id": "o1", "item_id": "beras", "movement_type": "sale", "qty": -2,
             "unit_cost": 10_000, "movement_date": "2026-11-02", "deleted_at": None},
            {"id": "m3", "outlet_id": "o1", "item_id": "beras", "movement_type": "wastage", "qty": -1,
             "unit_cost": 10_000, "total_value": -10_000, "movement_date": "2026-11-03", "deleted_at": None}])
        await db.transfers.insert_one({"id": "t1", "status": "sent", "lines": [], "deleted_at": None})
        r1 = await migrate_inventory_ledger()
        assert r1["movement_type_normalized"] == 3 and r1["total_cost_filled"] == 3 and r1["transfers_in_transit"] == 1
        m = {d["id"]: d async for d in db.inventory_movements.find({})}
        assert (m["m1"]["movement_type"], m["m2"]["movement_type"], m["m3"]["movement_type"]) == \
            ("receipt", "issue", "adjustment")
        assert m["m3"]["reason"] == "waste" and m["m3"]["movement_type_legacy"] == "wastage"
        assert (m["m1"]["total_cost"], m["m2"]["total_cost"], m["m3"]["total_cost"]) == (100_000, -20_000, -10_000)
        assert (await db.transfers.find_one({"id": "t1"}))["status"] == "in_transit"
        assert (await _bal(db, "o1", "beras"))["value"] == 70_000
        usage = await inv.list_movements(outlet_ids=["o1"], movement_type="wastage")
        assert usage is not None
        r2 = await migrate_inventory_ledger()
        assert (r2["movement_type_normalized"], r2["total_cost_filled"], r2["transfers_in_transit"], r2["updated"],
                r2["created"], r2["zeroed"]) == (0, 0, 0, 0, 0, 0)
    run(go())


def test_l40_ai_waste_dan_rekonsiliasi_membaca_kosakata_kanonis(db):
    """L-40 / E-43: pembaca AI (waste) & rekonsiliasi stok vs GL melihat mutasi yang ditulis modul stok
    (dulu mencari `wastage/purchase_receive` yang tak pernah ditulis → 0)."""
    from services import inventory_service as inv
    from services.ai_domain import inventory as ai_inv
    from services.ai_finance import reconcile as rc

    async def go():
        await _po_gr("kg", 10, 20_000)
        await inv.create_adjustment({"outlet_id": "o1", "reason": "waste", "adjustment_date": TODAY,
                                     "lines": [{"item_id": "beras", "qty_delta": -2}]}, user=A, auto_approve=True)
        t = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2", "transfer_date": TODAY,
                                       "lines": [{"item_id": "beras", "qty": 1}]}, user=A)
        await inv.send_transfer(t["id"], user=A)
        w = await ai_inv.waste(A, days=3650)
        assert w["ringkasan"]["total_waste"] == 40_000 and w["ringkasan"]["total_pembelian"] == 200_000
        rec = await rc.inventory_vs_gl(A, as_of="2026-12-31")
        by = {r["outlet_id"]: r for r in rec["rows"]}
        assert by["o1"]["status"] == "cocok" and by["o1"]["nilai_kartu_stok"] == 140_000
        assert rec["ringkasan"]["mutasi_penyesuaian_tanpa_jurnal"] == 0
        assert rec["ringkasan"]["dalam_perjalanan_buku"] == 20_000 == rec["ringkasan"]["dalam_perjalanan_gl"]
    run(go())


# ───────────────────────────── S-21 / L-34: master item ─────────────────────────────

def test_s21_master_whitelist_gema_diabaikan_field_baru_ditolak(db):
    """S-21 / R6-03: form master mengirim ulang seluruh dokumen — field lama yang tidak berubah diabaikan (tidak
    ditulis), field tak dikenal yang berubah/baru → 400; field sistem (created_by, id) tidak pernah ditimpa."""
    from routers import master

    async def go():
        await db.items.update_one({"id": "beras"}, {"$set": {"legacy_flag": "x"}})
        doc = {k: v for k, v in (await db.items.find_one({"id": "beras"})).items() if k != "_id"}
        r = await master.update_entity("items", "beras", {**doc, "name": "Beras Premium", "created_by": "hacker",
                                                          "id": "lain"}, user=A)
        d = await db.items.find_one({"id": "beras"})
        assert d["name"] == "Beras Premium" and d.get("created_by") != "hacker" and d["id"] == "beras"
        with pytest.raises(ValidationError):
            await master.update_entity("items", "beras", {**doc, "legacy_flag": "y"}, user=A)
        with pytest.raises(ValidationError):
            await master.create_entity("items", {"code": "X1", "name": "X", "unit_default": "kg",
                                                 "approved_by": "u"}, user=A)
        ok = await master.create_entity("vendors", {"code": "V9", "name": "CV Baru", "npwp": "", "active": True},
                                        user=A)
        assert (await db.vendors.find_one({"code": "V9"}))["name"] == "CV Baru" and ok
    run(go())


def test_l34_satuan_item_tanpa_mutasi_boleh_diganti(db):
    """L-34: kunci satuan dasar hanya berlaku bila item sudah bermutasi; item baru boleh dikoreksi & dihapus."""
    from routers import master

    async def go():
        await master.update_entity("items", "gula", {"unit_default": "g"}, user=A)
        assert (await db.items.find_one({"id": "gula"}))["unit_default"] == "g"
        await master.delete_entity("items", "gula", user=A)
        await _receive("o1", "beras", 1, 1_000)
        with pytest.raises(AuroraException):
            await master.update_entity("items", "beras", {"unit_default": "g"}, user=A)
        await master.update_entity("items", "beras", {"unit_default": "KG"}, user=A)   # sama (beda huruf) → boleh
    run(go())


# ───────────────────────────── atomik (core/tx.py) ─────────────────────────────

@pytest.mark.parametrize("supports_tx", [True, False], ids=["replica_set", "standalone"])
def test_l35_kirim_transfer_galat_jurnal_tidak_meninggalkan_setengah_jadi(monkeypatch, supports_tx):
    """L-35 / L-15: galat saat posting jurnal kirim transfer → tidak ada mutasi, saldo biaya kembali, status draft
    (klaim dilepas); replica set = transaksi dibatalkan, standalone = kompensasi `reverse_movements`. Retry berhasil."""
    from core import tx
    from tests.fake_tx import TxDb

    fake = TxDb(mongomock_motor.AsyncMongoMockClient()["p1_inventory_tx"], supports_tx=supports_tx)
    monkeypatch.setattr(core_db, "_db", fake)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.setattr(tx, "_warned", False)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping, inventory_service as inv
    gl_mapping.invalidate_cache()

    async def go():
        from seed import seed_production as sp
        await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        await fake.number_series.insert_one({"id": "ns-TRF", "code": "TRF", "format": "TRF-{0000}", "padding": 4,
                                             "current_value": 0, "reset": "never", "deleted_at": None})
        await fake.items.insert_one({"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg",
                                     "active": True, "deleted_at": None})
        await _receive("o1", "beras", 10, 10_000)
        t = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2", "transfer_date": TODAY,
                                       "lines": [{"item_id": "beras", "qty": 4}]}, user=A)
        fake.fail_on("journal_entries", "insert_one", RuntimeError("galat disuntik saat jurnal kirim"))
        with pytest.raises(RuntimeError):
            await inv.send_transfer(t["id"], user=A)
        assert (await fake.transfers.find_one({"id": t["id"]}))["status"] == "draft"
        assert await fake.inventory_movements.count_documents({"ref_type": "transfer"}) == 0
        b = await fake.inventory_cost_balances.find_one({"id": "o1:beras"})
        assert (b["qty"], b["value"]) == (10, 100_000)
        ok = await inv.send_transfer(t["id"], user=A)
        assert ok["status"] == "in_transit" and ok["journal_entry_send_id"]
        b = await fake.inventory_cost_balances.find_one({"id": "o1:beras"})
        assert (b["qty"], b["value"]) == (6, 60_000)
    run(go())
