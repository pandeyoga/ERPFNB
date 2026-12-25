"""Keputusan pemilik paket S: opname (M-187, M-188) dan kiriman antar toko (M-196, M-197). Tanpa jaringan.

Peran = peran bawaan instalasi produksi + `ensure_rbac_grants` (seperti instalasi lama yang di-update); stok, opname, dan
kiriman dibuat lewat produsen asli atau HTTP seperti layarnya.
"""
import asyncio
import secrets

import mongomock_motor
import pytest

from core import db as core_db
from core.clock import today_str
from core.exceptions import AuroraException
from tests.race import race, yield_db_ops
from tests.test_p3_u7_race import _code, call

SOD = "APPROVAL_SOD_VIOLATION"
BOS = {"id": "u-bos", "email": "bos@contoh.com", "full_name": "Orang bos", "outlet_ids": ["*"],
       "permissions": ["*", "finance.sod.override"]}
# kode → (peran bawaan, toko)
PEOPLE = {"manager": ("OUTLET_MANAGER", ["o1"]), "manager2": ("OUTLET_MANAGER", ["o2"]), "staff": ("OUTLET_STAFF", ["o1"]),
          "staff2": ("OUTLET_STAFF", ["o2"]), "dapur": ("KITCHEN_STAFF", ["o1"]), "bar": ("BAR_STAFF", ["o1"]),
          "floor": ("FLOOR_STAFF", ["o1"]), "gudang": ("INVENTORY_MANAGER", ["*"]), "gudang2": ("INVENTORY_MANAGER", ["*"])}


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


async def setup_store(mdb) -> None:
    from seed import seed_production as sp
    from services import gl_mapping
    from services.rbac_sync import ensure_rbac_grants
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await ensure_rbac_grants()
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await mdb.outlets.delete_many({})
    await mdb.items.delete_many({})
    for o, name in (("o1", "Toko Satu"), ("o2", "Toko Dua")):
        await mdb.outlets.insert_one({"id": o, "code": o.upper(), "name": name, "brand_id": "b1", "active": True, "status": "active",
                                      "deleted_at": None})
    await mdb.vendors.insert_one({"id": "v1", "code": "V1", "name": "Pemasok Uji", "active": True, "deleted_at": None})
    await mdb.items.insert_many([
        {"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True, "deleted_at": None},
        {"id": "gula", "code": "GLA", "name": "Gula", "unit_default": "kg", "active": True, "deleted_at": None},
        {"id": "susu", "code": "SUS", "name": "Susu UHT", "unit_default": "liter", "active": True, "deleted_at": None,
         "track_batch": True, "track_expiry": True}])
    await mdb.roles.insert_one({"id": "r-bos", "code": "UJI_BOS", "permissions": BOS["permissions"], "deleted_at": None})
    await mdb.users.insert_one({**BOS, "role_ids": ["r-bos"], "status": "active", "deleted_at": None})
    for key, (code, outlets) in PEOPLE.items():
        role = await mdb.roles.find_one({"code": code, "deleted_at": None})
        assert role, code
        await mdb.users.insert_one({"id": f"u-{key}", "email": f"{key}@contoh.com", "full_name": f"Orang {key}",
                                    "outlet_ids": outlets, "role_ids": [role["id"]], "status": "active", "deleted_at": None})


def make_db(monkeypatch, name: str):
    mdb = mongomock_motor.AsyncMongoMockClient()[name]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    run(setup_store(mdb))
    return mdb


@pytest.fixture()
def db(monkeypatch):
    return make_db(monkeypatch, "keputusan_s")


# ───────────────────────────── pembantu ─────────────────────────────

def who(key: str) -> dict:
    return BOS if key == "bos" else {"id": f"u-{key}", "email": f"{key}@contoh.com"}


async def person(key: str) -> dict:
    from core.security import load_active_user
    return await load_active_user(f"u-{key}")


async def ok(app, method, path, body=None, *, by, key=None):
    r = await call(app, method, path, body, user=who(by), key=key)
    assert r.status_code == 200, (by, method, path, r.status_code, r.text[:400])
    return r.json()["data"]


async def no(app, method, path, body=None, *, by, status, code=None) -> str:
    """Harus ditolak → kalimat penolakannya."""
    r = await call(app, method, path, body, user=who(by))
    assert r.status_code == status and (code is None or _code(r) == code), (by, method, path, r.status_code, r.text[:400])
    return r.json()["errors"][0]["message"]


async def buy(outlet: str, item: str, qty: float, cost: int = 10_000, **kw) -> None:
    """Stok masuk lewat GR (berjurnal), supaya kartu stok bisa dibandingkan dengan buku besar."""
    from services import procurement_service as ps
    await ps.post_gr({"vendor_id": "v1", "outlet_id": outlet, "invoice_no": f"INV-{secrets.token_hex(4)}", "lines": [
        {"item_id": item, "item_name": item, "qty_received": qty, "unit": "liter" if item == "susu" else "kg",
         "unit_cost": cost, **kw}]}, user=BOS)


async def use(outlet: str, item: str, qty: float) -> None:
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements
    await record_movements([{"outlet_id": outlet, "item_id": item, "movement_type": MT.ISSUE, "movement_date": today_str(),
                             "qty": -qty, "ref_type": "test", "ref_id": secrets.token_hex(4)}])


async def stock(outlet: str, item: str = "beras") -> float:
    from services._inventory.valuation import stock_rows
    return round(sum(float(r["qty"]) for r in await stock_rows(outlet_id=outlet, item_ids=[item])), 6)


async def limits(db, *, scope=("group", "*"), **data) -> None:
    from services import business_rules_service as rules
    await rules.create_rule({"rule_type": "control_limits_policy", "scope_type": scope[0], "scope_id": scope[1], "name": "Batas",
                             "rule_data": data, "effective_from": "2026-01-01", "active": True}, user=BOS)


async def told(db, key: str, text: str) -> list[dict]:
    return [n async for n in db.notifications.find({"user_id": f"u-{key}", "deleted_at": None}) if text in n["title"]]


async def queue(key: str, kind: str) -> list[dict]:
    from services import approval_service
    return [q for q in await approval_service.build_queue(await person(key)) if q["entity_type"] == kind]


O = "/api/inventory/opname"


async def count(app, counts: dict, *, by="staff", outlet="o1") -> str:
    """Mulai & hitung seperti layar → id sesi."""
    s = await ok(app, "POST", O + "/start", {"outlet_id": outlet}, by=by)
    await ok(app, "PATCH", f"{O}/{s['id']}/lines", {"lines": [{"item_id": i, "counted_qty": q} for i, q in counts.items()]}, by=by)
    return s["id"]


async def submit(app, sid: str, *, by="staff") -> dict:
    pv = await ok(app, "GET", f"{O}/{sid}/submit-preview", by=by)
    done = await ok(app, "POST", f"{O}/{sid}/submit", {"confirmed_item_ids": [x["item_id"] for x in pv["large"]]}, by=by)
    assert (done["status"] == "awaiting_approval") is pv["needs_approval"]       # pratinjau = kenyataan
    return done


async def booked(db, sid: str) -> tuple[int, int]:
    return (await db.inventory_movements.count_documents({"ref_type": "opname", "ref_id": sid, "deleted_at": None}),
            await db.journal_entries.count_documents({"source_type": "opname", "source_id": sid, "deleted_at": None}))


# ───────────────────────────── M-187: batas opname ─────────────────────────────

@pytest.mark.parametrize("hitung, nilai, status", [
    (60, 400_000, "posted"), (50, 500_000, "posted"), (49, 510_000, "awaiting_approval")])
def test_m187_di_bawah_tepat_dan_di_atas_batas(app, db, hitung, nilai, status):
    async def go():
        await buy("o1", "beras", 100)
        sid = await count(app, {"beras": hitung})
        r = await submit(app, sid)
        assert (r["status"], r["variance_abs_value"], r["approval_limit_idr"]) == (status, nilai, 500_000)
        if status == "posted":
            assert await stock("o1") == hitung and await booked(db, sid) == (1, 1) and r["posted_at"]
        else:
            assert await stock("o1") == 100 and await booked(db, sid) == (0, 0) and not r.get("posted_at")
            assert r["people"]["started_by"] == "Orang staff" and r["people"]["counted_by"] == ["Orang staff"]
    run(go())


def test_m187_lebih_dan_kurang_tidak_saling_menghapus(app, db):
    """Lebih Rp 300.000 dan kurang Rp 300.000 = selisih bersih nol, tetapi yang dibandingkan Rp 600.000."""
    async def go():
        await buy("o1", "beras", 100)
        await buy("o1", "gula", 100)
        r = await submit(app, await count(app, {"beras": 130, "gula": 70}))
        assert (r["status"], r["total_variance_value"], r["variance_abs_value"]) == ("awaiting_approval", 0, 600_000)
    run(go())


def test_m187_batas_nol_selalu_menunggu_dan_batas_toko_dipakai(app, db):
    async def go():
        await buy("o1", "beras", 100)
        await buy("o2", "beras", 100)
        await limits(db, opname_approval_idr=0)
        await limits(db, scope=("outlet", "o2"), opname_approval_idr=1_000_000)
        assert (await submit(app, await count(app, {"beras": 100})))["status"] == "awaiting_approval"      # tanpa selisih pun
        r = await submit(app, await count(app, {"beras": 0}, by="staff2", outlet="o2"), by="staff2")
        assert (r["status"], r["approval_limit_idr"]) == ("posted", 1_000_000)                              # tepat Rp 1 juta
    run(go())


def test_m187_opname_tanpa_barang_terhitung_ditolak(app, db):
    """Tanpa satu pun hitungan, bulan itu tidak boleh tampak sudah diopname. Yang tidak dihitung: stoknya tidak berubah."""
    async def go():
        await buy("o1", "beras", 100)
        await buy("o1", "gula", 40)
        s = await ok(app, "POST", O + "/start", {"outlet_id": "o1"}, by="staff")
        url = f"{O}/{s['id']}"
        msg = await no(app, "POST", url + "/submit", {"confirmed_item_ids": []}, by="staff", status=400, code="OPNAME_NOT_COUNTED")
        assert "Belum ada barang yang dihitung" in msg
        await ok(app, "PATCH", url + "/lines", {"lines": [{"item_id": "beras", "counted_qty": 90}]}, by="staff")
        await ok(app, "PATCH", url + "/lines", {"lines": [{"item_id": "beras", "counted_qty": None}]}, by="staff")
        await no(app, "POST", url + "/submit", {"confirmed_item_ids": []}, by="staff", status=400, code="OPNAME_NOT_COUNTED")
        assert (await ok(app, "GET", url, by="staff"))["status"] == "in_progress" and await booked(db, s["id"]) == (0, 0)
        await ok(app, "PATCH", url + "/lines", {"lines": [{"item_id": "beras", "counted_qty": 90}]}, by="staff")
        done = await submit(app, s["id"])
        assert (done["status"], done["counted_items"], done["total_items"]) == ("posted", 1, 2)
        assert (await stock("o1"), await stock("o1", "gula")) == (90, 40)
    run(go())


def test_m188_tim_toko_menghitung_hanya_tokonya(app, db):
    async def go():
        await buy("o1", "beras", 100)
        sid = await count(app, {"beras": 99}, by="staff")                        # dulu layarnya menolak staf toko
        assert (await submit(app, sid, by="manager"))["status"] == "posted"
        await no(app, "POST", O + "/start", {"outlet_id": "o1"}, by="manager2", status=403)
        await no(app, "GET", f"{O}/{sid}", by="manager2", status=404)
        await no(app, "POST", O + "/start", {"outlet_id": "o1"}, by="dapur", status=403)
        gudang = await count(app, {"beras": 98}, by="gudang")                    # tim gudang juga boleh
        assert (await submit(app, gudang, by="gudang"))["status"] == "posted"
    run(go())


def test_m188_yang_ikut_menghitung_tidak_bisa_mengesahkan(app, db):
    async def go():
        await buy("o1", "beras", 100)
        sid = await count(app, {"beras": 40})
        await ok(app, "PATCH", f"{O}/{sid}/lines", {"lines": [{"item_id": "beras", "counted_qty": 41}]}, by="gudang")
        await submit(app, sid, by="manager")
        await no(app, "POST", f"{O}/{sid}/approve", by="manager", status=403)                      # tanpa izin
        await no(app, "POST", f"{O}/{sid}/approve", by="gudang", status=403, code=SOD)             # ikut menghitung
        assert await stock("o1") == 100
        seen = await ok(app, "GET", f"{O}/{sid}", by="gudang2")
        assert seen["viewer"]["can_approve"] and not (await ok(app, "GET", f"{O}/{sid}", by="gudang"))["viewer"]["can_approve"]
        r = await ok(app, "POST", f"{O}/{sid}/approve", {"note": "cocok dengan kartu"}, by="gudang2")
        assert (r["status"], r["people"]["approved_by"]) == ("posted", "Orang gudang2")
        assert await stock("o1") == 41 and await booked(db, sid) == (1, 1)
        for key in ("staff", "manager", "gudang"):
            assert len(await told(db, key, "disahkan")) == 1, key
        await no(app, "POST", f"{O}/{sid}/approve", by="gudang2", status=409)
    run(go())


def test_m188_izin_pengecualian_keuangan_tidak_berlaku_untuk_opname(app, db):
    async def go():
        await buy("o1", "beras", 100)
        sid = await count(app, {"beras": 10}, by="bos")
        await submit(app, sid, by="bos")
        await no(app, "POST", f"{O}/{sid}/approve", by="bos", status=403, code=SOD)
    run(go())


def test_m187_ditolak_kembali_ke_hitungan_dan_selisihnya_tetap(app, db):
    """Barang yang keluar selama menunggu tidak dianggap selisih; barang yang dihitung ulang memakai stok terkini."""
    async def go():
        await buy("o1", "beras", 100)
        await buy("o1", "gula", 100)
        sid = await count(app, {"beras": 40, "gula": 90})
        await submit(app, sid)
        await no(app, "POST", f"{O}/{sid}/reject", {"reason": " "}, by="gudang", status=400)
        await use("o1", "beras", 5)
        r = await ok(app, "POST", f"{O}/{sid}/reject", {"reason": "Rak belakang belum dihitung"}, by="gudang")
        assert (r["status"], r["rejected_reason"]) == ("in_progress", "Rak belakang belum dihitung")
        assert await stock("o1") == 95 and len(await told(db, "staff", "ditolak")) == 1
        await use("o1", "gula", 10)                                              # gula dihitung ulang sesudah ini: 80 dari 90
        await ok(app, "PATCH", f"{O}/{sid}/lines", {"lines": [{"item_id": "gula", "counted_qty": 80}]}, by="staff")
        again = await submit(app, sid)
        assert {ln["item_id"]: ln["variance"] for ln in again["lines"]} == {"beras": -60, "gula": -10}
        await ok(app, "POST", f"{O}/{sid}/approve", by="gudang")
        assert (await stock("o1"), await stock("o1", "gula")) == (35, 80)
    run(go())


def test_m187_barang_masuk_selama_menunggu_tidak_hilang(app, db):
    async def go():
        await buy("o1", "beras", 100)
        sid = await count(app, {"beras": 40})
        await submit(app, sid)
        await buy("o1", "beras", 20)
        await ok(app, "POST", f"{O}/{sid}/approve", by="gudang")
        assert await stock("o1") == 60                                           # 40 terhitung + 20 yang baru masuk
    run(go())


def test_m187_stok_sudah_terpakai_minta_hitung_ulang(app, db):
    async def go():
        await buy("o1", "beras", 100)
        sid = await count(app, {"beras": 40})
        await submit(app, sid)
        await use("o1", "beras", 50)
        await no(app, "POST", f"{O}/{sid}/approve", by="gudang", status=409, code="OPNAME_RECOUNT")
        assert (await ok(app, "GET", f"{O}/{sid}", by="gudang"))["status"] == "awaiting_approval"
        assert await stock("o1") == 50 and await booked(db, sid) == (0, 0)
    run(go())


def test_m187_barang_yang_menunggu_tidak_dibukukan_dua_kali(app, db):
    async def go():
        await buy("o1", "beras", 100)
        await buy("o1", "gula", 100)
        first = await submit(app, await count(app, {"beras": 40}))
        second = await count(app, {"beras": 40})
        msg = await no(app, "POST", f"{O}/{second}/submit", {"confirmed_item_ids": ["beras"]}, by="staff", status=409,
                       code="OPNAME_ITEM_WAITING")
        assert "Beras" in msg and first["doc_no"] in msg
        assert (await submit(app, await count(app, {"gula": 99})))["status"] == "posted"         # barang lain tidak tertahan
        # ditolak, sementara opname lain membukukan beras → hitungan lama tidak boleh dipakai lagi
        await ok(app, "POST", f"{O}/{first['id']}/reject", {"reason": "hitung ulang"}, by="gudang")
        await submit(app, second)
        await ok(app, "POST", f"{O}/{second}/approve", by="gudang")
        await no(app, "POST", f"{O}/{first['id']}/submit", {"confirmed_item_ids": ["beras"]}, by="staff", status=409,
                 code="OPNAME_RECOUNT")
        assert await stock("o1") == 40
    run(go())


def test_m187_disahkan_bersamaan_dibukukan_sekali(app, db, monkeypatch):
    from services._inventory.opname_approval import approve_opname, reject_opname

    async def go():
        await buy("o1", "beras", 100)
        sid = await count(app, {"beras": 40})
        await submit(app, sid)
        g, g2 = await person("gudang"), await person("gudang2")
        yield_db_ops(monkeypatch)
        good, bad = await race(approve_opname(sid, user=g), approve_opname(sid, user=g2), approve_opname(sid, user=g),
                               reject_opname(sid, user=g2, reason="bersamaan"))
        assert len(good) == 1 and all(isinstance(e, AuroraException) and e.status_code == 409 for e in bad), bad
        won = good[0]["status"] == "posted"
        assert await stock("o1") == (40 if won else 100) and await booked(db, sid) == ((1, 1) if won else (0, 0))
    run(go())


def test_m187_antrean_notifikasi_dan_pusat_persetujuan(app, db):
    async def go():
        await buy("o1", "beras", 100)
        sid = await count(app, {"beras": 40})
        doc = await submit(app, sid)
        row, = await queue("gudang", "stock_opname")
        assert (row["entity_id"], row["amount"], row["link"]) == (sid, 600_000, f"/inventory/opname/{sid}")
        assert "kurang Rp 600.000" in row["summary"]
        assert not await queue("staff", "stock_opname") and not await queue("manager", "stock_opname")
        note, = await told(db, "gudang", doc["doc_no"])
        assert "Rp 600.000" in note["body"] and "Rp 500.000" in note["body"] and note["link"] == f"/inventory/opname/{sid}"
        assert not await told(db, "staff", "menunggu disahkan")
        act = {"entity_type": "stock_opname", "entity_id": sid}
        await no(app, "POST", "/api/approvals/quick-action", {**act, "action": "approve"}, by="manager", status=403)
        await ok(app, "POST", "/api/approvals/quick-action", {**act, "action": "reject", "reason": "hitung lagi"}, by="gudang")
        await submit(app, sid)
        assert len(await told(db, "gudang", doc["doc_no"])) == 2                                     # pengajuan ulang diberi tahu lagi
        await ok(app, "POST", "/api/approvals/quick-action", {**act, "action": "approve"}, by="gudang")
        assert await stock("o1") == 40 and not await queue("gudang", "stock_opname")
    run(go())


def test_m187_periode_terkunci_menahan_pengesahan_dan_tutup_buku_mengingatkan(app, db):
    from services._period.checks import closing_checks

    async def go():
        await buy("o1", "beras", 100)
        sid = await count(app, {"beras": 40})
        await submit(app, sid)
        period = today_str()[:7]
        row = next(c for c in (await closing_checks(period))["checks"] if c["id"] == "open_opname")
        assert row["status"] == "warn" and "1 menunggu disahkan" in row["detail"]
        await db.accounting_periods.update_one({"period": period}, {"$set": {"status": "locked", "deleted_at": None}}, upsert=True)
        await no(app, "POST", f"{O}/{sid}/approve", by="gudang", status=400, code="PERIOD_LOCKED")
        assert await stock("o1") == 100
        assert (await db.opname_sessions.find_one({"id": sid}))["status"] == "awaiting_approval"
    run(go())


def test_m187_data_lama_submitted_tampil_sudah_dibukukan(app, db):
    async def go():
        await buy("o1", "beras", 100)
        sid = await count(app, {"beras": 99})
        await submit(app, sid)
        await db.opname_sessions.update_one({"id": sid}, {"$set": {"status": "submitted"},
                                                          "$unset": {"posted_at": "", "posted_by": "", "approval_limit_idr": ""}})
        d = await ok(app, "GET", f"{O}/{sid}", by="staff")
        assert d["status"] == "posted" and d["posted_at"] == d["submitted_at"]
        assert [x["status"] for x in await ok(app, "GET", O + "?status=posted", by="staff")] == ["posted"]
        await no(app, "POST", f"{O}/{sid}/approve", by="gudang", status=409)
    run(go())


def test_m187_pembaca_lain_hanya_memakai_opname_yang_sudah_dibukukan(app, db):
    """Selisih yang masih menunggu belum menjadi temuan "kurang berulang" AI Auditor."""
    from services.ai_audit.auditor import _opname_recurring

    async def go():
        await buy("o1", "beras", 200)
        await submit(app, await count(app, {"beras": 170}))
        sid = await count(app, {"beras": 100})
        await submit(app, sid)
        assert await _opname_recurring("2026-01-01") == []
        await ok(app, "POST", f"{O}/{sid}/approve", by="gudang")
        hit, = await _opname_recurring("2026-01-01")
        assert hit["amount"] == 1_000_000
    run(go())


def test_m187_pratinjau_memberi_tahu_barang_tanpa_harga(app, db):
    """Barang tanpa harga bernilai Rp 0 sehingga tidak menambah selisih; penghitung diberi tahu sebelum mengajukan."""
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements

    async def go():
        await record_movements([{"outlet_id": "o1", "item_id": "gula", "movement_type": MT.OPENING, "movement_date": today_str(),
                                 "qty": 50, "total_cost": 0, "ref_type": "test", "ref_id": "awal"}])
        pv = await ok(app, "GET", f"{O}/{await count(app, {'gula': 48})}/submit-preview", by="staff")
        assert (pv["unpriced"], pv["abs_value"], pv["needs_approval"], pv["approval_limit_idr"]) == (["Gula"], 0, False, 500_000)
    run(go())


# ───────────────────────────── M-196: siapa mengirim, siapa menerima ─────────────────────────────

T = "/api/inventory/transfers"


async def ship(app, qty: float = 60, *, by="manager", send_by=None, item="beras") -> dict:
    t = await ok(app, "POST", T, {"from_outlet_id": "o1", "to_outlet_id": "o2", "lines": [{"item_id": item, "qty": qty}]}, by=by)
    return await ok(app, "POST", f"{T}/{t['id']}/send", by=send_by or by)


async def receive(app, t: dict, got: float, *, by="manager2", reason="Pecah di jalan") -> dict:
    return await ok(app, "POST", f"{T}/{t['id']}/receive", {"lines": [{"line_index": 0, "qty_received": got}],
                                                           "shortage_reason": reason}, by=by)


async def transit(db) -> tuple[float, float]:
    """(nilai dalam perjalanan menurut dokumen, menurut buku besar) — harus selalu sama."""
    from services.ai_finance import reconcile
    r = await reconcile.inventory_vs_gl(BOS)
    assert all(x["selisih"] == 0 for x in r["rows"]), r["rows"]                   # kartu stok = buku besar di kedua toko
    s = r["ringkasan"]
    return s["dalam_perjalanan_buku"], s["dalam_perjalanan_gl"]


def test_m196_manajer_toko_kirim_manajer_tujuan_terima(app, db):
    from services import home_service

    async def go():
        await buy("o1", "beras", 100)
        t = await ship(app)
        assert await stock("o1") == 40 and await transit(db) == (600_000, 600_000)
        note, = await told(db, "manager2", "Barang dalam perjalanan")
        assert "Toko Satu" in note["body"] and note["link"] == f"/inventory/transfers/{t['id']}"
        assert not await told(db, "gudang", "Barang dalam perjalanan")            # toko tujuan sudah punya orangnya
        assert (await ok(app, "GET", "/api/outlet/home", by="manager2"))["incoming_transfer_count"] == 1
        assert (await ok(app, "GET", "/api/outlet/home", by="manager"))["incoming_transfer_count"] == 0
        user = await person("manager2")
        rows = await home_service._inventory_items(user, {"inventory.transfer.receive"})
        assert [x["id"] for x in rows] == ["transfers_in_transit"] and rows[0]["count"] == 1
        got = await ok(app, "GET", f"{T}/{t['id']}", by="manager2")
        assert got["viewer"]["can_receive"] and (got["from_outlet_name"], got["people"]["sent_by"]) == ("Toko Satu", "Orang manager")
        r = await ok(app, "POST", f"{T}/{t['id']}/receive", by="manager2")
        assert r["status"] == "received" and not r.get("shortage_status")
        assert await stock("o2") == 60 and await transit(db) == (0, 0)
    run(go())


def test_m196_hanya_toko_asal_mengirim_dan_toko_tujuan_menerima(app, db):
    async def go():
        await buy("o1", "beras", 100)
        body = {"from_outlet_id": "o1", "to_outlet_id": "o2", "lines": [{"item_id": "beras", "qty": 5}]}
        await no(app, "POST", T, body, by="staff", status=403)
        await no(app, "POST", T, body, by="manager2", status=403)                 # bukan tokonya
        draft = await ok(app, "POST", T, body, by="manager")
        r = await call(app, "POST", f"{T}/{draft['id']}/send", user=who("manager2"))
        assert r.status_code in (403, 404) and await stock("o1") == 100
        await ok(app, "POST", f"{T}/{draft['id']}/send", by="manager")
        r = await call(app, "POST", f"{T}/{draft['id']}/receive", user=who("manager"))
        assert r.status_code in (403, 404) and await stock("o2") == 0
    run(go())


@pytest.mark.parametrize("pembuat, pengirim, penerima", [
    ("gudang", "gudang", "gudang"), ("gudang", "gudang2", "gudang"), ("gudang2", "gudang", "gudang"), ("bos", "bos", "bos")])
def test_m196_pembuat_atau_pengirim_tidak_boleh_menerima(app, db, pembuat, pengirim, penerima):
    async def go():
        await buy("o1", "beras", 100)
        t = await ship(app, by=pembuat, send_by=pengirim)
        await no(app, "POST", f"{T}/{t['id']}/receive", by=penerima, status=403, code=SOD)
        assert await stock("o2") == 0
        d = await ok(app, "GET", f"{T}/{t['id']}", by=penerima)
        assert not d["viewer"]["can_receive"] and "orang lain" in d["viewer"]["receive_reason"]
        assert (await ok(app, "POST", f"{T}/{t['id']}/receive", by="manager2"))["status"] == "received"
    run(go())


# ───────────────────────────── M-197: kurang di jalan ─────────────────────────────

def test_m197_alasan_wajib_berapa_pun_nilainya(app, db):
    async def go():
        await buy("o1", "beras", 100)
        t = await ship(app)
        for reason in (None, "  "):
            msg = await no(app, "POST", f"{T}/{t['id']}/receive", {"lines": [{"line_index": 0, "qty_received": 59}],
                                                                  "shortage_reason": reason}, by="manager2", status=400,
                           code="SHORTAGE_REASON_REQUIRED")
            assert "Beras" in msg
        assert await stock("o2") == 0 and (await db.transfers.find_one({"id": t["id"]}))["status"] == "in_transit"
        r = await receive(app, t, 59, reason="Karung bocor")
        assert (r["shortage_status"], r["shortage_reason"], r["shortage_value"]) == ("booked", "Karung bocor", 10_000)
    run(go())


@pytest.mark.parametrize("terima, nilai, status", [
    (11, 490_000, "booked"), (10, 500_000, "booked"), (9, 510_000, "awaiting_approval")])
def test_m197_di_bawah_tepat_dan_di_atas_batas(app, db, terima, nilai, status):
    async def go():
        await buy("o1", "beras", 100)
        r = await receive(app, await ship(app), terima)
        assert (r["status"], r["shortage_status"], r["shortage_value"]) == ("received", status, nilai)
        assert await stock("o2") == terima                                       # yang diterima selalu masuk stok
        held = nilai if status == "awaiting_approval" else 0
        assert await transit(db) == (held, held)
        assert len(await queue("gudang", "transfer_shortage")) == (1 if held else 0)
    run(go())


def test_m197_batas_dari_pengaturan(app, db):
    async def go():
        await buy("o1", "beras", 100)
        await limits(db, transfer_loss_approval_idr=0)
        assert (await receive(app, await ship(app, 10), 9))["shortage_status"] == "awaiting_approval"
        await limits(db, scope=("outlet", "o2"), transfer_loss_approval_idr=20_000)
        assert (await receive(app, await ship(app, 10), 8))["shortage_status"] == "booked"
    run(go())


def test_m197_disetujui_manajer_gudang_menjadi_rugi(app, db):
    async def go():
        await buy("o1", "beras", 100)
        t = await ship(app, by="manager", send_by="gudang")
        await receive(app, t, 0, reason="Mobil terbalik")
        for by in ("manager", "manager2"):
            await no(app, "POST", f"{T}/{t['id']}/shortage/approve", by=by, status=403)
        await no(app, "POST", f"{T}/{t['id']}/shortage/approve", by="gudang", status=403, code=SOD)       # ia pengirimnya
        assert not await told(db, "gudang", "perlu keputusan")
        note, = await told(db, "gudang2", "perlu keputusan")
        assert "Rp 600.000" in note["body"] and "Mobil terbalik" in note["body"]
        r = await ok(app, "POST", f"{T}/{t['id']}/shortage/approve", {"note": "berita acara lengkap"}, by="gudang2")
        assert r["shortage_status"] == "approved" and r["people"]["shortage_decided_by"] == "Orang gudang2"
        assert await transit(db) == (0, 0) and await stock("o2") == 0
        from services import gl_mapping
        je = await db.journal_entries.find_one({"id": r["journal_entry_loss_id"]})
        loss = await gl_mapping.resolve("loss_breakage")
        assert sum(x["dr"] for x in je["lines"] if x["coa_id"] == loss) == 600_000
        assert len(await told(db, "manager", "disetujui")) == len(await told(db, "manager2", "disetujui")) == 1
        await no(app, "POST", f"{T}/{t['id']}/shortage/approve", by="gudang2", status=409)
    run(go())


def test_m197_ditolak_ketemu_di_tujuan_lalu_sisanya_diputus_lagi(app, db):
    async def go():
        await buy("o1", "beras", 100)
        t = await ship(app)
        await receive(app, t, 0)
        F = f"{T}/{t['id']}/shortage"
        await no(app, "POST", F + "/reject", {"reason": ""}, by="gudang", status=400)
        await no(app, "POST", F + "/fix", {"side": "destination", "lines": [{"line_index": 0, "qty": 1}]}, by="manager2", status=409)
        r = await ok(app, "POST", F + "/reject", {"reason": "Cek gudang belakang"}, by="gudang")
        assert (r["shortage_status"], r["shortage_note"]) == ("rejected", "Cek gudang belakang")
        assert await transit(db) == (600_000, 600_000) and len(await told(db, "manager2", "diperiksa lagi")) == 1
        assert (await ok(app, "GET", f"{T}/{t['id']}", by="manager2"))["viewer"]["can_fix"] == ["destination"]
        body = {"side": "destination", "lines": [{"line_index": 0, "qty": 40}]}
        await no(app, "POST", F + "/fix", body, by="manager2", status=400, code="SHORTAGE_REASON_REQUIRED")
        await no(app, "POST", F + "/fix", {**body, "lines": [{"line_index": 0, "qty": 61}]}, by="manager2", status=400)
        r = await ok(app, "POST", F + "/fix", {**body, "reason": "Sisanya basah"}, by="manager2")
        assert (r["shortage_status"], r["shortage_value"]) == ("awaiting_approval", 200_000)       # di bawah batas pun diputus lagi
        assert await stock("o2") == 40 and await transit(db) == (200_000, 200_000)
        asks = await told(db, "gudang", "perlu keputusan")
        assert len(asks) == 2
        assert {"di atas batas" in n["body"] for n in asks} == {True, False}                         # sisanya bukan karena batas
        assert any(n["body"].startswith("Sebagian sudah ketemu. Sisanya masih kurang Rp 200.000") for n in asks)
        assert (r["shortage_decided_by"], r["shortage_decided_at"], r["shortage_note"]) == (None, None, None)
        row, = await queue("gudang", "transfer_shortage")
        assert (row["outlet_name"], row["requested_by_name"]) == ("Toko Dua", "Orang manager2")      # toko & orang yang melaporkan
        assert "inventory." not in (await ok(app, "GET", f"{T}/{t['id']}", by="manager2"))["viewer"]["shortage"]["reason"]
        await ok(app, "POST", F + "/approve", by="gudang")
        assert await transit(db) == (0, 0) and await stock("o2") == 40
    run(go())


def test_m197_ditolak_ternyata_masih_di_toko_asal(app, db):
    async def go():
        await buy("o1", "beras", 100)
        t = await ship(app)
        await receive(app, t, 5)
        F = f"{T}/{t['id']}/shortage"
        await ok(app, "POST", "/api/approvals/quick-action", {"entity_type": "transfer_shortage", "entity_id": t["id"],
                                                              "action": "reject", "reason": "Cek toko asal"}, by="gudang")
        body = {"side": "origin", "lines": [{"line_index": 0, "qty": 55}]}
        r = await call(app, "POST", F + "/fix", body, user=who("manager2"))        # orang toko tujuan bukan sisi asal
        assert r.status_code in (403, 404)
        r = await ok(app, "POST", F + "/fix", body, by="manager")
        assert (r["shortage_status"], r["shortage_value"], r["lines"][0]["qty_returned"]) == ("resolved", 0, 55)
        assert (await stock("o1"), await stock("o2")) == (95, 5) and await transit(db) == (0, 0)
        assert not await queue("gudang", "transfer_shortage")
    run(go())


def test_m197_satu_orang_tidak_mengurus_dua_sisi(app, db):
    async def go():
        await buy("o1", "beras", 100)
        t = await ship(app, by="gudang")
        await receive(app, t, 0, by="gudang2")
        F = f"{T}/{t['id']}/shortage"
        await no(app, "POST", F + "/approve", by="gudang2", status=403, code=SOD)                  # penerimanya
        await ok(app, "POST", F + "/reject", {"reason": "cari dulu"}, by="bos")
        for side, by in (("destination", "gudang"), ("origin", "gudang2")):
            await no(app, "POST", F + "/fix", {"side": side, "lines": [{"line_index": 0, "qty": 60}]}, by=by, status=403, code=SOD)
        assert (await stock("o1"), await stock("o2")) == (40, 0)
    run(go())


def test_m197_keputusan_dan_perbaikan_bersamaan_hanya_sekali(app, db, monkeypatch):
    from services._inventory.transfer_shortage import approve_shortage, fix_shortage, reject_shortage

    async def go():
        await buy("o1", "beras", 200)
        g, g2, m, m2 = [await person(k) for k in ("gudang", "gudang2", "manager", "manager2")]
        a, b = await ship(app), await ship(app)
        for t in (a, b):
            await receive(app, t, 0)
        await reject_shortage(b["id"], user=g, reason="cari dulu")
        yield_db_ops(monkeypatch)
        good, bad = await race(*(approve_shortage(a["id"], user=u) for u in (g, g2, g)))
        assert len(good) == 1 and all(isinstance(e, AuroraException) and e.status_code == 409 for e in bad), bad
        good, bad = await race(*(fix_shortage(b["id"], user=u, side=side, lines=[{"line_index": 0, "qty": 60}])
                                 for u, side in ((m2, "destination"), (m, "origin"), (m2, "destination"))))
        assert len(good) == 1 and all(isinstance(e, AuroraException) and e.status_code == 409 for e in bad), bad
        assert await stock("o1") + await stock("o2") == 140                       # 200 − 60 yang disetujui rugi
        assert await transit(db) == (0, 0)
    run(go())


def test_m197_barang_ketemu_kembali_ke_batch_yang_benar(app, db):
    async def go():
        await limits(db, transfer_loss_approval_idr=0)
        await buy("o1", "susu", 5, 20_000, batch_no="A", expiry_date="2027-01-10")
        await buy("o1", "susu", 10, 20_000, batch_no="B", expiry_date="2027-03-10")
        t = await ship(app, 8, item="susu")                                      # FEFO: A 5 + B 3
        await receive(app, t, 6)                                                 # A 5 + B 1; kurang = B 2
        await ok(app, "POST", f"{T}/{t['id']}/shortage/reject", {"reason": "cari"}, by="gudang")
        await ok(app, "POST", f"{T}/{t['id']}/shortage/fix", {"side": "destination", "lines": [{"line_index": 0, "qty": 2}]}, by="manager2")
        left: dict = {}
        async for x in db.inventory_batches.find({"outlet_id": "o2", "item_id": "susu"}):
            left[x["batch_no"]] = left.get(x["batch_no"], 0) + x["qty_remaining"]
        assert left == {"A": 5, "B": 3} and await stock("o2", "susu") == 8
    run(go())
