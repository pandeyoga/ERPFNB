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
          "floor": ("FLOOR_STAFF", ["o1"]), "gudang": ("INVENTORY_MANAGER", ["*"]),
          "gudang2": ("INVENTORY_MANAGER", ["o1", "o2"])}                 # tingkat Group lewat daftar semua toko (data contoh)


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


def test_opname_batch_yang_belum_dihitung_ditanyakan_sebelum_diajukan(app, db):
    """Satu dari tiga batch diisi: barangnya belum selesai dihitung, dan pengajuannya menyebut batch yang tertinggal."""
    async def go():
        for no_, qty, exp in (("A", 10, "2027-01-01"), ("B", 5, "2027-02-01"), ("C", 4, "2027-03-01")):
            await buy("o1", "susu", qty, batch_no=no_, expiry_date=exp)
        s = await ok(app, "POST", O + "/start", {"outlet_id": "o1"}, by="staff")
        ids = {b["batch_no"]: b["batch_id"] for b in s["lines"][0]["batches"]}

        async def fill(**qty) -> dict:
            return await ok(app, "PATCH", f"{O}/{s['id']}/lines", {"lines": [
                {"item_id": "susu", "batch_id": ids[k], "counted_qty": v} for k, v in qty.items()]}, by="staff")
        assert (await fill(A=9))["counted_items"] == 0
        pv = await ok(app, "GET", f"{O}/{s['id']}/submit-preview", by="staff")
        row, = pv["partial_batches"]
        assert (pv["counted_items"], row["item_name"], row["missing"], row["total"]) == (0, "Susu UHT", 2, 3)
        assert [(b["batch_no"], b["expiry_date"], b["system_qty"]) for b in row["batches"]] == [("B", "2027-02-01", 5), ("C", "2027-03-01", 4)]
        msg = await no(app, "POST", f"{O}/{s['id']}/submit", {}, by="staff", status=409, code="OPNAME_PARTIAL_BATCHES")
        assert "Susu UHT (2 dari 3 batch)" in msg and await stock("o1", "susu") == 19
        # selisih besar di barang yang sama disebut sekaligus: satu konfirmasi tidak meloloskan yang belum ditanyakan
        await fill(A=1_000)
        both = await no(app, "POST", f"{O}/{s['id']}/submit", {}, by="staff", status=409, code="OPNAME_LARGE_VARIANCE")
        assert "jauh dari stok sistem: Susu UHT" in both and "Susu UHT (2 dari 3 batch)" in both
        await fill(A=9)
        assert (await fill(B=5, C=0))["counted_items"] == 1                      # 0 = batchnya habis, sudah dihitung
        assert (await ok(app, "GET", f"{O}/{s['id']}/submit-preview", by="staff"))["partial_batches"] == []
        await fill(C=None)
        done = await ok(app, "POST", f"{O}/{s['id']}/submit", {"confirmed_item_ids": ["susu"]}, by="staff")
        assert (done["status"], done["counted_items"]) == ("posted", 0) and await stock("o1", "susu") == 18
    run(go())


# ───────────────────────────── bulan opname: bulan lalu dibukukan ke bulan lalu (M-030) ─────────────────────────────

@pytest.fixture()
def jam(monkeypatch):
    """Jam yang bisa dipindah: `jam("2026-12-02")`. Tiap stempel maju sedikit supaya urutan kejadian tetap terbaca."""
    from datetime import datetime, timedelta

    from core import clock
    at = {}

    def move(day: str, hour: int = 9):
        at["t"] = datetime(*map(int, day.split("-")), hour, tzinfo=clock.TZ)

    def now_utc():
        at["t"] += timedelta(milliseconds=1)
        return at["t"].astimezone(clock.UTC)
    monkeypatch.setattr(clock, "now_local", lambda: at["t"])
    monkeypatch.setattr(clock, "now_utc", now_utc)
    move("2026-11-20")
    return move


async def sell(db, day: str, amount: int = 5_000_000) -> None:
    from tests.test_p3_money_f3 import _sales
    await _sales(db, "o1", day, (amount, 0, 0), [("CASH", amount)])


async def opname(app, period: str, counts: dict, *, by="staff") -> str:
    s = await ok(app, "POST", O + "/start", {"outlet_id": "o1", "period": period}, by=by)
    await recount(app, s["id"], counts, by=by)
    return s["id"]


async def recount(app, sid: str, counts: dict, *, by="staff") -> dict:
    return await ok(app, "PATCH", f"{O}/{sid}/lines", {"lines": [{"item_id": i, "counted_qty": q} for i, q in counts.items()]}, by=by)


async def journals(db, sid: str) -> dict[str, float]:
    """{tanggal jurnal: HPP bersih (Dr − Cr)} semua jurnal opname ini; periode jurnal = bulan tanggalnya."""
    out = {}
    async for je in db.journal_entries.find({"source_type": "opname", "source_id": {"$regex": f"^{sid}"}, "deleted_at": None}):
        assert je["period"] == je["entry_date"][:7]
        out[je["entry_date"]] = sum(ln["dr"] - ln["cr"] for ln in je["lines"] if ln["coa_code"].startswith("5"))
    return out


async def at(day: str, item: str = "beras") -> tuple[float, float]:
    """(jumlah, nilai) stok o1 per akhir `day`."""
    from services._inventory.valuation import stock_rows
    r = await stock_rows(outlet_id="o1", item_ids=[item], as_of=day)
    return (r[0]["qty"], r[0]["value"]) if r else (0, 0)


async def same_as_books(*days: str) -> None:
    """Kartu stok = saldo buku besar per tiap tanggal (tanpa baris = keduanya nol)."""
    from services.ai_finance import reconcile
    seen = {day: (await reconcile.inventory_vs_gl(BOS, as_of=day))["rows"] for day in days}
    assert any(seen.values()) and all(x["selisih"] == 0 for rows in seen.values() for x in rows), seen


async def unfinished(period: str) -> bool:
    """Tanda M-030 "Belum opname: laba belum final" di Laba Rugi bulan itu."""
    from services._finance.reports import profit_loss
    return not (await profit_loss(period=period))["opname"]["final"]


async def hpp(period: str) -> float:
    from services._finance.reports import profit_loss
    return next(x["total"] for x in (await profit_loss(period=period))["sections"] if x["key"] == "cogs")


async def close(period: str) -> None:
    from services._period import close_period
    await close_period(period, user=BOS)


def test_opname_bulan_lalu_masuk_laba_rugi_bulan_lalu(app, db, jam):
    """Dihitung 2 Des untuk November: jurnal, mutasi, dan `opname_date` 30 Nov; HPP dan tanda M-030 ikut November. Barang yang
    datang sebelum dihitung maupun sesudahnya tidak mengganggu, dan harga Desember tidak masuk HPP November."""
    async def go():
        await limits(db, opname_approval_idr=2_000_000)
        await buy("o1", "beras", 100, 10_000)
        await sell(db, "2026-11-20")
        assert await unfinished("2026-11")
        jam("2026-12-02")
        await sell(db, "2026-12-01")
        await buy("o1", "beras", 50, 20_000)                                     # datang sebelum dihitung
        assert [(c["period"], c["book_date"], c["closed"]) for c in await ok(app, "GET", O + "/periods", by="staff")] == [
            ("2026-12", "2026-12-02", False), ("2026-11", "2026-11-30", False)]
        sid = await opname(app, "2026-11", {"beras": 60})
        jam("2026-12-04")
        await buy("o1", "beras", 20, 20_000)                                     # datang sesudah dihitung, sebelum diajukan
        d = await ok(app, "GET", f"{O}/{sid}", by="staff")
        assert (d["period"], d["counted_on"], d["booking"]["date"], d["booking"]["problem"]) == ("2026-11", "2026-12-02", "2026-11-30", None)
        pv = await ok(app, "GET", f"{O}/{sid}/submit-preview", by="staff")
        assert (pv["book_date"], pv["loss_value"], pv["late_items"]) == ("2026-11-30", 900_000, 0)
        assert [(m["item_name"], m["qty"]) for m in pv["moved"]] == [("Beras", 20)]
        done = await submit(app, sid)
        assert (done["status"], done["opname_date"], done["counted_on"]) == ("posted", "2026-11-30", "2026-12-02")
        assert await journals(db, sid) == {"2026-11-30": 900_000}                # 90 kg × harga November
        mv = await db.inventory_movements.find_one({"ref_id": sid})
        assert (mv["movement_date"], mv["qty"], mv["counted_on"]) == ("2026-11-30", -90, "2026-12-02")
        assert (await at("2026-11-30"), await at("2026-12-02"), await at("2026-12-04")) == (
            (10, 100_000), (60, 1_100_000), (80, 1_500_000))
        await same_as_books("2026-11-30", "2026-12-02", "2026-12-04")
        assert not await unfinished("2026-11") and await hpp("2026-11") == 900_000
        assert await unfinished("2026-12") and await hpp("2026-12") == 0         # Desember tetap harus diopname sendiri
        assert (await submit(app, await opname(app, "2026-12", {"beras": 80})))["opname_date"] == "2026-12-04"
        assert not await unfinished("2026-12")
    run(go())


def test_opname_bulan_lalu_kekurangan_sesudah_bulan_itu_dipisah(app, db, jam):
    """Kurang 160 kg padahal per 30 Nov hanya ada 100 kg: 60 kg pasti habis di Desember. Tanpa dipisah, stok per 30 Nov minus
    dan HPP November kebesaran."""
    async def go():
        await buy("o1", "beras", 100, 10_000)
        await sell(db, "2026-11-20")
        jam("2026-12-05")
        await buy("o1", "beras", 100, 20_000)
        await sell(db, "2026-12-04")
        sid = await opname(app, "2026-11", {"beras": 40})
        pv = await ok(app, "GET", f"{O}/{sid}/submit-preview", by="staff")
        assert (pv["loss_value"], pv["late_items"], pv["late_value"]) == (2_200_000, 1, 1_200_000)
        done = await submit(app, sid)
        assert done["variance_loss_value"] == 2_200_000
        done = await ok(app, "POST", f"{O}/{sid}/approve", by="gudang")
        assert (done["opname_date"], done["late_booked_on"], done["variance_loss_value"]) == ("2026-11-30", "2026-12-05", 2_200_000)
        assert await journals(db, sid) == {"2026-11-30": 1_000_000, "2026-12-05": 1_200_000}
        assert (await at("2026-11-30"), await at("2026-12-05")) == ((0, 0), (40, 800_000))
        await same_as_books("2026-11-30", "2026-12-05")
        linked = {m["movement_date"]: m["journal_entry_id"] async for m in db.inventory_movements.find({"ref_id": sid})}
        assert linked == {"2026-11-30": done["journal_entry_id"], "2026-12-05": done["late_journal_entry_id"]}
        # jurnal Desember dari opname November tidak membuat Desember tampak sudah diopname
        assert not await unfinished("2026-11") and await unfinished("2026-12")
    run(go())


def test_opname_bulan_lalu_sebagian_dilengkapi_opname_kedua(app, db, jam):
    """Dua opname November yang saling melengkapi menghilangkan tanda November; barang yang baru ada di Desember tidak ditagih."""
    from services._finance.store_results import opname_note

    async def go():
        await buy("o1", "beras", 100)
        await buy("o1", "gula", 10)
        await sell(db, "2026-11-20")
        jam("2026-12-03")
        await buy("o1", "susu", 5, batch_no="D", expiry_date="2027-01-01")
        await submit(app, await opname(app, "2026-11", {"beras": 98}))
        note = await opname_note("2026-11-01", "2026-11-30")
        assert (note["final"], note["badge"]) == (False, "Opname baru 1 dari 2 barang: laba belum final")
        await submit(app, await opname(app, "2026-11", {"gula": 9}))
        assert not await unfinished("2026-11") and await hpp("2026-11") == 30_000
    run(go())


def test_opname_bulan_lalu_batch_tetap_sama_dengan_stok(app, db, jam):
    async def go():
        await buy("o1", "susu", 10, 10_000, batch_no="N", expiry_date="2027-02-01")
        jam("2026-12-03")
        await buy("o1", "susu", 10, 20_000, batch_no="D", expiry_date="2027-01-01")
        s = await ok(app, "POST", O + "/start", {"outlet_id": "o1", "period": "2026-11"}, by="staff")
        ids = {b["batch_no"]: b["batch_id"] for b in s["lines"][0]["batches"]}
        await ok(app, "PATCH", f"{O}/{s['id']}/lines", {"lines": [
            {"item_id": "susu", "batch_id": ids["N"], "counted_qty": 6}, {"item_id": "susu", "batch_id": ids["D"], "counted_qty": 11}]},
            by="staff")
        await submit(app, s["id"])
        rows = {b["batch_no"]: b async for b in db.inventory_batches.find({"item_id": "susu"})}
        assert {k: b["qty_remaining"] for k, b in rows.items()} == {"N": 6, "D": 11} and await stock("o1", "susu") == 17
        assert rows["D"]["first_in_date"] == "2026-12-03"                        # batch Desember tidak tampak masuk November
        assert await at("2026-11-30", "susu") == (7, 70_000) and await journals(db, s["id"]) == {"2026-11-30": 30_000}
        await same_as_books("2026-11-30", "2026-12-03")
    run(go())


async def excel_total(day: str) -> tuple[float, float]:
    """Total nilai di laporan Excel stok dan valuasi per `day`."""
    from services.reports_excel_inventory_service import generate_inventory_valuation_excel, generate_stock_balance_excel
    out = []
    for make, label, col in ((generate_stock_balance_excel, 4, 7), (generate_inventory_valuation_excel, 0, 3)):
        rows = (await make(as_of_date=day)).active.iter_rows(values_only=True)
        out.append(next((r[col] for r in rows if r[label] == "TOTAL"), 0))
    return tuple(out)


@pytest.mark.parametrize("nov, des, kirim, hitung, koreksi", [
    (10_000, 20_000, 5, 5, 25_000),         # sisa 5 kg semuanya beli Desember: bernilai 100.000
    (20_000, 10_000, 5, 5, -25_000),        # harga turun: HPP Desember yang berkurang
    (10_000, 20_000, 10, 0, 50_000),        # sekarang pun habis: tidak ada nilai yang menempel di 0 kg
    (10_000, 20_000, 0, 10, 0)])            # belum ada yang keluar sesudahnya: tidak perlu koreksi
def test_opname_bulan_lalu_habis_dinilai_dengan_harga_bulan_itu(app, db, jam, nov, des, kirim, hitung, koreksi):
    """Stok 30 Nov (10 kg) ternyata habis. Kiriman Desember sudah telanjur dinilai dengan harga campuran; selisih harganya masuk
    HPP Desember, bukan mengubah HPP November atau menempel pada stok."""
    async def go():
        await limits(db, opname_approval_idr=5_000_000)
        await buy("o1", "beras", 10, nov)
        await buy("o1", "gula", 1, 1_000)
        await sell(db, "2026-11-20")
        jam("2026-12-05")
        await buy("o1", "beras", 10, des)
        if kirim:
            await ship(app, kirim)
        sid = await opname(app, "2026-11", {"beras": hitung})
        pv = await ok(app, "GET", f"{O}/{sid}/submit-preview", by="staff")
        assert (pv["net_value"], pv["late_items"], pv["price_fix_value"]) == (-10 * nov - koreksi, 0, koreksi)
        done = await submit(app, sid)
        assert done["total_variance_value"] == -10 * nov - koreksi and done["lines"][0]["variance_value"] == -10 * nov - koreksi
        assert await journals(db, sid) == {"2026-11-30": 10 * nov, **({"2026-12-05": koreksi} if koreksi else {})}
        assert await at("2026-11-30") == (0, 0) and await at("2026-12-05") == (hitung, hitung * des)
        assert await hpp("2026-11") == 10 * nov and await hpp("2026-12") == koreksi
        await same_as_books("2026-11-30", "2026-12-05")
        assert await excel_total("2026-11-30") == (1_000, 1_000)                 # tinggal gula
        assert await excel_total("2026-12-05") == (hitung * des + 1_000, hitung * des + 1_000)
    run(go())


def test_opname_bulan_lalu_hampir_habis_di_beberapa_batch(app, db, jam):
    """Tinggal 1 liter per 30 Nov: nilainya seharga beli November. Dengan harga sekarang, sisa itu bernilai minus."""
    async def go():
        await limits(db, opname_approval_idr=5_000_000)
        for no_, qty, exp in (("N1", 6, "2027-02-01"), ("N2", 4, "2027-03-01")):
            await buy("o1", "susu", qty, 10_000, batch_no=no_, expiry_date=exp)
        jam("2026-12-05")
        await buy("o1", "susu", 90, 40_000, batch_no="D", expiry_date="2027-04-01")
        await ship(app, 30, item="susu")                                         # N1, N2, dan 20 dari D, harga campuran 37.000
        for no_, exp in (("N1", "2027-02-01"), ("N2", "2027-03-01")):            # nomor batch yang sama datang lagi
            await buy("o1", "susu", 5, 40_000, batch_no=no_, expiry_date=exp)
        sid = await count_batches(app, "2026-11", "susu", {"N1": 0, "N2": 0, "D": 70})
        await submit(app, sid)                                                   # N1 −5; N2 −4 per 30 Nov dan −1 hari ini
        assert await at("2026-11-30", "susu") == (1, 10_000) and await at("2026-12-05", "susu") == (70, 2_800_000)
        assert (await journals(db, sid))["2026-11-30"] == 90_000
        await same_as_books("2026-11-30", "2026-12-05")
    run(go())


def test_koreksi_harga_opname_dibatalkan_utuh_bila_jurnalnya_gagal(app, db, jam, monkeypatch):
    from services import journal_service

    async def go():
        await buy("o1", "beras", 10, 10_000)
        jam("2026-12-05")
        await buy("o1", "beras", 10, 20_000)
        await ship(app, 5)
        sid = await opname(app, "2026-11", {"beras": 5})
        before = await db.inventory_cost_balances.find_one({"id": "o1:beras"})

        async def broken(*_a, **_k):
            raise RuntimeError("jurnal gagal")
        with monkeypatch.context() as m:
            m.setattr(journal_service, "post_for_opname", broken)
            assert (await call(app, "POST", f"{O}/{sid}/submit", {}, user=who("staff"))).status_code == 500
        after = await db.inventory_cost_balances.find_one({"id": "o1:beras"})
        assert (after["qty"], after["value_sen"]) == (before["qty"], before["value_sen"]) == (15, 22_500_000)
        assert await db.inventory_movements.count_documents({"ref_id": sid}) == 0
        assert (await submit(app, sid))["status"] == "posted" and await at("2026-12-05") == (5, 100_000)
    run(go())


def test_laporan_stok_per_tanggal_memuat_barang_nol_yang_masih_bernilai(app, db, jam):
    """Barang rusak bertanggal 30 Nov yang baru dicatat Desember dinilai dengan harga campuran, jadi per 30 Nov ada 0 kg yang
    masih bernilai. Laporan Excel tetap sama dengan buku besar."""
    async def go():
        await buy("o1", "beras", 10, 10_000)
        jam("2026-12-05")
        await buy("o1", "beras", 10, 20_000)
        a = await ok(app, "POST", "/api/inventory/adjustments", {"outlet_id": "o1", "reason": "damage", "adjustment_date": "2026-11-30",
                                                                "lines": [{"item_id": "beras", "qty_delta": -10}]}, by="gudang")
        await ok(app, "POST", f"/api/inventory/adjustments/{a['id']}/approve", by="bos")
        assert await at("2026-11-30") == (0, -50_000)
        await same_as_books("2026-11-30", "2026-12-05")
        assert await excel_total("2026-11-30") == (-50_000, -50_000) and await excel_total("2026-12-05") == (150_000, 150_000)
    run(go())


async def count_batches(app, period: str, item: str, counts: dict) -> str:
    s = await ok(app, "POST", O + "/start", {"outlet_id": "o1", "period": period}, by="staff")
    ids = {b["batch_no"]: b["batch_id"] for ln in s["lines"] if ln["item_id"] == item for b in ln["batches"]}
    await ok(app, "PATCH", f"{O}/{s['id']}/lines", {"lines": [
        {"item_id": item, "batch_id": ids[k], "counted_qty": v} for k, v in counts.items()]}, by="staff")
    return s["id"]


@pytest.mark.parametrize("hitung, nov, des", [
    ({"N": 9, "D": 7}, -1, -3),              # batch D baru datang Desember: kurangnya tidak mungkin di November
    ({"N": 11, "D": 7}, 0, -2),              # 1 liter tertukar label batch: bukan untung November dan rugi Desember
    ({"N": 10, "D": 0}, 0, -10)])
def test_opname_bulan_lalu_kekurangan_batch_bulan_ini_dicatat_bulan_ini(app, db, jam, hitung, nov, des):
    async def go():
        await limits(db, opname_approval_idr=5_000_000)
        await buy("o1", "susu", 10, 10_000, batch_no="N", expiry_date="2027-02-01")
        jam("2026-12-25")
        await buy("o1", "susu", 10, 10_000, batch_no="D", expiry_date="2027-01-01")
        sid = await count_batches(app, "2026-11", "susu", hitung)
        pv = await ok(app, "GET", f"{O}/{sid}/submit-preview", by="staff")
        assert (pv["late_items"], pv["late_value"]) == (1, -des * 10_000)
        await submit(app, sid)
        assert await at("2026-11-30", "susu") == (10 + nov, (10 + nov) * 10_000)
        assert await at("2026-12-25", "susu") == (sum(hitung.values()), sum(hitung.values()) * 10_000)
        assert {b["batch_no"]: b["qty_remaining"] async for b in db.inventory_batches.find({"item_id": "susu"})} == hitung
        got = {d: v for d, v in (await journals(db, sid)).items() if v}
        assert got == {d: -q * 10_000 for d, q in (("2026-11-30", nov), ("2026-12-25", des)) if q}
        await same_as_books("2026-11-30", "2026-12-25")
    run(go())


def test_opname_bulan_lalu_stok_dari_sebelum_pelacakan_batch_tetap_bulan_lalu(app, db, jam):
    """Batch tanpa nomor (stok yang sudah ada sebelum pelacakan dinyalakan) tidak punya riwayat mutasi per batch. Kekurangannya
    tetap masuk bulan opnamenya, bukan disangka batch baru."""
    from services._inventory import batches

    async def go():
        await buy("o1", "beras", 10)
        jam("2026-12-10")
        await db.items.update_one({"id": "beras"}, {"$set": {"track_expiry": True}})
        await batches.sync_item("beras")
        sid = await count_batches(app, "2026-11", "beras", {None: 7})
        await submit(app, sid)
        assert await journals(db, sid) == {"2026-11-30": 30_000} and await at("2026-11-30") == (7, 70_000)
    run(go())


def test_opname_hanya_bulan_ini_atau_bulan_lalu_yang_belum_ditutup(app, db, jam):
    async def go():
        await buy("o1", "beras", 100)
        jam("2026-12-25")
        for period, words in (("2027-01", "Jan 2027 belum berjalan"), ("2026-10", "Okt 2026 sudah lewat lebih dari satu bulan")):
            msg = await no(app, "POST", O + "/start", {"outlet_id": "o1", "period": period}, by="staff", status=400, code="OPNAME_PERIOD")
            assert words in msg and "Des 2026 (bulan ini) atau Nov 2026 (bulan lalu)" in msg
        await close("2026-11")
        msg = await no(app, "POST", O + "/start", {"outlet_id": "o1", "period": "2026-11"}, by="staff", status=400, code="PERIOD_CLOSED")
        assert msg == ("Buku Nov 2026 sudah ditutup, jadi opname tidak bisa dibukukan ke bulan itu. Pilih Des 2026, atau minta "
                       "manajer keuangan membuka kembali buku Nov 2026.")
        assert [(c["period"], c["closed"]) for c in await ok(app, "GET", O + "/periods", by="staff")] == [("2026-12", False), ("2026-11", True)]
        assert await db.opname_sessions.count_documents({}) == 0
        assert (await ok(app, "POST", O + "/start", {"outlet_id": "o1"}, by="staff"))["period"] == "2026-12"
    run(go())


def test_opname_berjalan_yang_bulannya_ditutup_pindah_bulan_tanpa_hitung_ulang(app, db, jam):
    from services._period.checks import closing_checks

    async def warned(period: str) -> dict:
        return next(c for c in (await closing_checks(period))["checks"] if c["id"] == "open_opname")

    async def go():
        await buy("o1", "beras", 100)
        jam("2026-12-03")
        sid = await opname(app, "2026-11", {"beras": 98})
        other = await opname(app, "2026-12", {"beras": 98})
        row = await warned("2026-11")                                            # hanya opname November yang disebut
        doc = (await ok(app, "GET", f"{O}/{sid}", by="staff"))["doc_no"]
        assert (row["status"], row["count"]) == ("warn", 1) and f"{doc} Toko Satu" in row["detail"] and "Nov 2026 ditutup" in row["detail"]
        assert (await warned("2026-12"))["count"] == 2
        await close("2026-11")
        for path, method in (("submit-preview", "GET"), ("submit", "POST")):
            msg = await no(app, method, f"{O}/{sid}/{path}", by="staff", status=400, code="PERIOD_CLOSED")
            assert "Buku Nov 2026 sudah ditutup" in msg and "Ganti periode opname ini ke Des 2026" in msg
        assert (await ok(app, "GET", f"{O}/{sid}", by="staff"))["booking"]["problem"] == msg
        assert await stock("o1") == 100
        await no(app, "PATCH", f"{O}/{sid}/period", {"period": "2026-10"}, by="staff", status=400)
        await no(app, "PATCH", f"{O}/{sid}/period", {"period": "2026-12"}, by="staff2", status=404)
        d = await ok(app, "PATCH", f"{O}/{sid}/period", {"period": "2026-12"}, by="staff")
        assert (d["period"], d["counted_items"], d["booking"]["problem"]) == ("2026-12", 1, None)
        await submit(app, sid)
        assert await journals(db, sid) == {"2026-12-03": 20_000}
        await no(app, "PATCH", f"{O}/{sid}/period", {"period": "2026-12"}, by="staff", status=409)      # sudah dibukukan
        await ok(app, "POST", f"{O}/{other}/cancel", by="staff")
    run(go())


def test_opname_disahkan_bulan_berikutnya_tetap_masuk_bulan_opnamenya(app, db, jam):
    async def go():
        jam("2026-12-01")
        await buy("o1", "beras", 100)
        jam("2026-12-30")
        sid = await count(app, {"beras": 40})
        doc = await submit(app, sid)
        assert (doc["status"], doc["opname_date"]) == ("awaiting_approval", "2026-12-30")
        assert "30 Des 2026" in (await told(db, "gudang", doc["doc_no"]))[0]["body"]
        jam("2027-01-03")
        await buy("o1", "beras", 10)
        await close("2026-12")
        d = await ok(app, "GET", f"{O}/{sid}", by="gudang")
        msg = await no(app, "POST", f"{O}/{sid}/approve", by="gudang", status=400, code="PERIOD_CLOSED")
        assert d["booking"]["problem"] == msg and "Tolak opname ini supaya tim toko memindahkannya ke Jan 2027" in msg
        assert "membuka kembali buku Des 2026" in msg and await stock("o1") == 110
        from services._period import reopen_period
        await reopen_period("2026-12", user=BOS, reason="Opname belum disahkan")
        await ok(app, "POST", f"{O}/{sid}/approve", by="gudang")
        assert await journals(db, sid) == {"2026-12-30": 600_000} and await stock("o1") == 50
        await same_as_books("2026-12-30", "2027-01-03")
    run(go())


@pytest.mark.parametrize("menunggu", [False, True])
def test_opname_lama_bertanggal_bulan_lain_mengikuti_periodenya(app, db, jam, menunggu):
    """Sesi dari sebelum aturan ini: periode November tetapi `opname_date` 25 Des."""
    async def go():
        await limits(db, opname_approval_idr=0 if menunggu else 5_000_000)
        await buy("o1", "beras", 100)
        jam("2026-12-25")
        sid = await opname(app, "2026-11", {"beras": 98})
        if menunggu:
            await submit(app, sid)
        await db.opname_sessions.update_one({"id": sid}, {"$set": {"opname_date": "2026-12-25"}, "$unset": {"counted_on": ""}})
        d = await ok(app, "GET", f"{O}/{sid}", by="gudang")
        assert (d["booking"]["date"], d["counted_on"]) == ("2026-11-30", "2026-12-25")
        done = await (ok(app, "POST", f"{O}/{sid}/approve", by="gudang") if menunggu else submit(app, sid))
        assert (done["status"], done["opname_date"]) == ("posted", "2026-11-30") and await journals(db, sid) == {"2026-11-30": 20_000}
    run(go())


def test_opname_barang_bergerak_antara_dihitung_dan_diajukan(app, db, jam):
    """Yang bergerak sesudah dihitung bukan selisih; yang hanya terlambat dicatat (barangnya sudah ada/hilang waktu dihitung)
    tetap ikut pembanding. Menyimpan ulang hitungan = dihitung sekarang."""
    from services import procurement_service as ps

    async def left(sid: str) -> dict:
        return await ok(app, "GET", f"{O}/{sid}/submit-preview", by="staff")

    async def go():
        jam("2026-12-10")
        await buy("o1", "beras", 100)
        w = await ok(app, "POST", "/api/inventory/waste", {"outlet_id": "o1", "cause": "tumpah", "lines": [{"item_id": "beras", "qty": 5}]}, by="dapur")
        sid = await count(app, {"beras": 125})                                   # 100 − 5 tumpah + 30 yang datang kemarin
        jam("2026-12-11")
        await ps.post_gr({"vendor_id": "v1", "outlet_id": "o1", "invoice_no": "TELAT", "receive_date": "2026-12-09", "lines": [
            {"item_id": "beras", "item_name": "Beras", "qty_received": 30, "unit": "kg", "unit_cost": 10_000}]}, user=BOS)
        await ok(app, "POST", f"/api/inventory/waste/{w['id']}/approve", by="manager")
        pv = await left(sid)
        assert (pv["moved"], pv["variance_items"]) == ([], 0)                    # sudah ikut terhitung: tidak ada selisih
        await use("o1", "beras", 7)                                              # benar-benar keluar sesudah dihitung
        pv = await left(sid)
        assert ([m["qty"] for m in pv["moved"]], pv["variance_items"]) == ([-7], 0)
        await recount(app, sid, {"beras": 117})
        pv = await left(sid)
        assert (pv["moved"], pv["loss_value"]) == ([], 10_000)                   # stok 118, dihitung 117
        await submit(app, sid)
        assert await stock("o1") == 117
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
        for g in ("gudang", "gudang2"):
            assert not await told(db, g, "Barang dalam perjalanan"), g            # toko tujuan sudah punya orangnya
        assert (await ok(app, "GET", "/api/outlet/home", by="manager2"))["incoming_transfer_count"] == 1
        assert (await ok(app, "GET", "/api/outlet/home", by="manager"))["incoming_transfer_count"] == 0
        user = await person("manager2")
        rows = await home_service._inventory_items(user, {"inventory.transfer.receive"})
        assert [x["id"] for x in rows] == ["transfers_in_transit"] and rows[0]["count"] == 1
        got = await ok(app, "GET", f"{T}/{t['id']}", by="manager2")
        assert got["viewer"]["can_receive"] and (got["from_outlet_name"], got["people"]["sent_by"]) == ("Toko Satu", "Orang manager")
        r = await ok(app, "POST", f"{T}/{t['id']}/receive", by="manager2")
        assert r["status"] == "received" and not r.get("shortage_status")
        # yang kalah cepat membaca kata di layar, bukan kode status
        assert await no(app, "POST", f"{T}/{t['id']}/receive", by="manager2", status=409) == (
            "Kiriman ini sekarang berstatus Diterima, jadi tidak bisa diterima lagi. Muat ulang halaman.")
        await db.transfers.update_one({"id": t["id"]}, {"$set": {"status": "receiving"}})
        assert "berstatus Proses Terima" in await no(app, "POST", f"{T}/{t['id']}/receive", by="manager2", status=409)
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
