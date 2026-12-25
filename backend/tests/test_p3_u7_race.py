"""P3 / U7 — G12: uji konkurensi route uang pengadaan, persediaan & reservasi (audit data 2026-12-12, L-05..L-08).

N permintaan identik bersamaan lewat app FastAPI asli (httpx ASGITransport, middleware Idempotency-Key, body bermodel
P3/G9) → tepat SATU efek (GR, jurnal, mutasi stok, status, DP); sisanya 409 (klaim kalah / kunci idempoten sedang
diproses) atau respons yang sama (PUT/DELETE idempoten) — tidak ada efek ganda. Balapan silang (batal vs terima DP,
hapus vs terima DP, batal vs terima transfer, GR invoice berbeda atas PO yang sama) menjaga invarian uang.

Data lewat produsen asli (seed produksi, `procurement_service`, `inventory_service`, `services._reservation`);
konsumen = buku besar, saldo stok/valuasi, hutang, dokumen. Tanpa jaringan (mongomock + `yield_db_ops`).
"""
import asyncio
import secrets
from datetime import date, timedelta

import httpx
import mongomock_motor
import pytest

from core import db as core_db
from core import idempotency
from tests.race import race, yield_db_ops

FUTURE = (date.today() + timedelta(days=30)).isoformat()
N = 4


def run(c):
    return asyncio.run(c)


def _user(code: str) -> dict:
    return {"id": f"u-u7-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"]}


A, B = _user("a"), _user("b")   # A = pembuat dokumen, B = penyetuju/keuangan (SoD)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_u7_race"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


async def _base(db) -> None:
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*"], "deleted_at": None})
    for u in (A, B):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    for oid, code in (("o-1", "T1"), ("o-2", "T2")):
        await db.outlets.insert_one({"id": oid, "code": code, "name": f"Toko {code}", "brand_id": "b-1",
                                     "active": True, "deleted_at": None})
    await db.vendors.insert_one({"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True, "deleted_at": None})
    await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung Terigu", "unit_default": "kg",
                               "active": True, "deleted_at": None})


async def call(app, method: str, path: str, body=None, *, user=A, key=None):
    from core.security import create_access_token
    h = {"Authorization": f"Bearer {create_access_token(user['id'], {'email': user['email'], 'tv': 0})}"}
    if key:
        h[idempotency.HEADER] = key
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        return await c.request(method, path, headers=h, json=body)


def _code(r) -> str:
    try:
        return ((r.json().get("errors") or [{}])[0]).get("code") or ""
    except ValueError:
        return ""


def _one_winner(rs, losers=(409,)) -> dict:
    """Tepat satu 200; sisanya berstatus `losers` (bawaan: 409 klaim kalah). Kembalikan data respons pemenang."""
    codes = sorted(r.status_code for r in rs)
    assert codes.count(200) == 1, [(r.status_code, r.text[:200]) for r in rs]
    assert all(c in losers for c in codes if c != 200), [(r.status_code, r.text[:200]) for r in rs]
    return next(r for r in rs if r.status_code == 200).json()["data"]


# ─────────────────────────────── pengadaan: GR ───────────────────────────────

async def _po(qty: float = 10, unit_cost: float = 12_000) -> dict:
    from services import procurement_service as ps
    po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
        {"item_id": "i-1", "item_name": "Tepung Terigu", "unit": "kg", "qty": qty, "unit_cost": unit_cost,
         "tax_rate": 0.11}]}, user=A)
    await ps.send_po(po["id"], user=A)
    return po


def _gr_body(po: dict, qty: float, invoice_no: str, **line) -> dict:
    return {"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1", "invoice_no": invoice_no,
            "receive_date": "2026-12-01", "lines": [{"po_line_index": 0, "item_id": "i-1", "qty_received": qty, **line}]}


async def _on_hand(outlet_id: str = "o-1") -> float:
    from services.inventory_service import _on_hand_qty
    return await _on_hand_qty(core_db.get_db(), outlet_id, "i-1")


def test_post_gr_parallel_same_invoice_one_receipt(app, db, monkeypatch):
    """POST /api/procurement/grs ×N (invoice & PO sama) → 1 GR, 1 hutang, 1 jurnal, stok sekali; GR paralel dengan
    invoice berbeda tidak melebihi sisa PO (FIN-02: kunci per PO)."""
    async def go():
        await _base(db)
        po = await _po(qty=10)
        body = _gr_body(po, 10, "INV-R1")
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", "/api/procurement/grs", body) for _ in range(N)))
        po2 = await _po(qty=6)
        rs2 = await asyncio.gather(*(call(app, "POST", "/api/procurement/grs", _gr_body(po2, 6, f"INV-X{i}"))
                                     for i in range(N)))
        return po, po2, rs, rs2

    po, po2, rs, rs2 = run(go())
    gr = _one_winner(rs)                                  # invoice sama → 409 (klaim/duplikat)
    assert gr["status"] == "posted"
    _one_winner(rs2, losers=(400, 409))                   # invoice beda → PO sudah diterima penuh (400)

    async def check():
        assert await db.goods_receipts.count_documents({"po_id": po["id"], "deleted_at": None}) == 1
        assert await db.ap_ledgers.count_documents({"gr_id": gr["id"]}) == 1
        assert await db.ap_ledgers.count_documents({}) == 2
        assert await db.journal_entries.count_documents({"source_type": "goods_receipt"}) == 2
        assert await db.inventory_movements.count_documents({"ref_type": "goods_receipt", "deleted_at": None}) == 2
        assert await _on_hand() == 16
    run(check())


async def _posted_gr(qty: float = 10, invoice_no: str = "INV-001", **line) -> dict:
    from services import procurement_service as ps
    po = await _po(qty=qty)
    return await ps.post_gr(_gr_body(po, qty, invoice_no, **line), user=A)


def test_reverse_gr_parallel_once(app, db, monkeypatch):
    """POST /api/procurement/grs/{id}/reverse ×N → 1 pembalikan: stok, hutang & jurnal dibalik SEKALI."""
    async def go():
        await _base(db)
        gr = await _posted_gr()
        assert await _on_hand() == 10
        n_je = await db.journal_entries.count_documents({})
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", f"/api/procurement/grs/{gr['id']}/reverse",
                                         {"reason": "Salah input qty"}, user=B) for _ in range(N)))
        return gr, rs, n_je

    gr, rs, n_je = run(go())
    out = _one_winner(rs)
    assert out["status"] == "reversed" and out["reversal_journal_entry_id"]

    async def check():
        assert await _on_hand() == 0
        bal = await db.inventory_cost_balances.find_one({"id": "o-1:i-1"})
        assert abs(bal["qty"]) < 1e-6 and abs(bal["value"]) < 0.01
        assert (await db.ap_ledgers.find_one({"gr_id": gr["id"]}))["status"] == "cancelled"
        assert (await db.journal_entries.find_one({"id": gr["journal_entry_id"]}))["reversed"]
        assert await db.journal_entries.count_documents({}) == n_je + 1      # tepat satu jurnal pembalik
        assert await db.journal_entries.count_documents({"id": out["reversal_journal_entry_id"]}) == 1
    run(check())


def test_approve_match_variance_parallel_once(app, db, monkeypatch):
    """POST /api/procurement/grs/{id}/approve-match ×N → selisih disetujui sekali (klaim AP), satu audit."""
    async def go():
        await _base(db)
        gr = await _posted_gr(invoice_no="INV-VAR", unit_cost=13_000)
        assert gr["match_status"] == "variance"
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", f"/api/procurement/grs/{gr['id']}/approve-match",
                                         {"note": "Vendor konfirmasi harga PO"}, user=B) for _ in range(N)))
        return gr, rs

    gr, rs = run(go())
    out = _one_winner(rs)
    assert out["match_status"] == "variance_approved"

    async def check():
        ap = await db.ap_ledgers.find_one({"gr_id": gr["id"]})
        assert ap["match_status"] == "variance_approved" and ap["match_approved_by"] == B["id"]
        assert await db.audit_log.count_documents({"entity_id": gr["id"], "action": "approve_match_variance"}) == 1
    run(check())


# ─────────────────────────────── persediaan: adjustment & transfer ───────────────────────────────

_ADJ = {"outlet_id": "o-1", "reason": "Rusak", "adjustment_date": "2026-12-05",
        "lines": [{"item_id": "i-1", "item_name": "Tepung Terigu", "qty_delta": -2, "unit": "kg"}]}


def test_create_adjustment_same_key_parallel_one_document(app, db, monkeypatch):
    """POST /api/inventory/adjustments ×N dengan Idempotency-Key sama (klik ganda/AsyncButton) → 1 dokumen; sisanya
    409 IDEMPOTENCY_IN_PROGRESS atau respons tersimpan yang sama."""
    async def go():
        await _base(db)
        await _posted_gr()
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", "/api/inventory/adjustments", _ADJ, key="adj-k1")
                                    for _ in range(N)))
        again = await call(app, "POST", "/api/inventory/adjustments", _ADJ, key="adj-k1")   # ulangan sesudahnya
        return rs, again

    rs, again = run(go())
    oks = [r for r in rs if r.status_code == 200]
    assert oks and all((r.status_code, _code(r)) == (409, "IDEMPOTENCY_IN_PROGRESS") for r in rs if r.status_code != 200)
    ids = {r.json()["data"]["id"] for r in oks} | {again.json()["data"]["id"]}
    assert again.status_code == 200 and len(ids) == 1

    async def check():
        assert await db.adjustments.count_documents({}) == 1
        assert await db.inventory_movements.count_documents({"ref_type": "adjustment"}) == 0   # belum disetujui
    run(check())


def test_approve_adjustment_parallel_posts_once(app, db, monkeypatch):
    """POST /api/inventory/adjustments/{id}/approve ×N → status approved sekali, mutasi & jurnal SEKALI (klaim
    `approved → posting`), stok berkurang 2 (bukan 2×N)."""
    from services import inventory_service

    async def go():
        await _base(db)
        await _posted_gr()
        adj = await inventory_service.create_adjustment(dict(_ADJ), user=A)
        assert adj["status"] == "submitted"
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", f"/api/inventory/adjustments/{adj['id']}/approve",
                                         {"note": "ok"}, user=B) for _ in range(N)))
        return adj, rs

    adj, rs = run(go())
    out = _one_winner(rs)
    assert out["status"] == "approved" and out["journal_entry_id"]

    async def check():
        assert await db.inventory_movements.count_documents({"ref_type": "adjustment", "ref_id": adj["id"],
                                                             "deleted_at": None}) == 1
        assert await db.journal_entries.count_documents({"source_type": "adjustment"}) == 1
        cur = await db.adjustments.find_one({"id": adj["id"]})
        assert len(cur["approval_chain"]) == 1 and cur["posted_at"]
        assert await _on_hand() == 8
    run(check())


async def _in_transit(qty: float = 4) -> dict:
    from services import inventory_service as inv
    t = await inv.create_transfer({"from_outlet_id": "o-1", "to_outlet_id": "o-2", "transfer_date": "2026-12-05",
                                   "lines": [{"item_id": "i-1", "qty": qty, "unit": "kg"}]}, user=A)
    t = await inv.send_transfer(t["id"], user=A)
    assert t["status"] == "in_transit"
    return t


def test_cancel_in_transit_transfer_parallel_returns_once(app, db, monkeypatch):
    """POST /api/inventory/transfers/{id}/cancel ×N → barang kembali ke toko asal SEKALI (1 mutasi balik, 1 jurnal
    batal), sisanya 409."""
    async def go():
        await _base(db)
        await _posted_gr()
        t = await _in_transit()
        assert await _on_hand() == 6
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", f"/api/inventory/transfers/{t['id']}/cancel",
                                         {"reason": "Salah tujuan"}) for _ in range(N)))
        return t, rs

    t, rs = run(go())
    out = _one_winner(rs)
    assert out["status"] == "cancelled" and len(out["movement_return_ids"]) == 1

    async def check():
        assert await _on_hand() == 10 and await _on_hand("o-2") == 0
        assert await db.inventory_movements.count_documents({"ref_type": "transfer", "ref_id": t["id"],
                                                             "note": "Batal transfer", "deleted_at": None}) == 1
        assert await db.journal_entries.count_documents({"id": out["journal_entry_cancel_id"]}) == 1
    run(check())


def test_cancel_vs_receive_transfer_one_outcome(app, db, monkeypatch):
    """Batal (N×, POST /api/inventory/transfers/{id}/cancel) bersamaan dengan terima → tepat satu menang; stok total
    tetap 10 (tidak kembali ke asal DAN masuk tujuan)."""
    async def go():
        await _base(db)
        await _posted_gr()
        t = await _in_transit()
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(
            call(app, "POST", f"/api/inventory/transfers/{t['id']}/receive", None, user=B),    # M-196: bukan pengirimnya
            *(call(app, "POST", f"/api/inventory/transfers/{t['id']}/cancel", {"reason": "Batal"}) for _ in range(N)))
        return t, rs

    t, rs = run(go())
    _one_winner(rs)

    async def check():
        cur = await db.transfers.find_one({"id": t["id"]})
        assert cur["status"] in ("cancelled", "received")
        assert await _on_hand() + await _on_hand("o-2") == 10
        assert await _on_hand("o-2") == (4 if cur["status"] == "received" else 0)
    run(check())


# ─────────────────────────────── reservasi & DP ───────────────────────────────

async def _resv(time: str = "19:00", **dp) -> dict:
    from services._reservation.crud import create_reservation
    return await create_reservation({"outlet_id": "o-1", "reservation_date": FUTURE, "reservation_time": time,
                                     "pax": 4, "customer_name": "Tamu Uji", "customer_phone": f"0812{time[:2]}000111",
                                     **dp}, created_by=A["id"], auto_link_member=False)


async def _dp_journals() -> list:
    return await core_db.get_db().journal_entries.find({"source_type": "reservation_deposit"}, {"_id": 0}).to_list(None)


def _dp_amount(je: dict) -> float:
    return sum(float(ln.get("dr") or 0) for ln in je["lines"])


def test_put_reservation_parallel_and_vs_receive_deposit(app, db, monkeypatch):
    """PUT /api/reservations/{id} ×N identik → semua 200 dengan hasil sama (idempoten). PUT nominal DP bersamaan
    dengan terima DP → nominal di dokumen = nominal yang dijurnal (filter `deposit_status` saat tulis)."""
    from services._reservation.status import update_deposit

    async def go():
        await _base(db)
        r = await _resv(deposit_amount=150_000, deposit_status="pending")
        body = {"deposit_amount": 200_000, "notes": "Ulang tahun"}
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "PUT", f"/api/reservations/{r['id']}", body) for _ in range(N)))
        r2 = await _resv(time="20:00", deposit_amount=100_000, deposit_status="pending")
        ok, errs = await race(call(app, "PUT", f"/api/reservations/{r2['id']}", {"deposit_amount": 300_000}),
                              update_deposit(r2["id"], user_id=B["id"], deposit_status="paid", dp_payment_method="cash"))
        return r, r2, rs, ok, errs

    r, r2, rs, ok, errs = run(go())
    assert all(x.status_code == 200 for x in rs)
    assert {x.json()["data"]["deposit_amount"] for x in rs} == {200_000}
    assert not errs, errs                                  # terima DP (layanan) tidak boleh gagal karena PUT

    async def check():
        cur = await db.reservations.find_one({"id": r["id"]})
        assert cur["deposit_amount"] == 200_000 and cur["deposit_status"] == "pending"
        cur2 = await db.reservations.find_one({"id": r2["id"]})
        jes = await _dp_journals()
        assert cur2["deposit_status"] == "paid" and len(jes) == 1
        assert abs(_dp_amount(jes[0]) - float(cur2["deposit_amount"])) < 0.01
    run(check())


def test_delete_reservation_parallel_and_vs_receive_deposit(app, db, monkeypatch):
    """DELETE /api/reservations/{id} ×N → terhapus sekali (semua 200, idempoten). Hapus bersamaan dengan terima DP →
    salah satu: terhapus tanpa jurnal, ATAU DP lunas berjurnal dan hapus 409 (DP tidak hilang dari catatan)."""
    from services._reservation.status import update_deposit

    async def go():
        await _base(db)
        r = await _resv()
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "DELETE", f"/api/reservations/{r['id']}") for _ in range(N)))
        r2 = await _resv(time="20:00", deposit_amount=100_000, deposit_status="pending")
        ok, errs = await race(call(app, "DELETE", f"/api/reservations/{r2['id']}"),
                              update_deposit(r2["id"], user_id=B["id"], deposit_status="paid", dp_payment_method="cash"))
        return r, r2, rs, ok, errs

    r, r2, rs, ok, errs = run(go())
    assert all(x.status_code == 200 for x in rs)

    async def check():
        assert (await db.reservations.find_one({"id": r["id"]}))["deleted_at"]
        cur2 = await db.reservations.find_one({"id": r2["id"]})
        jes = await _dp_journals()
        if cur2["deleted_at"]:
            assert jes == [] and cur2["deposit_status"] == "pending"
        else:
            delete = next(x for x in ok if isinstance(x, httpx.Response))
            assert delete.status_code == 409 and cur2["deposit_status"] == "paid" and len(jes) == 1
    run(check())


def test_status_parallel_cancel_once(app, db, monkeypatch):
    """POST /api/reservations/{id}/status (cancelled) ×N pada reservasi ber-DP lunas → satu pembatalan; DP menjadi
    refund_pending sekali, tanpa jurnal tambahan; sisanya 409."""
    from services._reservation.status import update_deposit, update_status

    async def go():
        await _base(db)
        r = await _resv(deposit_amount=250_000, deposit_status="pending")
        await update_status(r["id"], "confirmed", user_id=A["id"])
        await update_deposit(r["id"], user_id=B["id"], deposit_status="paid", dp_payment_method="cash")
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", f"/api/reservations/{r['id']}/status",
                                         {"status": "cancelled", "reason": "Tamu batal"}) for _ in range(N)))
        return r, rs

    r, rs = run(go())
    out = _one_winner(rs)
    assert out["status"] == "cancelled" and out["deposit_status"] == "refund_pending"

    async def check():
        cur = await db.reservations.find_one({"id": r["id"]})
        assert cur["status"] == "cancelled" and cur["deposit_status"] == "refund_pending"
        assert len(await _dp_journals()) == 1
    run(check())


def test_status_cancel_vs_receive_deposit_keeps_refund_pending(app, db, monkeypatch):
    """Batal reservasi (POST /api/reservations/{id}/status) bersamaan dengan terima DP: DP lunas pada reservasi batal
    WAJIB `refund_pending` (L-18) — dulu batal membaca DP `pending`, lalu terima DP menang lebih dulu, dan pembatalan
    tetap menulis `cancelled` sehingga DP lunas tertinggal sebagai `paid` di reservasi batal (P3/G12)."""
    from services._reservation.status import update_deposit, update_status

    async def go():
        await _base(db)
        ids = []
        for i in range(6):
            r = await _resv(time=f"1{i}:00", deposit_amount=100_000, deposit_status="pending")
            await update_status(r["id"], "confirmed", user_id=A["id"])
            ids.append(r["id"])
        yield_db_ops(monkeypatch)
        for rid in ids:   # beberapa urutan selang-seling (posisi tunda berbeda per putaran)
            await race(call(app, "POST", f"/api/reservations/{rid}/status", {"status": "cancelled", "reason": "Tamu batal"}),
                       update_deposit(rid, user_id=B["id"], deposit_status="paid", dp_payment_method="cash"))
        return [await db.reservations.find_one({"id": rid}, {"_id": 0}) for rid in ids]

    for cur in run(go()):
        assert not (cur["status"] == "cancelled" and cur["deposit_status"] == "paid"), cur
        assert cur["status"] in ("cancelled", "confirmed")
