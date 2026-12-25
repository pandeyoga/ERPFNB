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

PR, PO, GR, UP = "/api/procurement/prs", "/api/procurement/pos", "/api/procurement/grs", "/api/outlet/urgent-purchases"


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


# ───────────────────────────── M-126 ─────────────────────────────

async def beli(app, u, harga, *, tgl=0, outlet="o-1", unit="kg", qty=1, item="it-1") -> dict:
    """Barang datang sungguhan (GR posted) = pembelian terakhir barang itu di toko itu."""
    return await ok(app, "POST", GR, {
        "vendor_id": "v-1", "outlet_id": outlet, "receive_date": hari(tgl), "invoice_no": f"B-{outlet}-{tgl}-{harga}",
        "lines": [{"item_id": item, "qty_received": qty, "unit": unit, "unit_cost": harga}]}, user=u["pm"])


async def minta(app, u, *lines, siapa="staff", path=PR, **kw) -> dict:
    return await ok(app, "POST", path, {"outlet_id": "o-1", "lines": list(lines), **kw}, user=u[siapa])


def harga(pr: dict) -> list:
    return [(ln["unit_cost"], ln.get("price_source")) for ln in pr["lines"]]


def test_m126_harga_kosong_diisi_pembelian_terakhir_toko_itu_dulu(app, db):
    async def go():
        u = await siap(db, anggaran={"kdo_budget": 100_000_000})
        await beli(app, u, 10_000, tgl=-3)
        await beli(app, u, 14_000, tgl=-1, outlet="o-2")
        pr = await minta(app, u, baris(2), baris(2, unit="karung"), baris(1, est_cost=9_000), status="draft")
        assert harga(pr)[:2] == [(10_000, "last_purchase"), (250_000, "last_purchase")]     # karung = 25 kg
        assert pr["lines"][2]["est_cost"] == 9_000 and not pr["lines"][2].get("price_source")   # yang diketik dipertahankan
        lain = await ok(app, "POST", PR, {"outlet_id": "o-2", "lines": [baris(1)]}, user=u["staff"])
        assert harga(lain) == [(14_000, "last_purchase")]
        # jalur dapur (KDO), juga barang yang diketik namanya saja
        kdo = await minta(app, u, {"name": "beras", "qty": 3, "unit": "kg"}, siapa="dapur", path="/api/outlet/kdo")
        assert harga(kdo) == [(10_000, "last_purchase")]
        # draf memakai pembelian yang terbaru saat diajukan
        await beli(app, u, 11_000)
        await ok(app, "POST", f"{PR}/{pr['id']}/submit", user=u["staff"])
        diajukan = await ok(app, "GET", f"{PR}/{pr['id']}", user=u["staff"])
        assert [ln["unit_cost"] for ln in diajukan["lines"]] == [11_000, 275_000, 9_000]
    run(go())


def test_m126_po_terkirim_dihitung_pembelian_dan_harga_acuan_hanya_cadangan(app, db):
    async def go():
        from services import sourcing_service
        u = await siap(db)
        await beli(app, u, 14_000, tgl=-5, outlet="o-2")
        await po_datang(app, u, outlet="o-2", harga=15_000, kirim=False)            # draf PO belum pembelian
        assert harga(await minta(app, u, baris(1))) == [(14_000, "last_purchase")]
        await po_datang(app, u, outlet="o-2", harga=16_000)
        assert harga(await minta(app, u, baris(1))) == [(16_000, "last_purchase")]
        # barang yang belum pernah dibeli: penawaran supplier dipakai sebagai cadangan
        assert harga(await minta(app, u, baris(1, item_id="it-2", unit="liter"))) == [(0, "unknown")]
        await sourcing_service.upsert_offer({"vendor_id": "v-1", "item_id": "it-2", "unit": "liter", "price": 18_000,
                                             "valid_from": hari(-1)}, user=u["pm"])
        assert harga(await minta(app, u, baris(1, item_id="it-2", unit="liter"))) == [(18_000, "offer")]
    run(go())


@pytest.mark.parametrize("nilai,tahap", [(999_999, 1), (1_000_000, 2), (9_999_999, 2), (10_000_000, 3), (None, 3)])
def test_m126_harga_tidak_diketahui_naik_ke_jenjang_tertinggi(app, db, nilai, tahap):
    async def go():
        from services import approval_service
        u = await siap(db, anggaran={"kdo_budget": 100_000_000})
        pr = await minta(app, u, baris(1, est_cost=nilai) if nilai else baris(500))
        state = await approval_service.evaluate("purchase_request", pr)
        assert (len(state["steps"]), state["unknown_prices"]) == (tahap, [] if nilai else ["Beras"])
        if nilai:
            return
        # sebagian harga diketahui tetap tidak diketahui nilainya
        campur = await minta(app, u, baris(1, est_cost=5_000), {"name": "Kopi langka", "qty": 500, "unit": "kg"},
                             siapa="dapur", path="/api/outlet/kdo")
        assert len((await approval_service.evaluate("purchase_request", campur))["steps"]) == 3
        # tahap pertama saja tidak menyelesaikannya
        r = await ok(app, "POST", f"{PR}/{pr['id']}/approve", {}, user=u["pm"])
        assert r["status"] != "approved"
        assert (await call(app, "POST", f"{PR}/{pr['id']}/approve", {}, user=u["pm"])).status_code == 403
        await ok(app, "POST", f"{PR}/{pr['id']}/approve", {}, user=u["fm"])
        assert (await ok(app, "POST", f"{PR}/{pr['id']}/approve", {}, user=u["exec"]))["status"] == "approved"
    run(go())


def test_m126_antrean_notifikasi_dan_wa_menyebut_harga_belum_diketahui(app, db):
    async def go():
        from services.wa_bot import limits
        u = await siap(db)
        pr = await minta(app, u, baris(500), baris(1, item_id="it-2", item_name="Susu", unit="liter", est_cost=5_000))
        antre = (await ok(app, "GET", "/api/approvals/queue", user=u["pm"]))
        antre = antre["items"] if isinstance(antre, dict) else antre
        [baris_pr] = [x for x in antre if x["entity_id"] == pr["id"]]
        assert baris_pr["amount_unknown"] is True and "Harga belum diketahui: Beras" in baris_pr["summary"]
        kabar = [n async for n in db.notifications.find({"source_id": pr["id"], "user_id": u["pm"]["id"]})]
        assert kabar and all("harga belum diketahui: Beras" in n["body"] and "Rp" not in n["body"] for n in kabar)
        usul = {"method": "POST", "path_template": f"{PR}/{{id_}}/approve", "path_params": {"id_": pr["id"]}, "body": {}}
        cepat = {"method": "POST", "path_template": "/api/approvals/quick-action",
                 "body": {"entity_type": "purchase_request", "entity_id": pr["id"], "action": "approve"}}
        baru = {"method": "POST", "path_template": PR, "body": {"outlet_id": "o-1", "lines": [baris(500), baris(1, est_cost=5_000)]}}
        for aksi in (usul, cepat, baru):
            v = await limits.assess(aksi, u["pm"])
            assert (v.money, v.amount) == (True, None), aksi
        tahu = await minta(app, u, baris(2, est_cost=5_000))
        assert (await limits.assess({**usul, "path_params": {"id_": tahu["id"]}}, u["pm"])).amount == 10_000
    run(go())


def test_m126_pr_lama_yang_sudah_disetujui_tetap_terbaca_seperti_dulu(db):
    async def go():
        from services import approval_service
        await siap(db)
        lama = {"id": "pr-lama", "outlet_id": "o-1", "status": "approved", "lines": [{"item_name": "Beras", "qty": 5, "unit": "kg"}],
                "approval_chain": [{"step_idx": 0, "action": "approved", "user_id": "u-pm", "at": f"{hari(-30)}T00:00:00+00:00"}]}
        state = await approval_service.evaluate("purchase_request", lama)
        assert (len(state["steps"]), state["is_complete"], state["unknown_prices"]) == (1, True, [])
        # yang masih menunggu ikut aturan baru
        state = await approval_service.evaluate("purchase_request", {**lama, "status": "submitted", "approval_chain": []})
        assert (len(state["steps"]), state["unknown_prices"]) == (3, ["Beras"])
    run(go())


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
