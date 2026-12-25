"""Keputusan pemilik 2026-12-25, paket D — barang datang (M-160), pesanan tanpa harga (M-126), anggaran toko (M-082).

Tanpa jaringan. Dokumen dibuat lewat route/fungsi produsen yang asli, dengan peran bawaan instalasi produksi."""
import asyncio
from datetime import date, timedelta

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


def test_m126_harga_di_form_sama_dengan_yang_disimpan(app, db):
    """Penguji mandiri R2: formulir memakai pembelian toko mana pun (60.800), server memakai toko itu sendiri (60.900)."""
    async def go():
        u = await siap(db, anggaran={"kdo_budget": 1_000_000, "other_budget": 0})
        await beli(app, u, 60_900, tgl=-4)
        await beli(app, u, 60_800, tgl=-1, outlet="o-2")
        for toko, harap in (("o-1", 60_900), ("o-2", 60_800)):
            layar = await ok(app, "GET", f"/api/procurement/line-prices?outlet_id={toko}&item_ids=it-1,it-1,it-2&units=kg,karung,liter", user=u["staff"])
            assert [(x["unit_cost"], x["price_source"]) for x in layar] == [(harap, "last_purchase"), (harap * 25, "last_purchase"), (0, "unknown")]
            pr = await ok(app, "POST", PR, {"outlet_id": toko, "status": "draft", "lines": [
                baris(1), baris(1, unit="karung"), {"item_id": "it-2", "item_name": "Susu", "qty": 1, "unit": "liter"}]}, user=u["staff"])
            assert [ln["unit_cost"] for ln in pr["lines"]] == [x["unit_cost"] for x in layar]
            [saran] = await ok(app, "GET", f"/api/ai/items/suggest?q=Beras&outlet_id={toko}", user=u["staff"])
            assert saran["last_price"] == harap
        assert (await call(app, "GET", "/api/procurement/line-prices?outlet_id=o-2&item_ids=it-1", user=u["gudang"])).status_code == 403
        # tab lama masih memegang harga toko lain → dialog anggaran tetap memakai harga yang akan disimpan
        lama = {"outlet_id": "o-1", "source": "manual", "lines": [baris(20, est_cost=60_800, price_source="last_purchase")]}
        v = await ok(app, "POST", "/api/outlet-budget/precheck-pr", lama, user=u["staff"])
        r = await call(app, "POST", PR, lama, user=u["staff"])
        assert (v["pr_total"], r.status_code) == (1_218_000, 422) and "Rp 1.218.000" in pesan(r)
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


def test_m126_pr_tanpa_harga_tidak_bisa_menjadi_po_rp_0(app, db):
    """Penguji mandiri: PR yang harganya belum diketahui menjadi PO Rp 0 dan masuk jenjang terendah."""
    async def go():
        u = await siap(db)
        pr = await minta(app, u, baris(500), {"item_name": "Truffle", "qty": 2, "unit": "kg"})
        await setujui_pr(app, u, pr)
        isi = {"vendor_id": "v-1", "outlet_id": "o-1", "pr_ids": [pr["id"]]}
        for kosong in ({"unit_cost": 0}, {}):
            r = await call(app, "POST", PO, {**isi, "lines": [baris(500, unit_cost=9_000), {"item_name": "Truffle", "qty": 2, "unit": "kg", **kosong}]},
                           user=u["staff"])
            assert (r.status_code, r.json()["errors"][0]["code"], r.json()["errors"][0]["field"]) == (400, "PO_PRICE_MISSING", "lines[1].unit_cost"), r.text
            assert "Harga Truffle belum diisi" in pesan(r) and "Isi harga dari supplier" in pesan(r)
        assert await db.purchase_orders.count_documents({}) == 0
        assert (await db.purchase_requests.find_one({"id": pr["id"]}))["status"] == "approved"        # PR tetap bisa dipesan
        po, r = await buat_po(app, u, [baris(500, unit_cost=9_000), {"item_name": "Truffle", "qty": 2, "unit": "kg", "unit_cost": 5 * JT}], [pr["id"]])
        assert r.status_code == 200, r.text
    run(go())


def test_m126_po_rp_0_lama_ditahan_dan_naik_ke_jenjang_tertinggi(app, db):
    async def go():
        from services import approval_service
        u = await siap(db)
        draf, _ = await buat_po(app, u, [baris(10, unit_cost=9_000)], ajukan=False)
        nunggu, r = await buat_po(app, u, [baris(10, unit_cost=9_000)])
        assert r.status_code == 200, r.text
        from core.money import dual
        for po in (draf, nunggu):       # dokumen seperti buatan versi lama: harga kosong diterima sebagai Rp 0
            await db.purchase_orders.update_one({"id": po["id"]}, {"$set": {
                "lines.0.unit_cost": 0, **dual("lines.0.total", 0), **dual("subtotal", 0), **dual("grand_total", 0)}})
        for aksi in ("submit", "send"):
            r = await call(app, "POST", f"{PO}/{draf['id']}/{aksi}", user=u["staff"] if aksi == "submit" else u["pm"])
            assert r.status_code == 400 and "Batalkan PO ini, lalu buat lagi" in pesan(r), r.text
        state = await ok(app, "GET", f"{PO}/{nunggu['id']}/approval-state", user=u["pm"])
        wf = await approval_service.get_workflow("purchase_order")
        assert state["unknown_prices"] == ["Beras"]
        assert state["tier"]["min_amount"] == max(t.get("min_amount") or 0 for t in wf["rule_data"]["tiers"])
    run(go())


def test_r15_po_diskon_100_persen_naik_ke_jenjang_tertinggi(app, db):
    async def go():
        from services import approval_service
        from services.wa_bot import limits
        u = await siap(db)
        batas = [t.get("min_amount") or 0 for t in (await approval_service.get_workflow("purchase_order"))["rule_data"]["tiers"]]

        async def jenjang(po):
            state = await ok(app, "GET", f"{PO}/{po['id']}/approval-state", user=u["pm"])
            assert state["unknown_prices"] == []            # harganya diketahui, jadi tidak disebut "belum diketahui"
            return state["tier"]["min_amount"] or 0
        gratis, r = await buat_po(app, u, [baris(10, unit_cost=90_000, discount=900_000)])
        assert r.status_code == 200 and r.json()["data"]["grand_total"] == 0, r.text
        assert await jenjang(gratis) == max(batas) > min(batas)
        # baris gratis di pesanan yang tetap dibayar = bonus biasa: jenjang menurut totalnya
        bonus, _ = await buat_po(app, u, [baris(10, unit_cost=9_000), baris(1, unit_cost=9_000, discount=9_000)])
        assert await jenjang(bonus) == min(batas)
        # WhatsApp tidak boleh memutuskan atau membuat PO yang nilainya Rp 0
        for aksi in ({"path_template": f"{PO}/{{id_}}/approve", "path_params": {"id_": gratis["id"]}, "body": {}},
                     {"path_template": PO, "body": {"outlet_id": "o-1", "lines": [baris(10, unit_cost=90_000, discount=900_000)]}}):
            v = await limits.assess({"method": "POST", **aksi}, u["pm"])
            assert (v.money, v.amount) == (True, None), aksi
        # sesudah semua tahap setuju, jenjangnya tidak dihitung ulang
        for orang in ("pm", "fm", "exec", "gm", "owner"):
            await call(app, "POST", f"{PO}/{gratis['id']}/approve", {}, user=u[orang])
        assert (await db.purchase_orders.find_one({"id": gratis["id"]}))["status"] == "approved"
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
        kabar = await db.notifications.find_one({"source_id": tahu["id"], "user_id": u["pm"]["id"]})
        assert "perkiraan Rp 10.000" in kabar["body"]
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


# ───────────────────────────── M-082 ─────────────────────────────

JT = 1_000_000


def belanja(total, **kw) -> dict:
    return {"outlet_id": "o-1", "purchase_date": hari(), "vendor_text": "Warung",
            "items": [{"name": "Gas", "qty": 1, "total": total}], **kw}


async def terpakai(outlet="o-1") -> dict:
    """Bagian terpakai bulan ini, seperti yang dibaca layar Budget."""
    from models.outlet_budget import month_range
    from services import outlet_budget_service
    awal, akhir = month_range(today_local())
    out = await outlet_budget_service.compute_actuals(outlet, awal.isoformat(), akhir.isoformat())
    assert round(sum(out[k] for k in ("kdo", "bdo", "fdo", "other", "urgent")), 2) == out["total"] == out["combined"]
    return {k: v for k, v in out.items() if v and k not in ("total", "combined", "count")}


async def setujui_pr(app, u, pr) -> None:
    from services import approval_service
    for _ in (await approval_service.evaluate("purchase_request", pr))["steps"]:
        for siapa in ("pm", "fm", "exec"):
            r = await call(app, "POST", f"{PR}/{pr['id']}/approve", {}, user=u[siapa])
            if r.status_code == 200:
                break
        else:
            raise AssertionError(r.text)


async def buat_po(app, u, lines, pr_ids=(), ajukan=True):
    """PO oleh staf pembelian; `ajukan` → respons pengajuannya."""
    po = await ok(app, "POST", PO, {"vendor_id": "v-1", "outlet_id": "o-1", "pr_ids": list(pr_ids), "lines": lines}, user=u["staff"])
    return po, (await call(app, "POST", f"{PO}/{po['id']}/submit", user=u["staff"]) if ajukan else None)


def test_m082_terpakai_menghitung_semua_pembelian_toko_sekali_saja(app, db):
    async def go():
        u = await siap(db, anggaran={"kdo_budget": 20 * JT, "bdo_budget": 5 * JT, "other_budget": 25 * JT})
        await minta(app, u, baris(100, est_cost=10_000), siapa="dapur", path="/api/outlet/kdo")                    # dapur 1 jt
        pr = await minta(app, u, baris(100, est_cost=20_000))                                                      # lain 2 jt
        await minta(app, u, baris(1, est_cost=9 * JT), status="draft")                                             # draf: tidak dihitung
        await ok(app, "POST", UP, belanja(300_000), user=u["mgr"])
        assert await terpakai() == {"kdo": 1 * JT, "other": 2 * JT, "urgent": 300_000}
        # PO dari PR itu menggantikan perkiraannya (bukan menambah), juga sesudah barangnya datang
        await setujui_pr(app, u, pr)
        po, r = await buat_po(app, u, [baris(100, unit_cost=18_000)], [pr["id"]])
        assert r.status_code == 200, r.text
        assert await terpakai() == {"kdo": 1 * JT, "other": 1_800_000, "urgent": 300_000}
        await ok(app, "POST", f"{PO}/{po['id']}/approve", {}, user=u["pm"])
        await ok(app, "POST", f"{PO}/{po['id']}/send", user=u["pm"])
        await ok(app, "POST", GR, terima(po, 100, inv="D-1", harga=18_000), user=u["gudang"])
        assert (await terpakai())["other"] == 1_800_000
        # PO langsung & barang datang tanpa PO ikut; PO draf, yang batal, dan toko lain tidak
        langsung, r = await buat_po(app, u, [baris(10, unit_cost=50_000)])
        assert r.status_code == 200, r.text
        await buat_po(app, u, [baris(1, unit_cost=7 * JT)], ajukan=False)
        await beli(app, u, 40_000, qty=5)
        await po_datang(app, u, outlet="o-2")
        assert (await terpakai())["other"] == 1_800_000 + 500_000 + 200_000
        await ok(app, "POST", f"{PO}/{langsung['id']}/reject", {"reason": "tidak jadi"}, user=u["pm"])
        assert (await terpakai())["other"] == 2_000_000
        # belanja mendadak yang ditolak keluar lagi
        up = await ok(app, "POST", UP, belanja(700_000), user=u["mgr"])
        assert (await terpakai())["urgent"] == 1_000_000
        await ok(app, "POST", f"{UP}/{up['id']}/reject", {"reason": "bukan untuk toko"}, user=u["fm"])
        assert (await terpakai())["urgent"] == 300_000
    run(go())


def test_m082_satu_po_untuk_dua_bagian_dibagi_dan_sisa_ditutup(app, db):
    async def go():
        u = await siap(db, anggaran={"kdo_budget": 20 * JT, "bdo_budget": 20 * JT})
        dapur = await minta(app, u, baris(30, est_cost=10_000), siapa="dapur", path="/api/outlet/kdo")
        lain = await minta(app, u, baris(10, est_cost=10_000))
        for pr in (dapur, lain):
            await setujui_pr(app, u, pr)
        po, r = await buat_po(app, u, [baris(40, unit_cost=12_000)], [dapur["id"], lain["id"]])
        assert r.status_code == 200, r.text
        assert await terpakai() == {"kdo": 360_000, "other": 120_000}        # Rp 480.000 dibagi 3 : 1
        # datang sebagian lalu sisanya ditutup: yang dihitung hanya yang benar-benar datang
        await ok(app, "POST", f"{PO}/{po['id']}/approve", {}, user=u["pm"])
        await ok(app, "POST", f"{PO}/{po['id']}/send", user=u["pm"])
        await ok(app, "POST", GR, terima(po, 20, inv="D-2"), user=u["mgr"])
        await ok(app, "POST", f"{PO}/{po['id']}/close", {"reason": "sisa tidak dikirim"}, user=u["pm"])
        assert await terpakai() == {"kdo": 180_000, "other": 60_000}
    run(go())


@pytest.mark.parametrize("jalur", ["pr", "belanja mendadak", "po"])
def test_m082_semua_jalur_diperiksa_batas_yang_sama(app, db, jalur):
    async def go():
        u = await siap(db, anggaran={"kdo_budget": 1 * JT, "other_budget": 1 * JT})
        await minta(app, u, baris(50, est_cost=10_000), siapa="dapur", path="/api/outlet/kdo")       # sisa toko 1,5 jt

        async def beli_lewat(nilai):
            if jalur == "pr":
                return await call(app, "POST", PR, {"outlet_id": "o-1", "lines": [baris(1, est_cost=nilai)]}, user=u["staff"])
            if jalur == "po":
                return (await buat_po(app, u, [baris(1, unit_cost=nilai)]))[1]
            return await call(app, "POST", UP, belanja(nilai), user=u["mgr"])

        r = await beli_lewat(1_500_001)
        assert (r.status_code, r.json()["errors"][0]["code"], r.json()["errors"][0]["field"]) == (422, "OUTLET_BUDGET_BLOCK", "OVER_BUDGET")
        assert "melebihi sisa budget toko (Rp 1.500.000)" in pesan(r) and "Ajukan tambahan budget" in pesan(r), pesan(r)
        assert await terpakai() == {"kdo": 500_000}                 # yang ditolak tidak tersimpan sebagai belanja
        assert (await beli_lewat(1_499_999)).status_code == 200
        assert (await beli_lewat(1)).status_code == 200              # tepat di batas
        assert (await beli_lewat(1)).status_code == 422
        # dapur masih punya sisa bagiannya sendiri, tetapi total toko sudah habis
        r = await call(app, "POST", "/api/outlet/kdo", {"outlet_id": "o-1", "lines": [baris(1, est_cost=10_000)]}, user=u["dapur"])
        assert r.status_code == 422 and "sisa budget toko (Rp 0)" in pesan(r)
    run(go())


def akhir_bulan_lalu() -> str:
    return (today_local().replace(day=1) - timedelta(days=1)).isoformat()


async def anggaran_bulan(tgl: str, **kw) -> None:
    """Anggaran bulan yang memuat `tgl`."""
    from models.outlet_budget import month_key, month_range
    from services import outlet_budget_service
    awal, akhir = month_range(date.fromisoformat(tgl))
    await outlet_budget_service.set_budget({"outlet_id": "o-1", "period_type": "monthly", "period_key": month_key(awal),
                                            "period_start": awal.isoformat(), "period_end": akhir.isoformat(), **kw}, user={"id": "u-exec"})


async def total_bulan(tgl: str) -> float:
    from models.outlet_budget import month_range
    from services import outlet_budget_service
    awal, akhir = month_range(date.fromisoformat(tgl))
    return (await outlet_budget_service.compute_actuals("o-1", awal.isoformat(), akhir.isoformat()))["total"]


@pytest.mark.parametrize("jalur", ["kdo", "bdo", "fdo", "pr", "draf diajukan", "draf diubah lalu diajukan", "belanja mendadak", "po"])
def test_m082_tanggal_mundur_tidak_mengambil_sisa_bulan_lalu(app, db, jalur):
    """Penguji mandiri: anggaran bulan ini habis, tetapi pesanan bertanggal bulan lalu lolos memakai sisa bulan lalu."""
    async def go():
        lalu = akhir_bulan_lalu()
        u = await siap(db, anggaran={"kdo_budget": 1 * JT, "bdo_budget": 1 * JT, "fdo_budget": 1 * JT})
        await anggaran_bulan(lalu, kdo_budget=50 * JT, bdo_budget=50 * JT, fdo_budget=50 * JT)
        await minta(app, u, baris(1, est_cost=2_500_000))                         # sisa toko bulan ini 500 rb

        async def ajukan(nilai):
            isi = {"outlet_id": "o-1", "request_date": lalu, "lines": [baris(1, est_cost=nilai)]}
            if jalur in ("kdo", "bdo", "fdo"):
                siapa = u["dapur"] if jalur == "kdo" else u["mgr"]
                return await call(app, "POST", f"/api/outlet/{jalur}", isi, user=siapa)
            if jalur == "pr":
                return await call(app, "POST", PR, isi, user=u["staff"])
            if jalur.startswith("draf"):
                pr = await ok(app, "POST", PR, {**isi, "status": "draft"}, user=u["staff"])
                if jalur == "draf diajukan":
                    return await call(app, "POST", f"{PR}/{pr['id']}/submit", user=u["staff"])
                return await call(app, "PUT", f"{PR}/{pr['id']}", {**isi, "status": "submitted"}, user=u["staff"])
            if jalur == "po":
                po = await ok(app, "POST", PO, {"vendor_id": "v-1", "outlet_id": "o-1", "order_date": lalu,
                                                "lines": [baris(1, unit_cost=nilai)]}, user=u["staff"])
                return await call(app, "POST", f"{PO}/{po['id']}/submit", user=u["staff"])
            return await call(app, "POST", UP, belanja(nilai, purchase_date=lalu), user=u["mgr"])

        r = await ajukan(500_001)
        assert r.status_code == 422 and r.json()["errors"][0]["code"] == "OUTLET_BUDGET_BLOCK", r.text
        assert f"Walau bertanggal {lalu}, yang dipakai budget periode {hari()[:7]}" in pesan(r), pesan(r)
        # yang muat tetap diterima dengan tanggal aslinya, tetapi memotong bulan ini — jadi tidak bisa diulang-ulang
        r = await ajukan(500_000)
        assert r.status_code == 200, r.text
        assert lalu in (r.json()["data"].get("request_date"), r.json()["data"].get("order_date"), r.json()["data"].get("purchase_date"))
        assert (await total_bulan(hari()), await total_bulan(lalu)) == (3 * JT, 0)
        assert (await ajukan(1_000)).status_code == 422
    run(go())


def test_m082_pesanan_bulan_depan_memakai_anggaran_bulan_depan(app, db):
    async def go():
        depan = (today_local().replace(day=28) + timedelta(days=10)).isoformat()
        u = await siap(db, anggaran={"kdo_budget": 1 * JT})
        await anggaran_bulan(depan, kdo_budget=2 * JT)
        isi = {"outlet_id": "o-1", "request_date": depan, "lines": [baris(1, est_cost=1_500_000)]}
        # barangnya dibutuhkan bulan ini → tetap anggaran bulan ini walau tanggal pesanannya dimajukan
        cek = await ok(app, "POST", "/api/outlet-budget/precheck-pr", {**isi, "source": "kdo", "needed_by": hari()}, user=u["dapur"])
        assert cek["block"] and cek["remaining"] == 1 * JT
        r = await call(app, "POST", "/api/outlet/kdo", {**isi, "needed_by": hari()}, user=u["dapur"])
        assert r.status_code == 422, r.text
        await ok(app, "POST", "/api/outlet/kdo", {**isi, "needed_by": depan}, user=u["dapur"])
        assert (await total_bulan(hari()), await total_bulan(depan)) == (0, 1_500_000)
    run(go())


def test_m082_kelebihan_po_dari_pr_bulan_lalu_memotong_bulan_po(app, db, monkeypatch):
    """PR bulan lalu tetap di anggaran bulan lalu; kenaikan harganya baru terjadi sekarang, jadi memakai sisa bulan ini."""
    async def go():
        from services._outlet_budget import _common
        lalu = akhir_bulan_lalu()
        u = await siap(db, anggaran={"kdo_budget": 1 * JT})
        await anggaran_bulan(lalu, kdo_budget=50 * JT)
        with monkeypatch.context() as m:
            m.setattr(_common, "_today", lambda: date.fromisoformat(lalu))
            pr = await minta(app, u, baris(100, est_cost=10_000), siapa="dapur", path="/api/outlet/kdo", request_date=lalu)
        await setujui_pr(app, u, pr)
        assert (await total_bulan(lalu), await total_bulan(hari())) == (1 * JT, 0)
        po, r = await buat_po(app, u, [baris(100, unit_cost=20_001)], [pr["id"]])                 # +1.000.100, sisa 1 jt
        assert r.status_code == 422 and "Kelebihan harga PO" in pesan(r), r.text
        await ok(app, "POST", f"{PO}/{po['id']}/cancel", {"reason": "harga terlalu tinggi"}, user=u["staff"])
        po, r = await buat_po(app, u, [baris(100, unit_cost=15_000)], [pr["id"]])                 # +500 rb
        assert r.status_code == 200, r.text
        assert (await total_bulan(lalu), await total_bulan(hari())) == (1 * JT, 500_000)
        # yang ternyata lebih murah mengembalikan sisa di bulan PR-nya, bukan menambah sisa bulan ini
        await ok(app, "POST", f"{PO}/{po['id']}/reject", {"reason": "dapat harga lain"}, user=u["pm"])
        _, r = await buat_po(app, u, [baris(100, unit_cost=8_000)], [pr["id"]])
        assert r.status_code == 200, r.text
        assert (await total_bulan(lalu), await total_bulan(hari())) == (800_000, 0)
    run(go())


def test_m082_dokumen_lama_tanpa_hari_anggaran_memakai_tanggalnya(app, db):
    async def go():
        u = await siap(db, anggaran={"kdo_budget": 5 * JT})
        pr = await minta(app, u, baris(1, est_cost=1 * JT))
        up = await ok(app, "POST", UP, belanja(200_000), user=u["mgr"])
        po, _ = await buat_po(app, u, [baris(1, unit_cost=300_000)])
        for coll, d in (("purchase_requests", pr), ("urgent_purchases", up), ("purchase_orders", po)):
            await db[coll].update_one({"id": d["id"]}, {"$unset": {"budget_date": ""}})
        assert await terpakai() == {"other": 1_300_000, "urgent": 200_000}
    run(go())


def test_m082_po_dari_pr_hanya_diperiksa_kelebihannya(app, db):
    async def go():
        u = await siap(db, anggaran={"kdo_budget": 1 * JT, "other_budget": 0})
        pr = await minta(app, u, baris(90, est_cost=10_000), siapa="dapur", path="/api/outlet/kdo")
        await setujui_pr(app, u, pr)
        po, r = await buat_po(app, u, [baris(90, unit_cost=12_000)], [pr["id"]])        # +180 rb, sisa 100 rb
        assert r.status_code == 422 and "Kelebihan harga PO ini dari perkiraan PR-nya Rp 180.000" in pesan(r), r.text
        await ok(app, "POST", f"{PO}/{po['id']}/cancel", {"reason": "harga terlalu tinggi"}, user=u["staff"])
        po, r = await buat_po(app, u, [baris(90, unit_cost=11_000)], [pr["id"]])        # +90 rb: cukup
        assert r.status_code == 200, r.text
        assert await terpakai() == {"kdo": 990_000}
    run(go())


def test_m082_po_yang_ditahan_bisa_dimintakan_tambahan_dan_tokonya_tahu(app, db):
    async def go():
        u = await siap(db, anggaran={"kdo_budget": 1 * JT, "other_budget": 0})
        po, r = await buat_po(app, u, [baris(120, unit_cost=10_000)])
        assert r.status_code == 422, r.text
        await call(app, "POST", f"{PO}/{po['id']}/submit", user=u["staff"])
        v = await ok(app, "GET", f"{PO}/{po['id']}/budget-check", user=u["staff"])
        assert (v["block"], v["pr_total"], v["remaining"], v["shortfall"], v["effective_bucket"]) == (True, 1_200_000, 1 * JT, 200_000, "other")
        assert (await call(app, "GET", f"{PO}/{po['id']}/budget-check", user=u["dapur"])).status_code == 403
        kabar = [n async for n in db.notifications.find({"title": f"{po['doc_no']} ditahan budget toko"})]
        assert u["mgr"]["id"] in {n["user_id"] for n in kabar} and u["mgr2"]["id"] not in {n["user_id"] for n in kabar}
        assert len({n["id"] for n in kabar}) == len({n["user_id"] for n in kabar})          # satu kabar walau diajukan dua kali
        assert all(n["link"] == "/outlet/budget" and "Rp 1.200.000" in n["body"] for n in kabar)
        # manajer toko minta tambahan → disetujui → PO yang sama bisa diajukan
        req = await ok(app, "POST", "/api/outlet-budget/increase-requests", {
            "outlet_id": "o-1", "budget_id": v["budget_id"], "bucket": v["effective_bucket"], "requested_amount": v["shortfall"],
            "reason": "beras untuk pesanan katering"}, user=u["mgr"])
        await ok(app, "POST", f"/api/outlet-budget/increase-requests/{req['id']}/approve", {}, user=u["exec"])
        assert (await ok(app, "GET", f"{PO}/{po['id']}/budget-check", user=u["staff"]))["block"] is False
        await ok(app, "POST", f"{PO}/{po['id']}/submit", user=u["staff"])
        assert (await ok(app, "GET", f"{PO}/{po['id']}/budget-check", user=u["staff"]))["applicable"] is False
    run(go())


def test_m082_dua_pengajuan_bersamaan_tidak_sama_sama_lolos(app, db, monkeypatch):
    async def go():
        from tests.race import race, yield_db_ops
        u = await siap(db, anggaran={"kdo_budget": 1 * JT})
        yield_db_ops(monkeypatch)
        hasil, galat = await race(
            call(app, "POST", PR, {"outlet_id": "o-1", "lines": [baris(1, est_cost=600_000)]}, user=u["staff"]),
            call(app, "POST", UP, belanja(600_000), user=u["mgr"]))
        assert not galat and sorted(r.status_code for r in hasil) == [200, 422], (hasil, galat)
        assert [r.json()["errors"][0]["code"] for r in hasil if r.status_code == 422] == ["OUTLET_BUDGET_BLOCK"]
        assert sum((await terpakai()).values()) == 600_000
    run(go())


def test_m082_toko_tanpa_anggaran_dan_bulan_yang_belum_dianggarkan(app, db):
    async def go():
        u = await siap(db)
        # gudang/toko yang tidak pernah dianggarkan tetap bisa membeli; pesanan dapur tetap wajib punya anggaran
        await minta(app, u, baris(1, est_cost=9 * JT))
        r = await call(app, "POST", "/api/outlet/kdo", {"outlet_id": "o-1", "lines": [baris(1, est_cost=1_000)]}, user=u["dapur"])
        assert r.status_code == 422 and r.json()["errors"][0]["field"] == "NO_BUDGET"
        # toko yang sudah memakai anggaran tidak lolos hanya karena bulan ini belum diisi
        from services import outlet_budget_service
        await outlet_budget_service.set_budget({"outlet_id": "o-1", "period_type": "monthly", "period_key": "2020-01", "kdo_budget": JT,
                                                "period_start": "2020-01-01", "period_end": "2020-01-31"}, user={"id": "u-exec"})
        r = await call(app, "POST", UP, belanja(10_000), user=u["mgr"])
        assert r.status_code == 422 and "belum ditetapkan" in pesan(r) and "Outlet › Budget Toko" in pesan(r)
    run(go())


def test_m082_toko_tanpa_budget_bulan_itu_bisa_memintanya(app, db):
    """Penguji mandiri R5: dulu hanya "hubungi Executive", tanpa jalan apa pun di aplikasi."""
    async def go():
        from core.clock import period_label
        from models.outlet_budget import month_key
        u = await siap(db)
        kunci, minta_url = month_key(today_local()), "/api/outlet-budget/increase-requests"
        await minta(app, u, baris(10, est_cost=100_000))                       # sudah belanja 1 jt sebelum berbudget
        kdo = {"outlet_id": "o-1", "lines": [baris(5, est_cost=100_000)], "request_date": hari()}
        v = await ok(app, "POST", "/api/outlet-budget/precheck-pr", {**kdo, "source": "kdo"}, user=u["dapur"])
        assert (v["reason"], v["budget_id"], v["period_key"], v["spent"], v["shortfall"]) == ("NO_BUDGET", None, kunci, 1 * JT, 1_500_000)
        isi = {"outlet_id": "o-1", "period_key": kunci, "bucket": "combined", "requested_amount": 20 * JT, "reason": "belanja toko sebulan penuh"}
        assert (await call(app, "POST", minta_url, isi, user=u["dapur"])).status_code == 403
        assert (await call(app, "POST", minta_url, isi, user=u["mgr2"])).status_code in (403, 404)            # bukan tokonya
        assert (await call(app, "POST", minta_url, {**isi, "period_key": "2020-01"}, user=u["mgr"])).status_code == 400
        assert (await call(app, "POST", minta_url, {**isi, "period_key": None}, user=u["mgr"])).status_code == 400
        req = await ok(app, "POST", minta_url, isi, user=u["mgr"])
        assert (await db.notifications.find_one({"source_id": req["id"]}))["title"].startswith(f"Permintaan budget {period_label(kunci)}")
        r = await call(app, "POST", minta_url, isi, user=u["mgr"])
        assert r.status_code == 409 and "Rp 20.000.000" in pesan(r) and "menunggu keputusan" in pesan(r)
        assert (await call(app, "POST", f"{minta_url}/{req['id']}/approve", {"approved_amount": 0}, user=u["exec"])).status_code == 400
        # disetujui lebih kecil → jadi budget gabungan bulan itu, belanja sebelumnya ikut terhitung
        hasil = await ok(app, "POST", f"{minta_url}/{req['id']}/approve", {"approved_amount": 1_500_000}, user=u["exec"])
        [layar] = [x for x in (await ok(app, "GET", "/api/outlet-budget/my-current", user=u["mgr"]))["items"]]
        b = layar["monthly"]
        assert (hasil["status"], hasil["budget_id"], b["budget_mode"], b["combined_budget"], b["period_key"]) == ("approved", b["id"], "combined", 1_500_000, kunci)
        assert b["pace"]["combined"]["remaining"] == 500_000
        await ok(app, "POST", "/api/outlet/kdo", kdo, user=u["dapur"])
        r = await call(app, "POST", minta_url, isi, user=u["mgr"])
        assert r.status_code == 409 and "sudah ditetapkan" in pesan(r)
    run(go())


def test_m082_permintaan_budget_pertama_tidak_menimpa_yang_sudah_ditetapkan(app, db, monkeypatch):
    async def go():
        from models.outlet_budget import month_key
        from tests.race import race, yield_db_ops
        u = await siap(db)
        url = "/api/outlet-budget/increase-requests"
        isi = {"period_key": month_key(today_local()), "bucket": "combined", "requested_amount": 20 * JT, "reason": "belanja toko sebulan penuh"}
        req = await ok(app, "POST", url, {**isi, "outlet_id": "o-1"}, user=u["mgr"])
        await pasang_anggaran(kdo_budget=5 * JT)                                # Executive menetapkannya lewat Alokasi lebih dulu
        r = await call(app, "POST", f"{url}/{req['id']}/approve", {}, user=u["exec"])
        assert r.status_code == 409 and "sudah ditetapkan" in pesan(r)
        assert [(b["total_budget"], b["budget_mode"]) async for b in db.outlet_budgets.find({})] == [(5 * JT, "per_bucket")]
        await ok(app, "POST", f"{url}/{req['id']}/reject", {"note": "sudah dialokasikan"}, user=u["exec"])    # tetap bisa ditutup
        # dua penyetuju bersamaan → satu budget
        req = await ok(app, "POST", url, {**isi, "outlet_id": "o-2"}, user=u["mgr2"])
        from services import outlet_budget_service as svc
        yield_db_ops(monkeypatch)
        berhasil, gagal = await race(*(svc.approve_increase_request(req["id"], user=x) for x in (u["exec"], u["fm"])))
        assert (len(berhasil), len(gagal), await db.outlet_budgets.count_documents({"outlet_id": "o-2"})) == (1, 1, 1)
    run(go())


def test_m082_tambahan_budget_toko_menambah_total_saja_dan_bertahan(app, db):
    async def go():
        from services import outlet_budget_service as svc
        u = await siap(db, anggaran={"kdo_budget": 1 * JT})
        [b] = await svc.list_budgets(outlet_ids=["o-1"])
        assert (b["total_budget"], b["other_budget"]) == (1 * JT, 0)
        minta_tambah = {"outlet_id": "o-1", "budget_id": b["id"], "bucket": "other", "requested_amount": 500_000,
                        "reason": "belanja kebersihan bulan ini"}
        req = await ok(app, "POST", "/api/outlet-budget/increase-requests", minta_tambah, user=u["mgr"])
        kabar = await db.notifications.find_one({"source_id": req["id"]})
        assert "TOKO (UMUM)" in kabar["title"]
        await ok(app, "POST", f"/api/outlet-budget/increase-requests/{req['id']}/approve", {}, user=u["exec"])
        b = await svc.get_budget(b["id"])
        assert (b["kdo_budget"], b["other_budget"], b["total_budget"]) == (1 * JT, 500_000, 1_500_000)
        # menyimpan ulang alokasi tanpa menyebut bagian lain tidak menghapus tambahan itu
        await pasang_anggaran(kdo_budget=2 * JT)
        b = await svc.get_budget(b["id"])
        assert (b["kdo_budget"], b["other_budget"], b["total_budget"]) == (2 * JT, 500_000, 2_500_000)
        [baris_layar] = (await svc.current_periods_for_outlets(["o-1"]))
        assert baris_layar["monthly"]["pace"]["combined"]["budget"] == 2_500_000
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


# ───────────────────────────── S6: akun barang di Urgent Purchase ─────────────────────────────

async def _akun(db, *codes) -> list[str]:
    return [(await db.chart_of_accounts.find_one({"code": c, "deleted_at": None}))["id"] for c in codes]


def test_s6_akun_barang_tidak_boleh_akun_kas_bank_atau_piutang(app, db):
    """Dulu penyetuju memilih 1110 → jurnal debit 1110 dan kredit 1110: belanjanya hilang dari beban."""
    async def go():
        u = await siap(db)
        bayar = (await db.payment_methods.find_one({"type": "card"}))["id"]
        up = await ok(app, "POST", UP, belanja(500_000, payment_method_id=bayar), user=u["mgr"])
        url = f"{UP}/{up['id']}"
        pilihan = {a["code"]: a["id"] for a in (await ok(app, "GET", url, user=u["fm"]))["account_options"]}
        assert {"1301", "1513", "5101", "5304"} <= set(pilihan)
        terlarang = ("1101", "1102", "1110", "1111", "1120", "1201", "1210", "2101", "4001", "1300", "1401", "1601")
        assert not set(terlarang) & set(pilihan)
        for kode, akun in zip(terlarang, await _akun(db, *terlarang)):
            r = await call(app, "POST", f"{url}/approve", {"item_accounts": [{"index": 0, "gl_account_id": akun}]}, user=u["fm"])
            assert r.status_code == 400 and kode in pesan(r), (kode, r.text)
        assert "Gas" in pesan(await call(app, "POST", f"{url}/approve", {}, user=u["fm"]))
        assert (await ok(app, "GET", url, user=u["fm"]))["status"] == "submitted"
        assert await db.journal_entries.count_documents({"source_id": up["id"]}) == 0
        await ok(app, "POST", f"{url}/approve", {"item_accounts": [{"index": 0, "gl_account_id": pilihan["5304"]}]}, user=u["fm"])
        je = await db.journal_entries.find_one({"source_id": up["id"]})
        assert [(ln["coa_code"], ln["dr"], ln["cr"]) for ln in je["lines"]] == [("5304", 500_000, 0), ("1110", 0, 500_000)]
        # pembuatnya tidak memutuskan, jadi tidak diberi daftar akun
        assert "account_options" not in await ok(app, "GET", url, user=u["mgr"])
    run(go())


def test_s6_akun_bank_dari_pembuat_atau_kategori_lama_tidak_dipakai(app, db):
    """Jalan lain: baris/saran dari API, Asisten AI, dan WhatsApp, serta kategori lama yang sudah berakun kas."""
    async def go():
        u = await siap(db)
        bank, kas, bahan = await _akun(db, "1110", "1101", "5101")
        await db.categories.insert_one({"id": "k-lama", "code": "LAMA", "name": "Lama", "type": "item", "gl_account_id": kas,
                                        "active": True, "deleted_at": None})
        await db.items.update_one({"id": "it-2"}, {"$set": {"category_id": "k-lama"}})
        barang = [{"name": "Gas", "qty": 1, "total": 100_000, "gl_account_id": bank},
                  {"item_id": "it-2", "name": "Susu", "qty": 1, "total": 50_000}]
        up = await ok(app, "POST", UP, belanja(0, items=barang, suggested_gl_id=bank), user=u["mgr"])
        assert [i["account"] for i in (await ok(app, "GET", f"{UP}/{up['id']}", user=u["fm"]))["items"]] == [None, None]
        cepat = {"entity_type": "urgent_purchase", "entity_id": up["id"], "action": "approve"}
        r = await call(app, "POST", "/api/approvals/quick-action", cepat, user=u["fm"])     # Pusat Persetujuan, WhatsApp
        assert r.status_code == 400 and "Gas, Susu" in pesan(r)
        up = await ok(app, "POST", UP, belanja(0, items=barang, suggested_gl_id=bahan), user=u["mgr"])
        await ok(app, "POST", "/api/approvals/quick-action", {**cepat, "entity_id": up["id"]}, user=u["fm"])
        je = await db.journal_entries.find_one({"source_id": up["id"]})
        assert [ln["coa_code"] for ln in je["lines"] if ln["dr"]] == ["5101", "5101"]
    run(go())
