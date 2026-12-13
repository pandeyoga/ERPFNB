"""P3 / F3 bagian A — Kas & Bank, posisi kas, rekonsiliasi bank, Daily Sales & tutup harian (audit data 2026-12-12).

- G12: N permintaan identik bersamaan lewat app FastAPI asli (httpx ASGITransport, middleware Idempotency-Key, body
  bermodel) → tepat SATU efek (status, jurnal, klaim baris, pasangan rekon); sisanya 409/400 (klaim kalah / status sudah
  berubah) atau respons setara (set saldo idempoten) — tidak ada efek ganda.
- G12 + bug nyata: `cash_position_service.update_balance` dulu membaca saldo lama lalu `$set` terpisah — pembaruan
  bersamaan (POST …/balance, unggah CSV) sama-sama memakai saldo lama yang sama → rantai `delta` snapshot putus.
- Sisa temuan P2-5 / L-43: rekon AI lintas sesi dulu hanya QUERY (`in_use_elsewhere`) — dua rekening koran tumpang
  tindih yang menerapkan usulan bersamaan sama-sama memposting jurnal penyesuaian. Kini baris fisik diklaim atomik.
- B-11 (E-61 / L-38): body draft Daily Sales dulu `dict`; form mengirim angka sebagai TEKS (`e.target.value`) yang
  tersimpan apa adanya di `revenue_buckets[].amount` sehingga `$sum` MongoDB mengabaikannya. Kini dinormalkan ke angka
  (router & service: Impor Cerdas memanggil service langsung); teks bukan angka → 422.
- G9: body route `cash_bank`, `cash`, `bank_recon`, `daily_sales`, `daily_close` bermodel (field asing → 422).

Data lewat produsen asli (seed produksi, `cash_bank_service`, `cash_position_service`, `_bank_recon`, `ai_finance.recon`,
`outlet_service`, master metode bayar). Tanpa jaringan (mongomock + `yield_db_ops`).
"""
import asyncio

import httpx
import mongomock_motor
import pytest

from core import db as core_db
from tests.race import race, yield_db_ops
from tests.test_p2_finance_controls import A, B, _base, _je, _stmt, _today, _voucher

N = 4


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_f3_cash"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


async def call(app, method: str, path: str, body=None, *, user=A, files=None):
    from core.security import create_access_token
    h = {"Authorization": f"Bearer {create_access_token(user['id'], {'email': user['email'], 'tv': 0})}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        if files is not None:
            return await c.request(method, path, headers=h, files=files)
        return await c.request(method, path, headers=h, json=body)


def _one_winner(rs, losers=(409,)) -> dict:
    codes = sorted(r.status_code for r in rs)
    assert codes.count(200) == 1, [(r.status_code, r.text[:200]) for r in rs]
    assert all(c in losers for c in codes if c != 200), [(r.status_code, r.text[:200]) for r in rs]
    return next(r for r in rs if r.status_code == 200).json()["data"]


# ─────────────────────────────── Kas & Bank: voucher & pemindahan dana ───────────────────────────────

def test_voucher_submit_reject_and_transfer_reject_parallel_once(app, db, monkeypatch):
    """POST /api/finance/cash-bank/vouchers/{vid}/submit, …/vouchers/{vid}/reject, …/transfers/{tid}/reject ×N →
    satu transisi; sisanya 400/409; tanpa jurnal."""
    from services import cash_bank_service as cb

    async def go():
        ctx = await _base(db)
        draft = await cb.create_voucher(_voucher(ctx, "Draft", submit=False), user=A)
        sub = await cb.create_voucher(_voucher(ctx, "Diajukan"), user=A)
        trf = await cb.create_transfer({"from_account_id": ctx["bank"]["id"], "to_account_id": ctx["kas"]["id"],
                                        "amount": 500_000, "date": _today()}, user=A)
        assert (draft["status"], sub["status"], trf["status"]) == ("draft", "submitted", "submitted")
        yield_db_ops(monkeypatch)
        r_sub = await asyncio.gather(*(call(app, "POST", f"/api/finance/cash-bank/vouchers/{draft['id']}/submit")
                                       for _ in range(N)))
        r_rej = await asyncio.gather(*(call(app, "POST", f"/api/finance/cash-bank/vouchers/{sub['id']}/reject",
                                            {"reason": "Salah akun"}, user=B) for _ in range(N)))
        r_trf = await asyncio.gather(*(call(app, "POST", f"/api/finance/cash-bank/transfers/{trf['id']}/reject",
                                            {"reason": "Dobel input"}, user=B) for _ in range(N)))
        st = {d["id"]: d["status"] async for d in db.cash_vouchers.find({}, {"id": 1, "status": 1})}
        return draft, sub, trf, r_sub, r_rej, r_trf, st

    draft, sub, trf, r_sub, r_rej, r_trf, st = run(go())
    assert _one_winner(r_sub, (400, 409))["status"] == "submitted"
    assert _one_winner(r_rej, (400, 409))["status"] == "rejected"
    assert _one_winner(r_trf, (400, 409))["status"] == "rejected"
    assert st == {draft["id"]: "submitted", sub["id"]: "rejected"}

    async def check():
        assert (await db.fund_transfers.find_one({"id": trf["id"]}))["rejection_reason"] == "Dobel input"
        assert await db.journal_entries.count_documents({"source_type": {"$in": ["cash_voucher", "fund_transfer"]}}) == 0
    run(check())


# ─────────────────────────────── rekonsiliasi bank ───────────────────────────────

def test_recon_bulk_accept_commit_reverse_apply_rules_parallel_once(app, db, monkeypatch):
    """POST …/bank-recon/sessions/{id}/bulk-auto-accept, …/commit, …/reverse-commit, …/apply-rules ×N → satu efek:
    satu pasangan, satu commit (satu klaim baris & target), satu pembatalan, satu jurnal aturan."""
    from services._bank_recon.rules import save_rule

    async def go():
        ctx = await _base(db)
        s = await _stmt(ctx, [("TRF KELUAR SERVIS", -250_000)])
        je = await _je(ctx, 250_000)                      # dibuat SETELAH sesi → baris belum cocok
        await save_rule({"name": "Biaya admin bank", "keywords": "biaya adm", "direction": "out",
                         "coa_id": ctx["coa"]["5304"]}, user=B)
        s2 = await _stmt(ctx, [("BIAYA ADM BULANAN", -6_500)])
        yield_db_ops(monkeypatch)
        r_bulk = await asyncio.gather(*(call(app, "POST", f"/api/finance/bank-recon/sessions/{s['id']}/bulk-auto-accept",
                                             {"min_score": 0}) for _ in range(N)))
        row = (await db.bank_recon_sessions.find_one({"id": s["id"]}))["rows"][0]
        r_commit = await asyncio.gather(*(call(app, "POST", f"/api/finance/bank-recon/sessions/{s['id']}/commit")
                                          for _ in range(N)))
        claims = await db.bank_recon_row_claims.count_documents({"session_id": s["id"]})
        rec = (await db.journal_entries.find_one({"id": je["id"]})).get("reconciled_session_id")
        r_rev = await asyncio.gather(*(call(app, "POST", f"/api/finance/bank-recon/sessions/{s['id']}/reverse-commit")
                                       for _ in range(N)))
        after = await db.bank_recon_sessions.find_one({"id": s["id"]})
        r_rules = await asyncio.gather(*(call(app, "POST", f"/api/finance/bank-recon/sessions/{s2['id']}/apply-rules",
                                              {}) for _ in range(N)))
        rule_jes = [j async for j in db.journal_entries.find({"source_type": "bank_rule", "deleted_at": None})]
        left = await db.bank_recon_row_claims.count_documents({"session_id": s["id"]})
        return je, r_bulk, row, r_commit, claims, rec, r_rev, after, r_rules, rule_jes, left

    je, r_bulk, row, r_commit, claims, rec, r_rev, after, r_rules, rule_jes, left = run(go())
    assert all(r.status_code in (200, 409) for r in r_bulk), [r.text[:200] for r in r_bulk]
    assert sum(r.json()["data"].get("accepted", 0) for r in r_bulk if r.status_code == 200) == 1
    assert row["matched"] and row["match_target_id"] == je["id"]
    assert _one_winner(r_commit)["status"] == "committed"
    assert claims == 1 and rec is not None
    _one_winner(r_rev)
    assert after["status"] == "pending" and left == 0
    assert all(r.status_code in (200, 409) for r in r_rules), [r.text[:200] for r in r_rules]
    assert len([j for j in rule_jes if not j.get("reversed")]) == 1, rule_jes


def test_ai_recon_apply_overlapping_sessions_parallel_posts_one_journal(db, monkeypatch):
    """Sisa temuan P2-5 / L-43: dua unggahan rekening koran tumpang tindih menerapkan usulan rekon AI untuk baris fisik
    yang sama BERSAMAAN → dulu keduanya lolos query `in_use_elsewhere` dan memposting 2 jurnal penyesuaian. Kini klaim
    baris atomik: satu jurnal; sesi pemenang tetap bisa commit (klaimnya sendiri), lepas pasangan melepas klaim."""
    from services._bank_recon.session import commit_session, reverse_commit, unmatch_row
    from services.ai_finance import recon

    async def go():
        ctx = await _base(db)
        s1 = await _stmt(ctx, [("BIAYA ADM BULANAN", -6_500)])
        s2 = await _stmt(ctx, [("BIAYA ADM BULANAN", -6_500)])
        for s in (s1, s2):
            await recon.analyze(s["id"], A, use_ai=False)
        yield_db_ops(monkeypatch)
        outs, errs = await race(recon.apply(s1["id"], A, row_ids=["r1"]), recon.apply(s2["id"], A, row_ids=["r1"]))
        live = [j async for j in db.journal_entries.find({"description": {"$regex": "^Rekonsiliasi bank"},
                                                          "deleted_at": None, "reversed": {"$ne": True},
                                                          "reversal_of": None})]
        claims = [c async for c in db.bank_recon_row_claims.find({}, {"_id": 0})]
        win = s1 if any(o["posted"] for o in outs[:1]) else s2
        committed = await commit_session(win["id"], user=A)
        n_commit = await db.bank_recon_row_claims.count_documents({})
        await reverse_commit(win["id"], user=A)
        await recon.apply(win["id"], A, row_ids=["r1"])            # baris sudah cocok → tidak dijurnal lagi
        await unmatch_row(win["id"], "r1", user=A)
        return outs, errs, live, claims, win, committed, n_commit, await db.bank_recon_row_claims.count_documents({})

    outs, errs, live, claims, win, committed, n_commit, n_left = run(go())
    assert not errs, errs
    assert sum(len(o["posted"]) for o in outs) == 1 and sum(len(o["failed"]) for o in outs) == 1, outs
    assert len(live) == 1, live
    assert len(claims) == 1 and claims[0]["session_id"] == win["id"]
    assert committed["status"] == "committed" and n_commit == 1
    assert n_left == 0


# ─────────────────────────────── posisi kas ───────────────────────────────

def test_cash_balance_parallel_updates_keep_delta_chain(app, db, monkeypatch):
    """POST /api/finance/cash/accounts/{id}/balance ×N (nilai berbeda), …/reconcile ×N, /api/finance/cash/upload-csv ×N:
    dulu saldo lama dibaca terpisah dari `$set` → semua snapshot ber-delta terhadap saldo awal yang sama (rantai putus,
    Σdelta ≠ saldo akhir − saldo awal). Kini saldo lama diambil atomik."""
    from services import cash_position_service as cps

    async def go():
        await _base(db)
        acc = await cps.create_account({"code": "KAS-POS", "name": "Kas Pusat", "type": "petty_cash",
                                        "current_balance": 1_000_000}, user=A)
        yield_db_ops(monkeypatch)
        r_bal = await asyncio.gather(*(call(app, "POST", f"/api/finance/cash/accounts/{acc['id']}/balance",
                                            {"balance": 1_100_000 + i * 10_000}) for i in range(N)))
        r_rec = await asyncio.gather(*(call(app, "POST", f"/api/finance/cash/accounts/{acc['id']}/reconcile")
                                       for _ in range(N)))
        csv_bytes = b"account_code,balance\nKAS-POS,2000000\n"
        r_csv = await asyncio.gather(*(call(app, "POST", "/api/finance/cash/upload-csv",
                                            files={"file": ("saldo.csv", csv_bytes, "text/csv")}) for _ in range(N)))
        snaps = [s async for s in db.cash_balance_snapshots.find({"cash_account_id": acc["id"]}, {"_id": 0})]
        return r_bal, r_rec, r_csv, snaps, await db.cash_accounts.find_one({"id": acc["id"]})

    r_bal, r_rec, r_csv, snaps, acc = run(go())
    assert all(r.status_code == 200 for r in r_bal + r_rec + r_csv), [r.text[:200] for r in r_bal + r_rec + r_csv]
    assert sum(r.json()["data"]["updated"] for r in r_csv) == N
    assert acc["current_balance"] == 2_000_000 and acc["last_reconciled_at"]
    moves = [s["delta"] for s in snaps if s["source"] != "opening"]
    assert len(moves) == 2 * N
    assert sum(moves) == pytest.approx(2_000_000 - 1_000_000), moves     # rantai delta utuh
    assert sorted(moves).count(0) >= N - 1                                # CSV identik: hanya satu yang mengubah


# ─────────────────────────────── Daily Sales ───────────────────────────────

async def _pm(ctx: dict) -> dict:
    from routers import master
    return (await master.create_entity("payment-methods", {"code": "TUNAI", "name": "Tunai", "type": "cash",
                                                           "gl_account_id": ctx["coa"]["1101"]}, user=B))["data"]


def _draft(pm: dict, **over) -> dict:
    """Bentuk body form DailySalesFormPkg: angka dari `<input>` = TEKS (akar B-11)."""
    return {"outlet_id": "o-1", "brand_id": None, "sales_date": _today(),
            "channels": [{"channel": "dine_in", "label": "Dine-in", "gross": "260000", "discount": "10000", "net": 250000}],
            "revenue_buckets": [{"bucket": "food", "label": "Food", "amount": "200000"},
                                {"bucket": "beverage", "label": "Beverage", "amount": "50000.50"},
                                {"bucket": "other", "label": "Other", "amount": ""}],
            "payment_breakdown": [{"payment_method_id": pm["id"], "payment_method_name": "Tunai", "amount": "250000.50"}],
            "service_charge": 0, "tax_amount": 0, "transaction_count": "12", "notes": "", "voucher_code": None,
            "voucher_discount_amount": 0, "voucher_meta": None, **over}


def test_b11_daily_sales_draft_text_amounts_stored_as_numbers(app, db):
    """B-11: angka-teks form disimpan sebagai ANGKA (dulu teks → `$sum` mengabaikannya: omzet/insentif kurang); teks
    bukan angka → 422 tanpa dokumen; jalur service (Impor Cerdas) juga dinormalkan."""
    from services import outlet_service

    async def go():
        ctx = await _base(db)
        pm = await _pm(ctx)
        bad = await call(app, "POST", "/api/outlet/daily-sales/draft",
                         _draft(pm, revenue_buckets=[{"bucket": "food", "amount": "Rp 250.000"}]))
        n_bad = await db.daily_sales.count_documents({})
        ok = await call(app, "POST", "/api/outlet/daily-sales/draft", _draft(pm))
        total = [x async for x in db.daily_sales.aggregate([
            {"$unwind": "$revenue_buckets"}, {"$group": {"_id": None, "t": {"$sum": "$revenue_buckets.amount"}}}])]
        await db.daily_sales.delete_many({})
        await outlet_service.upsert_daily_sales_draft({
            "outlet_id": "o-1", "sales_date": _today(), "revenue_buckets": [{"bucket": "food", "amount": "120000"}],
            "channels": [{"channel": "gofood", "gross": "120000", "discount": "0", "net": "120000"}],
            "payment_breakdown": [{"payment_method_id": pm["id"], "amount": "120000"}], "service_charge": "0"}, user=A)
        svc = await db.daily_sales.find_one({}, {"_id": 0})
        return bad, n_bad, ok, total, svc

    bad, n_bad, ok, total, svc = run(go())
    assert bad.status_code == 422 and n_bad == 0, bad.text
    assert ok.status_code == 200, ok.text
    d = ok.json()["data"]
    assert [b["amount"] for b in d["revenue_buckets"]] == [200_000, 50_000.5, 0]
    assert d["channels"][0]["gross"] == 260_000 and d["transaction_count"] == 12 and d["grand_total"] == 250_000.5
    assert total[0]["t"] == 250_000.5
    assert all(isinstance(r[k], (int, float)) for r in svc["channels"] for k in ("gross", "discount", "net"))
    assert isinstance(svc["revenue_buckets"][0]["amount"], float) and isinstance(svc["service_charge"], float)


def test_daily_sales_validate_parallel_posts_one_journal(app, db, monkeypatch):
    """POST /api/outlet/daily-sales/{id}/validate ×N → satu jurnal penjualan, status validated; sisanya 409/400."""
    from services import outlet_service

    async def go():
        ctx = await _base(db)
        pm = await _pm(ctx)
        r = await call(app, "POST", "/api/outlet/daily-sales/draft", _draft(pm))
        ds = r.json()["data"]
        await outlet_service.submit_daily_sales(ds["id"], user=A)
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", f"/api/outlet/daily-sales/{ds['id']}/validate", user=B)
                                    for _ in range(N)))
        jes = [j async for j in db.journal_entries.find({"source_type": "sales", "source_id": ds["id"]})]
        return rs, jes, await db.daily_sales.find_one({"id": ds["id"]})

    rs, jes, ds = run(go())
    _one_winner(rs, (400, 409))
    assert len(jes) == 1 and ds["status"] == "validated" and ds["journal_entry_id"] == jes[0]["id"]
    assert sum(ln.get("dr") or 0 for ln in jes[0]["lines"]) == pytest.approx(250_000.5)


# ─────────────────────────────── G9: body bermodel ───────────────────────────────

def test_g9_cash_recon_close_bodies_reject_foreign_fields(app, db):
    """G9: dulu `payload: dict` — field asing ikut ke `$set` (PATCH rekening posisi kas mengubah `current_balance` tanpa
    snapshot/audit saldo), `target_type` sembarang sampai ke service. Kini 422; PATCH aturan rekon tetap bisa
    mengosongkan batas nominal dengan `null` (perilaku form)."""
    from services import cash_position_service as cps
    from services._bank_recon.rules import save_rule

    async def go():
        ctx = await _base(db)
        acc = await cps.create_account({"code": "KAS-G9", "name": "Kas", "type": "petty_cash",
                                        "current_balance": 500_000}, user=A)
        r_bal = await call(app, "PATCH", f"/api/finance/cash/accounts/{acc['id']}", {"current_balance": 9})
        r_name = await call(app, "PATCH", f"/api/finance/cash/accounts/{acc['id']}", {"name": "Kas Baru",
                                                                                     "bank_name": None})
        r_cb = await call(app, "POST", "/api/finance/cash-bank/accounts", {
            "code": "BK-9", "name": "X", "type": "bank", "account_number": "9", "gl_account_id": ctx["coa"]["1110"],
            "deleted_at": "2026-01-01"}, user=B)
        rule = await save_rule({"name": "Bunga", "keywords": "bunga", "direction": "in", "coa_id": ctx["coa"]["5304"],
                                "min_amount": 1_000}, user=B)
        r_rule = await call(app, "PATCH", f"/api/finance/bank-recon/rules/{rule['id']}", {"min_amount": None}, user=B)
        s = await _stmt(ctx, [("SETOR", 1_000)])
        r_match = await call(app, "POST", f"/api/finance/bank-recon/sessions/{s['id']}/rows/r1/match",
                             {"target_type": "users", "target_id": "u-a"})
        r_close = await call(app, "POST", "/api/outlet/daily-close/submit", {"outlet_id": "o-1", "status": "closed"})
        return (r_bal, r_name, r_cb, r_rule, r_match, r_close, await db.cash_accounts.find_one({"id": acc["id"]}),
                await db.bank_recon_rules.find_one({"id": rule["id"]}))

    r_bal, r_name, r_cb, r_rule, r_match, r_close, acc, rule = run(go())
    assert r_bal.status_code == 422 and acc["current_balance"] == 500_000, r_bal.text
    assert r_name.status_code == 200 and acc["name"] == "Kas Baru", r_name.text
    assert r_cb.status_code == 422, r_cb.text
    assert r_rule.status_code == 200 and rule.get("min_amount") is None, r_rule.text
    assert r_match.status_code == 422 and r_close.status_code == 422, (r_match.text, r_close.text)
