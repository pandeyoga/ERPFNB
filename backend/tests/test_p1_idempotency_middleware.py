"""Middleware `Idempotency-Key` umum untuk semua mutasi (audit data 2026-12-12, P1-15 / L-09 / R4-18 / R1-04 / De2).

Dulu (P0-15) hanya 4 alur uang yang membaca kunci; route uang lain (jurnal manual, pembayaran, payroll, GR, …) yang
diulang (timeout + "coba lagi", agen AI/bot WA yang mengulang) menggandakan transaksi, dan header yang dikirim agen AI
diabaikan. Sekarang `core.idempotency.IdempotencyMiddleware` (dipasang di `server.py`) menyimpan
(pengguna, kunci, metode, path, sidik isi) → status + body respons:
- ulangan identik → respons tersimpan, handler tidak dijalankan lagi (1 jurnal, 1 pembayaran);
- isi berbeda → 422 `IDEMPOTENCY_KEY_REUSED`; paralel → satu menang, sisanya 409 `IDEMPOTENCY_IN_PROGRESS`;
- 4xx/5xx tidak mengunci kunci (bisa diulang); retensi lewat registri koleksi (≥ 24 jam);
- route uang (`core/money_routes.py`) tanpa kunci dari agen AI → 400 `IDEMPOTENCY_KEY_REQUIRED`.
Tanpa jaringan (mongomock + httpx ASGITransport ke app FastAPI asli).
"""
import asyncio
import json
import uuid
from pathlib import Path

import httpx
import mongomock_motor
import pytest
from fastapi.routing import APIRoute

from core import db as core_db
from core import idempotency, money_routes
from tests.race import yield_db_ops

KEY = idempotency.HEADER
REPO = Path(__file__).resolve().parents[2]


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def app():
    import server
    from services.ai.agent import catalog, executor
    executor.set_app(server.app)
    catalog.reset()
    catalog.catalog(server.app)
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["idem_mw"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def _user(code: str) -> dict:
    return {"id": f"u-idem-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"]}


A, B = _user("a"), _user("b")


def _token(user: dict, *, agent: bool = False, tv: int = 0) -> str:
    from core.security import create_access_token
    claims = {"email": user["email"], "tv": tv}
    if agent:
        claims["via"] = "ai_agent"
    return create_access_token(user["id"], claims)


async def _users(db, *users) -> None:
    if not await db.roles.find_one({"id": "r-uji"}):
        # P3 / L-42: JE manual langsung oleh pembuatnya butuh izin eksplisit SoD override (`*` tidak dihitung)
        await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*", "finance.sod.override"],
                                   "deleted_at": None})
    for u in users:
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})


async def _base(db) -> dict:
    """COA/pemetaan produksi + pengguna A, B + outlet + rekening kas (jalur yang sama dengan UI)."""
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password=f"Uji-{uuid.uuid4().hex}")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await _users(db, A, B)
    await db.outlets.insert_one({"id": "o-1", "code": "CFS", "name": "Toko Satu", "brand_id": "b-1", "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    kas = await cb.save_account({"code": "KAS-1", "name": "Kas", "type": "cash", "gl_account_id": coa["1101"]}, user=A)
    return {"coa": coa, "kas": kas}


async def call(app, method: str, path: str, body=None, *, key=None, user=A, agent=False, tv=0, headers=None):
    h = {"Authorization": f"Bearer {_token(user, agent=agent, tv=tv)}", **(headers or {})}
    if key:
        h[KEY] = key
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        return await c.request(method, path, headers=h, json=body)


def _code(r) -> str:
    try:
        return ((r.json().get("errors") or [{}])[0]).get("code") or ""
    except ValueError:
        return ""


def _je_body(coa: dict, amount: int = 125_000, memo: str = "Koreksi idem") -> dict:
    return {"entry_date": "2026-12-05", "description": memo,
            "lines": [{"coa_id": coa["5101"], "dr": amount, "cr": 0}, {"coa_id": coa["1101"], "dr": 0, "cr": amount}]}


# ───────────────────────────── efek tunggal dengan handler asli ─────────────────────────────

def test_l09_manual_journal_retry_same_key_one_journal(app, db):
    """POST jurnal manual diulang (timeout → coba lagi) dengan kunci sama → 1 jurnal, respons kedua = respons pertama."""
    async def go():
        ctx = await _base(db)
        body = _je_body(ctx["coa"])
        r1 = await call(app, "POST", "/api/finance/journals/manual", body, key="k-je-1")
        r2 = await call(app, "POST", "/api/finance/journals/manual", body, key="k-je-1")
        n = await db.journal_entries.count_documents({"description": "Koreksi idem"})
        r3 = await call(app, "POST", "/api/finance/journals/manual", body, key="k-je-2")   # kunci baru = aksi baru
        return r1, r2, r3, n, await db.journal_entries.count_documents({"description": "Koreksi idem"})

    r1, r2, r3, n, n_after = run(go())
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200 and r2.headers.get(idempotency.REPLAY_HEADER) == "true"
    assert r2.json() == r1.json()                       # respons tersimpan, bukan dokumen baru
    assert idempotency.REPLAY_HEADER not in r1.headers
    assert n == 1 and r3.status_code == 200 and n_after == 2


def test_l09_payment_retry_same_key_one_payment(app, db):
    """POST pembayaran diulang dengan kunci sama → 1 dokumen pembayaran."""
    async def go():
        ctx = await _base(db)
        body = {"payee_type": "other", "payee_text": "Tukang listrik", "amount": 450_000, "description": "Servis idem",
                "gl_debit_id": ctx["coa"]["5101"], "bank_account_id": ctx["kas"]["id"]}
        rs = [await call(app, "POST", "/api/finance/payments", body, key="k-pay-1") for _ in range(3)]
        return rs, await db.payment_requests.count_documents({"description": "Servis idem"})

    rs, n = run(go())
    assert [r.status_code for r in rs] == [200, 200, 200], rs[0].text
    assert n == 1 and len({r.json()["data"]["id"] for r in rs}) == 1


def test_l09_mark_paid_retry_replays_compatible_with_p0_claim(app, db):
    """Alur P0 mark-paid (klaim CAS) di belakang middleware: ulangan berkunci → respons sukses yang sama (bukan 409
    'sudah dibayar'), tetap 1 jurnal pembayaran; ulangan TANPA kunci tetap ditolak klaim P0."""
    from services import approval_service, payment_service as ps

    async def go():
        ctx = await _base(db)
        p = await ps.create_payment({"payee_type": "other", "payee_text": "Sewa tenda", "amount": 300_000,
                                     "description": "Bayar idem", "gl_debit_id": ctx["coa"]["5101"],
                                     "bank_account_id": ctx["kas"]["id"]}, user=A)
        p = await ps.submit_payment(p["id"], user=A)
        if p["status"] != "approved":
            await approval_service.approve("payment_request", p["id"], user=B)
        path = f"/api/finance/payments/{p['id']}/mark-paid"
        body = {"payment_date": "2026-12-05", "payment_ref": "TRF-1"}
        r1 = await call(app, "POST", path, body, key="k-paid")
        r2 = await call(app, "POST", path, body, key="k-paid")
        r3 = await call(app, "POST", path, body)
        jes = await db.journal_entries.count_documents({"source_type": {"$in": ["payment", "payment_request"]},
                                                        "source_id": p["id"]})
        return r1, r2, r3, jes, (await db.payment_requests.find_one({"id": p["id"]}))["status"]

    r1, r2, r3, jes, status = run(go())
    assert r1.status_code == 200, r1.text
    assert r2.status_code == 200 and r2.json() == r1.json() and r2.headers.get(idempotency.REPLAY_HEADER) == "true"
    assert r3.status_code == 409 and status == "paid" and jes == 1


def test_r4_18_goods_receipt_without_invoice_no_retry_one_gr(app, db):
    """R4-18 W04: GR tanpa nomor invoice (tidak ada kunci alami) yang dikirim ulang dulu terposting 2× (stok & hutang
    ganda). Dengan kunci yang sama → 1 GR, 1 hutang."""
    from services import procurement_service as ps

    async def go():
        await _base(db)
        await db.vendors.insert_one({"id": "v-1", "code": "V1", "name": "PT Sayur", "active": True, "deleted_at": None})
        await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung", "unit_default": "kg", "active": True,
                                   "deleted_at": None})
        po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
            {"item_id": "i-1", "item_name": "Tepung", "unit": "kg", "qty": 10, "unit_cost": 12_000}]}, user=A)
        await ps.send_po(po["id"], user=A)
        body = {"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1",
                "lines": [{"po_line_index": 0, "item_id": "i-1", "qty_received": 4}]}
        rs = [await call(app, "POST", "/api/procurement/grs", body, key="k-gr") for _ in range(2)]
        return rs, await db.goods_receipts.count_documents({"po_id": po["id"]}), \
            await db.ap_ledgers.count_documents({"vendor_id": "v-1"})

    rs, grs, aps = run(go())
    assert [r.status_code for r in rs] == [200, 200], rs[0].text[:300]
    assert rs[1].headers.get(idempotency.REPLAY_HEADER) == "true" and grs == 1 and aps == 1


def test_l09_same_key_different_body_rejected(app, db):
    """Kunci sama dengan isi berbeda → 422 IDEMPOTENCY_KEY_REUSED, tanpa efek kedua."""
    async def go():
        ctx = await _base(db)
        r1 = await call(app, "POST", "/api/finance/journals/manual", _je_body(ctx["coa"]), key="k-beda")
        r2 = await call(app, "POST", "/api/finance/journals/manual", _je_body(ctx["coa"], 1_000), key="k-beda")
        r3 = await call(app, "POST", "/api/finance/payments", {"payee_type": "other"}, key="k-beda")  # path lain
        return r1, r2, r3, await db.journal_entries.count_documents({"description": "Koreksi idem"})

    r1, r2, r3, n = run(go())
    assert r1.status_code == 200
    assert (r2.status_code, _code(r2)) == (422, "IDEMPOTENCY_KEY_REUSED")
    assert (r3.status_code, _code(r3)) == (422, "IDEMPOTENCY_KEY_REUSED")
    assert n == 1


def test_l09_parallel_same_key_one_wins(app, db, monkeypatch):
    """Permintaan bersamaan dengan kunci sama → satu dijalankan, sisanya 409 IDEMPOTENCY_IN_PROGRESS (klaim atomik)."""
    async def go():
        ctx = await _base(db)
        body = _je_body(ctx["coa"], memo="Paralel idem")
        yield_db_ops(monkeypatch)
        rs = await asyncio.gather(*(call(app, "POST", "/api/finance/journals/manual", body, key="k-par")
                                    for _ in range(4)))
        return rs, await db.journal_entries.count_documents({"description": "Paralel idem"})

    rs, n = run(go())
    codes = sorted((r.status_code, _code(r)) for r in rs)
    assert n == 1
    assert [c for c in codes if c[0] == 200] and all(c in ((200, ""), (409, "IDEMPOTENCY_IN_PROGRESS")) for c in codes)
    assert sum(1 for c in codes if c[0] == 409) >= 1


def test_l09_server_error_is_not_locked(app, db, monkeypatch):
    """5xx (galat tak tertangani) melepas kunci → ulangan dengan kunci sama dijalankan normal, tetap 1 jurnal."""
    from services._finance import journals

    async def go():
        ctx = await _base(db)
        body = _je_body(ctx["coa"], memo="Gagal dulu idem")
        real = journals.post_manual_journal
        calls = {"n": 0}

        async def flaky(payload, *, user, **kw):   # kw: sod=True dari route (P3 / L-42)
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("koneksi DB putus")
            return await real(payload, user=user, **kw)
        monkeypatch.setattr(journals, "post_manual_journal", flaky)
        from services import finance_service
        monkeypatch.setattr(finance_service, "post_manual_journal", flaky, raising=False)
        r1 = await call(app, "POST", "/api/finance/journals/manual", body, key="k-5xx")
        rec_after_fail = await db.idempotency_keys.find_one({"_id": idempotency.http_record_id(A["id"], "k-5xx")})
        r2 = await call(app, "POST", "/api/finance/journals/manual", body, key="k-5xx")
        r3 = await call(app, "POST", "/api/finance/journals/manual", body, key="k-5xx")
        return r1, rec_after_fail, r2, r3, await db.journal_entries.count_documents({"description": "Gagal dulu idem"})

    r1, rec, r2, r3, n = run(go())
    assert r1.status_code == 500 and rec is None
    assert r2.status_code == 200 and idempotency.REPLAY_HEADER not in r2.headers
    assert r3.status_code == 200 and r3.headers.get(idempotency.REPLAY_HEADER) == "true"
    assert n == 1


def test_l09_client_error_does_not_lock_key(app, db):
    """4xx (validasi) tidak mengunci: form diperbaiki lalu dikirim ulang dengan kunci yang sama (kunci per form) →
    dijalankan, bukan 422 KEY_REUSED."""
    async def go():
        ctx = await _base(db)
        bad = {**_je_body(ctx["coa"]), "lines": [{"coa_id": ctx["coa"]["5101"], "dr": 10, "cr": 0}]}
        r1 = await call(app, "POST", "/api/finance/journals/manual", bad, key="k-form")
        r2 = await call(app, "POST", "/api/finance/journals/manual", _je_body(ctx["coa"]), key="k-form")
        return r1, r2

    r1, r2 = run(go())
    assert 400 <= r1.status_code < 500 and r2.status_code == 200   # 422 model body (P1-10) atau 400 service


def test_l09_same_key_other_user_is_independent(app, db):
    async def go():
        ctx = await _base(db)
        body = _je_body(ctx["coa"], memo="Dua orang idem")
        await call(app, "POST", "/api/finance/journals/manual", body, key="k-sama", user=A)
        r = await call(app, "POST", "/api/finance/journals/manual", body, key="k-sama", user=B)
        return r, await db.journal_entries.count_documents({"description": "Dua orang idem"})

    r, n = run(go())
    assert r.status_code == 200 and idempotency.REPLAY_HEADER not in r.headers and n == 2


def test_l09_replay_requires_live_session(app, db):
    """Respons tersimpan tidak diputar ulang untuk token yang sudah dicabut (S-15) — dan handler tidak dijalankan."""
    async def go():
        ctx = await _base(db)
        body = _je_body(ctx["coa"], memo="Sesi idem")
        await call(app, "POST", "/api/finance/journals/manual", body, key="k-sesi")
        await db.users.update_one({"id": A["id"]}, {"$set": {"token_version": 1}})
        r = await call(app, "POST", "/api/finance/journals/manual", body, key="k-sesi", tv=0)
        return r, await db.journal_entries.count_documents({"description": "Sesi idem"})

    r, n = run(go())
    assert r.status_code == 401 and n == 1


def test_l09_stale_processing_claim_is_taken_over(app, db):
    """Klaim "processing" yang macet (proses mati) melewati lease → diambil alih atomik, bukan 409 selamanya."""
    async def go():
        ctx = await _base(db)
        body = _je_body(ctx["coa"], memo="Macet idem")
        rid = idempotency.http_record_id(A["id"], "k-macet")
        fp = idempotency.http_fingerprint("POST", "/api/finance/journals/manual", b"", "application/json",
                                          json.dumps(body).encode())
        stale = {"_id": rid, "id": rid, "kind": "http", "user_id": A["id"], "fingerprint": fp, "status": "processing",
                 "attempt": "lama", "lease_until": "2026-01-01T00:00:00+00:00", "created_at": "2026-12-12T00:00:00+00:00"}
        await db.idempotency_keys.insert_one(stale)
        r = await call(app, "POST", "/api/finance/journals/manual", body, key="k-macet")
        await db.idempotency_keys.update_one({"_id": rid}, {"$set": {"status": "processing", "attempt": "baru",
                                                                     "lease_until": "2999-01-01T00:00:00+00:00"}})
        busy = await call(app, "POST", "/api/finance/journals/manual", body, key="k-macet")
        return r, busy

    r, busy = run(go())
    assert r.status_code == 200
    assert (busy.status_code, _code(busy)) == (409, "IDEMPOTENCY_IN_PROGRESS")


def test_l09_invalid_key_rejected(app, db):
    async def go():
        await _users(db, A)
        return await call(app, "POST", "/api/finance/journals/manual", {}, key="x" * 201)

    r = run(go())
    assert (r.status_code, _code(r)) == (400, "IDEMPOTENCY_KEY_INVALID")


# ───────────────────────────── agen AI & bot WA ─────────────────────────────

def test_r1_04_ai_action_key_is_honoured_on_retry(app, db, monkeypatch):
    """R1-04 / De2: usulan AI yang disetujui (layar maupun bot WA → `actions.approve`) berjalan dengan kunci tetap per
    usulan. Eksekusi ulang dengan kunci itu (retry transport) → respons tersimpan, tidak ada jurnal kedua."""
    from core.config import settings
    from services.ai.agent import actions, catalog, executor
    monkeypatch.setattr(settings, "feature_ai_enabled", False)
    op = next(o for o in catalog.catalog() if o.method == "POST" and o.path == "/api/finance/journals/manual")

    async def go():
        ctx = await _base(db)
        body = _je_body(ctx["coa"], memo="Usulan AI idem")
        out = await actions.propose(user=A, session_id="s", run_id="r", summary="uji",
                                    items=[{"op_id": op.id, "title": "Jurnal", "body": body}])
        a = await actions.approve(out["actions"][0]["id"], user=A)
        stored = await db.ai_actions.find_one({"id": a["id"]})
        again = await executor.call(op, A, body=body, idempotency_key=stored["idempotency_key"])
        return a, again, await db.journal_entries.count_documents({"description": "Usulan AI idem"})

    a, again, n = run(go())
    assert a["status"] == "done" and again["status"] == 200 and n == 1


def test_r1_04_agent_without_key_on_money_route_is_rejected(app, db, monkeypatch):
    """IDEMPOTENCY_REQUIRED=ai (bawaan): token agen AI tanpa kunci ke route uang → 400; klien web lama tetap dilayani
    (dicatat); `all` mewajibkan semua klien; `off` hanya mencatat."""
    async def go():
        ctx = await _base(db)
        body = _je_body(ctx["coa"], memo="Tanpa kunci idem")
        ai = await call(app, "POST", "/api/finance/journals/manual", body, agent=True)
        web = await call(app, "POST", "/api/finance/journals/manual", body)
        monkeypatch.setenv("IDEMPOTENCY_REQUIRED", "all")
        web_all = await call(app, "POST", "/api/finance/journals/manual", body)
        monkeypatch.setenv("IDEMPOTENCY_REQUIRED", "off")
        ai_off = await call(app, "POST", "/api/finance/journals/manual", body, agent=True)
        non_money = await call(app, "POST", "/api/notifications/mark-all-read", {}, agent=True)
        return ai, web, web_all, ai_off, non_money

    ai, web, web_all, ai_off, non_money = run(go())
    assert (ai.status_code, _code(ai)) == (400, "IDEMPOTENCY_KEY_REQUIRED")
    assert web.status_code == 200
    assert (web_all.status_code, _code(web_all)) == (400, "IDEMPOTENCY_KEY_REQUIRED")
    assert ai_off.status_code == 200
    assert non_money.status_code < 500 and _code(non_money) != "IDEMPOTENCY_KEY_REQUIRED"


def test_executor_always_sends_key_for_writes(app, db, monkeypatch):
    """Panggilan tulis agen tanpa kunci eksplisit tetap membawa kunci sekali pakai (tidak ditolak middleware)."""
    from services.ai.agent import catalog, executor
    op = next(o for o in catalog.catalog() if o.method == "POST" and o.path == "/api/finance/journals/manual")

    async def go():
        ctx = await _base(db)
        res = await executor.call(op, A, body=_je_body(ctx["coa"], memo="Eksekutor idem"))
        return res, await db.idempotency_keys.count_documents({"kind": "http", "via": "ai_agent"})

    res, n = run(go())
    assert res["status"] == 200 and n == 1


# ───────────────────────────── perilaku middleware (app mini) ─────────────────────────────

def _mini(counter: dict, *, cookie: bool = False, media: str = "application/json"):
    from starlette.applications import Starlette
    from starlette.responses import Response
    from starlette.routing import Route

    async def handler(request):
        counter["n"] = counter.get("n", 0) + 1
        await request.body()
        r = Response(json.dumps({"n": counter["n"]}), media_type=media)
        if cookie:
            r.set_cookie("sesi", "rahasia")
        return r
    return idempotency.IdempotencyMiddleware(Starlette(routes=[Route("/api/{p:path}", handler, methods=["POST"])]))


def test_non_storable_response_is_locked_not_rerun(db):
    """Respons ber-Set-Cookie/berkas tidak disimpan, tetapi kunci tetap terkunci: ulangan → 409 REPLAY_UNAVAILABLE
    (handler tidak dijalankan dua kali)."""
    counter: dict = {}

    async def go():
        await _users(db, A)
        app = _mini(counter, cookie=True)
        r1 = await call(app, "POST", "/api/x", {"a": 1}, key="k-cookie")
        r2 = await call(app, "POST", "/api/x", {"a": 1}, key="k-cookie")
        rec = await db.idempotency_keys.find_one({"_id": idempotency.http_record_id(A["id"], "k-cookie")})
        return r1, r2, rec

    r1, r2, rec = run(go())
    assert r1.status_code == 200 and counter["n"] == 1
    assert (r2.status_code, _code(r2)) == (409, "IDEMPOTENCY_REPLAY_UNAVAILABLE")
    assert rec["response"]["stored"] is False and rec["response"]["body"] is None


def test_record_shape_and_no_raw_key_stored(db):
    """Catatan berisi pengguna, metode, path, sidik isi + respons; kunci mentah tidak disimpan."""
    counter: dict = {}

    async def go():
        await _users(db, A)
        await call(_mini(counter), "POST", "/api/finance/x", {"a": 1}, key="k-bentuk-rahasia")
        return await db.idempotency_keys.find_one({"kind": "http"})

    rec = run(go())
    assert rec["user_id"] == A["id"] and rec["method"] == "POST" and rec["path"] == "/api/finance/x"
    assert rec["status"] == "done" and rec["response"]["status"] == 200 and json.loads(rec["response"]["body"]) == {"n": 1}
    assert len(rec["fingerprint"]) == 64 and "k-bentuk-rahasia" not in json.dumps(rec, default=str)
    assert rec["created_at"] and rec["created_at"][:4].isdigit()


def test_fingerprint_canonical_json_and_multipart_boundary():
    a = idempotency.http_fingerprint("POST", "/api/x", b"b=2&a=1", "application/json", b'{"x": 1, "y": [1, 2]}')
    b = idempotency.http_fingerprint("POST", "/api/x", b"a=1&b=2", "application/json; charset=utf-8",
                                     b'{"y":[1,2],"x":1}')
    assert a == b
    assert a != idempotency.http_fingerprint("POST", "/api/x", b"a=1&b=2", "application/json", b'{"x": 2, "y": [1, 2]}')
    assert a != idempotency.http_fingerprint("PUT", "/api/x", b"a=1&b=2", "application/json", b'{"x": 1, "y": [1, 2]}')
    body = b'--AbC\r\nContent-Disposition: form-data; name="f"\r\n\r\nisi\r\n--AbC--\r\n'
    other = body.replace(b"AbC", b"ZzZ9")
    assert idempotency.http_fingerprint("POST", "/api/u", b"", "multipart/form-data; boundary=AbC", body) == \
        idempotency.http_fingerprint("POST", "/api/u", b"", "multipart/form-data; boundary=ZzZ9", other)


def test_retention_registered_at_least_24h():
    """Kunci dipangkas job `data_retention` dari registri (bukan TTL sendiri); umur ≥ 24 jam (Stripe/IETF)."""
    from core.collections import RETENTION, get as coll_get
    pol = RETENTION["idempotency_keys"]
    assert pol.action == "delete" and pol.age_field == "created_at"
    assert pol.days_from == "fixed" and pol.days >= 1
    assert coll_get("idempotency_keys") is not None


# ───────────────────────────── daftar route uang ─────────────────────────────

def _mutations(app) -> set:
    out = set()
    for r in app.routes:
        if isinstance(r, APIRoute):
            out.update((m, r.path) for m in r.methods - {"GET", "HEAD", "OPTIONS"})
    return out


def test_money_route_list_is_complete_and_current(app):
    """Setiap route mutasi di domain uang terklasifikasi (MONEY_ROUTES atau NOT_MONEY beralasan); tidak ada entri basi;
    tidak ada route uang yang dianggap 'baca' oleh agen (tanpa kunci)."""
    from services.ai.agent import catalog
    routes = _mutations(app)
    money = {(m, t) for m, t, _d in money_routes.MONEY_ROUTES}
    assert len(money) == len(money_routes.MONEY_ROUTES), "entri ganda di MONEY_ROUTES"
    assert not money - routes, f"MONEY_ROUTES basi: {sorted(money - routes)}"
    assert not set(money_routes.NOT_MONEY) - routes, f"NOT_MONEY basi: {sorted(set(money_routes.NOT_MONEY) - routes)}"
    assert not money & set(money_routes.NOT_MONEY)
    unclassified = sorted(r for r in routes if r[1].startswith(money_routes.MONEY_PREFIXES)
                          and r not in money and r not in money_routes.NOT_MONEY)
    assert not unclassified, f"route mutasi baru di domain uang belum diklasifikasikan: {unclassified}"
    assert all(reason.strip() for reason in money_routes.NOT_MONEY.values())
    assert not {t for _m, t in money} & catalog.READ_LIKE_POSTS
    for m, t, _d in money_routes.MONEY_ROUTES:
        assert money_routes.match(m, _concrete(t)) == (t, _d)
    assert money_routes.match("GET", "/api/finance/payments") is None
    assert money_routes.match("POST", "/api/ar/invoices/abc/pdf") is None


def test_frontend_money_routes_in_sync():
    """`frontend/src/lib/moneyRoutes.generated.js` = keluaran `scripts/gen_money_routes.py` (lib/api.js memakainya)."""
    path = REPO / "frontend" / "src" / "lib" / "moneyRoutes.generated.js"
    if not path.exists():
        pytest.skip("checkout tanpa frontend")
    assert path.read_text(encoding="utf-8") == money_routes.js_module(), \
        "moneyRoutes.generated.js basi — jalankan: python3 scripts/gen_money_routes.py"


_PARAM_VALUES = {"period": "2026-11", "code": "VCR-TIDAK-ADA"}


def _concrete(template: str) -> str:
    import re
    return re.sub(r"\{([^}/]+)\}", lambda m: _PARAM_VALUES.get(m.group(1), "00000000-0000-4000-8000-00000000dead"),
                  template)


@pytest.mark.parametrize("method,template", [(m, t) for m, t, _d in money_routes.MONEY_ROUTES],
                         ids=[f"{m} {t}" for m, t, _d in money_routes.MONEY_ROUTES])
def test_every_money_route_supports_key(app, db, monkeypatch, method, template):
    """Tiap route uang (handler asli): agen tanpa kunci → 400 REQUIRED; dengan kunci → tidak 5xx; ulangan identik →
    sukses diputar ulang (tanpa menjalankan ulang) atau galat 4xx diulang normal; isi beda setelah sukses → 422."""
    from core.config import settings
    monkeypatch.setattr(settings, "feature_ai_enabled", False)
    user = _user("r" + uuid.uuid4().hex[:8])
    path = _concrete(template)
    body = None if method == "DELETE" else {}
    other = None if method == "DELETE" else {"catatan": "isi lain"}

    async def go():
        await _users(db, user)
        r0 = await call(app, method, path, body, user=user, agent=True)
        r1 = await call(app, method, path, body, key="k-rute", user=user)
        r2 = await call(app, method, path, body, key="k-rute", user=user)
        r3 = await call(app, method, path + ("?beda=1" if method == "DELETE" else ""), other, key="k-rute", user=user)
        return r0, r1, r2, r3

    r0, r1, r2, r3 = run(go())
    assert (r0.status_code, _code(r0)) == (400, "IDEMPOTENCY_KEY_REQUIRED"), r0.text[:300]
    assert r1.status_code < 500, r1.text[:300]
    assert r2.status_code == r1.status_code
    if r1.status_code < 400:
        assert r2.headers.get(idempotency.REPLAY_HEADER) == "true" and r2.content == r1.content
        assert (r3.status_code, _code(r3)) == (422, "IDEMPOTENCY_KEY_REUSED")
    else:
        assert idempotency.REPLAY_HEADER not in r2.headers
