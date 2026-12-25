"""Keputusan pemilik 2026-12-25, paket D — barang datang (M-160), pesanan tanpa harga (M-126), anggaran toko (M-082).

Tanpa jaringan. Dokumen dibuat lewat route/fungsi produsen yang asli, dengan peran bawaan instalasi produksi."""
import asyncio
from datetime import timedelta

import mongomock_motor
import pytest

from core import db as core_db
from core.clock import today_local
from tests.test_p3_journal_asset_controls import call
from tests.test_uat_c_2 import _add_user, _setup

PR, PO, GR, UP = "/api/procurement/prs", "/api/procurement/pos", "/api/procurement/grs", "/api/outlet/urgent-purchase"


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["keputusan_d"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


async def siap(db, *, anggaran: dict | None = None) -> dict:
    """Instalasi produksi + 2 toko + satu orang per peran; staf toko/gudang hanya berlingkup Toko Uji (o-1)."""
    u = await _setup(db)
    await db.outlets.insert_one({"id": "o-2", "code": "TK2", "name": "Toko Dua", "status": "active", "active": True, "deleted_at": None})
    await db.items.insert_one({"id": "it-2", "code": "SSU", "name": "Susu", "unit_default": "liter", "active": True, "deleted_at": None})
    await db.items.update_one({"id": "it-1"}, {"$set": {"conversion_units": [{"unit": "karung", "factor": 25}]}})
    for key, code, oid in (("dapur", "KITCHEN_STAFF", "o-1"), ("mgr", "OUTLET_MANAGER", "o-1"), ("mgr2", "OUTLET_MANAGER", "o-2"),
                           ("gudang", "INVENTORY_STAFF", "o-1"), ("kagud", "INVENTORY_MANAGER", "o-1")):
        u[key] = await _add_user(db, key, await db.roles.find_one({"code": code, "deleted_at": None}))
        await db.users.update_one({"id": u[key]["id"]}, {"$set": {"outlet_ids": [oid]}})
        u[key]["outlet_ids"] = [oid]
    if anggaran is not None:
        await pasang_anggaran(**anggaran)
    return u


async def pasang_anggaran(outlet="o-1", **kw) -> dict:
    """Anggaran bulan ini untuk satu toko, lewat fungsi layar Alokasi."""
    from models.outlet_budget import month_key, month_range
    from services import outlet_budget_service
    awal, akhir = month_range(today_local())
    return await outlet_budget_service.set_budget({"outlet_id": outlet, "period_type": "monthly", "period_key": month_key(awal),
                                                   "period_start": awal.isoformat(), "period_end": akhir.isoformat(), **kw}, user={"id": "u-exec"})


def hari(n: int = 0) -> str:
    return (today_local() + timedelta(days=n)).isoformat()


def baris(qty, **kw) -> dict:
    return {"item_id": "it-1", "item_name": "Beras", "qty": qty, "unit": "kg", **kw}


def pesan(r) -> str:
    return r.json()["errors"][0]["message"]


async def ok(app, method, path, body=None, *, user):
    r = await call(app, method, path, body, user=user)
    assert r.status_code == 200, (method, path, user["id"], r.text)
    return r.json()["data"]


# ───────────────────────────── M-160 ─────────────────────────────

TUNGGU = "/api/procurement/receivable-pos"


async def po_datang(app, u, *, outlet="o-1", qty=10, harga=12_000, kirim=True) -> dict:
    """PO sungguhan: dibuat staf pembelian, disetujui, lalu dikirim ke supplier."""
    po = await ok(app, "POST", PO, {"vendor_id": "v-1", "outlet_id": outlet, "expected_delivery_date": hari(),
                                    "payment_terms_days": 14, "lines": [baris(qty, unit_cost=harga)]}, user=u["staff"])
    if kirim:
        await ok(app, "POST", f"{PO}/{po['id']}/submit", user=u["staff"])
        await ok(app, "POST", f"{PO}/{po['id']}/approve", {}, user=u["pm"])
        await ok(app, "POST", f"{PO}/{po['id']}/send", user=u["pm"])
    return po


def terima(po, qty, *, inv, **kw) -> dict:
    return {"vendor_id": "v-1", "outlet_id": po["outlet_id"], "po_id": po["id"], "invoice_no": inv,
            "lines": [{"item_id": "it-1", "po_line_index": 0, "qty_received": qty, "unit": "kg", "unit_cost": kw.pop("harga", 12_000)}], **kw}


async def stok(db, outlet="o-1") -> float:
    return sum([m["qty"] async for m in db.inventory_movements.find({"item_id": "it-1", "outlet_id": outlet, "deleted_at": None})])


@pytest.mark.parametrize("siapa", ["gudang", "kagud", "mgr"])
def test_m160_penerima_di_lokasi_mencatat_barang_dari_po(app, db, siapa):
    async def go():
        u = await siap(db)
        draf = await po_datang(app, u, kirim=False)
        po, lain = await po_datang(app, u), await po_datang(app, u, outlet="o-2")
        daftar = await ok(app, "GET", TUNGGU, user=u[siapa])
        assert [(r["doc_no"], r["vendor_name"], r["outlet_name"], r["items"]) for r in daftar] == [
            (po["doc_no"], "Pemasok Uji", "Toko Uji", [{"name": "Beras", "qty": 10, "unit": "kg"}])], daftar
        assert not any("cost" in k or "total" in k for k in daftar[0])          # daftar tanpa nominal
        assert (await ok(app, "GET", f"{TUNGGU}?search=susu", user=u[siapa])) == []
        assert (await call(app, "GET", f"{TUNGGU}/{lain['id']}", user=u[siapa])).status_code == 404
        r = await call(app, "GET", f"{TUNGGU}/{draf['id']}", user=u[siapa])
        assert r.status_code == 409 and "belum disetujui" in pesan(r)
        gr = await ok(app, "POST", GR, terima(po, 4, inv="F-1", payment_terms_days=365), user=u[siapa])
        assert (gr["status"], gr["match_status"], gr["payment_terms_days"], gr["received_by"]) == ("posted", "matched", 14, u[siapa]["id"])
        assert await stok(db) == 4 and await db.ap_ledgers.count_documents({"gr_id": gr["id"], "status": "open"}) == 1
        sisa = await ok(app, "GET", f"{TUNGGU}/{po['id']}", user=u[siapa])
        assert (sisa["status"], sisa["lines"][0]["qty_remaining"]) == ("partial", 6)
        r = await call(app, "POST", GR, terima(po, 7, inv="F-2"), user=u[siapa])
        assert r.status_code == 400 and "sisa pesanan 6 kg" in pesan(r)
        await ok(app, "POST", GR, terima(po, 6, inv="F-2"), user=u[siapa])
        assert (await ok(app, "GET", TUNGGU, user=u[siapa])) == []
        assert (await call(app, "GET", f"{TUNGGU}/{po['id']}", user=u[siapa])).status_code == 409
    run(go())


def test_m160_toko_lain_tanpa_po_dan_peran_lain_ditolak(app, db):
    async def go():
        u = await siap(db)
        po = await po_datang(app, u)
        for orang, kode in (("mgr2", 403), ("dapur", 403)):         # manajer toko lain; staf dapur tanpa izin
            assert (await call(app, "POST", GR, terima(po, 1, inv="X-1"), user=u[orang])).status_code == kode
        r = await call(app, "POST", GR, {**terima(po, 1, inv="X-1"), "outlet_id": "o-2"}, user=u["mgr2"])       # menyamar sebagai toko sendiri
        assert r.status_code == 400 and "harus sama dengan PO" in pesan(r)
        assert (await ok(app, "GET", TUNGGU, user=u["mgr2"])) == [] and (await call(app, "GET", TUNGGU, user=u["dapur"])).status_code == 403
        tanpa_po = {"vendor_id": "v-1", "outlet_id": "o-1", "invoice_no": "X-2", "lines": [
            {"item_id": "it-1", "item_name": "Beras", "qty_received": 1, "unit": "kg", "unit_cost": 1_000}]}
        r = await call(app, "POST", GR, tanpa_po, user=u["gudang"])
        assert r.status_code == 403 and "ada PO-nya" in pesan(r)
        assert (await call(app, "GET", PO, user=u["gudang"])).status_code == 403                                # izin baca PO tetap sempit
        assert await db.goods_receipts.count_documents({}) == 0 and await stok(db) == 0
        await ok(app, "POST", GR, tanpa_po, user=u["staff"])                                                    # pembelian: seperti semula
    run(go())


def test_m160_selisih_harga_tetap_disetujui_keuangan(app, db):
    async def go():
        u = await siap(db)
        po = await po_datang(app, u)
        gr = await ok(app, "POST", GR, terima(po, 10, inv="S-1", harga=15_000), user=u["gudang"])
        assert gr["match_status"] == "variance" and gr["subtotal"] == 120_000           # hutang tetap harga PO
        assert await db.notifications.count_documents({"user_id": u["fm"]["id"], "source_id": gr["id"]}) == 1
        for orang in ("gudang", "mgr"):
            assert (await call(app, "POST", f"{GR}/{gr['id']}/approve-match", {"note": "Ok"}, user=u[orang])).status_code == 403
        assert (await ok(app, "POST", f"{GR}/{gr['id']}/approve-match", {"note": "Harga naik"}, user=u["fm"]))["match_status"] == "variance_approved"
    run(go())


def test_m160_dua_penerima_bersamaan_hanya_satu_yang_tercatat(app, db, monkeypatch):
    from tests.race import race, yield_db_ops

    async def go():
        u = await siap(db)
        po = await po_datang(app, u)
        yield_db_ops(monkeypatch)
        (a, b), _ = await race(call(app, "POST", GR, terima(po, 10, inv="D-1"), user=u["gudang"]),
                               call(app, "POST", GR, terima(po, 10, inv="D-2"), user=u["mgr"]))
        assert sorted((a.status_code, b.status_code)) == [200, 400], (a.text, b.text)
        assert await stok(db) == 10
    run(go())


def test_m160_izin_baru_sampai_ke_instalasi_lama_sekali_saja(app, db):
    from services.rbac_sync import ensure_rbac_grants

    async def go():
        await siap(db)
        izin = "procurement.gr.receive"
        await db.roles.update_many({}, {"$pull": {"permissions": izin, "default_permissions": izin}})        # sebelum versi ini
        await ensure_rbac_grants()
        punya = {r["code"] async for r in db.roles.find({"permissions": izin})}
        assert punya == {"INVENTORY_STAFF", "INVENTORY_MANAGER", "OUTLET_MANAGER"}
        await db.roles.update_one({"code": "OUTLET_MANAGER"}, {"$pull": {"permissions": izin}})              # dicabut admin
        await ensure_rbac_grants()
        assert izin not in (await db.roles.find_one({"code": "OUTLET_MANAGER"}))["permissions"]
    run(go())
