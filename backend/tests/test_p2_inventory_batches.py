"""P2-6 / L-48: batch & tanggal kedaluwarsa persediaan (ADR-0013) + PPN masukan entitas non-PKP. Tanpa jaringan/DB nyata.

Temuan: L-48 (A2-19, E-50) — item/GR/mutasi tanpa batch & kedaluwarsa (recall mustahil), PPN masukan non-PKP dibukukan
sebagai aset. Keputusan pemilik: KP-10 = batch + tanggal kedaluwarsa (tanpa halal); KP-01 = PKP & non-PKP.

Gaya kontrak: data dibuat lewat produsen asli (`procurement_service.post_gr/reverse_gr`, `inventory_service` transfer/
penyesuaian/opname, `credit_note_service`, `_inventory.valuation.record_movements`, PATCH master item), lalu konsumen
(daftar batch, hampir kedaluwarsa, penelusuran, job harian, jurnal, nilai persediaan) dicek. Setiap tes GAGAL di kode
sebelum P2-6 (koleksi `inventory_batches`, field batch, flag pelacakan & kapitalisasi PPN belum ada).
"""
import asyncio
import secrets
from datetime import date, timedelta

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import AuroraException, ValidationError
from tests.race import race, yield_db_ops

# pengguna uji tunggal: memposting dokumen buatannya sendiri butuh izin eksplisit (SoD P2-5; `*` tidak dihitung)
A = {"id": "u-a", "email": "a@contoh.com", "full_name": "A", "outlet_ids": ["*"], "role_ids": [],
     "permissions": ["*", "finance.sod.override"],
     "status": "active"}
B = {**A, "id": "u-b", "email": "b@contoh.com", "full_name": "B"}      # penerima kiriman (M-196: bukan pengirimnya)


def run(c):
    return asyncio.run(c)


def _d(days: int) -> str:
    from core.clock import today_str
    return (date.fromisoformat(today_str()) + timedelta(days=days)).isoformat()


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p2_batches"]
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
        for c in ("PO", "GR", "OPN", "TRF", "ADJ", "DN"):
            if not await mdb.number_series.find_one({"code": c}):
                await mdb.number_series.insert_one({"id": "ns-" + c, "code": c, "format": c + "-{0000}", "padding": 4,
                                                    "current_value": 0, "reset": "never", "deleted_at": None})
        for o in ("o1", "o2"):
            await mdb.outlets.insert_one({"id": o, "code": o.upper(), "name": f"Toko {o}", "active": True,
                                          "deleted_at": None})
        await mdb.vendors.insert_one({"id": "v1", "code": "V1", "name": "PT Pemasok", "active": True, "deleted_at": None})
        await mdb.items.insert_many([
            {"id": "susu", "code": "SSU", "name": "Susu UHT", "unit_default": "l", "active": True, "deleted_at": None,
             "track_batch": True, "track_expiry": True},
            {"id": "keju", "code": "KJU", "name": "Keju", "unit_default": "kg", "active": True, "deleted_at": None,
             "track_expiry": True},
            {"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True, "deleted_at": None},
        ])
        await core_db.ensure_indexes()   # index unik kunci batch (core/db.py) ikut diuji
    run(seed())
    return mdb


async def _gr(item, qty, cost, *, batch_no=None, expiry=None, outlet="o1", tax_rate=None, invoice=None):
    from services import procurement_service as ps
    ln = {"item_id": item, "qty_received": qty, "unit_cost": cost, "unit": {"susu": "l"}.get(item, "kg")}
    if batch_no:
        ln["batch_no"] = batch_no
    if expiry:
        ln["expiry_date"] = expiry
    payload = {"vendor_id": "v1", "outlet_id": outlet, "lines": [ln],
               "invoice_no": invoice or "INV-" + secrets.token_hex(4)}
    if tax_rate is not None:
        payload["tax_rate"] = tax_rate
    return await ps.post_gr(payload, user=A)


async def _batches(db, outlet, item):
    return {(b["batch_no"], b["expiry_date"]): round(b["qty_remaining"], 6)
            async for b in db.inventory_batches.find({"outlet_id": outlet, "item_id": item})}


async def _book(db, outlet, item) -> float:
    q = 0.0
    async for m in db.inventory_movements.find({"outlet_id": outlet, "item_id": item, "deleted_at": None}):
        q += m["qty"]
    return round(q, 6)


async def _assert_consistent(db, outlet, item):
    """Invarian ADR-0013: Σ qty batch = stok buku (mutasi) per (toko, item); tidak ada batch negatif."""
    rows = [b async for b in db.inventory_batches.find({"outlet_id": outlet, "item_id": item})]
    assert all(b["qty_remaining"] >= 0 for b in rows)
    assert round(sum(b["qty_remaining"] for b in rows), 6) == await _book(db, outlet, item)


# ───────────────────────────── bawaan mati & validasi GR ─────────────────────────────

def test_item_tanpa_flag_alur_lama_tidak_berubah(db):
    """Bawaan mati: item tanpa track_batch/track_expiry tidak membuat batch; nomor batch yang diketik tetap tersimpan
    sebagai info di baris GR & mutasi (tanpa alokasi)."""
    async def go():
        gr = await _gr("beras", 10, 12_000, batch_no="LOT-9", expiry=_d(90))
        assert await db.inventory_batches.count_documents({}) == 0
        m = await db.inventory_movements.find_one({"ref_id": gr["id"]})
        assert m["batch_no"] == "LOT-9" and "batches" not in m and m["total_cost"] == 120_000
        assert gr["lines"][0]["batch_no"] == "LOT-9" and gr["lines"][0]["expiry_date"] == _d(90)
    run(go())


def test_l48_gr_item_terlacak_wajib_batch_dan_kedaluwarsa(db):
    """L-48 / A2-19: GR item terlacak tanpa nomor batch / tanggal kedaluwarsa ditolak SEBELUM jurnal/GR/stok ditulis;
    barang yang sudah lewat tanggal kedaluwarsa ditolak (catat sebagai qty ditolak)."""
    async def go():
        for kw, field in (({"expiry": _d(30)}, "batch_no"), ({"batch_no": "A1"}, "expiry_date"),
                          ({"batch_no": "A1", "expiry": _d(-1)}, "expiry_date")):
            with pytest.raises(ValidationError) as e:
                await _gr("susu", 5, 20_000, **kw)
            assert e.value.field == field
        with pytest.raises(ValidationError) as e:          # keju: track_expiry saja
            await _gr("keju", 1, 90_000, batch_no="K1")
        assert e.value.field == "expiry_date"
        assert await db.goods_receipts.count_documents({}) == 0
        assert await db.journal_entries.count_documents({"source_type": "goods_receipt"}) == 0
        assert await db.inventory_movements.count_documents({}) == 0
        assert await db.inventory_batches.count_documents({}) == 0
        gr = await _gr("keju", 2, 90_000, expiry=_d(20))    # tanpa nomor batch: boleh untuk track_expiry saja
        assert await _batches(db, "o1", "keju") == {(None, _d(20)): 2}
        assert gr["lines"][0]["expiry_date"] == _d(20)
    run(go())


def test_l48_model_body_gr_menerima_dan_memvalidasi_field_batch():
    """Batas sistem (G9/P1-10): body GR menerima `batch_no`/`expiry_date`; tanggal di luar kalender ditolak 422."""
    import pydantic
    from models.money_in import GoodsReceiptIn
    ok = GoodsReceiptIn(vendor_id="v1", outlet_id="o1", lines=[
        {"item_id": "susu", "qty_received": 1, "batch_no": 12345, "expiry_date": "2027-01-31"}])
    ln = ok.to_payload()["lines"][0]
    assert ln["batch_no"] == "12345" and ln["expiry_date"] == "2027-01-31"
    for bad in ({"expiry_date": "2027-13-45"}, {"expiry_date": "31-01-2027"}, {"batch_no": {"$ne": None}}):
        with pytest.raises(pydantic.ValidationError):
            GoodsReceiptIn(vendor_id="v1", outlet_id="o1", lines=[{"item_id": "susu", "qty_received": 1, **bad}])


# ───────────────────────────── FEFO, transfer, pembalikan ─────────────────────────────

def test_l48_fefo_transfer_membawa_batch_susut_dan_batal(db):
    """Keluar = FEFO (kedaluwarsa terdekat dulu); transfer membawa batch ke tujuan (susut dibebankan ke batch terakhir);
    batal transfer dalam perjalanan mengembalikan ke batch asal yang SAMA. Σ batch = stok buku di kedua toko."""
    from services import inventory_service as inv

    async def go():
        await _gr("susu", 10, 20_000, batch_no="A", expiry=_d(30))
        await _gr("susu", 5, 22_000, batch_no="B", expiry=_d(10))
        t = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2",
                                       "lines": [{"item_id": "susu", "qty": 8}]}, user=A)
        t = await inv.send_transfer(t["id"], user=A)
        out = await db.inventory_movements.find_one({"ref_id": t["id"], "movement_type": "transfer_out"})
        assert [(a["batch_no"], a["qty"]) for a in out["batches"]] == [("B", -5), ("A", -3)]
        assert await _batches(db, "o1", "susu") == {("B", _d(10)): 0, ("A", _d(30)): 7}
        await inv.receive_transfer(t["id"], user=B, lines=[{"line_index": 0, "qty_received": 6}], reason="tumpah")
        assert await _batches(db, "o2", "susu") == {("B", _d(10)): 5, ("A", _d(30)): 1}
        for o in ("o1", "o2"):
            await _assert_consistent(db, o, "susu")
        a_id = (await db.inventory_batches.find_one({"outlet_id": "o1", "batch_no": "A"}))["id"]
        t2 = await inv.create_transfer({"from_outlet_id": "o1", "to_outlet_id": "o2",
                                        "lines": [{"item_id": "susu", "qty": 2}]}, user=A)
        await inv.send_transfer(t2["id"], user=A)
        assert (await db.inventory_batches.find_one({"id": a_id}))["qty_remaining"] == 5
        await inv.cancel_transfer(t2["id"], user=A, reason="salah kirim")
        assert (await db.inventory_batches.find_one({"id": a_id}))["qty_remaining"] == 7
        assert await db.inventory_batches.count_documents({"outlet_id": "o1"}) == 2   # tidak ada batch baru di asal
        await _assert_consistent(db, "o1", "susu")
        # nilai tetap rata-rata bergerak (batch tanpa biaya): 15 masuk = 310.000 → rata-rata 20.666,67
        from services._inventory.valuation import unit_cost
        assert await unit_cost("o1", "susu") == pytest.approx(310_000 / 15, abs=0.01)
    run(go())


def test_l48_buang_batch_kedaluwarsa_lewat_penyesuaian(db):
    """Waste barang kedaluwarsa = penyesuaian beralasan `expired` (dihitung waste) yang menunjuk batch: hanya batch itu
    yang berkurang (bukan FEFO), melebihi sisa batch ditolak, batch_id berupa operator Mongo ditolak."""
    from services import inventory_service as inv
    from services._inventory import movement_types as MT

    async def go():
        await _gr("susu", 4, 20_000, batch_no="OLD", expiry=_d(2))
        await _gr("susu", 6, 20_000, batch_no="NEW", expiry=_d(60))
        new_id = (await db.inventory_batches.find_one({"batch_no": "NEW"}))["id"]
        for bad, field in (({"batch_id": new_id, "qty_delta": -7}, "qty_delta"),
                           ({"batch_id": {"$ne": None}, "qty_delta": -1}, "batch_id"),
                           ({"batch_id": "tidak-ada", "qty_delta": -1}, "batch_id")):
            with pytest.raises(ValidationError) as e:
                await inv.create_adjustment({"outlet_id": "o1", "reason": MT.EXPIRED_REASON,
                                             "lines": [{"item_id": "susu", **bad}]}, user=A, auto_approve=True)
            assert e.value.field == field
        adj = await inv.create_adjustment({"outlet_id": "o1", "reason": MT.EXPIRED_REASON,
                                           "lines": [{"item_id": "susu", "qty_delta": -2, "batch_id": new_id}]},
                                          user=A, auto_approve=True)
        assert adj["posted_at"] and adj["journal_entry_id"]
        assert await _batches(db, "o1", "susu") == {("OLD", _d(2)): 4, ("NEW", _d(60)): 4}
        m = await db.inventory_movements.find_one({"ref_id": adj["id"]})
        assert [a["batch_id"] for a in m["batches"]] == [new_id] and inv._is_waste(m)
        _rows, meta = await inv.list_movements(usage_only=True)
        assert meta["summary"]["waste_value"] == 40_000
        await _assert_consistent(db, "o1", "susu")
    run(go())


def test_l48_opname_selisih_per_batch_yang_dihitung(db):
    """P3/F4-B (dulu FEFO buta): item terlacak dihitung per batch — selisih kurang diambil dari batch yang dihitung
    kurang (bukan batch kedaluwarsa terdekat), batch yang baru ditemukan saat hitung masuk dengan nomor & tanggalnya;
    hitungan tingkat item untuk item ber-batch ditolak."""
    from services import inventory_service as inv

    async def go():
        await _gr("susu", 5, 20_000, batch_no="X", expiry=_d(5))
        await _gr("susu", 5, 20_000, batch_no="Y", expiry=_d(50))
        s = await inv.start_opname({"outlet_id": "o1"}, user=A)
        ids = {b["batch_no"]: b["batch_id"] for b in next(ln for ln in s["lines"] if ln["item_id"] == "susu")["batches"]}
        with pytest.raises(ValidationError):
            await inv.update_opname_lines(s["id"], [{"item_id": "susu", "counted_qty": 7}], user=A)
        await inv.update_opname_lines(s["id"], [{"item_id": "susu", "batch_id": ids["X"], "counted_qty": 5},
                                               {"item_id": "susu", "batch_id": ids["Y"], "counted_qty": 2}], user=A)
        await inv.submit_opname(s["id"], user=A)
        assert await _batches(db, "o1", "susu") == {("X", _d(5)): 5, ("Y", _d(50)): 2}   # FEFO lama: X 2, Y 5
        s2 = await inv.start_opname({"outlet_id": "o1"}, user=A)
        await inv.update_opname_lines(s2["id"], [{"item_id": "susu", "batch_no": "Z", "expiry_date": _d(30),
                                                  "counted_qty": 1}], user=A)
        await inv.submit_opname(s2["id"], user=A, confirmed_item_ids=["susu"])     # batch X & Y sengaja tidak dihitung
        assert (await _batches(db, "o1", "susu"))[("Z", _d(30))] == 1
        await _assert_consistent(db, "o1", "susu")
    run(go())


def test_l48_batal_gr_dan_retur_vendor_memakai_batch_gr(db):
    """Retur ke vendor (debit note baris GR) diambil dari batch GR itu; batal GR mengembalikan batch yang sama — bila
    batch itu sudah terpakai (FEFO), sisanya diambil dari batch lain sehingga Σ batch tetap = stok buku."""
    from services import credit_note_service as cn
    from services import inventory_service as inv
    from services import procurement_service as ps

    async def go():
        g1 = await _gr("susu", 5, 20_000, batch_no="P", expiry=_d(20))
        g2 = await _gr("susu", 10, 20_000, batch_no="Q", expiry=_d(40))
        g1_ap = await db.ap_ledgers.find_one({"gr_id": g1["id"]})
        note = await cn.create_note({"kind": "ap_debit_note", "reason": "retur rusak", "ap_id": g1_ap["id"],
                                     "lines": [{"line_index": 0, "qty": 2}], "post_now": True}, user=A)
        rv = await db.inventory_movements.find_one({"ref_id": note["id"]})
        assert [(a["batch_no"], a["qty"]) for a in rv["batches"]] == [("P", -2)]
        with pytest.raises(ValidationError) as e:       # keluar yang menunjuk batch melebihi sisanya → ditolak
            await inv_issue(db, "susu", -4, batch_no="P", expiry_date=_d(20))
        assert e.value.code == "BATCH_STOCK_SHORT"
        await cn.void_note(note["id"], user=A, reason="batal retur")
        assert (await _batches(db, "o1", "susu"))[("P", _d(20))] == 5      # kembali ke batch yang sama
        # pakai 5 (FEFO → habis dari P), lalu batalkan GR P → diambil dari Q
        await inv.create_adjustment({"outlet_id": "o1", "reason": "waste", "lines": [{"item_id": "susu",
                                                                                     "qty_delta": -5}]},
                                    user=A, auto_approve=True)
        assert await _batches(db, "o1", "susu") == {("P", _d(20)): 0, ("Q", _d(40)): 10}
        await ps.reverse_gr(g1["id"], user=A, reason="GR salah input")
        assert await _batches(db, "o1", "susu") == {("P", _d(20)): 0, ("Q", _d(40)): 5}
        m = await db.inventory_movements.find_one({"ref_id": g1["id"]})
        assert m["deleted_at"] and [(a["batch_no"], a["qty"]) for a in m["batches_reversed"]] == [("Q", -5)]
        await _assert_consistent(db, "o1", "susu")
        assert g2["status"] == "posted"
    run(go())


async def inv_issue(db, item, qty, *, outlet="o1", **batch):
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements
    return await record_movements([{"outlet_id": outlet, "item_id": item, "movement_type": MT.ISSUE,
                                    "movement_date": _d(0), "qty": qty, "ref_type": "test", "ref_id": "t", **batch}])


# ───────────────────────────── transaksi & konkurensi ─────────────────────────────

def test_l48_batch_ikut_transaksi_gr(monkeypatch):
    """Qty batch ditambah di transaksi yang SAMA dengan mutasi/JE/AP: galat setelah mutasi (insert AP) → batch tidak
    bertambah (replica set: abort; standalone: kompensasi lewat reverse_movements)."""
    from core import tx
    from tests.fake_tx import TxDb

    for supports_tx in (True, False):
        fake = TxDb(mongomock_motor.AsyncMongoMockClient()[f"p2b_tx_{supports_tx}"], supports_tx=supports_tx)
        monkeypatch.setattr(core_db, "_db", fake)
        monkeypatch.setattr(tx, "_support", (None, False))
        monkeypatch.setattr(tx, "_warned", False)
        from core import runtime_config
        runtime_config.invalidate()
        from services import gl_mapping
        gl_mapping.invalidate_cache()

        async def go():
            from seed import seed_production as sp
            await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
            await gl_mapping.ensure_default_accounts()
            gl_mapping.invalidate_cache()
            await fake.outlets.insert_one({"id": "o1", "code": "O1", "name": "Toko", "active": True, "deleted_at": None})
            await fake.vendors.insert_one({"id": "v1", "code": "V1", "name": "V", "active": True, "deleted_at": None})
            await fake.items.insert_one({"id": "susu", "code": "S", "name": "Susu", "unit_default": "l", "active": True,
                                         "deleted_at": None, "track_batch": True, "track_expiry": True})
            fake.fail_on("ap_ledgers", "insert_one", RuntimeError("galat disuntik setelah mutasi stok"))
            with pytest.raises(RuntimeError, match="setelah mutasi"):
                await _gr("susu", 5, 20_000, batch_no="T1", expiry=_d(30))
            assert sum([b["qty_remaining"] async for b in fake.inventory_batches.find({})]) == 0
            assert await fake.inventory_movements.count_documents({"deleted_at": None}) == 0
            await _gr("susu", 5, 20_000, batch_no="T1", expiry=_d(30))   # retry utuh
            assert [b["qty_remaining"] async for b in fake.inventory_batches.find({})] == [5]
        run(go())


def test_l48_konkurensi_fefo_tidak_pernah_negatif(db, monkeypatch):
    """Dua pemakaian bersamaan 8 + 8 dari batch berisi 10 (selang-seling operasi DB): satu berhasil, satu ditolak
    BATCH_STOCK_SHORT; qty batch tidak negatif dan Σ batch = stok buku = saldo biaya (kompensasi saldo biaya ikut)."""
    async def go():
        await _gr("susu", 10, 20_000, batch_no="R", expiry=_d(30))
        yield_db_ops(monkeypatch)
        ok, errs = await race(inv_issue(db, "susu", -8), inv_issue(db, "susu", -8))
        assert len(ok) == 1 and len(errs) == 1
        assert isinstance(errs[0], AuroraException) and errs[0].code == "BATCH_STOCK_SHORT"
        b = await db.inventory_batches.find_one({"batch_no": "R"})
        assert b["qty_remaining"] == 2
        await _assert_consistent(db, "o1", "susu")
        bal = await db.inventory_cost_balances.find_one({"id": "o1:susu"})
        assert bal["qty"] == 2
        # masuk bersamaan ke kunci batch yang sama → satu dokumen batch (bukan kembar)
        from services._inventory import movement_types as MT
        from services._inventory.valuation import record_movements

        async def recv():
            return await record_movements([{"outlet_id": "o1", "item_id": "susu", "movement_type": MT.RECEIPT,
                                            "movement_date": _d(0), "qty": 3, "total_cost": 60_000, "batch_no": "R",
                                            "expiry_date": _d(30), "ref_type": "test", "ref_id": "t"}])
        ok, errs = await race(recv(), recv())
        assert not errs and await db.inventory_batches.count_documents({"batch_no": "R"}) == 1
        assert (await db.inventory_batches.find_one({"batch_no": "R"}))["qty_remaining"] == 8
        await _assert_consistent(db, "o1", "susu")
    run(go())


# ───────────────────────────── hampir kedaluwarsa, job harian, penyelarasan ─────────────────────────────

def test_l48_hampir_kedaluwarsa_dan_job_harian_notifikasi(db):
    """Daftar hampir kedaluwarsa (ambang hari bisa diatur) + job harian: peringatan per toko lewat outbox ke pengguna
    stok yang lingkupnya mencakup toko itu (sekali per batch), lalu batch lewat tanggal ditandai `expired` (klaim
    atomik) dan diberitahukan; job diulang tidak menggandakan notifikasi."""
    from services._inventory import batches

    async def go():
        await db.roles.insert_one({"id": "r-stok", "code": "STOK", "name": "Stok",
                                   "permissions": ["inventory.balance.read"], "deleted_at": None})
        for uid, outs in (("u-o1", ["o1"]), ("u-o2", ["o2"])):
            await db.users.insert_one({"id": uid, "email": f"{uid}@contoh.com", "status": "active",
                                       "role_ids": ["r-stok"], "outlet_ids": outs, "deleted_at": None})
        await _gr("susu", 4, 20_000, batch_no="N", expiry=_d(3))
        await _gr("susu", 6, 20_000, batch_no="F", expiry=_d(40))
        res = await batches.expiring(outlet_ids=["o1"])
        assert res["days"] == 7 and [r["batch_no"] for r in res["rows"]] == ["N"] and res["rows"][0]["days_left"] == 3
        assert (await batches.expiring(outlet_ids=["o1"], days=60))["total"] == 2
        assert (await batches.expiring(outlet_ids=["o2"], days=60))["total"] == 0
        assert (await batches.expiring(outlet_ids=["o1"], days=1))["total"] == 0

        r1 = await batches.run_expiry_job()
        assert r1["near"] == 1 and r1["expired"] == 0
        notes = [n async for n in db.notifications.find({"user_id": "u-o1"})]
        assert len(notes) == 1 and "hampir kedaluwarsa" in notes[0]["title"] and "N" in notes[0]["body"]
        assert await db.notifications.count_documents({"user_id": "u-o2"}) == 0
        assert (await batches.run_expiry_job())["near"] == 0                 # sekali per batch
        assert await db.notifications.count_documents({"user_id": "u-o1"}) == 1

        later = _d(5)
        r2 = await batches.run_expiry_job(today=later)
        assert r2["expired"] == 1
        assert (await db.inventory_batches.find_one({"batch_no": "N"}))["status"] == "expired"
        assert (await db.inventory_batches.find_one({"batch_no": "F"}))["status"] == "active"
        assert await db.notifications.count_documents({"user_id": "u-o1", "title": {"$regex": "^1 batch kedaluwarsa"}}) == 1
        assert (await batches.run_expiry_job(today=later))["expired"] == 0
        assert await db.outbox.count_documents({"source_type": "inventory_batch"}) == \
            await db.notifications.count_documents({"source_type": "inventory_batch"})

        # Dataset AI `inventory_batches`: lingkup toko dirangkai terakhir — filter toko lain tidak membukanya.
        from services.ai.agent import datasets
        spec = {"dataset": "inventory_batches", "fields": ["batch_no", "outlet_id", "qty_remaining"],
                "filters": [{"field": "outlet_id", "op": "eq", "value": "o1"}]}
        u_o2 = {"id": "u-o2", "permissions": ["inventory.balance.read"], "outlet_ids": ["o2"]}
        u_o1 = {"id": "u-o1", "permissions": ["inventory.balance.read"], "outlet_ids": ["o1"]}
        assert (await datasets.run(u_o2, spec))["rows"] == []
        assert sorted(r["batch_no"] for r in (await datasets.run(u_o1, spec))["rows"]) == ["F", "N"]
    run(go())


def test_l48_flag_dinyalakan_stok_lama_jadi_batch_tanpa_nomor(monkeypatch):
    """PATCH master item `track_expiry: true` untuk item yang sudah bersaldo → stok lama menjadi batch tanpa nomor
    (Σ batch = stok buku) sehingga pengeluaran berikutnya tidak ditolak; flag bukan boolean → 400. Endpoint batch
    menegakkan lingkup toko (404/kosong di luar lingkup)."""
    from tests.inprocess_api import client, fresh_db, make_user

    db = fresh_db(monkeypatch, "p2_batches_api")

    async def go():
        from services._inventory import movement_types as MT
        from services._inventory.valuation import record_movements
        for o in ("o1", "o2"):
            await db.outlets.insert_one({"id": o, "code": o, "name": o, "active": True, "deleted_at": None})
        await db.items.insert_one({"id": "keju", "code": "KJU", "name": "Keju", "unit_default": "kg", "active": True,
                                   "deleted_at": None})
        await record_movements([{"outlet_id": "o1", "item_id": "keju", "movement_type": MT.OPENING,
                                 "movement_date": _d(-5), "qty": 3, "total_cost": 270_000, "ref_type": "t",
                                 "ref_id": "t"}])
        admin = await make_user(db, ["*"])
        o2 = await make_user(db, ["inventory.balance.read", "inventory.movement.read"], outlet_ids=["o2"])
        async with client() as c:
            r = await c.patch("/api/master/items/keju", json={"track_expiry": "true"}, headers=admin)
            assert r.status_code == 400
            r = await c.patch("/api/master/items/keju", json={"track_expiry": True}, headers=admin)
            assert r.status_code == 200, r.text
            b = await db.inventory_batches.find_one({"item_id": "keju"})
            assert (b["batch_no"], b["expiry_date"], b["qty_remaining"]) == (None, None, 3)
            await record_movements([{"outlet_id": "o1", "item_id": "keju", "movement_type": MT.RECEIPT,
                                     "movement_date": _d(0), "qty": 2, "total_cost": 180_000, "expiry_date": _d(4),
                                     "ref_type": "t", "ref_id": "t2"}])
            r = await c.get("/api/inventory/batches/expiring", headers=admin)
            assert r.status_code == 200 and r.json()["data"]["total"] == 1
            r = await c.get("/api/inventory/batches?item_id=keju", headers=admin)
            assert r.status_code == 200 and len(r.json()["data"]) == 2
            r = await c.get(f"/api/inventory/batches/{b['id']}/movements", headers=admin)
            assert r.status_code == 200 and r.json()["data"]["batch"]["id"] == b["id"]
            r = await c.get("/api/inventory/batches/expiring", headers=o2)
            assert r.status_code == 200 and r.json()["data"]["total"] == 0
            r = await c.get(f"/api/inventory/batches/{b['id']}/movements", headers=o2)
            assert r.status_code == 404
            r = await c.get("/api/inventory/batches/expiring?days=999", headers=admin)
            assert r.status_code == 422
        await record_movements([{"outlet_id": "o1", "item_id": "keju", "movement_type": MT.ISSUE,
                                 "movement_date": _d(0), "qty": -4, "ref_type": "t", "ref_id": "t3"}])
        assert {(x["expiry_date"], x["qty_remaining"]) async for x in db.inventory_batches.find({})} == \
            {(None, 1), (_d(4), 0)}
    run(go())


# ───────────────────────────── PPN masukan non-PKP (L-48 bagian pajak) ─────────────────────────────

def test_l48_ppn_masukan_non_pkp_dikapitalisasi_pkp_tetap_aset(db):
    """Profil Pajak non-PKP pada tanggal GR → PPN masukan bagian biaya perolehan (Dr Persediaan = DPP + PPN, tanpa baris
    PPN Masukan; nilai mutasi & rata-rata termasuk PPN); retur (debit note) mengikuti. Entitas PKP → tetap aset."""
    from services import credit_note_service as cn
    from services import gl_mapping, tax_profile_service

    async def go():
        in_vat = await gl_mapping.resolve("input_vat")
        inv_acc = await gl_mapping.resolve("inventory", scope_outlet_id="o1")
        await tax_profile_service.save_version({"effective_from": "2026-01-01", "is_pkp": False}, user=A)
        gr = await _gr("beras", 10, 10_000, tax_rate=0.11)
        assert gr["input_vat_capitalized"] is True and gr["grand_total"] == 111_000
        je = await db.journal_entries.find_one({"id": gr["journal_entry_id"]})
        assert not [ln for ln in je["lines"] if ln["coa_id"] == in_vat]
        assert sum(ln["dr"] for ln in je["lines"] if ln["coa_id"] == inv_acc) == 111_000
        m = await db.inventory_movements.find_one({"ref_id": gr["id"]})
        assert m["total_cost"] == 111_000 and m["unit_cost"] == 11_100
        ap = await db.ap_ledgers.find_one({"gr_id": gr["id"]})
        note = await cn.create_note({"kind": "ap_debit_note", "reason": "retur", "ap_id": ap["id"],
                                     "lines": [{"line_index": 0, "qty": 2}], "post_now": True}, user=A)
        dje = await db.journal_entries.find_one({"id": note["journal_entry_id"]})
        assert not [ln for ln in dje["lines"] if ln["coa_id"] == in_vat]
        assert sum(ln.get("cr") or 0 for ln in dje["lines"] if ln["coa_id"] == inv_acc) == 22_200
        rv = await db.inventory_movements.find_one({"ref_id": note["id"]})
        assert rv["total_cost"] == -22_200

        await tax_profile_service.save_version({"effective_from": "2026-02-01", "is_pkp": True,
                                                "npwp": "0123456789012345"}, user=A)
        gr2 = await _gr("beras", 10, 10_000, tax_rate=0.11)
        assert not gr2.get("input_vat_capitalized")
        je2 = await db.journal_entries.find_one({"id": gr2["journal_entry_id"]})
        assert sum(ln["dr"] for ln in je2["lines"] if ln["coa_id"] == in_vat) == 11_000
        assert (await db.inventory_movements.find_one({"ref_id": gr2["id"]}))["total_cost"] == 100_000
    run(go())
