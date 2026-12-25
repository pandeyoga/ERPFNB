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

A = {"id": "u-a", "email": "a@contoh.com", "full_name": "A", "outlet_ids": ["*"], "role_ids": ["r-h"], "permissions": ["*"],
     "status": "active"}
B = {**A, "id": "u-b", "email": "b@contoh.com", "full_name": "B"}      # orang kedua (pengesah opname, penerima kiriman)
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
        # izin menyetujui dinilai server dari peran (SEC-4), bukan dari dict pengguna
        await mdb.roles.insert_one({"id": "r-h", "code": "UJI_H", "permissions": ["*"], "deleted_at": None})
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
    r = await inv.submit_opname(s["id"], user=A, confirmed_item_ids=list(counts) if confirm else [])
    if r["status"] == "awaiting_approval":                                  # di atas batas (M-187) → disahkan orang lain
        from services._inventory.opname_approval import approve_opname
        r = await approve_opname(s["id"], user=B)
    return r


def _row(rows, item, outlet="o1"):
    return next(r for r in rows if r["item_id"] == item and r["outlet_id"] == outlet)


# ───────────────────────────── M-182: pemakaian = selisih bersih opname/penyesuaian ─────────────────────────────

def test_m182_koreksi_salah_ketik_opname_bukan_pemakaian(db):
    """Stok 44,5 salah ketik 445 (+400,5) lalu dibetulkan (−400,5): batas minimum tetap dari pemakaian nyata (−60)."""
    from services import inventory_matrix_service as ims

    async def go():
        await _receive("o1", "susu", 104.5, 20_000, days=10)
        await _count("o1", {"susu": 44.5})                                  # selisih −60 = pemakaian sejak opname lalu
        before = _row((await ims.stock_check(outlet_ids=["o1"]))["items"], "susu")
        assert before["par_level"] == pytest.approx(60 / 30 * 7, abs=0.01) and before["par_source"] == "computed"
        await _count("o1", {"susu": 445})
        await _count("o1", {"susu": 44.5})
        after = _row((await ims.stock_check(outlet_ids=["o1"]))["items"], "susu")
        assert after["par_level"] == before["par_level"]
        low = await ims.low_stock(outlet_ids=["o1"])
        assert "susu" not in {r["item_id"] for r in low["items"]}           # dulu: par 107, saran beli 63 liter
    run(go())


def test_m182_transfer_batal_dan_retur_vendor_bukan_pemakaian(db):
    from services import inventory_matrix_service as ims
    from services import inventory_service as inv
    from services._inventory import movement_types as MT

    async def go():
        await _receive("o1", "beras", 100, 12_000)
        t = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2",
                                       "lines": [{"item_id": "beras", "qty": 60}]}, user=A)
        await inv.send_transfer(t["id"], user=A)
        await inv.cancel_transfer(t["id"], user=A, reason="salah toko")
        await _move(MT.RETURN_TO_VENDOR, "o1", "beras", -10, cost=12_000)
        assert _row((await ims.stock_check(outlet_ids=["o1"]))["items"], "beras")["par_level"] == 0
        await _move(MT.ISSUE, "o1", "beras", -30)
        t2 = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2",
                                        "lines": [{"item_id": "beras", "qty": 15}]}, user=A)
        await inv.send_transfer(t2["id"], user=A)
        await inv.receive_transfer(t2["id"], user=B)
        rows = (await ims.stock_check())["items"]
        assert _row(rows, "beras", "o1")["par_level"] == pytest.approx(45 / 30 * 7, abs=0.01)
        assert _row(rows, "beras", "o2")["par_level"] == 0                  # penerima transfer: bukan pemakaian
    run(go())


# ───────────────────────────── M-172: hitungan atas semua baris ─────────────────────────────

def test_m172_stok_menipis_menghitung_semua_baris(db):
    from services import inventory_matrix_service as ims
    from services.ai_domain import outlet_hr
    from services.ai_executive_qa_service import _tool_get_low_stock_count

    async def go():
        await db.items.insert_many([{"id": f"x{n:03d}", "code": f"X{n:03d}", "name": f"Barang {n:03d}",
                                     "unit_default": "pcs", "active": True, "deleted_at": None} for n in range(600)])
        await _receive("o1", "bawang", 25.5, 30_000)                        # di bawah batas 33,02, tidak habis
        res = await ims.low_stock()
        # o1: 602 habis + 1 rendah; o2: 603 habis (dulu daftar berhenti di 200 baris / 500 barang)
        assert (res["total_below"], res["critical"], res["low"]) == (1206, 1205, 1)
        assert len(res["items"]) == 1206 and sum(1 for r in res["items"] if r["severity"] == "low") == 1
        assert {o["outlet_id"]: (o["total"], o["critical"], o["low"]) for o in res["by_outlet"]} == \
            {"o1": (603, 602, 1), "o2": (603, 603, 0)}
        few = await ims.low_stock(limit=8)
        assert len(few["items"]) == 8 and (few["total_below"], few["critical"], few["low"]) == (1206, 1205, 1)
        assert (await _tool_get_low_stock_count({}, user=A))["critical_count"] == 1205
        brief = await outlet_hr.outlet_briefing(A)
        assert {r["outlet_id"]: [p for p in r["perhatian"] if "di bawah par" in p] for r in brief["rows"]} == \
            {"o1": ["603 item di bawah par"], "o2": ["603 item di bawah par"]}
    run(go())


def test_m172_pengingat_otomatis_menulis_jumlah_sebenarnya(db, monkeypatch):
    from services._scheduler import jobs
    sent = []

    async def fake(msg):
        sent.append(msg)
    monkeypatch.setattr(jobs, "_notify_ops", fake)

    async def go():
        await db.items.insert_many([{"id": f"x{n:03d}", "code": f"X{n:03d}", "name": f"Barang {n:03d}",
                                     "unit_default": "pcs", "active": True, "deleted_at": None} for n in range(150)])
        await jobs.job_low_stock_digest()
    run(go())
    assert "306 item" in sent[0] and "306 habis" in sent[0]


def test_m172_saran_beli_dari_semua_baris_dan_tidak_dibulatkan_lebih(db):
    from services.ai_purchasing import restock

    async def go():
        await db.items.insert_many([{"id": f"x{n:03d}", "code": f"X{n:03d}", "name": f"Barang {n:03d}", "par_level": 3,
                                     "unit_default": "pcs", "active": True, "deleted_at": None} for n in range(150)])
        res = await restock.suggest(A)
        assert res["ringkasan"]["item_di_bawah_par"] == 301                 # 150 × 2 toko + bawang o1 (dulu 200)
        lines = {ln["item_id"]: ln["qty"] for p in res["pr_drafts"] if p["outlet_id"] == "o1" for ln in p["lines"]}
        assert lines["x000"] == 3 and lines["bawang"] == 34                 # kurang 3 → 3 (dulu 4); 33,02 → 34
    run(go())


# ───────────────────────────── M-173 / M-174: cek stok toko ─────────────────────────────

def test_m173_m174_cek_stok_memakai_batas_yang_sama_dan_menampilkan_barang_habis(db):
    from services import inventory_matrix_service as ims

    async def go():
        await _receive("o1", "bawang", 25.5, 30_000)
        await _receive("o1", "beras", 4, 15_000)
        res = await ims.stock_check(outlet_ids=["o1"])
        rows = res["items"]
        assert [(r["item_id"], r["qty"], r["status"]) for r in rows] == \
            [("susu", 0, "critical"), ("bawang", 25.5, "low"), ("beras", 4, "ok")]      # yang habis paling atas
        assert _row(rows, "bawang")["par_level"] == 33.02 and _row(rows, "susu")["unit"] == "liter"
        assert res["summary"] == {"items": 3, "critical": 1, "low": 1, "total_value": 825_000}
        low = await ims.low_stock(outlet_ids=["o1"])
        assert {(r["item_id"], r["severity"]) for r in low["items"]} == \
            {(r["item_id"], r["status"]) for r in rows if r["status"] != "ok"}
        assert (low["critical"], low["low"]) == (res["summary"]["critical"], res["summary"]["low"])
    run(go())


def test_m174_saringan_cari_halaman_dan_barang_nonaktif_yang_masih_ada_stoknya(db):
    from services import inventory_matrix_service as ims
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "beras", 10, 15_000)
        await _receive("o1", "susu", 2, 20_000)
        await db.items.update_one({"id": "susu"}, {"$set": {"active": False}})
        res = await ims.stock_check(outlet_ids=["o1"])
        susu = _row(res["items"], "susu")
        assert (susu["status"], susu["qty"], susu["total_value"]) == ("inactive", 2, 40_000)    # nilainya tetap dihitung
        assert res["summary"]["total_value"] == (await inv.valuation(outlet_id="o1"))["total_value"] == 190_000
        below = await ims.stock_check(outlet_ids=["o1"], status="below")
        assert [r["item_id"] for r in below["items"]] == ["bawang"] and below["total"] == 1
        found = await ims.stock_check(outlet_ids=["o1"], search="bera")
        assert [r["item_id"] for r in found["items"]] == ["beras"] and found["summary"]["items"] == 3
        p2 = await ims.stock_check(outlet_ids=["o1"], page=2, per_page=2)
        assert len(p2["items"]) == 1 and p2["total"] == 3
    run(go())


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


# ───────────────────────────── M-189: hitungan opname yang menyimpang jauh ─────────────────────────────

def test_m189_salah_letak_koma_harus_dikonfirmasi_per_barang(db):
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "beras", 20.9, 59_000)
        await _receive("o1", "susu", 10, 20_000)
        s = await inv.start_opname({"outlet_id": "o1"}, user=A)
        await inv.update_opname_lines(s["id"], [{"item_id": "beras", "counted_qty": 209},
                                                {"item_id": "susu", "counted_qty": 9}], user=A)
        pv = await inv.opname_submit_preview(s["id"])
        assert (pv["counted_items"], pv["total_items"]) == (2, 2)
        assert [(x["item_id"], x["system_qty"], x["counted_qty"], x["variance"], x["variance_value"])
                for x in pv["large"]] == [("beras", 20.9, 209, 188.1, 11_097_900)]
        assert (pv["gain_value"], pv["loss_value"], pv["net_value"]) == (11_097_900, 20_000, 11_077_900)
        for confirmed in ((), ("susu",)):
            with pytest.raises(ConflictError) as e:
                await inv.submit_opname(s["id"], user=A, confirmed_item_ids=confirmed)
            assert e.value.code == "OPNAME_LARGE_VARIANCE" and "Beras" in e.value.message and "209" in e.value.message
        assert (await inv.get_opname(s["id"]))["status"] == "in_progress"           # belum dibukukan, bisa dibetulkan
        assert await db.inventory_movements.count_documents({"ref_type": "opname"}) == 0
        done = await inv.submit_opname(s["id"], user=A, confirmed_item_ids=["beras"])   # memang benar → tidak dihalangi
        assert done["status"] == "awaiting_approval" and done["total_variance_value"] == 11_077_900   # di atas batas (M-187)
        ln = {x["item_id"]: x for x in done["lines"]}
        assert ln["beras"]["variance_confirmed_by"] == "u-a" and "variance_confirmed_by" not in ln["susu"]
    run(go())


def test_m189_selisih_dibandingkan_dengan_stok_saat_diajukan(db):
    """Barang masuk 100 kg selama hitung sudah ada di stok: hitungan 120 wajar walau stok sistem saat mulai 20."""
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "beras", 20, 15_000)
        s = await inv.start_opname({"outlet_id": "o1"}, user=A)
        await _receive("o1", "beras", 100, 15_000, ref="t2")
        await inv.update_opname_lines(s["id"], [{"item_id": "beras", "counted_qty": 119}], user=A)
        pv = await inv.opname_submit_preview(s["id"])
        assert pv["large"] == [] and pv["net_value"] == -15_000
        assert (await inv.submit_opname(s["id"], user=A))["total_variance_value"] == -15_000
    run(go())


@pytest.mark.parametrize("system,counted,cost,large", [
    (44.5, 445, 24_456, True),      # koma hilang
    (44.5, 4.45, 24_456, True),     # koma tergeser ke kiri
    (10, 100, 500, False),          # 10 kali, tetapi nilainya hanya Rp 45.000
    (10, 100, 0, True),             # harga belum diketahui → nilai tidak bisa dinilai kecil
    (10, 9, 5_000_000, False),      # mahal tetapi selisihnya kecil
    (10, 4, 200_000, True),         # berkurang 60% dan Rp 1,2 jt
    (10, 4, 50_000, False),         # berkurang 60%, Rp 300.000 → pemakaian wajar
    (10, 0, 30_000, False),         # habis, Rp 300.000 → wajar
    (0, 5, 20_000, False),          # barang ditemukan, nilai kecil
    (0, 100, 20_000, True),
    (10, 10, 20_000, False),
])
def test_m189_aturan_selisih_besar(system, counted, cost, large):
    from services._inventory import opname_check
    assert opname_check.is_large(system, counted, cost) is large


def test_m189_hitungan_bisa_dikosongkan_lagi(db):
    from services import inventory_service as inv

    async def go():
        await _receive("o1", "beras", 20, 15_000)
        s = await inv.start_opname({"outlet_id": "o1"}, user=A)
        await inv.update_opname_lines(s["id"], [{"item_id": "beras", "counted_qty": 200}], user=A)
        r = await inv.update_opname_lines(s["id"], [{"item_id": "beras", "notes": "cek lagi"}], user=A)
        assert r["counted_items"] == 1                                              # hanya catatan → hitungan tetap
        r = await inv.update_opname_lines(s["id"], [{"item_id": "beras", "counted_qty": None}], user=A)
        assert r["counted_items"] == 0 and r["lines"][0]["variance"] == 0 and r["total_variance_value"] == 0
    run(go())


# ───────────────────────────── route ─────────────────────────────

def _client(app_user):
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from core import security
    from core.exceptions import error_envelope
    from routers import inventory
    app = FastAPI()
    app.include_router(inventory.router)

    @app.exception_handler(AuroraException)
    async def _err(_: Request, e: AuroraException):
        return JSONResponse(error_envelope(e.code, e.message, e.field), status_code=e.status_code)
    app.dependency_overrides[security.current_user] = lambda: app_user
    return TestClient(app)


def test_route_cek_stok_dan_pengajuan_opname(db):
    from services import inventory_service as inv

    async def prep():
        await db.roles.insert_one({"id": "r-gudang", "code": "gudang", "name": "Gudang", "deleted_at": None, "permissions": [
            "inventory.balance.read", "inventory.opname.submit", "inventory.adjustment.create"]})
        await _receive("o1", "beras", 20.9, 59_000)
        s = await inv.start_opname({"outlet_id": "o1"}, user=A)
        await inv.update_opname_lines(s["id"], [{"item_id": "beras", "counted_qty": 209}], user=A)
        return s["id"]
    sid = run(prep())
    c = _client({**A, "role_ids": ["r-gudang"]})
    r = c.get("/api/inventory/stock-check", params={"outlet_id": "o1"}).json()
    assert r["meta"]["summary"]["critical"] == 2 and r["meta"]["total"] == 3 and r["data"][0]["status"] == "critical"
    low = c.get("/api/inventory/low-stock").json()["data"]
    assert low["critical"] + low["low"] == low["total_below"] == len(low["items"])
    assert c.get(f"/api/inventory/opname/{sid}/submit-preview").json()["data"]["large"][0]["item_id"] == "beras"
    bad = c.post(f"/api/inventory/opname/{sid}/submit")
    assert bad.status_code == 409 and bad.json()["errors"][0]["code"] == "OPNAME_LARGE_VARIANCE"
    ok = c.post(f"/api/inventory/opname/{sid}/submit", json={"confirmed_item_ids": ["beras"]})
    assert ok.status_code == 200 and ok.json()["data"]["status"] == "awaiting_approval"      # Rp 11 juta
    bad = c.post("/api/inventory/adjustments", json={"outlet_id": "o1", "reason": "waste",
                                                     "lines": [{"item_id": "beras", "qty_delta": 3}]})
    assert bad.status_code == 400 and bad.json()["errors"][0]["field"] == "qty_delta"
