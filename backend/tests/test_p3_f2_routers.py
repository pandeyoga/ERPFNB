"""P3 / F2 — router & sisa temuan AR/AP/payment (audit data 2026-12-12; gerbang G8/G9/G12).

- G12: N permintaan identik bersamaan lewat app FastAPI asli (httpx ASGITransport, middleware Idempotency-Key, body
  bermodel) → tepat SATU efek (invoice terbit/jurnal, Payment, run, nota, PAY dari template); sisanya 409 (klaim kalah /
  kunci idempoten sedang diproses) atau respons yang sama (PATCH/PUT idempoten).
- Temuan (a): receipt AR memakai metode bayar & akunnya (`_journal._common.resolve_receipt_target`) — tunai → Kas,
  QRIS/kartu → Piutang kartu, `other` tanpa akun → 409 PAYMENT_METHOD_UNMAPPED (dulu SELALU rekening bank).
- Temuan (b): terbit invoice AR (`mark_sent`) atomik `draft → sending → sent` (dulu kirim ganda semua 200 & ubah ∥ terbit
  → total invoice ≠ jurnal AR). Ubah invoice / Payment hanya selama masih draft (tulis bersyarat status).
- G8: detail pelanggan lewat `services/_ar/customer.get_customer_detail` (bentuk respons sama).
- G9: body bermodel — payload frontend (ARInvoiceDialogs, PaymentDetail, PaymentRunDetail, CreditNotes,
  PaymentRunTemplateList/Detail) tetap diterima, field asing → 422.

Data lewat produsen asli (seed produksi, `_ar.invoice`, `payment_service`, `_finance/payment_runs`, `credit_note_service`,
`_finance/payment_run_templates`); konsumen = buku besar, dokumen, status. Tanpa jaringan (mongomock + `yield_db_ops`).
"""
import asyncio
import secrets

import httpx
import mongomock_motor
import pytest

from core import db as core_db
from core import idempotency
from tests.ar_draft import seen
from tests.race import race, yield_db_ops

N = 4
DATE = "2026-12-05"


def run(c):
    return asyncio.run(c)


def _user(code: str) -> dict:
    return {"id": f"u-f2-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"]}


A, B = _user("a"), _user("b")   # A = pembuat dokumen, B = penyetuju/penerbit (SoD)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_f2_routers"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


async def _base(db) -> dict:
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*"], "deleted_at": None})
    for u in (A, B):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    await db.vendors.insert_one({"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True,
                                 "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=A)
    return {"coa": coa, "bank": bank}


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


def _same_key_once(rs, again) -> dict:
    """Idempotency-Key sama: satu eksekusi; sisanya 409 IDEMPOTENCY_IN_PROGRESS atau respons tersimpan yang sama."""
    oks = [r for r in rs if r.status_code == 200]
    assert oks and all((r.status_code, _code(r)) == (409, "IDEMPOTENCY_IN_PROGRESS") for r in rs if r.status_code != 200)
    assert again.status_code == 200
    assert len({r.json()["data"].get("id") or r.json()["data"].get("template_id") for r in [*oks, again]}) == 1
    return again.json()["data"]


# ─────────────────────────────── produsen ───────────────────────────────

async def _draft_invoice(amount: float = 1_000_000, **extra) -> dict:
    from services._ar.invoice import create_invoice
    return await create_invoice({"customer_name": "PT Katering", "invoice_date": "2026-12-01", **extra,
                                 "lines": [{"description": "Katering", "qty": 1, "unit_price": amount}]},
                                user_id=A["id"])


async def _sent_invoice(amount: float = 1_000_000, **extra) -> dict:
    from services._ar.invoice import mark_sent
    return await mark_sent((await _draft_invoice(amount, **extra))["id"], user_id=B["id"])


async def _ar_journals(inv_id: str) -> list:
    return await core_db.get_db().journal_entries.find({"source_type": "ar_invoice", "source_id": inv_id}).to_list(None)


def _side(je: dict, coa_id: str, side: str) -> float:
    return round(sum(float(x.get(side) or 0) for x in je["lines"] if x["coa_id"] == coa_id), 2)


def _pay_body(ctx: dict, amount: float = 500_000, **kw) -> dict:
    return {"payee_type": "vendor", "payee_id": "v-1", "amount": amount, "description": "Sewa gudang Desember",
            "gl_debit_id": ctx["coa"]["5304"], "bank_account_id": ctx["bank"]["id"], **kw}


async def _approved_pay(ctx: dict, amount: float = 500_000) -> dict:
    from services import approval_service, payment_service as ps
    p = await ps.create_payment(_pay_body(ctx, amount), user=A)
    p = await ps.submit_payment(p["id"], user=A)
    if p["status"] != "approved":
        await approval_service.approve("payment_request", p["id"], user=B)
    p = await ps.get_payment(p["id"])
    assert p["status"] == "approved"
    return p


async def _run(ctx: dict, *, confirmed: bool = False) -> dict:
    from services._finance import payment_runs as pr
    pays = [await _approved_pay(ctx, 400_000), await _approved_pay(ctx, 600_000)]
    run_ = await pr.create_payment_run({"payment_date": DATE, "bank_account_id": ctx["bank"]["id"],
                                        "pay_ids": [p["id"] for p in pays]}, user=A)
    if confirmed:
        run_ = await pr.confirm_payment_run(run_["id"], user=A)
    return run_


# ─────────────────────────────── temuan (b): terbit invoice AR ───────────────────────────────

def test_send_invoice_parallel_posts_once(app, db, monkeypatch):
    """Temuan (b): POST /api/ar/invoices/{id}/send ×N → tepat satu terbit (200), sisanya 409; jurnal AR satu, status
    `sent` tanpa sisa klaim. Kode lama: semua 200 (cek draft tidak atomik; jurnal/Faktur/log SoD diulang)."""
    async def go():
        await _base(db)
        inv = await _draft_invoice()
        body = await seen(db, inv["id"])
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", f"/api/ar/invoices/{inv['id']}/send", body, user=B) for _ in range(N)))
        return inv, rs

    inv, rs = run(go())
    out = _one_winner(rs)
    assert out["status"] == "sent" and out["total_amount"] == 1_000_000

    async def check():
        cur = await db.ar_invoices.find_one({"id": inv["id"]})
        assert cur["status"] == "sent" and cur.get("sent_at") and "claimed_at" not in cur
        jes = await _ar_journals(inv["id"])
        assert len(jes) == 1 and cur["je_id"] == jes[0]["id"]
    run(check())


def test_update_invoice_vs_send_journal_matches_invoice(app, db, monkeypatch):
    """Temuan (b) / G12 PUT: PUT /api/ar/invoices/{id} ×N identik → semua 200 hasil sama. Ubah ∥ terbit → total invoice
    = jurnal AR (dulu ubah menulis `{"id"}` saja → invoice terbit 1,5 jt, jurnal 1 jt)."""
    body = {"lines": [{"description": "Katering + snack", "qty": 1, "unit_price": 1_500_000}]}

    async def go():
        await _base(db)
        inv = await _draft_invoice()
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "PUT", f"/api/ar/invoices/{inv['id']}", body) for _ in range(N)))
        inv2 = await _draft_invoice()
        shown = await seen(db, inv2["id"])
        ok, errs = await race(call(app, "PUT", f"/api/ar/invoices/{inv2['id']}", body),
                              call(app, "POST", f"/api/ar/invoices/{inv2['id']}/send", shown, user=B))
        return inv, inv2, rs, ok, errs

    inv, inv2, rs, ok, errs = run(go())
    assert not errs and all(r.status_code == 200 for r in rs)
    assert {r.json()["data"]["total_amount"] for r in rs} == {1_500_000}
    # kalah: 400 INVALID_STATUS (cek awal melihat `sending`/`sent`) atau 409 (tulis bersyarat / klaim kalah)
    assert all(r.status_code in (200, 400, 409) for r in ok), [(r.status_code, r.text[:200]) for r in ok]

    async def check(inv_id):
        from services._ar.journal import resolve_ar_accounts
        ar_id, _rev, _ppn = await resolve_ar_accounts()
        cur = await db.ar_invoices.find_one({"id": inv_id})
        jes = await _ar_journals(inv_id)
        if cur["status"] == "draft":       # ubahan menang: yang dikirim bukan lagi yang dilihat pengirim (M-473 S1)
            assert not jes and cur["total_amount"] == 1_500_000
            return
        assert cur["status"] == "sent" and len(jes) == 1
        assert _side(jes[0], ar_id, "dr") == cur["total_amount"]
    run(check(inv2["id"]))


def test_update_invoice_after_send_claim_is_rejected(app, db, monkeypatch):
    """Temuan (b), urutan deterministik: invoice terbit TEPAT di antara cek draft & tulis PUT → PUT 409, invoice & jurnal
    tetap 1 jt. Kode lama: PUT 200 dan invoice `sent` berubah jadi 1,5 jt sementara jurnal AR 1 jt."""
    from services._ar import invoice as inv_mod
    real = inv_mod._price_lines
    sent = []

    async def price_then_send(*a, **k):
        out = await real(*a, **k)
        if not sent:
            sent.append(await inv_mod.mark_sent(target[0], user_id=B["id"]))
        return out

    target: list = []

    async def go():
        await _base(db)
        inv = await _draft_invoice()
        target.append(inv["id"])
        monkeypatch.setattr(inv_mod, "_price_lines", price_then_send)
        return inv, await call(app, "PUT", f"/api/ar/invoices/{inv['id']}",
                               {"lines": [{"description": "Katering + snack", "qty": 1, "unit_price": 1_500_000}]})

    inv, r = run(go())
    assert sent and r.status_code == 409, r.text[:300]

    async def check():
        cur = await db.ar_invoices.find_one({"id": inv["id"]})
        jes = await _ar_journals(inv["id"])
        assert cur["status"] == "sent" and cur["total_amount"] == 1_000_000 and len(jes) == 1
    run(check())


# ─────────────────────────────── temuan (a): receipt AR per metode bayar ───────────────────────────────

def test_receipt_debit_account_follows_payment_method(app, db):
    """Temuan (a): akun debit receipt AR = metode bayar (`resolve_receipt_target`). Kode lama: semua ke rekening bank
    (`bank_default`) — tunai & QRIS ikut masuk bank."""
    from services import gl_mapping

    async def go():
        ctx = await _base(db)
        inv = await _sent_invoice(10_000_000)
        qris = await db.payment_methods.find_one({"code": "QRIS"})
        out = {}
        for tag, body in (("cash", {"payment_method": "cash"}),
                          ("qris", {"payment_method": "qris"}),
                          ("qris_master", {"payment_method_id": qris["id"]}),
                          ("default", {}),
                          ("giro", {"payment_method": "giro"}),
                          ("other_bank", {"payment_method": "other", "bank_account_id": ctx["bank"]["id"]})):
            r = await call(app, "POST", f"/api/ar/invoices/{inv['id']}/receipt",
                           {"amount": 100_000, "receipt_date": DATE, **body}, key=f"rcpt-{tag}")
            assert r.status_code == 200, (tag, r.text[:300])
            je = await db.journal_entries.find_one({"source_type": "ar_receipt", "source_id": r.json()["data"]["id"]})
            out[tag] = next(ln["coa_id"] for ln in je["lines"] if float(ln.get("dr") or 0) > 0)
        n_je = await db.journal_entries.count_documents({"source_type": "ar_receipt"})
        bad = await call(app, "POST", f"/api/ar/invoices/{inv['id']}/receipt",
                         {"amount": 100_000, "payment_method": "other"}, key="rcpt-other")
        unknown = await call(app, "POST", f"/api/ar/invoices/{inv['id']}/receipt",
                             {"amount": 100_000, "payment_method_id": "pm-tidak-ada"}, key="rcpt-unknown")
        cur = await db.ar_invoices.find_one({"id": inv["id"]})
        maps = {k: await gl_mapping.resolve(k) for k in ("cash_on_hand", "cards_receivable", "bank_default")}
        return ctx, out, n_je, bad, unknown, cur, maps, await db.journal_entries.count_documents(
            {"source_type": "ar_receipt"})

    ctx, out, n_je, bad, unknown, cur, maps, n_je_after = run(go())
    assert len({maps["cash_on_hand"], maps["cards_receivable"], maps["bank_default"]}) == 3
    assert out["cash"] == maps["cash_on_hand"]
    assert out["qris"] == out["qris_master"] == maps["cards_receivable"]
    assert out["default"] == out["giro"] == maps["bank_default"]          # transfer/giro tanpa rekening: perilaku lama
    assert out["other_bank"] == ctx["coa"]["1110"]                        # rekening dipilih eksplisit
    assert (bad.status_code, _code(bad)) == (409, "PAYMENT_METHOD_UNMAPPED")
    assert unknown.status_code == 400
    assert n_je == n_je_after == 6 and cur["outstanding"] == 10_000_000 - 600_000


# ─────────────────────────────── Payment ───────────────────────────────

def test_payment_create_patch_submit_parallel(app, db, monkeypatch):
    """G12: POST /api/finance/payments ×N (kunci sama) → 1 Payment; PATCH /api/finance/payments/{id} ×N identik → semua
    200 hasil sama; POST /api/finance/payments/{id}/submit ×N → satu pemenang, sisanya 409."""
    async def go():
        ctx = await _base(db)
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", "/api/finance/payments", _pay_body(ctx), key="pay-k1")
                                    for _ in range(N)))
        again = await call(app, "POST", "/api/finance/payments", _pay_body(ctx), key="pay-k1")
        pay = _same_key_once(rs, again)
        rp = await asyncio.gather(*(call(app, "PATCH", f"/api/finance/payments/{pay['id']}", {"amount": 750_000})
                                    for _ in range(N)))
        rsub = await asyncio.gather(*(call(app, "POST", f"/api/finance/payments/{pay['id']}/submit")
                                      for _ in range(N)))
        return pay, rp, rsub

    pay, rp, rsub = run(go())
    assert all(r.status_code == 200 for r in rp) and {r.json()["data"]["amount"] for r in rp} == {750_000}
    out = _one_winner(rsub)
    assert out["status"] in ("submitted", "awaiting_approval", "approved")

    async def check():
        assert await db.payment_requests.count_documents({}) == 1
        cur = await db.payment_requests.find_one({"id": pay["id"]})
        assert cur["amount"] == 750_000 and cur["status"] == out["status"]
    run(check())


def test_patch_payment_after_submit_is_rejected(app, db, monkeypatch):
    """G12 PATCH, urutan deterministik: Payment di-submit TEPAT di antara cek draft & tulis PATCH → 409, nominal yang
    diajukan ke penyetuju tetap. Kode lama: PATCH 200 mengganti nominal Payment yang sudah masuk persetujuan."""
    from services import payment_service as ps
    real = ps._check_refs
    target: list = []

    async def refs_then_submit(*a, **k):
        out = await real(*a, **k)
        if len(target) == 1:
            target.append(await ps.submit_payment(target[0], user=A))
        return out

    async def go():
        ctx = await _base(db)
        pay = await ps.create_payment(_pay_body(ctx), user=A)
        target.append(pay["id"])
        monkeypatch.setattr(ps, "_check_refs", refs_then_submit)
        return pay, await call(app, "PATCH", f"/api/finance/payments/{pay['id']}", {"amount": 9_000_000})

    pay, r = run(go())
    assert len(target) == 2 and r.status_code == 409, r.text[:300]

    async def check():
        cur = await db.payment_requests.find_one({"id": pay["id"]})
        assert cur["amount"] == 500_000 and cur["status"] != "draft"
    run(check())


# ─────────────────────────────── Payment Run ───────────────────────────────

def test_payment_run_lifecycle_parallel(app, db, monkeypatch):
    """G12: POST /api/finance/payment-runs ×N (kunci sama) → 1 run; PATCH /api/finance/payment-runs/{id} ×N identik →
    semua 200; POST .../confirm ×N, .../post ×N (B, SoD), .../cancel ×N → tepat satu pemenang; jurnal batch SEKALI,
    Payment `paid` sekali."""
    async def go():
        ctx = await _base(db)
        pays = [await _approved_pay(ctx, 400_000), await _approved_pay(ctx, 600_000)]
        body = {"payment_date": DATE, "bank_account_id": ctx["bank"]["id"], "pay_ids": [p["id"] for p in pays]}
        other = await _run(ctx, confirmed=True)
        yield_db_ops(monkeypatch)
        rc = await asyncio.gather(*(call(app, "POST", "/api/finance/payment-runs", body, key="prn-k1")
                                    for _ in range(N)))
        again = await call(app, "POST", "/api/finance/payment-runs", body, key="prn-k1")
        run_ = _same_key_once(rc, again)
        rp = await asyncio.gather(*(call(app, "PATCH", f"/api/finance/payment-runs/{run_['id']}",
                                         {"notes": "Batch Desember"}) for _ in range(N)))
        rconf = await asyncio.gather(*(call(app, "POST", f"/api/finance/payment-runs/{run_['id']}/confirm")
                                       for _ in range(N)))
        rpost = await asyncio.gather(*(call(app, "POST", f"/api/finance/payment-runs/{run_['id']}/post", {}, user=B)
                                       for _ in range(N)))
        rcan = await asyncio.gather(*(call(app, "POST", f"/api/finance/payment-runs/{other['id']}/cancel",
                                           {"reason": "Jadwal mundur"}, user=B) for _ in range(N)))
        return run_, pays, other, rp, rconf, rpost, rcan

    run_, pays, other, rp, rconf, rpost, rcan = run(go())
    assert all(r.status_code == 200 for r in rp) and {r.json()["data"]["notes"] for r in rp} == {"Batch Desember"}
    assert _one_winner(rconf)["status"] == "confirmed"
    posted = _one_winner(rpost)
    assert posted["status"] == "posted" and posted["total_amount"] == 1_000_000
    assert _one_winner(rcan)["status"] == "cancelled"

    async def check():
        assert await db.payment_runs.count_documents({}) == 2
        assert await db.journal_entries.count_documents({"source_type": "payment_run", "source_id": run_["id"]}) == 1
        for p in pays:
            assert (await db.payment_requests.find_one({"id": p["id"]}))["status"] == "paid"
        for pid in other["pay_ids"]:
            assert (await db.payment_requests.find_one({"id": pid}))["status"] == "approved"
    run(check())


# ─────────────────────────────── Nota kredit ───────────────────────────────

def test_credit_note_submit_and_reject_parallel(app, db, monkeypatch):
    """G12: POST /api/finance/credit-notes/{nid}/submit ×N → satu pemenang; POST .../reject ×N (B) → satu pemenang;
    status akhir `rejected`, saldo invoice tidak berubah."""
    from services import credit_note_service as cn

    async def go():
        await _base(db)
        inv = await _sent_invoice()
        note = await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 100_000,
                                     "reason": "Porsi kurang", "date": DATE, "submit": False}, user=A)
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", f"/api/finance/credit-notes/{note['id']}/submit")
                                    for _ in range(N)))
        rr = await asyncio.gather(*(call(app, "POST", f"/api/finance/credit-notes/{note['id']}/reject",
                                         {"reason": "Bukti kurang"}, user=B) for _ in range(N)))
        return inv, note, rs, rr

    inv, note, rs, rr = run(go())
    assert _one_winner(rs)["status"] == "submitted"
    assert _one_winner(rr)["status"] == "rejected"

    async def check():
        cur = await db.ar_invoices.find_one({"id": inv["id"]})
        assert cur["outstanding"] == 1_000_000
        assert (await db.credit_notes.find_one({"id": note["id"]}))["rejection_reason"] == "Bukti kurang"
    run(check())


# ─────────────────────────────── Template payment run ───────────────────────────────

def test_template_apply_same_key_creates_payments_once(app, db, monkeypatch):
    """G12: POST /api/finance/payment-run-templates/{id}/apply ×N (kunci sama, klik ganda) → satu set Payment."""
    from services._finance import payment_run_templates as prt

    async def go():
        ctx = await _base(db)
        tmpl = await prt.create_template({"name": "Sewa bulanan", "bank_account_id": ctx["bank"]["id"],
                                          "schedule_day": 5, "items": [
                                              {"payee_type": "vendor", "payee_id": "v-1", "amount": 2_500_000,
                                               "description": "Sewa gudang", "gl_debit_id": ctx["coa"]["5304"]}]},
                                         user=A)
        yield_db_ops(monkeypatch)
        body = {"payment_date": DATE, "notes": "Desember"}
        rs = await asyncio.gather(*(call(app, "POST", f"/api/finance/payment-run-templates/{tmpl['id']}/apply",
                                         body, key="tmpl-k1") for _ in range(N)))
        again = await call(app, "POST", f"/api/finance/payment-run-templates/{tmpl['id']}/apply", body, key="tmpl-k1")
        return tmpl, rs, again

    tmpl, rs, again = run(go())
    out = _same_key_once(rs, again)
    assert len(out["pr_ids"]) == 1

    async def check():
        assert await db.payment_requests.count_documents({"template_id": tmpl["id"]}) == 1
        assert (await db.payment_run_templates.find_one({"id": tmpl["id"]}))["apply_count"] == 1
    run(check())


# ─────────────────────────────── G8 / G9 ───────────────────────────────

def test_customer_detail_from_service_and_customer_bodies(app, db):
    """G8: GET /api/ar/customers/{id} = pelanggan + invoice terbuka (sent/partial/overdue) — kini dari service.
    G9: payload dialog pelanggan (string kosong, termin int) diterima; field asing / termin teks → 422."""
    form = {"name": "PT Katering Sehat", "channel": "b2b", "npwp": "", "nik": "", "address": "Jl. Mawar 1",
            "contact_person": "Budi", "phone": "0811", "email": "", "credit_terms_days": 14, "notes": ""}

    async def go():
        await _base(db)
        r = await call(app, "POST", "/api/ar/customers", form)
        cust = r.json()["data"]
        sent = await _sent_invoice(customer_id=cust["id"])
        await _draft_invoice(customer_id=cust["id"])
        upd = await call(app, "PUT", f"/api/ar/customers/{cust['id']}", {**form, "phone": "0812"})
        detail = await call(app, "GET", f"/api/ar/customers/{cust['id']}")
        missing = await call(app, "GET", "/api/ar/customers/c-tidak-ada")
        bad = [await call(app, "POST", "/api/ar/customers", {**form, "is_active": False}),
               await call(app, "POST", "/api/ar/customers", {**form, "credit_terms_days": "30"}),
               await call(app, "POST", "/api/ar/customers", {"channel": "b2b"}),
               await call(app, "PUT", f"/api/ar/customers/{cust['id']}", {"created_by": "x"})]
        return r, sent, upd, detail, missing, bad

    r, sent, upd, detail, missing, bad = run(go())
    assert r.status_code == 200 and r.json()["data"]["credit_terms_days"] == 14
    assert upd.status_code == 200 and upd.json()["data"]["phone"] == "0812"
    d = detail.json()["data"]
    assert set(d) == {"customer", "outstanding_invoices"} and d["customer"]["name"] == "PT Katering Sehat"
    assert [i["id"] for i in d["outstanding_invoices"]] == [sent["id"]]
    assert (missing.status_code, _code(missing)) == (400, "CUSTOMER_NOT_FOUND")
    assert [x.status_code for x in bad] == [422, 422, 422, 422]


def test_action_bodies_frontend_payloads_and_unknown_fields(app, db):
    """G9: body aksi bermodel — payload frontend tetap lolos validasi (approve `{}`/`{note: ""}`, tolak/batal
    `{reason}`, post `{}`, ingatkan `{channel}`, template `{items}` berisi field turunan server), field asing → 422,
    endpoint Payment Request lama → 410 apa pun body-nya."""
    async def go():
        ctx = await _base(db)
        inv = await _sent_invoice()
        from services._finance import payment_run_templates as prt
        tmpl = await prt.create_template({"name": "Kebersihan", "bank_account_id": ctx["bank"]["id"], "items": [
            {"payee_type": "vendor", "payee_id": "v-1", "amount": 1_000_000, "description": "Jasa kebersihan",
             "gl_debit_id": ctx["coa"]["5304"], "wh_type": "pph23", "wh_rate": 2}]}, user=A)
        echoed = [{**it, "payee_id": it["payee_id"] or "", "wh_coa_id": ""} for it in tmpl["items"]]
        echoed.append({"id": "baru-1", "payee_type": "other", "payee_id": "", "payee_name": "Satpam",
                       "amount": 750_000, "description": "Keamanan", "gl_debit_id": ctx["coa"]["5304"],
                       "wh_type": "", "wh_rate": 0, "wh_coa_id": ""})
        ok = {
            "remind": await call(app, "POST", f"/api/ar/invoices/{inv['id']}/remind", {"channel": "telegram"}),
            "tmpl_create": await call(app, "POST", "/api/finance/payment-run-templates", {
                "name": "Listrik", "description": "", "bank_account_id": ctx["bank"]["id"], "schedule_day": None,
                "auto_approve": True, "items": []}),
            "tmpl_patch": await call(app, "PATCH", f"/api/finance/payment-run-templates/{tmpl['id']}",
                                     {"items": echoed}),
        }
        bad = {
            "remind": await call(app, "POST", f"/api/ar/invoices/{inv['id']}/remind", {"channel": "fax"}),
            "pay_approve": await call(app, "POST", "/api/finance/payments/p-x/approve", {"note": "", "amount": 1}),
            "pay_reject": await call(app, "POST", "/api/finance/payments/p-x/reject", {"reason": "x", "status": "x"}),
            "pay_cancel": await call(app, "POST", "/api/finance/payments/p-x/cancel", {"reason": 5}),
            "run_post": await call(app, "POST", "/api/finance/payment-runs/r-x/post", {"total_amount": 1}),
            "run_cancel": await call(app, "POST", "/api/finance/payment-runs/r-x/cancel", {"reason": "x", "x": 1}),
            "cn_approve": await call(app, "POST", "/api/finance/credit-notes/n-x/approve", {"amount": 1}),
            "cn_reject": await call(app, "POST", "/api/finance/credit-notes/n-x/reject", {"reason": ["x"]}),
            "cn_void": await call(app, "POST", "/api/finance/credit-notes/n-x/void", {"reason": "x", "y": 1}),
            "tmpl_apply": await call(app, "POST", f"/api/finance/payment-run-templates/{tmpl['id']}/apply",
                                     {"payment_date": "2026-13-45"}),
            "tmpl_item": await call(app, "PATCH", f"/api/finance/payment-run-templates/{tmpl['id']}",
                                    {"items": [{**echoed[0], "amount": -5}]}),
        }
        unknown_id = {
            "pay_approve": await call(app, "POST", "/api/finance/payments/p-x/approve", {"note": ""}),
            "pay_reject": await call(app, "POST", "/api/finance/payments/p-x/reject", {"reason": "x"}),
            "run_post": await call(app, "POST", "/api/finance/payment-runs/r-x/post", {}),
            "cn_approve": await call(app, "POST", "/api/finance/credit-notes/n-x/approve", {}),
        }
        retired = [await call(app, "POST", "/api/finance/payment-requests", {"anything": 1}),
                   await call(app, "POST", "/api/finance/payment-requests/pr-x/approve"),
                   await call(app, "POST", "/api/finance/payment-requests/pr-x/reject", {"reason": "x"})]
        cur = await db.payment_run_templates.find_one({"id": tmpl["id"]})
        return ok, bad, unknown_id, retired, cur

    ok, bad, unknown_id, retired, cur = run(go())
    assert all(r.status_code == 200 for r in ok.values()), {k: r.text[:200] for k, r in ok.items()}
    assert ok["tmpl_create"].json()["data"]["schedule_day"] == 1 and ok["tmpl_create"].json()["data"]["auto_approve"] is False
    items = ok["tmpl_patch"].json()["data"]["items"]
    assert [it["amount"] for it in items] == [1_000_000, 750_000] and items[1]["payee_id"] is None
    assert items[0]["wh_rate"] == 2 and items[0]["gl_debit_code"] == "5304" and cur["total_amount"] == 1_750_000
    assert {k: r.status_code for k, r in bad.items()} == {k: 422 for k in bad}
    assert all(400 <= r.status_code < 500 for r in unknown_id.values()), {k: r.text[:200] for k, r in unknown_id.items()}
    assert [r.status_code for r in retired] == [410, 410, 410]
