"""P4 — pengembalian SEBAGIAN DP reservasi (keputusan pemilik 2026-12; lanjutan P1-5 / L-18, P3/F6 ADR-0012).

Keputusan: hanya reservasi batal/no-show (`FORFEIT_RES_STATUSES`) dengan DP `paid`/`refund_pending`. Sisa DP yang tidak
dikembalikan langsung menjadi Pendapatan lain (biaya pembatalan) di JURNAL YANG SAMA dan DP selesai (`refunded`):
Dr Uang Muka Pelanggan = DP tersimpan; Cr kas/bank = nominal kembali; Cr Pendapatan lain = sisa — seimbang persis dalam
sen. Reservasi aktif → hanya penuh (sebagian 422). Izin & alur sama dengan pengembalian penuh; audit log memuat
nominal kembali & ditahan (rupiah).

Tes kontrak lewat produsen asli: seed produksi, `create_reservation`, `receive_deposit`, `update_status` (batal /
no-show), lalu PATCH /api/reservations/{id}/deposit lewat app FastAPI asli (httpx ASGITransport: model body, middleware
Idempotency-Key, router, service). Konsumen: buku besar (`_finance.balances._aggregate_balance_sen` = saldo neraca
saldo), ringkasan DP keuangan (service + GET API), audit log, dataset AI reservasi, invarian `money_mirror` /
`--check`. Tanpa jaringan (mongomock + `tests/race.py`).
"""
import asyncio
import secrets
from datetime import date, timedelta

import httpx
import mongomock_motor
import pytest

from core import db as core_db
from core import idempotency
from core.clock import today_str
from tests.race import race, yield_db_ops

FUTURE = (date.today() + timedelta(days=30)).isoformat()
DP = 333_333.35                 # 33.333.335 sen — pecahan sen ganjil: pemecahan harus persis
DP_SEN = 33_333_335


def run(c):
    return asyncio.run(c)


def _user(code: str) -> dict:
    return {"id": f"u-p4-{code}", "email": f"p4-{code}@contoh.com", "full_name": f"Pengguna P4 {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-p4"], "permissions": ["*"]}


A, B = _user("a"), _user("b")


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p4_dp_partial_refund"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


async def _base(db) -> dict:
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_one({"id": "r-p4", "code": "UJI_P4", "permissions": ["*"], "deleted_at": None})
    for u in (A, B):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    return {k: await gl_mapping.resolve(k) for k in ("customer_deposit", "cash_on_hand", "revenue_other")}


async def call(app, method: str, path: str, body=None, *, user=A, key=None):
    from core.security import create_access_token
    h = {"Authorization": f"Bearer {create_access_token(user['id'], {'email': user['email'], 'tv': 0})}"}
    if key:
        h[idempotency.HEADER] = key
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        return await c.request(method, path, headers=h, json=body)


async def _paid(time: str = "19:00", *, amount: float = DP, then: str = "cancelled") -> dict:
    """Reservasi → DP diterima tunai (`receive_deposit`, jurnal kewajiban) → status `then` (batal/no-show/confirmed)."""
    from services._reservation.crud import create_reservation
    from services._reservation.deposit import receive_deposit
    from services._reservation.status import update_status
    r = await create_reservation({"outlet_id": "o-1", "reservation_date": FUTURE, "reservation_time": time, "pax": 4,
                                  "customer_name": "Tamu P4", "customer_phone": f"0813{time[:2]}000222",
                                  "deposit_amount": amount, "deposit_status": "pending"},
                                 created_by=A["id"], auto_link_member=False)
    await receive_deposit(r["id"], user_id=B["id"], amount=amount, method="cash")
    if then in ("confirmed", "no_show"):
        await update_status(r["id"], "confirmed", user_id=A["id"])
    if then == "no_show":      # Tidak Hadir baru bisa dicatat pada harinya (WIB)
        await core_db.get_db().reservations.update_one({"id": r["id"]}, {"$set": {"reservation_date": today_str()}})
    if then in ("cancelled", "no_show"):
        await update_status(r["id"], then, user_id=A["id"], reason="Tamu batal")
    return await core_db.get_db().reservations.find_one({"id": r["id"]}, {"_id": 0})


def _patch(rid: str, **body):
    return ("PATCH", f"/api/reservations/{rid}/deposit", {"deposit_status": "refunded", "dp_payment_method": "cash",
                                                           **body})


async def _refund_jes(db, rid: str) -> list:
    return await db.journal_entries.find({"source_type": "reservation_deposit_refund", "source_id": rid},
                                         {"_id": 0}).to_list(None)


async def _bal(coa: dict, period: str) -> dict:
    """Saldo GL resmi (neraca saldo, integer sen) per kunci gl_mapping: Dr − Cr kumulatif."""
    from services._finance.balances import _aggregate_balance_sen
    b = await _aggregate_balance_sen(list(coa.values()), period)
    return {k: b[v]["cumulative_dr"] - b[v]["cumulative_cr"] for k, v in coa.items()}


def _err(r) -> dict:
    return (r.json().get("errors") or [{}])[0]


def test_partial_refund_cancelled_one_balanced_journal_report_audit(app, db):
    """Batal + DP 333.333,35 dikembalikan 200.000,12 → satu JE 3 baris seimbang persis (sen): Dr 2170 = DP, Cr kas =
    kembali, Cr pendapatan lain = 133.333,23 (biaya pembatalan). Saldo GL: uang muka 0, kas −kembali, pendapatan lain
    +sisa. Ringkasan DP: refunded = kembali, retained = ditahan, kewajiban 0. Audit log rupiah. Cermin = sen."""
    from services._money.migrate import mirror_report, preview
    from services._reservation.reports import finance_deposit_summary
    from services.ai.agent import datasets

    async def go():
        coa = await _base(db)
        r = await _paid()
        assert r["status"] == "cancelled" and r["deposit_status"] == "refund_pending"
        period = today_str()[:7]                                   # jurnal terima/kembali bertanggal hari ini (WIB)
        before = await _bal(coa, period)
        assert before["customer_deposit"] == -DP_SEN and before["cash_on_hand"] == DP_SEN

        resp = await call(app, *_patch(r["id"], refund_amount=200_000.12, reason="Batal H-1, potong biaya"),
                          key="p4-partial-1")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["deposit_status"] == "refunded" and data["deposit_amount"] == DP
        assert (data["dp_refund_amount"], data["dp_retained_amount"]) == (200_000.12, 133_333.23)
        assert "_sen" not in resp.text and "_money_v" not in resp.text           # API tetap rupiah

        jes = await _refund_jes(db, r["id"])
        assert len(jes) == 1 and data["dp_refund_journal_entry_id"] == jes[0]["id"]
        je = jes[0]
        assert len(je["lines"]) == 3
        by = {ln["coa_id"]: ln for ln in je["lines"]}
        assert (by[coa["customer_deposit"]]["dr_sen"], by[coa["customer_deposit"]]["cr_sen"]) == (DP_SEN, 0)
        assert (by[coa["cash_on_hand"]]["dr_sen"], by[coa["cash_on_hand"]]["cr_sen"]) == (0, 20_000_012)
        assert (by[coa["revenue_other"]]["dr_sen"], by[coa["revenue_other"]]["cr_sen"]) == (0, 13_333_323)
        assert "Biaya pembatalan reservasi" in by[coa["revenue_other"]]["memo"]
        assert sum(ln["dr_sen"] for ln in je["lines"]) == sum(ln["cr_sen"] for ln in je["lines"]) == je["total_dr_sen"]
        assert je["total_dr_sen"] == je["total_cr_sen"] == DP_SEN and je["status"] == "posted"

        after = await _bal(coa, je["period"])
        assert after["customer_deposit"] == 0                                     # kewajiban lunas seluruhnya
        assert after["cash_on_hand"] - before["cash_on_hand"] == -20_000_012      # kas −nominal kembali
        assert after["revenue_other"] - before["revenue_other"] == -13_333_323    # Cr = pendapatan +sisa

        raw = await db.reservations.find_one({"id": r["id"]})
        assert (raw["dp_refund_amount_sen"], raw["dp_retained_amount_sen"]) == (20_000_012, 13_333_323)
        assert (raw["dp_refund_amount"], raw["dp_retained_amount"]) == (200_000.12, 133_333.23)

        summ = await finance_deposit_summary()
        assert summ["totals"]["refunded"] == 200_000.12 and summ["totals"]["retained"] == 133_333.23
        assert summ["liability_outstanding"] == 0 and summ["total_amount"] == DP
        api = (await call(app, "GET", f"/api/reservations/reports/deposits?period={FUTURE[:7]}")).json()["data"]
        assert api["totals"]["refunded"] == 200_000.12 and api["totals"]["retained"] == 133_333.23
        assert [(o["outlet_id"], o["refunded"], o["retained"]) for o in api["by_outlet"]] == [
            ("o-1", 200_000.12, 133_333.23)]

        logs = await db.audit_log.find({"entity_id": r["id"], "action": "deposit_refunded"}, {"_id": 0}).to_list(None)
        assert len(logs) == 1
        aft = logs[0]["after"]
        assert (aft["dp_refund_amount"], aft["dp_retained_amount"]) == (200_000.12, 133_333.23)
        assert not any(k.endswith("_sen") for k in aft) and aft["deposit_status"] == "refunded"

        q = await datasets.run(A, {"dataset": "reservations", "date_from": FUTURE, "date_to": FUTURE,
                                   "metrics": [{"fn": "sum", "field": "dp_refund_amount", "as": "kembali"},
                                               {"fn": "sum", "field": "dp_retained_amount", "as": "ditahan"}]})
        row = q["rows"][0]
        assert (row["kembali"], row["ditahan"]) == (200_000.12, 133_333.23)

        assert not (await mirror_report())["reservations"]                       # *_sen = cermin, tanpa backfill
        assert (await preview())["reservations"]["unreadable"] == 0

    run(go())


@pytest.mark.parametrize("then", ["no_show", "cancelled"])
def test_full_refund_unchanged_two_lines_without_revenue(app, db, then):
    """Nominal = DP (atau kosong) → perilaku lama: 2 baris (Dr 2170 / Cr kas), tanpa pendapatan; ditahan 0. Reservasi
    aktif tanpa nominal tetap bisa dikembalikan penuh."""
    from services._reservation.reports import finance_deposit_summary

    async def go():
        coa = await _base(db)
        a = await _paid("18:00", then=then)
        b = await _paid("20:00", amount=150_000, then="confirmed")
        ra = await call(app, *_patch(a["id"], refund_amount=DP), key="p4-full-a")
        rb = await call(app, *_patch(b["id"]), key="p4-full-b")
        assert ra.status_code == 200 and rb.status_code == 200, (ra.text, rb.text)
        for rid, sen, resp in ((a["id"], DP_SEN, ra), (b["id"], 15_000_000, rb)):
            jes = await _refund_jes(db, rid)
            assert len(jes) == 1 and len(jes[0]["lines"]) == 2
            got = {(ln["coa_id"], ln["dr_sen"], ln["cr_sen"]) for ln in jes[0]["lines"]}
            assert got == {(coa["customer_deposit"], sen, 0), (coa["cash_on_hand"], 0, sen)}
            d = resp.json()["data"]
            assert (d["dp_refund_amount"], d["dp_retained_amount"]) == (sen / 100, 0)
        assert not await db.journal_entries.count_documents({"lines.coa_id": coa["revenue_other"]})
        summ = await finance_deposit_summary()
        assert summ["totals"]["refunded"] == DP + 150_000 and summ["totals"]["retained"] == 0
        assert summ["liability_outstanding"] == 0

    run(go())


def test_invalid_refund_amount_rejected_422_without_side_effects(app, db):
    """> DP, ≤ 0, bukan angka, status DP selain refunded, reservasi aktif (sebagian), DP lama tanpa jurnal penerimaan
    (sebagian) → 422 ber-field `refund_amount`; dokumen, jurnal & audit log tidak berubah. DP lama tetap bisa
    dikembalikan penuh (tanpa jurnal, `legacy_no_journal`)."""
    from services._reservation.crud import create_reservation
    from services._reservation.status import update_status

    async def go():
        await _base(db)
        c = await _paid("17:00")                                      # batal, refund_pending
        act = await _paid("18:00", then="confirmed")                  # aktif, paid
        lg = await create_reservation({"outlet_id": "o-1", "reservation_date": FUTURE, "reservation_time": "21:00",
                                       "pax": 2, "customer_name": "Tamu Lama", "customer_phone": "081321000333",
                                       "deposit_amount": 90_000, "deposit_status": "pending"},
                                      created_by=A["id"], auto_link_member=False)
        # DP lunas data lama (sebelum P1-5): status `paid` tanpa jurnal penerimaan
        await db.reservations.update_one({"id": lg["id"]}, {"$set": {"deposit_status": "paid"}})
        await update_status(lg["id"], "cancelled", user_id=A["id"])
        snap = {rid: await db.reservations.find_one({"id": rid}, {"_id": 0}) for rid in (c["id"], act["id"], lg["id"])}
        n_je = await db.journal_entries.count_documents({})
        cases = [
            (c["id"], {"refund_amount": DP + 0.01}, "melebihi DP"),
            (c["id"], {"refund_amount": 0}, "lebih dari 0"),
            (c["id"], {"refund_amount": -5}, None),                   # Money ge=0 (batas model)
            (c["id"], {"refund_amount": "100000"}, None),             # teks → ditolak model (strict)
            (c["id"], {"refund_amount": 100_000, "deposit_status": "forfeited"}, "hanya untuk status DP 'refunded'"),
            (act["id"], {"refund_amount": 100_000}, "hanya untuk reservasi batal/no-show"),
            (lg["id"], {"refund_amount": 50_000}, "DP lama tanpa jurnal"),
        ]
        for rid, body, msg in cases:
            resp = await call(app, *_patch(rid, **body), key=secrets.token_hex(8))
            assert resp.status_code == 422, (body, resp.status_code, resp.text)
            assert _err(resp).get("field") == "refund_amount", (body, resp.text)
            if msg:
                assert msg in resp.text, (body, resp.text)
        for rid, before in snap.items():
            assert await db.reservations.find_one({"id": rid}, {"_id": 0}) == before
        assert await db.journal_entries.count_documents({}) == n_je
        assert not await db.audit_log.count_documents({"action": "deposit_refunded"})

        ok = await call(app, *_patch(lg["id"]), key="p4-legacy-full")    # penuh tetap boleh (tanpa jurnal)
        assert ok.status_code == 200, ok.text
        d = ok.json()["data"]
        assert d["deposit_status"] == "refunded" and d["legacy_no_journal"] is True
        assert (d["dp_refund_amount"], d["dp_retained_amount"]) == (90_000, 0)
        assert await db.journal_entries.count_documents({}) == n_je

        # DP sudah refunded: simpan ulang dengan nominal sama = tanpa efek; nominal berbeda → 422
        done = await call(app, *_patch(c["id"], refund_amount=200_000), key="p4-done-1")
        assert done.status_code == 200
        same = await call(app, *_patch(c["id"], refund_amount=200_000), key="p4-done-2")
        assert same.status_code == 200 and same.json()["data"]["dp_retained_amount"] == 133_333.35
        diff = await call(app, *_patch(c["id"], refund_amount=100_000), key="p4-done-3")
        assert diff.status_code == 422 and _err(diff).get("field") == "refund_amount"
        assert len(await _refund_jes(db, c["id"])) == 1

    run(go())


def test_parallel_partial_refunds_one_effect(app, db, monkeypatch):
    """Dua pengembalian sebagian bersamaan (kunci berbeda: dua kasir) → satu jurnal & satu status; yang lain 409.
    Pengembalian sebagian vs hangus bersamaan → tepat satu hasil, kewajiban lepas sekali."""
    async def go():
        coa = await _base(db)
        r = await _paid("19:00")
        n = await _paid("20:00", then="no_show")
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(call(app, *_patch(r["id"], refund_amount=100_000), key="kasir-1"),
                                  call(app, *_patch(r["id"], refund_amount=120_000), user=B, key="kasir-2"))
        codes = sorted(x.status_code for x in rs)
        assert codes == [200, 409], [(x.status_code, x.text[:200]) for x in rs]
        win = next(x for x in rs if x.status_code == 200).json()["data"]
        jes = await _refund_jes(db, r["id"])
        assert len(jes) == 1 and len(jes[0]["lines"]) == 3
        cash = next(ln for ln in jes[0]["lines"] if ln["coa_id"] == coa["cash_on_hand"])
        assert cash["cr_sen"] == round(win["dp_refund_amount"] * 100)
        assert await db.audit_log.count_documents({"entity_id": r["id"], "action": "deposit_refunded"}) == 1

        from services._reservation.deposit import forfeit_deposit, refund_deposit
        ok, errs = await race(refund_deposit(n["id"], user_id=A["id"], method="cash", amount=50_000),
                              forfeit_deposit(n["id"], user_id=B["id"], reason="Tidak datang"))
        assert len(ok) == 1 and len(errs) == 1, errs
        n_jes = await db.journal_entries.count_documents(
            {"source_id": n["id"], "source_type": {"$in": ["reservation_deposit_refund", "reservation_deposit_forfeit"]}})
        assert n_jes == 1
        bal = await _bal(coa, today_str()[:7])
        assert bal["customer_deposit"] == 0                     # semua DP lepas tepat sekali

    run(go())


def test_idempotent_replay_same_key(app, db):
    """Klik ulang / retry dengan Idempotency-Key sama → respons pertama diputar ulang, tanpa jurnal kedua; kunci sama
    dengan isi berbeda → 422 IDEMPOTENCY_KEY_REUSED."""
    async def go():
        await _base(db)
        r = await _paid()
        first = await call(app, *_patch(r["id"], refund_amount=250_000), key="p4-idem")
        again = await call(app, *_patch(r["id"], refund_amount=250_000), key="p4-idem")
        other = await call(app, *_patch(r["id"], refund_amount=260_000), key="p4-idem")
        return r, first, again, other

    r, first, again, other = run(go())
    assert first.status_code == again.status_code == 200, (first.text, again.text)
    assert again.headers.get(idempotency.REPLAY_HEADER) == "true"
    assert again.json() == first.json()
    assert first.json()["data"]["dp_retained_amount"] == 83_333.35
    assert other.status_code == 422 and "IDEMPOTENCY_KEY_REUSED" in other.text

    async def check():
        assert len(await _refund_jes(db, r["id"])) == 1
        assert await db.audit_log.count_documents({"entity_id": r["id"], "action": "deposit_refunded"}) == 1
    run(check())


async def _requested(amount: float, time: str = "18:00") -> str:
    """Reservasi dengan DP DIMINTA (`pending`), uang belum diterima."""
    from services._reservation.crud import create_reservation
    r = await create_reservation({"outlet_id": "o-1", "reservation_date": FUTURE, "reservation_time": time, "pax": 2,
                                  "customer_name": "Tamu Balap", "customer_phone": f"0812{time.replace(':', '')}00333",
                                  "deposit_amount": amount, "deposit_status": "pending"},
                                 created_by=A["id"], auto_link_member=False)
    return r["id"]


def _interleave(monkeypatch, other):
    """Jalinan dipaksa: `other(rid)` selesai SELURUHNYA tepat di antara aksi pertama membaca reservasi dan mengklaimnya."""
    from services._reservation import deposit as dep
    orig, armed = dep._load, [True]

    async def load(rid):
        doc = await orig(rid)
        if armed:
            armed.clear()
            await other(rid)
        return doc
    monkeypatch.setattr(dep, "_load", load)


def test_refund_that_read_before_receive_uses_the_received_deposit(db, monkeypatch):
    """Refund membaca DP `pending` 500.000, lalu DP diterima 300.000, baru refund mengklaim. Dulu `legacy` & nominal dari
    bacaan basi: `refunded` tanpa jurnal, 300.000 tertinggal di 2170, `dp_refund_amount` 500.000."""
    from services._money.migrate import mirror_report
    from services._reservation import deposit as dep

    async def go():
        coa = await _base(db)
        rid = await _requested(500_000)
        _interleave(monkeypatch, lambda i: dep.receive_deposit(i, user_id=B["id"], amount=300_000, method="cash"))
        out = await dep.refund_deposit(rid, user_id=A["id"], method="cash")
        assert (out["deposit_status"], out["deposit_amount"], out["dp_refund_amount"], out["dp_retained_amount"]) == (
            "refunded", 300_000.0, 300_000.0, 0.0)
        assert "legacy_no_journal" not in out and "deposit_claim_from" not in out
        jes = await _refund_jes(db, rid)
        assert [j["total_dr_sen"] for j in jes] == [30_000_000] and out["dp_refund_journal_entry_id"] == jes[0]["id"]
        assert await _bal(coa, today_str()[:7]) == {"customer_deposit": 0, "cash_on_hand": 0, "revenue_other": 0}
        assert not any((await mirror_report()).values())

    run(go())


def test_refund_amount_above_the_deposit_received_meanwhile_is_rejected_and_released(db, monkeypatch):
    """Refund 500.000 (= DP yang diminta saat dibaca) tetapi yang diterima ternyata 300.000 → 422 dan klaim dilepas: DP
    tetap `paid`, tanpa jurnal pengembalian, dan bisa dikembalikan lagi."""
    from core.exceptions import ValidationError
    from services._reservation import deposit as dep

    async def go():
        coa = await _base(db)
        rid = await _requested(500_000)
        _interleave(monkeypatch, lambda i: dep.receive_deposit(i, user_id=B["id"], amount=300_000, method="cash"))
        with pytest.raises(ValidationError) as e:
            await dep.refund_deposit(rid, user_id=A["id"], method="cash", amount=500_000)
        assert e.value.status_code == 422 and e.value.field == "refund_amount"
        doc = await db.reservations.find_one({"id": rid})
        assert doc["deposit_status"] == "paid" and not {"deposit_claimed_at", "deposit_claim_from"} & set(doc)
        assert not await _refund_jes(db, rid)
        assert (await dep.refund_deposit(rid, user_id=A["id"], method="cash"))["dp_refund_amount"] == 300_000.0
        assert (await _bal(coa, today_str()[:7]))["customer_deposit"] == 0

    run(go())


@pytest.mark.parametrize("other", ["ubah_nominal", "terima_lalu_kembalikan"])
def test_receive_that_read_before_the_other_action(db, monkeypatch, other):
    """Arah sebaliknya: terima DP membaca lebih dulu. Nominal permintaan diubah 500.000 → 700.000 di tengah jalan →
    yang dijurnal & disimpan 700.000 (dulu 500.000 dari bacaan basi). DP sudah diterima & dikembalikan → 409, tanpa
    jurnal kedua."""
    from core.exceptions import ConflictError
    from services._reservation import deposit as dep

    async def go():
        coa = await _base(db)
        rid = await _requested(500_000)

        async def between(i):
            if other == "ubah_nominal":
                await dep.request_deposit(i, user_id=B["id"], amount=700_000)
            else:
                await dep.receive_deposit(i, user_id=B["id"], method="cash")
                await dep.refund_deposit(i, user_id=B["id"], method="cash")
        _interleave(monkeypatch, between)
        if other == "ubah_nominal":
            out = await dep.receive_deposit(rid, user_id=A["id"], method="cash")
            assert (out["deposit_status"], out["deposit_amount"]) == ("paid", 700_000.0)
            assert (await _bal(coa, today_str()[:7]))["customer_deposit"] == -70_000_000
        else:
            with pytest.raises(ConflictError):
                await dep.receive_deposit(rid, user_id=A["id"], method="cash")
            assert (await db.reservations.find_one({"id": rid}))["deposit_status"] == "refunded"
            assert await db.journal_entries.count_documents({"source_id": rid}) == 2       # 1 terima + 1 kembali
            assert (await _bal(coa, today_str()[:7]))["customer_deposit"] == 0

    run(go())


@pytest.mark.parametrize("first", ["terima", "kembalikan"])
def test_receive_and_refund_at_every_offset_keep_ledger_equal_to_documents(db, monkeypatch, first):
    """Terima ∥ kembalikan DP tanpa jalinan paksa: aksi kedua mulai k operasi DB sesudah yang pertama, k = 0..39. Untuk
    setiap k: 2170 = Σ DP yang masih `paid`, dan setiap `refunded` punya jurnal dengan nominal yang benar-benar diterima."""
    from services._reservation import deposit as dep

    async def go():
        coa = await _base(db)
        yield_db_ops(monkeypatch)
        held = refunded = 0
        for k in range(40):
            rid = await _requested(500_000, time=f"{10 + k // 20}:{k % 20:02d}")

            async def late(co):
                for _ in range(k):
                    await asyncio.sleep(0)
                return await co
            recv = dep.receive_deposit(rid, user_id=B["id"], amount=300_000, method="cash")
            back = dep.refund_deposit(rid, user_id=A["id"], method="cash")
            await (race(recv, late(back)) if first == "terima" else race(back, late(recv)))
            d = await db.reservations.find_one({"id": rid})
            assert d["deposit_status"] in ("paid", "refunded"), (k, d["deposit_status"])
            if d["deposit_status"] == "paid":
                held += d["deposit_amount_sen"]
            else:
                refunded += 1
                assert (d["dp_refund_amount_sen"], bool(d.get("dp_refund_journal_entry_id"))) == (30_000_000, True), k
        assert (await _bal(coa, today_str()[:7]))["customer_deposit"] == -held
        assert refunded or first == "kembalikan"

    run(go())


CLAIM_KEYS = {"deposit_claimed_at", "deposit_claim_from", "deposit_claim_fields"}


async def _killed(db, monkeypatch, rid: str, action, via: str, *, after_journal: bool) -> None:
    """Proses mati mendadak di tengah aksi DP (`action()`): sebelum/sesudah jurnal terposting, klaim tidak sempat dilepas."""
    from services._journal import _common
    from services._reservation import deposit as dep
    real = _common._post_journal

    async def post(**kw):
        if after_journal:
            await real(**kw)
        raise asyncio.CancelledError

    async def not_released(*_a, **_k):
        return False

    async def dies(*_a, **_k):
        raise asyncio.CancelledError
    with monkeypatch.context() as m:
        m.setattr(_common, "_post_journal", post)
        m.setattr(dep, "release_claim", not_released)
        if via == "applying":                 # tanpa jurnal: mati tepat sebelum status akhir ditulis
            m.setattr(dep, "run_in_transaction", dies)
        with pytest.raises(asyncio.CancelledError):
            await action()
    assert (await db.reservations.find_one({"id": rid}))["deposit_status"] == via


async def _killed_refund(db, monkeypatch, rid: str, *, after_journal: bool, amount=None) -> None:
    from services._reservation.deposit import refund_deposit
    await _killed(db, monkeypatch, rid, lambda: refund_deposit(rid, user_id=A["id"], method="cash", amount=amount),
                  "refunding", after_journal=after_journal)
    assert (await db.reservations.find_one({"id": rid}))["deposit_claim_from"] in ("paid", "refund_pending")


async def _age_claim(db, rid: str) -> None:
    from datetime import datetime
    d = await db.reservations.find_one({"id": rid})
    old = (datetime.fromisoformat(d["deposit_claimed_at"]) - timedelta(minutes=20)).isoformat()
    await db.reservations.update_one({"id": rid}, {"$set": {"deposit_claimed_at": old}})


@pytest.mark.parametrize("amount,refund,retained", [(None, DP_SEN, 0), (100_000, 10_000_000, DP_SEN - 10_000_000)])
def test_sweeper_finishes_refund_whose_journal_was_posted(db, monkeypatch, amount, refund, retained):
    """`refunding` macet SESUDAH jurnal terposting (standalone) → `refunded` dengan nominal kembali/ditahan dari jurnal
    itu, tanpa jurnal kedua. Dulu: reservasi terkunci selamanya (refund ulang 409, hapus 409) tanpa alarm."""
    from services import claim_sweeper
    from services._money.migrate import mirror_report

    async def go():
        coa = await _base(db)
        r = await _paid()
        await _killed_refund(db, monkeypatch, r["id"], after_journal=True, amount=amount)
        assert (await claim_sweeper.sweep())["seen"] == 0                     # klaim masih baru
        await _age_claim(db, r["id"])
        assert (await claim_sweeper.sweep())["finished"] == 1
        d = await db.reservations.find_one({"id": r["id"]})
        jes = await _refund_jes(db, r["id"])
        assert (d["deposit_status"], d["status"]) == ("refunded", "cancelled")
        assert (d["dp_refund_amount_sen"], d["dp_retained_amount_sen"]) == (refund, retained)
        assert [j["id"] for j in jes] == [d["dp_refund_journal_entry_id"]] and d["dp_refunded_by"] == A["id"]
        assert not CLAIM_KEYS & set(d)
        assert (await _bal(coa, today_str()[:7]))["customer_deposit"] == 0
        log = await db.audit_log.find_one({"entity_id": r["id"], "action": "claim_sweep.finish"})
        assert log["before"]["deposit_status"] == "refunding" and log["after"]["deposit_status"] == "refunded"
        assert (await claim_sweeper.sweep())["seen"] == 0
        assert not any((await mirror_report()).values())

    run(go())


@pytest.mark.parametrize("case", ["asal", "dibatalkan_saat_klaim", "klaim_lama_tanpa_asal"])
def test_sweeper_releases_refund_without_journal(db, monkeypatch, case):
    """`refunding` macet SEBELUM jurnal → dilepas ke status asal dan bisa dikembalikan lagi. Reservasi yang dibatalkan
    selagi klaim macet → `refund_pending` (bukan `paid`). Klaim versi lama (tanpa `deposit_claim_from`) juga dilepas."""
    from services import claim_sweeper
    from services._reservation import deposit as dep
    from services._reservation.status import update_status

    async def go():
        coa = await _base(db)
        r = await _paid(then="confirmed")
        await _killed_refund(db, monkeypatch, r["id"], after_journal=False)
        if case == "dibatalkan_saat_klaim":
            await update_status(r["id"], "cancelled", user_id=B["id"], reason="Tamu batal")
        if case == "klaim_lama_tanpa_asal":
            await db.reservations.update_one({"id": r["id"]}, {"$unset": {"deposit_claim_from": ""}})
        await _age_claim(db, r["id"])
        assert (await claim_sweeper.sweep())["released"] == 1
        d = await db.reservations.find_one({"id": r["id"]})
        assert d["deposit_status"] == ("refund_pending" if case == "dibatalkan_saat_klaim" else "paid")
        assert not CLAIM_KEYS & set(d) and not await _refund_jes(db, r["id"])
        out = await dep.refund_deposit(r["id"], user_id=A["id"], method="cash")
        assert out["deposit_status"] == "refunded" and len(await _refund_jes(db, r["id"])) == 1
        assert (await _bal(coa, today_str()[:7]))["customer_deposit"] == 0

    run(go())


def test_sweeper_alerts_when_refund_journal_does_not_match_the_deposit(db, monkeypatch):
    """Jurnal ada tetapi nominalnya bukan DP tersimpan → tidak diputuskan otomatis: alarm sekali, dokumen dibiarkan."""
    from core.money import dual
    from services import claim_sweeper

    async def go():
        await _base(db)
        r = await _paid()
        await _killed_refund(db, monkeypatch, r["id"], after_journal=True)
        await db.reservations.update_one({"id": r["id"]}, {"$set": dual("deposit_amount", DP_SEN + 1)})
        await _age_claim(db, r["id"])
        assert (await claim_sweeper.sweep())["alerted"] == 1
        assert (await claim_sweeper.sweep())["alerted"] == 0
        assert (await db.reservations.find_one({"id": r["id"]}))["deposit_status"] == "refunding"

    run(go())


async def _jes(db, rid: str, source_type: str) -> list:
    return await db.journal_entries.find({"source_type": source_type, "source_id": rid}, {"_id": 0}).to_list(None)


@pytest.mark.parametrize("cancelled", [False, True])
def test_sweeper_finishes_receive_whose_journal_was_posted(db, monkeypatch, cancelled):
    """`receiving` macet SESUDAH jurnal → DP diterima sebesar jurnalnya (di sini ≠ nominal yang diminta) lengkap dengan
    metode bayarnya, sehingga pengembalian bawaan keluar dari bank, bukan Kas. Reservasi yang batal selagi macet →
    `refund_pending`."""
    from services import claim_sweeper, gl_mapping
    from services._money.migrate import mirror_report
    from services._reservation import deposit as dep
    from services._reservation.status import update_status

    async def go():
        coa = await _base(db)
        rid = await _requested(300_000)
        await _killed(db, monkeypatch, rid, lambda: dep.receive_deposit(
            rid, user_id=B["id"], amount=350_000.5, method="transfer_bank", reference="TRF-9"), "receiving", after_journal=True)
        if cancelled:
            await update_status(rid, "cancelled", user_id=A["id"], reason="Tamu batal")
        await _age_claim(db, rid)
        assert (await claim_sweeper.sweep())["finished"] == 1
        d = await db.reservations.find_one({"id": rid})
        jes = await _jes(db, rid, "reservation_deposit")
        assert (d["deposit_status"], d["deposit_amount_sen"]) == ("refund_pending" if cancelled else "paid", 35_000_050)
        assert (d["dp_payment_method"], d["dp_reference"], d["dp_received_by"]) == ("transfer_bank", "TRF-9", B["id"])
        assert [j["id"] for j in jes] == [d["dp_journal_entry_id"]] and not CLAIM_KEYS & set(d)
        assert (await _bal(coa, today_str()[:7]))["customer_deposit"] == -35_000_050
        assert not any((await mirror_report()).values())
        await dep.refund_deposit(rid, user_id=A["id"])
        out = (await _refund_jes(db, rid))[0]["lines"]
        assert [ln["coa_id"] for ln in out if ln["cr_sen"]] == [await gl_mapping.resolve("bank_default")]

    run(go())


def test_sweeper_finishes_forfeit_whose_journal_was_posted(db, monkeypatch):
    from services import claim_sweeper
    from services._reservation import deposit as dep

    async def go():
        coa = await _base(db)
        rid = (await _paid(then="no_show"))["id"]
        await _killed(db, monkeypatch, rid, lambda: dep.forfeit_deposit(rid, user_id=A["id"], reason="Tidak datang"),
                      "forfeiting", after_journal=True)
        await _age_claim(db, rid)
        assert (await claim_sweeper.sweep())["finished"] == 1
        d = await db.reservations.find_one({"id": rid})
        jes = await _jes(db, rid, "reservation_deposit_forfeit")
        assert (d["deposit_status"], d["dp_forfeit_reason"], d["dp_forfeited_by"]) == ("forfeited", "Tidak datang", A["id"])
        assert [j["id"] for j in jes] == [d["dp_forfeit_journal_entry_id"]] and not CLAIM_KEYS & set(d)
        bal = await _bal(coa, today_str()[:7])
        assert (bal["customer_deposit"], bal["revenue_other"]) == (0, -DP_SEN)

    run(go())


@pytest.mark.parametrize("via,case,back", [
    ("receiving", "none", "none"), ("receiving", "pending", "pending"),
    ("forfeiting", "no_show", "paid"), ("forfeiting", "cancelled", "refund_pending")])
def test_sweeper_releases_receive_and_forfeit_without_journal(db, monkeypatch, via, case, back):
    """Macet SEBELUM jurnal → kembali ke status asal; aksi yang sama lalu berhasil dengan tepat satu jurnal."""
    from services import claim_sweeper
    from services._reservation import deposit as dep

    async def go():
        coa = await _base(db)
        if via == "receiving":
            rid = await _requested(300_000)
            if case == "none":
                await dep.cancel_request(rid, user_id=A["id"])
            done, source, saldo = "paid", "reservation_deposit", -DP_SEN

            def act():
                return dep.receive_deposit(rid, user_id=A["id"], amount=DP, method="cash")
        else:
            rid = (await _paid(then=case))["id"]
            done, source, saldo = "forfeited", "reservation_deposit_forfeit", 0

            def act():
                return dep.forfeit_deposit(rid, user_id=A["id"])
        await _killed(db, monkeypatch, rid, act, via, after_journal=False)
        assert (await claim_sweeper.sweep())["seen"] == 0                 # klaim masih baru
        await _age_claim(db, rid)
        assert (await claim_sweeper.sweep())["released"] == 1
        d = await db.reservations.find_one({"id": rid})
        assert d["deposit_status"] == back and not CLAIM_KEYS & set(d) and not await _jes(db, rid, source)
        assert (await act())["deposit_status"] == done and len(await _jes(db, rid, source)) == 1
        assert (await _bal(coa, today_str()[:7]))["customer_deposit"] == saldo

    run(go())


@pytest.mark.parametrize("case", ["terima_klaim_lama_berjurnal", "terima_klaim_lama_tanpa_jurnal", "hangus_nominal_beda", "dipakai"])
def test_sweeper_reports_deposit_claims_it_cannot_prove(db, monkeypatch, case):
    """Tanpa bukti yang cukup → alarm sekali, dokumen tidak diubah. `applying` selalu begini: aksinya tidak menjurnal, dan
    melepasnya ke `paid` membuka pengembalian DP yang mungkin sudah dipakai di tagihan."""
    from core.money import dual
    from services import claim_sweeper
    from services._reservation import deposit as dep

    async def go():
        await _base(db)
        if case.startswith("terima"):
            rid, via = await _requested(300_000), "receiving"
            await _killed(db, monkeypatch, rid, lambda: dep.receive_deposit(rid, user_id=A["id"], method="cash"), via,
                          after_journal=case.endswith("berjurnal"))
            await db.reservations.update_one({"id": rid}, {"$unset": {"deposit_claim_from": "", "deposit_claim_fields": ""}})
        elif case == "dipakai":
            rid, via = (await _paid(then="confirmed"))["id"], "applying"
            await _killed(db, monkeypatch, rid, lambda: dep.apply_deposit(rid, user_id=A["id"], sales_date="2026-12-20"),
                          via, after_journal=False)
        else:
            rid, via = (await _paid(then="no_show"))["id"], "forfeiting"
            await _killed(db, monkeypatch, rid, lambda: dep.forfeit_deposit(rid, user_id=A["id"]), via, after_journal=True)
            await db.reservations.update_one({"id": rid}, {"$set": dual("deposit_amount", DP_SEN + 1)})
        await _age_claim(db, rid)
        before = await db.reservations.find_one({"id": rid})
        assert (await claim_sweeper.sweep())["alerted"] == 1
        assert (await claim_sweeper.sweep())["alerted"] == 0
        assert await db.reservations.find_one({"id": rid}) == before and before["deposit_status"] == via
        log = await db.audit_log.find_one({"entity_id": rid, "action": "claim_sweep.alert"})
        assert case != "dipakai" or "Daily Sales 2026-12-20" in log["reason"]

    run(go())
