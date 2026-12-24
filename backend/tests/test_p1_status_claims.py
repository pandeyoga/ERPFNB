"""P1-7 (audit data 2026-12-12): transisi status keuangan yang tersisa lewat klaim atomik (`core/claims.py`), G1 = 0.

Temuan: L-27 (payment run konfirmasi ∥ batal), L-30 (payment run `pay_ids` ganda, `net_amount` basi), L-43 (rekon bank:
target dipakai ulang, commit ganda, baris saling timpa, rekon AI tak idempoten, R4-29 pembalikan JE terekonsiliasi),
L-32 (pelunasan AP paralel → saldo/status hilang karena `$set` dari snapshot), L-29 (rekon kas kecil membaca saldo basi).

Data dibuat lewat produsen asli (seed produksi, payment/payment run, sesi rekon dari baris mutasi, jurnal manual,
procurement PO → GR, kas kecil), lalu aksi yang sama dijalankan paralel dengan `tests/race.yield_db_ops`. Tanpa jaringan.
"""
import asyncio
import contextvars
import uuid

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import ConflictError
from tests.race import race, yield_db_ops


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1statusclaims"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def _user(code: str) -> dict:
    return {"id": f"u-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"]}


A, B = _user("a"), _user("b")


def _is409(e, code: str | None = None) -> bool:
    return isinstance(e, ConflictError) and e.status_code == 409 and (code is None or e.code == code)


async def _base(db) -> dict:
    """Seed produksi + akun default + index + peran uji, outlet/vendor/item, rekening bank BCA (GL 1110)."""
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password=f"Uji-{uuid.uuid4().hex}")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*"], "deleted_at": None})
    for u in (A, B):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    await db.vendors.insert_many([
        {"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True, "deleted_at": None},
        {"id": "v-2", "code": "V2", "name": "CV Jasa Kebersihan", "active": True, "deleted_at": None}])
    await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung Terigu", "unit_default": "kg",
                               "active": True, "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=A)
    return {"coa": coa, "bank": bank}


def _today() -> str:
    from core.clock import today_str
    return today_str()


async def _approved_pay(payload: dict) -> dict:
    from services import approval_service, payment_service as ps
    p = await ps.create_payment(payload, user=A)
    p = await ps.submit_payment(p["id"], user=A)
    if p["status"] != "approved":
        await approval_service.approve("payment_request", p["id"], user=B)
    p = await ps.get_payment(p["id"])
    assert p["status"] == "approved"
    return p


def _plain_pay(ctx: dict, amount: float = 1_000_000) -> dict:
    return {"payee_type": "vendor", "payee_id": "v-2", "amount": amount, "description": "Servis AC",
            "gl_debit_id": ctx["coa"]["5304"], "bank_account_id": ctx["bank"]["id"]}


def _wht_pay(ctx: dict) -> dict:
    return {**_plain_pay(ctx, 10_000_000), "description": "Jasa kebersihan", "wh_type": "pph23", "wh_rate": 2}


async def _bank_cr(db, ctx: dict, source_ids: list[str]) -> float:
    """Total kredit akun bank (GL 1110) pada jurnal live milik dokumen sumber tertentu."""
    total = 0.0
    async for j in db.journal_entries.find({"source_id": {"$in": source_ids}, "status": "posted", "deleted_at": None}):
        total += sum(float(ln.get("cr") or 0) for ln in j["lines"] if ln.get("coa_id") == ctx["coa"]["1110"])
    return round(total, 2)


# ───────────────────────────── L-30 / L-27 payment run ─────────────────────────────

def test_l30_payment_run_dedupes_pay_ids_and_recomputes_net(db):
    """L-30 / A1-02 / E-09 / R2-17: `pay_ids` ganda dulu tersimpan apa adanya (baris debit jurnal batch dobel, bank
    terkredit 2× untuk satu Payment) dan `net_amount` tidak dihitung ulang saat run diubah (pratinjau ≠ jurnal)."""
    from services._finance import payment_runs as pr

    async def go():
        ctx = await _base(db)
        p1 = await _approved_pay(_plain_pay(ctx))
        p2 = await _approved_pay(_wht_pay(ctx))
        r = await pr.create_payment_run({"payment_date": _today(), "bank_account_id": ctx["bank"]["id"],
                                         "pay_ids": [p1["id"], p1["id"]]}, user=A)
        created = (r["pay_ids"], r["total_amount"], r["net_amount"])
        u = await pr.update_payment_run(r["id"], {"pay_ids": [p2["id"], p2["id"], p1["id"]]}, user=A)
        updated = (u["pay_ids"], u["total_amount"], u["net_amount"])
        await pr.confirm_payment_run(r["id"], user=B)
        out = await pr.post_payment_run(r["id"], {}, user=B)
        return p1, p2, r, created, updated, out, await _bank_cr(db, ctx, [r["id"], p1["id"], p2["id"]])

    p1, p2, r, created, updated, out, bank_cr = run(go())
    assert created == ([p1["id"]], 1_000_000, 1_000_000)
    assert updated == ([p2["id"], p1["id"]], 11_000_000, 10_800_000)        # neto = total − PPh 23 (2 % × 10 jt)
    assert out["status"] == "posted" and out["net_amount"] == 10_800_000
    assert bank_cr == 10_800_000                                              # bank terkredit sekali per Payment


def test_l27_payment_run_double_confirm_and_post_vs_cancel(db, monkeypatch):
    """L-27 (G1): konfirmasi ganda dulu sama-sama "berhasil" (audit ganda), dan batal ∥ eksekusi dulu menimpa status
    `posting` menjadi `cancelled` sementara jurnal bank tetap terposting (run batal tapi kas keluar). Sekarang satu
    menang, sisanya 409; status akhir konsisten dengan jurnal."""
    from services._finance import payment_runs as pr

    async def go():
        ctx = await _base(db)
        p1 = await _approved_pay(_plain_pay(ctx))
        r = await pr.create_payment_run({"payment_date": _today(), "bank_account_id": ctx["bank"]["id"],
                                         "pay_ids": [p1["id"]]}, user=A)
        yield_db_ops(monkeypatch)
        ok1, err1 = await race(*(pr.confirm_payment_run(r["id"], user=B) for _ in range(3)))
        confirms = await db.audit_log.count_documents({"entity_id": r["id"], "action": "confirm"})
        ok2, err2 = await race(pr.post_payment_run(r["id"], {}, user=B),
                               pr.cancel_payment_run(r["id"], {"reason": "salah bank"}, user=A))
        doc = await db.payment_runs.find_one({"id": r["id"]})
        jes = await db.journal_entries.count_documents({"source_id": r["id"], "status": "posted", "deleted_at": None})
        pay = await db.payment_requests.find_one({"id": p1["id"]})
        return ok1, err1, confirms, ok2, err2, doc, jes, pay

    ok1, err1, confirms, ok2, err2, doc, jes, pay = run(go())
    assert len(ok1) == 1 and len(err1) == 2 and all(_is409(e) for e in err1) and confirms == 1, err1
    assert len(ok2) == 1 and len(err2) == 1 and _is409(err2[0]), err2
    if doc["status"] == "posted":
        assert jes == 1 and pay["status"] == "paid"
    else:
        assert doc["status"] == "cancelled" and jes == 0 and pay["status"] == "approved"


# ───────────────────────────── L-43 rekonsiliasi bank ─────────────────────────────

async def _je(ctx: dict, amount: float, date: str = "2026-12-01") -> dict:
    from services._finance.journals import post_manual_journal
    return await post_manual_journal({"entry_date": date, "description": "Bayar servis",
                                      "lines": [{"coa_id": ctx["coa"]["5304"], "dr": amount},
                                                {"coa_id": ctx["coa"]["1110"], "cr": amount}]}, user=A, sod_exempt="data uji")


async def _session(ctx: dict, n: int = 1, amount: float = -250_000) -> dict:
    """Sesi baru = mutasi rekening koran BERBEDA (keterangan unik). Baris identik di dua sesi kini dianggap baris fisik
    yang sama (rekening koran tumpang tindih) dan ditolak `RECON_ROW_USED` — diuji di test_p2_finance_controls."""
    from services._bank_recon.session import create_session_from_rows
    tag = uuid.uuid4().hex[:6]
    rows = [{"id": f"r{i}", "date": "2026-12-02", "description": f"TRF KELUAR {tag}-{i}", "amount": amount}
            for i in range(1, n + 1)]
    return await create_session_from_rows(bank_account_id=ctx["bank"]["id"], filename="mutasi.csv", rows=rows, user=A)


def test_l43_bank_recon_target_reconciled_once(db):
    """L-43 / A1-12 / E-30: satu JE dulu bisa menutup mutasi di dua sesi (commit sesi kedua menimpa
    `reconciled_session_id`) dan dua baris di sesi yang sama. Sekarang 409 `RECON_TARGET_USED`, sesi kedua tetap pending."""
    from services._bank_recon.session import commit_session, set_manual_match

    async def go():
        ctx = await _base(db)
        je = await _je(ctx, 999_000)                       # nominal beda dari mutasi → tidak ikut auto-match
        s1, s2, s3 = await _session(ctx), await _session(ctx), await _session(ctx, n=2)
        await set_manual_match(s1["id"], "r1", "journal_entry", je["id"], user=A)
        await set_manual_match(s2["id"], "r1", "journal_entry", je["id"], user=A)   # belum direkonsiliasi → boleh
        await commit_session(s1["id"], user=A)
        errs = []
        for coro in (commit_session(s2["id"], user=A),
                     set_manual_match(s3["id"], "r1", "journal_entry", je["id"], user=A)):
            try:
                await coro
            except Exception as e:  # noqa: BLE001
                errs.append(e)
        je2 = await _je(ctx, 888_000)
        await set_manual_match(s3["id"], "r1", "journal_entry", je2["id"], user=A)
        try:
            await set_manual_match(s3["id"], "r2", "journal_entry", je2["id"], user=A)  # baris kedua, sesi sama
        except Exception as e:  # noqa: BLE001
            errs.append(e)
        return (errs, await db.journal_entries.find_one({"id": je["id"]}),
                await db.bank_recon_sessions.find_one({"id": s2["id"]}), s1)

    errs, je, s2, s1 = run(go())
    assert len(errs) == 3 and all(_is409(e, "RECON_TARGET_USED") for e in errs), errs
    assert je["reconciled_session_id"] == s1["id"] and s2["status"] == "pending"


def test_l43_bank_recon_commit_race_and_rows_lost_update(db, monkeypatch):
    """L-43 / A1-12 (P1-7): commit ganda dulu sama-sama "berhasil" (audit & tanda target ganda); dua pasangan manual
    bersamaan di baris berbeda saling menimpa `rows` (satu pasangan hilang diam-diam). Sekarang: commit 1×, sisanya 409;
    pasangan yang tersimpan = pasangan yang dilaporkan berhasil (kalah → 409 `RECON_SESSION_CHANGED`)."""
    from services._bank_recon.session import commit_session, get_session, set_manual_match

    async def go():
        ctx = await _base(db)
        je_a, je_b, je_c = await _je(ctx, 991_000), await _je(ctx, 992_000), await _je(ctx, 993_000)
        s = await _session(ctx, n=2)
        yield_db_ops(monkeypatch)
        ok_m, err_m = await race(set_manual_match(s["id"], "r1", "journal_entry", je_a["id"], user=A),
                                 set_manual_match(s["id"], "r2", "journal_entry", je_b["id"], user=A))
        rows = (await get_session(s["id"]))["rows"]
        matched = sorted(r["match_target_id"] for r in rows if r.get("matched"))
        c = await _session(ctx)
        await set_manual_match(c["id"], "r1", "journal_entry", je_c["id"], user=A)
        ok_c, err_c = await race(*(commit_session(c["id"], user=A) for _ in range(3)))
        commits = await db.audit_log.count_documents({"entity_id": c["id"], "action": "commit"})
        return ok_m, err_m, matched, ok_c, err_c, commits, await db.bank_recon_sessions.find_one({"id": c["id"]})

    ok_m, err_m, matched, ok_c, err_c, commits, sess = run(go())
    assert all(_is409(e, "RECON_SESSION_CHANGED") for e in err_m), err_m
    assert len(matched) == len(ok_m) >= 1                                   # tidak ada pasangan yang hilang diam-diam
    assert len(ok_c) == 1 and len(err_c) == 2 and all(_is409(e) for e in err_c), err_c
    assert commits == 1 and sess["status"] == "committed" and "claim_from" not in sess


def test_l43_ai_recon_apply_twice_posts_one_journal(db, monkeypatch):
    """L-43 / A1-13: terapkan usulan rekon AI dua kali (klik ganda / retry) dulu memposting jurnal penyesuaian 2×
    untuk satu mutasi. Sekarang baris diklaim di sesi sebelum jurnal diposting → 1 jurnal, baris cocok ke jurnal itu."""
    from services.ai_finance import recon

    async def go():
        ctx = await _base(db)
        s = await _session(ctx, amount=-6_500)
        await db.bank_recon_sessions.update_one({"id": s["id"]}, {"$set": {"rows.0.description": "BIAYA ADM BULANAN"}})
        res = await recon.analyze(s["id"], A, use_ai=False)
        assert {r["row_id"]: r["status"] for r in res["rows"]}["r1"] == "usulan"
        yield_db_ops(monkeypatch)
        outs, errs = await race(*(recon.apply(s["id"], A, row_ids=["r1"]) for _ in range(3)))
        jes = [j async for j in db.journal_entries.find({"description": {"$regex": "^Rekonsiliasi bank"},
                                                          "deleted_at": None})]
        row = (await db.bank_recon_sessions.find_one({"id": s["id"]}))["rows"][0]
        return outs, errs, jes, row

    outs, errs, jes, row = run(go())
    assert not errs and sum(len(o["posted"]) for o in outs) == 1, (outs, errs)
    live = [j for j in jes if not j.get("reversed") and not j.get("reversal_of")]
    assert len(live) == 1 and row["matched"] and row["match_target_id"] == live[0]["id"]
    assert not row.get("ai_apply_claim")


def test_r429_reverse_journal_reconciled_blocked_and_double_reverse_409(db, monkeypatch):
    """R4-29 / L-43: JE yang sudah direkonsiliasi bank dulu tetap bisa dibalik (rekon berikutnya selisih) → sekarang 409
    `JE_RECONCILED`. Balik ganda bersamaan dulu berakhir `DuplicateKeyError` (500) → sekarang satu pembalik, sisanya 409
    `ALREADY_REVERSED`."""
    from services._bank_recon.session import commit_session, set_manual_match
    from services._finance.journals import reverse_journal

    async def go():
        ctx = await _base(db)
        rec = await _je(ctx, 999_000)
        s = await _session(ctx)
        await set_manual_match(s["id"], "r1", "journal_entry", rec["id"], user=A)
        await commit_session(s["id"], user=A)
        try:
            await reverse_journal(rec["id"], user=B, reason="salah akun")
            blocked = None
        except Exception as e:  # noqa: BLE001
            blocked = e
        free = await _je(ctx, 120_000)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(reverse_journal(free["id"], user=B, reason="salah input") for _ in range(3)))
        return (blocked, await db.journal_entries.find_one({"id": rec["id"]}),
                await db.journal_entries.count_documents({"reversal_of": rec["id"]}), ok, errs,
                await db.journal_entries.count_documents({"reversal_of": free["id"]}),
                await db.journal_entries.find_one({"id": free["id"]}))

    blocked, rec, rec_revs, ok, errs, n_rev, free = run(go())
    assert _is409(blocked, "JE_RECONCILED") and not rec.get("reversed") and rec_revs == 0
    assert len(ok) == 1 and len(errs) == 2 and all(_is409(e, "ALREADY_REVERSED") for e in errs), errs
    assert n_rev == 1 and free["reversed"] is True and free["reversal_je_id"] == ok[0]["id"]


# ───────────────────────────── L-32 pelunasan AP paralel ─────────────────────────────

SLOW = contextvars.ContextVar("slow_writes", default=False)


def _asymmetric_latency(monkeypatch, delay: int = 60) -> None:
    """Tulis (`update_one`) dari coroutine bertanda SLOW tiba `delay` giliran event loop lebih lambat — meniru latensi
    jaringan asimetris (E-29 / R4-02: lost update hanya muncul bila tulisan pemanggil pertama tiba belakangan)."""
    cls = type(core_db.get_db().ap_ledgers)
    real = cls.update_one

    async def update_one(self, *a, **k):
        if SLOW.get():
            for _ in range(delay):
                await asyncio.sleep(0)
        return await real(self, *a, **k)
    monkeypatch.setattr(cls, "update_one", update_one)


def test_l32_parallel_ap_payments_do_not_lose_balance_or_status(db, monkeypatch):
    """L-32 / E-29 / R4-02 / A1-11: dua pelunasan sebagian GR yang sama; tulisan pembayar pertama tiba terlambat. Dulu
    `$set {"balance": <snapshot>, "status": ...}` sesudah `$inc` → saldo yang sudah dilunasi pembayar kedua dikembalikan
    (AP lunas tapi saldo 50 % & status partial). Sekarang saldo hanya `$inc`, status = update bersyarat dari nilai DB."""
    from services import procurement_service as ps
    from services._finance import ap_settlement as aps

    async def go():
        await _base(db)
        po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
            {"item_id": "i-1", "item_name": "Tepung Terigu", "unit": "kg", "qty": 10, "unit_cost": 12_000}]}, user=A)
        await ps.send_po(po["id"], user=A)
        gr = await ps.post_gr({"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1", "invoice_no": "INV-L32",
                               "lines": [{"po_line_index": 0, "item_id": "i-1", "qty_received": 10}]}, user=A)
        half = round(gr["grand_total"] / 2, 2)
        rest = round(gr["grand_total"] - half, 2)
        yield_db_ops(monkeypatch)
        _asymmetric_latency(monkeypatch)

        async def first():
            SLOW.set(True)
            await aps.apply_gr_payment(core_db.get_db(), gr_id=gr["id"], amount=half, payment_id="pay-1",
                                       payment_ref="PAY-1", payment_date="2026-12-10")

        async def second():
            for _ in range(75):
                await asyncio.sleep(0)
            await aps.apply_gr_payment(core_db.get_db(), gr_id=gr["id"], amount=rest, payment_id="pay-2",
                                       payment_ref="PAY-2", payment_date="2026-12-10")

        ok, errs = await race(first(), second())
        return (gr, ok, errs, await db.ap_ledgers.find_one({"gr_id": gr["id"]}),
                await db.goods_receipts.find_one({"id": gr["id"]}))

    gr, ok, errs, ap, g = run(go())
    assert not errs, errs
    assert (round(ap["balance"], 2), ap["status"], len(ap["payments"])) == (0.0, "paid", 2)
    assert (round(g["paid_amount"], 2), g["payment_status"]) == (round(gr["grand_total"], 2), "paid")


# ───────────────────────────── L-29 rekon kas kecil ─────────────────────────────

def test_l29_petty_cash_reconcile_book_balance_is_sum_of_transactions(db):
    """L-29 / A2-13 / E-45: rekon kas kecil dulu memakai `balance_after` baris terakhir urut tanggal — transaksi
    bertanggal mundur membuat saldo buku basi. Sekarang saldo buku = Σ transaksi disahkan = saldo kas kecil."""
    from services import outlet_service as os_
    from services.ai_finance import reconcile

    async def go():
        ctx = await _base(db)
        rep = await os_.add_petty_cash({"outlet_id": "o-1", "type": "replenish", "amount": 100_000,
                                        "txn_date": "2026-12-01", "description": "Isi kas"}, user=A)
        await os_.approve_petty_cash(rep["id"], user=B)
        for amt, d in ((30_000, "2026-12-05"), (20_000, "2026-12-03")):            # yang kedua bertanggal mundur
            await os_.add_petty_cash({"outlet_id": "o-1", "type": "purchase", "amount": amt, "txn_date": d,
                                      "gl_account_id": ctx["coa"]["5304"], "description": "Belanja"}, user=A)
        res = await reconcile.petty_cash(A, outlet_id="o-1")
        return res["rows"], await os_.petty_cash_balance("o-1")

    rows, bal = run(go())
    assert bal == 50_000 and [r["saldo_buku"] for r in rows] == [50_000]
