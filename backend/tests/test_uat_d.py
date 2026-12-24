"""UAT Desember 2026, paket D (Pembelian): RFQ, PR → PO, satuan, penerimaan barang.

- M-147/M-148/M-149: tiap baris RFQ punya kunci sendiri (`line_id`); harga kosong = tidak menawar; toko tujuan wajib.
- M-133/M-135: PO mencatat baris PR yang dipesan (`po_allocations`); PR yang belum habis tetap terbuka; PO satu toko.
- M-162: satuan yang tidak bisa dikonversi ditolak di PR/PO/RFQ; M-161: baris GR 0 = belum datang.
- M-163: pemegang izin setujui selisih bisa membaca daftar GR dan diberi tahu.

Data dibuat lewat produsen asli (`rfq_service`, `procurement_service`). Tanpa jaringan (mongomock + `fake_tx`).
"""
import asyncio
import secrets

import mongomock_motor
import pytest

from core import db as core_db
from core import tx
from core.exceptions import AuroraException, ConflictError, ValidationError
from tests.fake_tx import TxDb

BUYER = {"id": "u-buyer", "email": "buyer@contoh.com", "outlet_ids": ["*"], "role_ids": [], "permissions": ["*"]}
FIN = {"id": "u-fin", "email": "fin@contoh.com", "outlet_ids": ["*"], "role_ids": ["r-setuju"], "status": "active", "deleted_at": None}
SATU_TOKO = {**BUYER, "id": "u-satu", "outlet_ids": ["o-1"]}
DUA_TOKO = {**BUYER, "id": "u-dua", "outlet_ids": ["o-1", "o-2"]}

DAGING = {"item_name": "Daging sapi", "qty": 50, "uom": "kg"}
AYAM = {"item_name": "Ayam", "qty": 40, "uom": "kg"}
BERAS = {"item_name": "Beras premium", "qty": 200, "uom": "kg"}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    fake = TxDb(mongomock_motor.AsyncMongoMockClient()["uat_d"], supports_tx=True)
    monkeypatch.setattr(core_db, "_db", fake)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.setattr(tx, "_warned", False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()

    async def seed():
        from seed import seed_production as sp
        await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        # penyetuju memegang izin lewat peran — server menilai izinnya sendiri saat menyetujui (SEC-4), bukan hanya di route
        await fake.roles.insert_one({"id": "r-setuju", "code": "UJI_SETUJU", "name": "Penyetuju", "deleted_at": None,
                                     "permissions": ["procurement.pr.approve", "procurement.po.approve"]})
        await fake.users.insert_one(dict(FIN))
        for o, name in (("o-1", "Toko Satu"), ("o-2", "Toko Dua")):
            await fake.outlets.insert_one({"id": o, "code": o.upper(), "name": name, "active": True, "deleted_at": None})
        for v in ("v-1", "v-2"):
            await fake.vendors.insert_one({"id": v, "code": v.upper(), "name": f"Supplier {v}", "active": True,
                                           "pkp": "non_pkp", "deleted_at": None})
        await fake.items.insert_many([
            {"id": "susu", "code": "SSU", "name": "Susu", "unit_default": "l", "active": True, "deleted_at": None},
            {"id": "gula", "code": "GLA", "name": "Gula", "unit_default": "kg", "active": True, "deleted_at": None,
             "conversion_units": [{"unit": "karung", "factor": 25}]},
            {"id": "keju", "code": "KJU", "name": "Keju", "unit_default": "kg", "active": True, "deleted_at": None},
            {"id": "telur", "code": "TLR", "name": "Telur", "unit_default": "butir", "active": True, "deleted_at": None},
        ])
    run(seed())
    return fake


def _err(exc) -> str:
    return str(getattr(exc.value, "message", "") or exc.value)


# ─────────────────────────────── M-147 / M-148 / M-149 RFQ ───────────────────────────────

def _harga(rfq: dict, *prices) -> dict:
    """Penawaran seperti dikirim layar: satu baris per barang RFQ, urutannya sengaja dibalik."""
    lines = [{"line_id": it.get("line_id"), "item_name": it["item_name"], "unit_price": p, "lead_time_days": 2}
             for it, p in zip(rfq["items"], prices)]
    return {"lines": lines[::-1]}


async def _rfq(**kw) -> dict:
    from services import rfq_service as rs
    return await rs.create_rfq({"title": "Bahan minggu ini", "outlet_id": "o-1", "vendor_ids": ["v-1", "v-2"],
                                "items": [dict(DAGING), dict(AYAM), dict(BERAS)], **kw}, BUYER)


def test_m147_free_text_rows_keep_their_own_price_and_qty(db):
    """RFQ-26-0002: tiga barang diketik bebas (tanpa item_id) — harga & jumlah tidak boleh tertukar antar baris."""
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        assert len({it["line_id"] for it in rfq["items"]}) == 3
        await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, 120_000, 55_000, 14_000))
        await rs.upsert_quote(rfq["id"], "v-2", _harga(rfq, 118_000, 57_000, 11_000))
        m = await rs.get_compare_matrix(rfq["id"])
        assert [r["quotes"]["v-1"]["unit_price"] for r in m["items"]] == [120_000, 55_000, 14_000]
        assert [r["quotes"]["v-2"]["unit_price"] for r in m["items"]] == [118_000, 57_000, 11_000]
        assert [[v for v, q in r["quotes"].items() if q["is_cheapest"]] for r in m["items"]] == [["v-2"], ["v-1"], ["v-2"]]
        tot = {v["vendor_id"]: v["total_est"] for v in m["vendors"]}
        assert tot == {"v-1": 50 * 120_000 + 40 * 55_000 + 200 * 14_000,
                       "v-2": 50 * 118_000 + 40 * 57_000 + 200 * 11_000}
        # baca ulang untuk "Ubah penawaran": baris penawaran urut sesuai barang, dengan harganya sendiri
        cur = await rs.get_rfq(rfq["id"])
        q1 = next(q for q in cur["quotes"] if q["vendor_id"] == "v-1")
        assert [ln["line_id"] for ln in q1["lines"]] == [it["line_id"] for it in rfq["items"]]
        assert [ln["unit_price"] for ln in q1["lines"]] == [120_000, 55_000, 14_000]
        po = (await rs.accept_quote(rfq["id"], "v-2", BUYER))["po"]
        assert [(ln["item_name"], ln["qty"], ln["unit"], ln["unit_cost"]) for ln in po["lines"]] == [
            ("Daging sapi", 50, "kg", 118_000), ("Ayam", 40, "kg", 57_000), ("Beras premium", 200, "kg", 11_000)]
        assert po["grand_total"] == tot["v-2"]
    run(go())


def test_m147_same_item_twice_stays_two_rows(db):
    """Barang yang sama di dua baris (mis. dua ukuran kemasan) tidak saling menimpa."""
    from services import rfq_service as rs, sourcing_service as ss

    async def go():
        rfq = await _rfq(items=[{"item_id": "gula", "item_name": "Gula", "qty": 10, "uom": "kg"},
                                {"item_id": "gula", "item_name": "Gula", "qty": 4, "uom": "karung"},
                                {"item_id": "susu", "item_name": "Susu", "qty": 12, "uom": "l"}])
        saved = await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, 15_000, 350_000, 20_000))
        quote = saved["quotes"][0]
        assert await ss.offers_from_rfq_quote(saved, quote, user=BUYER) == 3
        offers = {(o["item_id"], o["unit"]): o["price"] async for o in db.supplier_prices.find({"deleted_at": None})}
        assert offers == {("gula", "kg"): 15_000, ("gula", "karung"): 350_000, ("susu", "l"): 20_000}
        po = (await rs.accept_quote(rfq["id"], "v-1", BUYER))["po"]
        assert [(ln["item_id"], ln["qty"], ln["unit"], ln["unit_cost"]) for ln in po["lines"]] == [
            ("gula", 10, "kg", 15_000), ("gula", 4, "karung", 350_000), ("susu", 12, "l", 20_000)]
    run(go())


def test_m147_old_rfq_without_line_id_is_read_by_row_order(db):
    """RFQ lama (tanpa `line_id`, item_id kosong): penawaran dibaca menurut urutan barang, PO memakai jumlah barisnya."""
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, 118_000, 57_000, 11_000))
        # bentuk yang ditulis versi lama: tanpa kunci baris, harga kosong = 0
        cur = await db.rfqs.find_one({"id": rfq["id"]})
        old_items = [{k: v for k, v in it.items() if k != "line_id"} for it in cur["items"]]
        old_lines = [{"item_id": None, "item_name": it["item_name"], "unit_price": p, "moq": 1.0, "lead_time_days": 3,
                      "validity_date": None, "notes": ""} for it, p in zip(old_items, (120_000.0, 0.0, 14_000.0))]
        await db.rfqs.update_one({"id": rfq["id"]}, {"$set": {"items": old_items, "quotes": [
            {"vendor_id": "v-1", "vendor_name": "Supplier v-1", "lines": old_lines, "total_est": 38_860_000.0, "notes": ""}]}})
        m = await rs.get_compare_matrix(rfq["id"])
        assert [r["quotes"]["v-1"]["unit_price"] for r in m["items"]] == [120_000, None, 14_000]
        v = m["vendors"][0]
        assert v["total_est"] == 50 * 120_000 + 200 * 14_000 and v["complete"] is False
        got = await rs.get_rfq(rfq["id"])
        assert len({it["line_id"] for it in got["items"]}) == 3
        await rs.upsert_quote(rfq["id"], "v-1", _harga(got, 120_000, 55_000, 14_000))
        po = (await rs.accept_quote(rfq["id"], "v-1", BUYER))["po"]
        assert [(ln["qty"], ln["unit_cost"]) for ln in po["lines"]] == [(50, 120_000), (40, 55_000), (200, 14_000)]
    run(go())


def test_m147_quote_line_outside_rfq_is_rejected(db):
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        with pytest.raises(ValidationError) as e:
            await rs.upsert_quote(rfq["id"], "v-1", {"lines": [{"item_name": "Garam", "unit_price": 5_000}]})
        assert "Garam" in _err(e)
    run(go())


@pytest.mark.parametrize("kosong", [None, 0])
def test_m148_empty_price_means_not_offered(db, kosong):
    """Harga kosong = tidak menawar: bukan Rp 0, bukan termurah, dan supplier itu tidak bisa menang diam-diam."""
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, 120_000, kosong, 14_000))
        await rs.upsert_quote(rfq["id"], "v-2", _harga(rfq, 118_000, 57_000, 15_000))
        m = await rs.get_compare_matrix(rfq["id"])
        ayam = m["items"][1]["quotes"]
        assert ayam["v-1"]["unit_price"] is None and ayam["v-1"]["is_cheapest"] is False and ayam["v-2"]["is_cheapest"]
        v1, v2 = m["vendors"]
        assert v1["total_est"] < v2["total_est"]                       # angkanya lebih kecil …
        assert not v1["is_lowest_total"] and v2["is_lowest_total"]     # … tetapi bukan yang termurah: belum lengkap
        assert (v1["quoted_items"], v1["item_count"], v1["missing_items"]) == (2, 3, ["Ayam"])
        with pytest.raises(ConflictError) as e:
            await rs.accept_quote(rfq["id"], "v-1", BUYER)
        assert e.value.code == "QUOTE_INCOMPLETE" and "Ayam" in _err(e)
        assert (await db.rfqs.find_one({"id": rfq["id"]}))["status"] == "quotes_received"
        po = (await rs.accept_quote(rfq["id"], "v-1", BUYER, allow_incomplete=True))["po"]
        assert [(ln["item_name"], ln["qty"]) for ln in po["lines"]] == [("Daging sapi", 50), ("Beras premium", 200)]
    run(go())


def test_m148_quote_without_any_price_cannot_win(db):
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, None, None, None))
        with pytest.raises(ValidationError) as e:
            await rs.accept_quote(rfq["id"], "v-1", BUYER, allow_incomplete=True)
        assert "harga" in _err(e).lower()
        assert await db.purchase_orders.count_documents({}) == 0
        assert (await db.rfqs.find_one({"id": rfq["id"]}))["status"] == "quotes_received"
    run(go())


def test_m149_store_must_be_chosen(db):
    """Toko tujuan tidak lagi ditebak dari toko pertama pengguna."""
    from services import rfq_service as rs

    async def go():
        body = {"title": "T", "vendor_ids": ["v-1"], "items": [dict(DAGING)]}
        for user in (BUYER, DUA_TOKO):
            with pytest.raises(ValidationError) as e:
                await rs.create_rfq(dict(body), user)
            assert e.value.field == "outlet_id" and "toko" in _err(e).lower()
        with pytest.raises(ValidationError):
            await rs.create_rfq({**body, "outlet_id": "*"}, BUYER)
        assert (await rs.create_rfq(dict(body), SATU_TOKO))["outlet_id"] == "o-1"      # hanya satu toko: tidak ambigu
        assert (await rs.create_rfq({**body, "outlet_id": "o-2"}, DUA_TOKO))["outlet_id"] == "o-2"
    run(go())


def test_m149_old_rfq_without_store_can_be_corrected_before_accept(db):
    from services import rfq_service as rs

    async def go():
        rfq = await _rfq()
        await rs.upsert_quote(rfq["id"], "v-1", _harga(rfq, 120_000, 55_000, 14_000))
        await db.rfqs.update_one({"id": rfq["id"]}, {"$set": {"outlet_id": "*"}})   # hasil versi lama, pengguna semua toko
        with pytest.raises(ValidationError) as e:
            await rs.accept_quote(rfq["id"], "v-1", BUYER)
        assert e.value.field == "outlet_id"
        with pytest.raises(ValidationError):
            await rs.update_rfq(rfq["id"], {"outlet_id": "tidak-ada"})
        assert (await rs.update_rfq(rfq["id"], {"outlet_id": "o-2"}))["outlet_id"] == "o-2"
        po = (await rs.accept_quote(rfq["id"], "v-1", BUYER))["po"]
        assert po["outlet_id"] == "o-2"
    run(go())


# ─────────────────────────────── M-133 / M-135 PR → PO ───────────────────────────────

def _ln(item: str, qty: float, unit: str, **kw) -> dict:
    return {"item_id": item, "item_name": item.title(), "qty": qty, "unit": unit, **kw}


async def _pr(*lines, outlet: str = "o-1") -> dict:
    from services import procurement_service as ps
    pr = await ps.create_pr({"outlet_id": outlet, "status": "submitted", "lines": list(lines)}, user=BUYER)
    return await ps.approve_pr(pr["id"], user=FIN)


async def _po(prs: list[dict], *lines, outlet: str = "o-1", **kw) -> dict:
    from services import procurement_service as ps
    return await ps.create_po({"vendor_id": "v-1", "outlet_id": outlet, "pr_ids": [p["id"] for p in prs],
                               "lines": [{"unit_cost": 10_000, **ln} for ln in lines], **kw}, user=BUYER)


async def _sisa(pr: dict) -> tuple:
    """(status, kemajuan, sisa per baris) seperti dibaca layar."""
    from services import procurement_service as ps
    cur = await ps.get_pr_by_id(pr["id"])
    return cur["status"], cur["order_progress"], [ln["qty_remaining"] for ln in cur["lines"]]


def test_m135_lines_left_out_of_po_stay_open(db):
    """PO-2612-0111: telur dicoret sebelum PO disimpan → PR tetap terbuka dengan sisa telur, dan bisa dipesan lagi."""
    from services import procurement_service as ps

    async def go():
        pr = await _pr(_ln("susu", 10, "l"), _ln("telur", 30, "butir"))
        assert await _sisa(pr) == ("approved", "none", [10, 30])
        po1 = await _po([pr], _ln("susu", 10, "l"))
        assert await _sisa(pr) == ("approved", "partial", [0, 30])
        listed = next(p for p in (await ps.list_prs(status="approved"))[0] if p["id"] == pr["id"])
        assert listed["order_progress"] == "partial"
        assert listed["converted_to_po_ids"] == [po1["id"]]
        po2 = await _po([pr], _ln("telur", 30, "butir"))
        assert await _sisa(pr) == ("converted", "full", [0, 0])
        # PO kedua batal → hanya telur yang terbuka lagi, susu tetap terpesan
        await ps.cancel_po(po2["id"], user=BUYER, reason="Vendor tidak sanggup")
        assert await _sisa(pr) == ("approved", "partial", [0, 30])
        await ps.cancel_po(po1["id"], user=BUYER, reason="Salah vendor")
        assert await _sisa(pr) == ("approved", "none", [10, 30])
    run(go())


def test_m135_reduced_qty_and_other_unit_leave_the_right_remainder(db):
    async def go():
        pr = await _pr(_ln("gula", 30, "kg"), _ln("susu", 10, "l"))
        await _po([pr], _ln("gula", 1, "karung"), _ln("susu", 4_000, "ml"))      # 1 karung = 25 kg; 4.000 ml = 4 l
        assert await _sisa(pr) == ("approved", "partial", [5, 6])
        await _po([pr], _ln("gula", 5, "kg"), _ln("susu", 7, "l"))               # memesan lebih dari sisa: tetap habis
        assert await _sisa(pr) == ("converted", "full", [0, 0])
    run(go())


def test_m135_consolidated_line_covers_each_pr_by_its_own_share(db):
    """Satu baris PO gabungan dua PR (rujukan baris dari layar): PR yang barangnya dicoret tidak ikut terkonversi."""
    async def go():
        a = await _pr(_ln("susu", 10, "l"), _ln("telur", 30, "butir"))
        b = await _pr(_ln("susu", 15, "l"))
        c = await _pr(_ln("keju", 2, "kg"))
        po = await _po([a, b, c], _ln("susu", 25, "l", pr_refs=[{"pr_id": a["id"], "line_index": 0},
                                                               {"pr_id": b["id"], "line_index": 0}]))
        assert po["pr_ids"] == [a["id"], b["id"]]
        assert await _sisa(a) == ("approved", "partial", [0, 30])
        assert await _sisa(b) == ("converted", "full", [0])
        assert await _sisa(c) == ("approved", "none", [2])           # tidak ada barangnya di PO → tidak tersentuh
    run(go())


def test_m135_replaced_item_still_counts_for_its_pr_line(db):
    """Barang PR diketik bebas lalu dipilih dari daftar item di form PO: rujukan baris menjaga PR tidak dipesan dua kali."""
    async def go():
        pr = await _pr({"item_name": "susu full cream", "qty": 6, "unit": "l"})
        await _po([pr], _ln("susu", 6, "l", pr_refs=[{"pr_id": pr["id"], "line_index": 0}]))
        assert await _sisa(pr) == ("converted", "full", [0])
    run(go())


def test_m135_rejected_po_reopens_pr(db):
    """PO ditolak = barang tidak jadi dipesan; dulu PR-nya tetap 'Dikonversi' dan tidak ada yang membelinya."""
    from services import procurement_service as ps

    async def go():
        pr = await _pr(_ln("susu", 10, "l"))
        po = await _po([pr], _ln("susu", 10, "l"))
        await ps.submit_po_for_approval(po["id"], user=BUYER)
        await ps.reject_po(po["id"], user=FIN, reason="Harga terlalu tinggi")
        assert await _sisa(pr) == ("approved", "none", [10])
    run(go())


def test_m135_close_pr_remainder_needs_reason_and_a_po(db):
    from services import procurement_service as ps

    async def go():
        pr = await _pr(_ln("susu", 10, "l"), _ln("telur", 30, "butir"))
        with pytest.raises(ValidationError):                      # belum ada PO sama sekali → bukan "sisa"
            await ps.close_pr_remainder(pr["id"], user=BUYER, reason="Tidak jadi")
        po = await _po([pr], _ln("susu", 10, "l"))
        with pytest.raises(ValidationError):
            await ps.close_pr_remainder(pr["id"], user=BUYER, reason=" ")
        await ps.close_pr_remainder(pr["id"], user=BUYER, reason="Telur masih ada")
        assert await _sisa(pr) == ("converted", "closed", [0, 0])
        await ps.cancel_po(po["id"], user=BUYER, reason="Batal")          # semua terbuka lagi, termasuk yang ditutup
        assert await _sisa(pr) == ("approved", "none", [10, 30])
    run(go())


def test_m135_closed_remainder_no_longer_uses_the_store_budget(db):
    from core.clock import today_local
    from services import outlet_budget_service as obs
    from services import procurement_service as ps
    from services._outlet_budget.actuals import compute_actuals

    async def go():
        hari = today_local().isoformat()
        await obs.set_budget({"outlet_id": "o-1", "period_type": "monthly", "period_key": hari[:7],
                              "period_start": hari, "period_end": hari, "kdo_budget": 5_000_000}, user=FIN)
        pr = await ps.create_pr({"outlet_id": "o-1", "status": "submitted", "source": "kdo", "lines": [
            _ln("susu", 10, "l", est_cost=1_000), _ln("telur", 30, "butir", est_cost=100)]}, user=BUYER)
        pr = await ps.approve_pr(pr["id"], user=FIN)
        await _po([pr], _ln("susu", 10, "l"))
        assert (await compute_actuals("o-1", hari, hari))["kdo"] == 13_000
        await ps.close_pr_remainder(pr["id"], user=BUYER, reason="Stok masih cukup")
        assert (await compute_actuals("o-1", hari, hari))["kdo"] == 10_000
    run(go())


def test_m135_old_converted_pr_keeps_old_rule(db):
    """PR yang dikonversi versi lama (tanpa catatan per baris) tetap terbaca habis dan terbuka lagi bila PO-nya batal."""
    from services import procurement_service as ps

    async def go():
        pr = await _pr(_ln("susu", 10, "l"), _ln("telur", 30, "butir"))
        po = await _po([pr], _ln("susu", 10, "l"), _ln("telur", 30, "butir"))
        await db.purchase_requests.update_one({"id": pr["id"]}, {"$unset": {"po_allocations": ""}})
        assert await _sisa(pr) == ("converted", "full", [0, 0])
        await ps.cancel_po(po["id"], user=BUYER, reason="Batal")
        assert await _sisa(pr) == ("approved", "none", [10, 30])
    run(go())


def test_m135_two_partial_pos_at_once_do_not_order_twice(db, monkeypatch):
    from services import procurement_service as ps
    from tests.race import race, yield_db_ops

    async def go():
        pr = await _pr(_ln("susu", 10, "l"), _ln("telur", 30, "butir"))
        body = {"vendor_id": "v-1", "outlet_id": "o-1", "pr_ids": [pr["id"]], "lines": [_ln("susu", 10, "l", unit_cost=1)]}
        yield_db_ops(monkeypatch)
        ok, errs = await race(ps.create_po(dict(body), user=BUYER), ps.create_po(dict(body), user=BUYER))
        pos = await db.purchase_orders.count_documents({"pr_ids": pr["id"]})
        assert pos == 1 and len(ok) == 1, (ok, errs)               # yang kalah ditolak, bukan membuat PO kembar
        assert await _sisa(pr) == ("approved", "partial", [0, 30])
    run(go())


def test_m133_po_for_one_store_refuses_other_stores_pr(db):
    """PO-2612-0116: PR dua toko menjadi satu PO ke satu toko tanpa peringatan → kini ditolak dengan penjelasan."""
    async def go():
        a = await _pr(_ln("susu", 10, "l"), outlet="o-1")
        b = await _pr(_ln("susu", 15, "l"), outlet="o-2")
        with pytest.raises(ValidationError) as e:
            await _po([a, b], _ln("susu", 25, "l"), outlet="o-1")
        assert b["doc_no"] in _err(e) and "Toko Dua" in _err(e) and "toko" in _err(e).lower()
        assert await _sisa(a) == ("approved", "none", [10]) and await _sisa(b) == ("approved", "none", [15])
        assert await db.purchase_orders.count_documents({}) == 0
        await _po([a], _ln("susu", 10, "l"), outlet="o-1")
        await _po([b], _ln("susu", 15, "l"), outlet="o-2")
        assert (await _sisa(a))[0] == (await _sisa(b))[0] == "converted"
    run(go())


def test_m135_rfq_from_pr_asks_only_for_the_remainder(db):
    from services import rfq_service as rs

    async def go():
        pr = await _pr(_ln("susu", 10, "l"), _ln("telur", 30, "butir"))
        await _po([pr], _ln("susu", 10, "l"))
        rfq = await rs.create_rfq({"title": "Telur", "vendor_ids": ["v-2"], "pr_ids": [pr["id"]]}, BUYER)
        assert rfq["outlet_id"] == "o-1"
        assert [(it["item_id"], it["qty"], it["uom"]) for it in rfq["items"]] == [("telur", 30, "butir")]
        await rs.upsert_quote(rfq["id"], "v-2", _harga(rfq, 2_000))
        await rs.accept_quote(rfq["id"], "v-2", BUYER)
        assert await _sisa(pr) == ("converted", "full", [0, 0])
        with pytest.raises(ValidationError):
            await rs.create_rfq({"title": "Lagi", "vendor_ids": ["v-2"], "pr_ids": [pr["id"]]}, BUYER)
    run(go())


# ─────────────────────────────── M-161 barang yang belum datang ───────────────────────────────

async def _po_terkirim(*lines) -> dict:
    from services import procurement_service as ps
    po = await _po([], *lines)
    await ps.send_po(po["id"], user=BUYER)
    return po


def _gr(po: dict, *lines, invoice_no: str = "INV-1") -> dict:
    """Body GR seperti dikirim layar, lewat model route yang asli."""
    from models.money_in import GoodsReceiptIn
    return GoodsReceiptIn(po_id=po["id"], vendor_id=po["vendor_id"], outlet_id=po["outlet_id"], invoice_no=invoice_no,
                          lines=[dict(ln) for ln in lines]).to_payload()


def test_m161_item_not_arrived_is_zero_and_stays_open(db):
    from services import procurement_service as ps

    async def go():
        po = await _po_terkirim(_ln("susu", 20, "l"), _ln("keju", 10, "kg"))
        gr = await ps.post_gr(_gr(po, {"po_line_index": 0, "qty_received": 20}, {"po_line_index": 1, "qty_received": 0}),
                              user=BUYER)
        # keju yang belum datang tidak tercatat diterima maupun ditolak
        assert [(ln["item_id"], ln["qty_received"], ln["qty_rejected"]) for ln in gr["lines"]] == [("susu", 20, 0)]
        assert (await ps.get_po_by_id(po["id"]))["status"] == "partial"
        await ps.post_gr(_gr(po, {"po_line_index": 1, "qty_received": 10}, invoice_no="INV-2"), user=BUYER)
        assert (await ps.get_po_by_id(po["id"]))["status"] == "received"
    run(go())


def test_m161_receipt_still_needs_something(db):
    from pydantic import ValidationError as BodyError
    from models.money_in import GoodsReceiptIn
    from services import procurement_service as ps

    async def go():
        po = await _po_terkirim(_ln("susu", 20, "l"))
        with pytest.raises(BodyError, match="minimal"):
            _gr(po, {"po_line_index": 0, "qty_received": 0})
        with pytest.raises(BodyError, match="lebih dari 0"):       # tanpa PO: baris 0 tidak punya arti
            GoodsReceiptIn(vendor_id="v-1", outlet_id="o-1", lines=[{"item_id": "susu", "qty_received": 1},
                                                                    {"item_id": "keju", "qty_received": 0}])
        with pytest.raises(ValidationError):
            await ps.post_gr({"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1",
                              "lines": [{"po_line_index": 0, "qty_received": 0}]}, user=BUYER)
    run(go())


# ─────────────────────────────── M-162 satuan salah dicegat di awal ───────────────────────────────

def test_m162_unknown_unit_is_refused_before_the_goods_arrive(db):
    """Dulu 'dus' lolos PR, PO, persetujuan, dan kirim vendor; baru ditolak saat barang sudah di gudang."""
    from services import procurement_service as ps
    from services import rfq_service as rs

    async def go():
        lines = [_ln("susu", 5, "l"), _ln("gula", 2, "dus")]
        body = {"outlet_id": "o-1", "status": "draft", "lines": lines}
        with pytest.raises(ValidationError) as pr_err:
            await ps.create_pr(body, user=BUYER)
        for part in ("Baris 2", "Gula", "'dus'", "kg", "karung", "Master Data"):       # barang, sebab, dan cara membetulkan
            assert part in _err(pr_err)
        with pytest.raises(ValidationError, match="Baris 2"):
            await _po([], *lines)
        items = [{"item_id": "gula", "item_name": "Gula", "qty": 2, "uom": "dus"}]
        with pytest.raises(ValidationError, match="Baris 1"):
            await _rfq(items=items)
        rfq = await _rfq(items=[{**items[0], "uom": "kg"}])
        with pytest.raises(ValidationError, match="Baris 1"):
            await rs.update_rfq(rfq["id"], {"items": items})
        assert await db.purchase_requests.count_documents({}) == await db.purchase_orders.count_documents({}) == 0
        # satuan terdaftar, satuan sedimensi, dan barang ketikan bebas tetap boleh
        await _po([], _ln("gula", 2, "karung"), _ln("gula", 500, "gram"), {"item_name": "Sapu", "qty": 1, "unit": "dus"})
    run(go())


def test_m162_missing_unit_follows_the_item(db):
    async def go():
        po = await _po([], {"item_id": "gula", "item_name": "Gula", "qty": 2})
        rfq = await _rfq(items=[{"item_id": "gula", "item_name": "Gula", "qty": 2}])
        assert (po["lines"][0]["unit"], rfq["items"][0]["uom"]) == ("kg", "kg")        # dulu 'pcs'
    run(go())


def test_m162_item_units_for_the_picker(db):
    from routers.procurement import item_units

    async def go():
        data = (await item_units(item_ids="gula,susu,tidak-ada", user=BUYER))["data"]
        assert data["gula"][:2] == [{"unit": "kg", "factor": 1}, {"unit": "karung", "factor": 25}]
        assert {"unit": "g", "factor": 0.001} in data["gula"]
        assert [u["unit"] for u in data["susu"]] == ["l", "ml"]
        assert "tidak-ada" not in data
    run(go())


def test_m162_stuck_po_is_received_after_unit_is_registered(db, monkeypatch):
    """PO lama bersatuan salah: konversi didaftarkan di Master Data → GR lolos dan stok masuk dalam satuan dasar."""
    from models.master_in import MasterRecordIn
    from routers import master
    from services import procurement_service as ps
    from services.inventory_service import _on_hand_qty

    async def simpan(units):
        return await master.update_entity("items", "gula", MasterRecordIn(conversion_units=units), user=BUYER)

    async def go():
        with monkeypatch.context() as m:           # versi lama: satuan tidak dicek saat PO dibuat
            async def lolos(lines, **_): return lines, {}
            m.setattr(ps, "checked_lines", lolos)
            po = await _po_terkirim(_ln("gula", 10, "dus"))
        gr = _gr(po, {"po_line_index": 0, "qty_received": 10})
        with pytest.raises(ValidationError, match="Gula"):
            await ps.post_gr(gr, user=BUYER)
        for salah in ([{"unit": "dus", "factor": 0}], [{"unit": "", "factor": 2}], [{"unit": "KG", "factor": 2}], "dus",
                      [{"unit": "dus", "factor": 12}, {"unit": "Dus", "factor": 6}], [{"unit": "dus", "factor": "dua"}]):
            with pytest.raises(ValidationError) as e:
                await simpan(salah)
            assert e.value.field == "conversion_units"
        await simpan([{"unit": "karung", "factor": 25}, {"unit": " dus ", "factor": "12"}])
        assert (await db.items.find_one({"id": "gula"}))["conversion_units"][1] == {"unit": "dus", "factor": 12}
        await ps.post_gr(gr, user=BUYER)
        assert await _on_hand_qty(db, "o-1", "gula") == 120
    run(go())


# ─────────────────────────────── M-163 selisih harga penerimaan ───────────────────────────────

async def _gr_selisih() -> dict:
    from services import procurement_service as ps
    po = await _po_terkirim(_ln("susu", 10, "l", unit_cost=20_000))
    return await ps.post_gr(_gr(po, {"po_line_index": 0, "qty_received": 10, "unit_cost": 23_000}), user=BUYER)


def test_m163_finance_manager_sees_is_told_and_approves(db):
    """Peran bawaan Finance Manager memegang izin setujui selisih, tetapi daftar GR-nya dulu 403 dan tidak ada kabar."""
    from tests.inprocess_api import client, make_user

    async def go():
        perms = (await db.roles.find_one({"code": "FINANCE_MANAGER"}))["permissions"]
        assert "procurement.gr.match_approve" in perms and "procurement.gr.create" not in perms
        fm = await make_user(db, perms, uid="u-fm")
        await make_user(db, perms, uid="u-fm-lain", outlet_ids=["o-2"])         # toko lain: tidak dikabari
        await make_user(db, ["procurement.gr.match_approve"], uid=BUYER["id"])   # pencatat GR sendiri: tidak dikabari
        gr = await _gr_selisih()
        assert gr["match_status"] == "variance"
        told = {n["user_id"]: n async for n in db.notifications.find({"source_id": gr["id"], "source_type": "goods_receipt"})}
        assert "u-fm" in told and not {"u-fm-lain", BUYER["id"]} & set(told)
        assert gr["doc_no"] in told["u-fm"]["title"] and told["u-fm"]["link"] == f"/procurement/gr/{gr['id']}"
        async with client() as c:
            for q in ("", "?match_status=variance", f"?gr_id={gr['id']}"):
                r = await c.get(f"/api/procurement/grs{q}", headers=fm)
                assert (r.status_code, [g["id"] for g in r.json()["data"]]) == (200, [gr["id"]]), r.text
            assert (await c.get("/api/procurement/grs?match_status=matched", headers=fm)).json()["data"] == []
            r = await c.post("/api/procurement/grs", headers=fm, json={})
            assert r.status_code == 403                                          # membaca ≠ boleh mencatat GR
            r = await c.post(f"/api/procurement/grs/{gr['id']}/approve-match", headers=fm, json={"note": "Harga naik"})
            assert r.status_code == 200, r.text
            nobody = await make_user(db, ["finance.payment.create"], uid="u-lain")
            assert (await c.get("/api/procurement/grs", headers=nobody)).status_code == 403
        assert (await db.ap_ledgers.find_one({"gr_id": gr["id"]}))["match_status"] == "variance_approved"
    run(go())


def test_m163_matched_receipt_tells_nobody(db):
    from services import procurement_service as ps
    from tests.inprocess_api import make_user

    async def go():
        await make_user(db, ["procurement.gr.match_approve"], uid="u-fm")
        po = await _po_terkirim(_ln("susu", 10, "l"))
        gr = await ps.post_gr(_gr(po, {"po_line_index": 0, "qty_received": 10}), user=BUYER)
        assert gr["match_status"] == "matched"
        assert await db.notifications.count_documents({"source_type": "goods_receipt"}) == 0
    run(go())
