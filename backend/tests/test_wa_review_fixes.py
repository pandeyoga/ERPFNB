"""Regresi tinjauan bot WhatsApp Asisten AI (Des 2026).

1. Nomor usulan mengacu daftar yang ditampilkan: "SETUJUI 2" tidak pernah bergeser ke usulan lain.
2. Batas Rp10 jt fail-closed: nominal yang tidak bisa dipastikan hanya lewat aplikasi (`services/wa_bot/limits.py`).
9. PIN & kode tautan tidak pernah tersimpan polos (log pesan, percakapan agen), termasuk data lama (migrasi).
10/18. Webhook: token/tanda tangan non-ASCII → 403 (dulu 500), body raksasa → 413, kiriman ulang basi/ganda tidak diproses.
"""
from __future__ import annotations

import asyncio
import json
import time
import types
from datetime import timedelta

import httpx
import pytest

from tests.inprocess_api import app, client, make_user, run
from tests.race import race, yield_db_ops
from tests.test_wa_meta_webhook import SECRET, USER, env, meta_payload, settle, sign, text_msg  # noqa: F401 (env = fixture)

PIN = "135790"
SMALL = {"method": "POST", "path_template": "/api/procurement/pos", "body": {"lines": [{"qty": 1, "unit_cost": 50_000}]}}


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    """Jeda antar-pesan WhatsApp tidak perlu ditunggu di tes."""
    from services.wa_bot import service as wa
    monkeypatch.setattr(wa, "asyncio", types.SimpleNamespace(create_task=asyncio.create_task, sleep=lambda _s: asyncio.sleep(0)))


def raw_client():
    """Galat server tampil sebagai 500 (bukan dilempar ke tes)."""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app(), raise_app_exceptions=False), base_url="http://x")


async def say(env, text, mid=None, *, at=None):
    from services.wa_bot import service as wa
    m = text_msg(text, mid or f"m-{time.monotonic_ns()}")
    if at is not None:
        m["timestamp"] = str(int(at))
    n = len(env.sent)
    await wa.handle_meta_webhook(meta_payload([m]))
    await settle()
    return "\n".join(t for _, t in env.sent[n:])


async def link(env, *, pin=True, session="s1"):
    from services.wa_bot import service as wa
    code = (await wa.start_link(USER))["code"]
    await say(env, f"LINK {code}")
    if pin:
        await wa.set_pin(USER, PIN)
        await say(env, f"PIN {PIN}")
    await env.db.wa_links.update_one({"status": "active"}, {"$set": {"session_id": session}})
    return code


def act(i, title, **kw):
    return {"id": i, "batch_id": "b", "session_id": "s1", "user_id": USER["id"], "status": "pending", "title": title,
            "risk": "sedang", "created_at": i, "path_params": {}, **SMALL, **kw}


async def show(env):
    """Bot mengirim jawaban agen yang berisi usulan → daftar usulan yang menunggu ikut dikirim."""
    from services.wa_bot import service as wa
    ln = await env.db.wa_links.find_one({"status": "active"}, {"_id": 0})
    rid, n = f"r-{time.monotonic_ns()}", len(env.sent)
    ui = [{"type": "action", "action_id": a["id"]} async for a in env.db.ai_actions.find({"status": "pending"})]
    await env.db.ai_runs.insert_one({"id": rid, "session_id": "s1", "user_id": USER["id"], "status": "done", "steps": [],
                                     "answer": {"text": "", "ui": ui}})
    await wa._deliver_run(ln, await wa._load_user(USER["id"]), ln["jid"], rid)
    return "\n".join(t for _, t in env.sent[n:])


@pytest.fixture()
def approved(env, monkeypatch):
    """Aksi yang benar-benar dijalankan (executor tiruan; klaim & status memakai kode asli)."""
    from services.ai.agent import actions, runtime
    done = []

    async def ap(aid, user, body=None):
        a = await env.db.ai_actions.find_one_and_update({"id": aid, "status": "pending"}, {"$set": {"status": "done"}})
        if not a:
            return {"id": aid, "status": "done", "batch_id": "b", "already_decided": True}
        done.append(aid)
        return {"id": aid, "status": "done", "batch_id": "b"}

    async def cont(a, u):
        return None
    monkeypatch.setattr(actions, "approve", ap)
    monkeypatch.setattr(runtime, "continue_after_decisions", cont)
    return done


# ───────────────────────────── 1. nomor usulan ─────────────────────────────

def test_nomor_tetap_setelah_usulan_lain_diputuskan(env, approved):
    async def go():
        await link(env)
        await env.db.ai_actions.insert_many([act("a1", "PO daging"), act("a2", "PO sayur"), act("a3", "Hapus supplier X")])
        out = await show(env)
        assert "1. PO daging" in out and "2. PO sayur" in out and "3. Hapus supplier X" in out
        assert "✅ 1. PO daging" in await say(env, "SETUJUI 1")
        assert "✅ 2. PO sayur" in await say(env, "SETUJUI 2")          # dulu: nomor bergeser → "Hapus supplier X" jalan
        assert approved == ["a1", "a2"]
        out = await say(env, "SETUJUI 1")                               # sudah diproses → tidak menjalankan apa pun
        assert "sudah diproses" in out and "3" in out and approved == ["a1", "a2"]
        assert "tidak ada di daftar" in await say(env, "SETUJUI 9") and approved == ["a1", "a2"]
        await say(env, "TOLAK 3")
        assert (await env.db.ai_actions.find_one({"id": "a3"}))["status"] == "rejected"
        assert "sudah diproses" in await say(env, "SETUJUI SEMUA") and approved == ["a1", "a2"]
    run(go())


def test_belum_ada_daftar_tidak_menebak(env, approved):
    async def go():
        await link(env)
        await env.db.ai_actions.insert_many([act("a1", "PO daging"), act("a2", "PO sayur")])
        out = await say(env, "SETUJUI 1")                               # pengguna belum pernah melihat nomor apa pun
        assert approved == [] and "1. PO daging" in out and "2. PO sayur" in out
        await say(env, "SETUJUI 1")
        assert approved == ["a1"]
    run(go())


def test_usulan_baru_di_antara_dua_balasan(env, approved):
    async def go():
        await link(env)
        await env.db.ai_actions.insert_many([act("a2", "PO daging"), act("a3", "PO sayur")])
        await show(env)
        # usulan baru yang urutannya PALING ATAS (created_at terkecil) masuk dari aplikasi, belum pernah ditampilkan
        await env.db.ai_actions.insert_one(act("a1", "Bayar vendor Z"))
        out = await say(env, "SETUJUI SEMUA")
        assert approved == ["a2", "a3"]                                 # yang belum ditampilkan tidak ikut disetujui
        assert "3. Bayar vendor Z" in out                               # lalu ditampilkan dengan nomor baru
        assert "sudah diproses" in await say(env, "SETUJUI 1") and approved == ["a2", "a3"]
        await say(env, "SETUJUI 3")
        assert approved == ["a2", "a3", "a1"]
    run(go())


def test_balasan_dikirim_sebelum_daftar_baru_tampil(env, approved):
    async def go():
        await link(env)
        await env.db.ai_actions.insert_one(act("a1", "PO daging"))
        await show(env)
        await env.db.ai_actions.insert_one(act("a2", "Bayar vendor Z"))
        await env.db.wa_links.update_one({"status": "active"}, {"$set": {"shown_actions.items.0.at": "2026-01-01T00:00:00+00:00"}})
        await show(env)                                                 # daftar baru (1, 2) sudah dikirim …
        await say(env, "SETUJUI SEMUA", at=time.time() - 60)            # … tetapi balasan ini ditulis semenit sebelumnya
        assert approved == ["a1"]
        await say(env, "SETUJUI SEMUA")
        assert approved == ["a1", "a2"]
    run(go())


def test_dua_pesan_bersamaan(env, monkeypatch):
    """`actions.approve` asli: dua "SETUJUI 1" serentak → satu eksekusi, usulan lain tidak tersentuh."""
    from services.ai import client as ai
    from services.ai.agent import catalog, executor, runtime
    from services.wa_bot import service as wa
    ran = []

    async def call(op, user, **kw):
        ran.append(kw["idempotency_key"])
        return {"status": 200, "data": {"id": "x"}}

    async def cont(a, u):
        return None

    async def policy(user):
        return {"enabled": True, "write_actions_enabled": True, "version": 0}
    monkeypatch.setattr(executor, "call", call)
    monkeypatch.setattr(runtime, "continue_after_decisions", cont)
    monkeypatch.setattr(ai, "effective_policy", policy)
    monkeypatch.setattr(catalog, "get", lambda op_id: object())

    async def go():
        await link(env)
        await env.db.ai_actions.insert_many([act(f"a{i}", f"PO {i}", op_id="x", idempotency_key=f"k{i}", query={}) for i in (1, 2, 3)])
        await show(env)
        yield_db_ops(monkeypatch)
        await race(wa.handle_meta_webhook(meta_payload([text_msg("SETUJUI 1", "d1")])),
                   wa.handle_meta_webhook(meta_payload([text_msg("SETUJUI 1", "d2")])))
        await settle()
        assert ran == ["k1"]
        await race(wa.handle_meta_webhook(meta_payload([text_msg("SETUJUI 2", "d3")])),
                   wa.handle_meta_webhook(meta_payload([text_msg("SETUJUI SEMUA", "d4")])))
        await settle()
        assert sorted(ran) == ["k1", "k2", "k3"]
    run(go())


def test_dua_daftar_bersamaan_nomor_unik(env, monkeypatch):
    from services.wa_bot import service as wa

    async def go():
        await link(env)
        ln = await env.db.wa_links.find_one({"status": "active"}, {"_id": 0})
        yield_db_ops(monkeypatch)
        ok, err = await race(wa._number(ln["id"], "s1", [act("a1", "A"), act("a2", "B")]),
                             wa._number(ln["id"], "s1", [act("a2", "B"), act("a3", "C")]))
        assert not err and len(ok) == 2
        items = await wa._shown_items(ln["id"], "s1")
        assert sorted(i["no"] for i in items) == [1, 2, 3] and {i["id"] for i in items} == {"a1", "a2", "a3"}
        final = {i["id"]: i["no"] for i in items}
        assert all(final[i["id"]] == i["no"] for shown in ok for i in shown)   # nomor yang sempat dikirim tetap berlaku
    run(go())


def test_percakapan_baru_memulai_nomor_baru(env, approved):
    async def go():
        await link(env)
        await env.db.ai_actions.insert_one(act("a1", "PO daging"))
        await show(env)
        await say(env, "BARU")
        assert "Tidak ada usulan" in await say(env, "SETUJUI 1") and approved == []
    run(go())


# ───────────────────────────── 2. batas Rp10 jt ─────────────────────────────

BIG = [
    ("jurnal dr/cr", "/api/finance/journals/manual", {"lines": [{"coa_id": "x", "dr": 500_000_000, "cr": 0},
                                                                {"coa_id": "y", "dr": 0, "cr": 500_000_000}]}),
    ("jurnal debit/credit", "/api/finance/journals/manual", {"lines": [{"debit": 500_000_000}, {"credit": 500_000_000}]}),
    ("teks angka", "/api/finance/payments", {"amount": "90000000"}),
    ("teks berformat", "/api/finance/payments", {"amount": "Rp 9.000"}),
    ("PO dengan PPN", "/api/procurement/pos", {"lines": [{"qty": 1, "unit_cost": 9_500_000, "tax_rate": 11}]}),
    ("tanpa nominal", "/api/finance/payments", {}),
    ("body bukan objek", "/api/finance/payments", None),
    ("route tak terdaftar", "/api/hr/payroll/run", {"total": 1000}),
]


@pytest.mark.parametrize("nama,path,body", BIG, ids=[b[0] for b in BIG])
def test_nominal_besar_atau_tidak_pasti_hanya_lewat_aplikasi(env, approved, nama, path, body):
    async def go():
        await link(env)
        await env.db.ai_actions.insert_many([act("a1", nama, path_template=path, body=body), act("a2", "PO kecil")])
        assert "· setujui di aplikasi" in await show(env)
        out = await say(env, "SETUJUI SEMUA")
        assert approved == ["a2"] and "aplikasi" in out and nama in out
        assert (await env.db.ai_actions.find_one({"id": "a1"}))["status"] == "pending"
        await say(env, "TOLAK 1")                                       # menolak tidak dibatasi nominal
        assert (await env.db.ai_actions.find_one({"id": "a1"}))["status"] == "rejected"
    run(go())


def test_aksi_atas_dokumen_membaca_nominal_aslinya(env, approved):
    async def go():
        await link(env)
        await env.db.roles.update_one({"id": "r-own"}, {"$set": {"permissions": ["*"]}})
        await env.db.outlets.insert_one({"id": "o1", "name": "Lounge", "status": "active", "deleted_at": None})
        await env.db.users.update_one({"id": USER["id"]}, {"$set": {"outlet_ids": ["o1"]}})
        po = {"outlet_id": "o1", "status": "submitted", "deleted_at": None}
        await env.db.purchase_orders.insert_many([{"id": "kecil", "grand_total": 2_000_000, "grand_total_sen": 200_000_000, **po},
                                                  {"id": "besar", "grand_total": 80_000_000, "grand_total_sen": 8_000_000_000, **po}])
        path = "/api/procurement/pos/{id_}/approve"
        await env.db.ai_actions.insert_many([
            act("a1", "Setujui PO besar", path_template=path, path_params={"id_": "besar"}, body={}),
            act("a2", "Setujui PO kecil", path_template=path, path_params={"id_": "kecil"}, body={}),
            act("a3", "Setujui PO hilang", path_template=path, path_params={"id_": "tidak-ada"}, body={}),
            act("a4", "Persetujuan cepat PO besar", path_template="/api/approvals/quick-action",
                body={"entity_type": "purchase_order", "entity_id": "besar", "action": "approve"}),
            act("a5", "Setujui cuti", path_template="/api/hr/leaves/{leave_id}/approve", path_params={"leave_id": "c1"}, body={}),
        ])
        out = await show(env)
        assert "1. Setujui PO besar — risiko sedang (≈ Rp 80.000.000) · setujui di aplikasi" in out
        assert "2. Setujui PO kecil — risiko sedang (≈ Rp 2.000.000)\n" in out
        await say(env, "SETUJUI SEMUA")
        assert approved == ["a2", "a5"]
    run(go())


def test_tabel_batas_sesuai_katalog():
    """Setiap route yang boleh disetujui lewat WA benar-benar ada sebagai aksi tulis agen; daftar "tanpa nominal" tidak
    boleh memuat route uang (`core/money_routes.py`) dan satu route hanya di satu tabel."""
    import server
    from core.money_routes import MONEY_ROUTES
    from services.ai.agent import catalog
    from services.wa_bot import limits
    catalog.reset()
    ops = {(o.method, o.path): o for o in catalog.catalog(server.app)}
    tables = [set(limits.NO_MONEY), set(limits.BODY_AMOUNT), set(limits.DOC_AMOUNT), {limits.QUICK_ACTION}]
    listed = set().union(*tables)
    assert len(listed) == sum(map(len, tables)), "route terdaftar di dua tabel"
    missing = sorted(k for k in listed if k not in ops or ops[k].kind != "write")
    assert not missing, f"tidak ada di katalog aksi tulis: {missing}"
    assert not {(m, p) for m, p, _ in MONEY_ROUTES} & set(limits.NO_MONEY)
    for (_, path), (_, param) in limits.DOC_AMOUNT.items():
        assert "{" + param + "}" in path


# ───────────────────────────── 9. PIN tidak tersimpan polos ─────────────────────────────

def test_pin_dan_kode_tautan_tidak_tercatat(env, monkeypatch):
    from services.ai.agent import runtime
    asked = []

    async def start(user, **kw):
        asked.append(kw["message"])
        return {"session_id": "s1", "run_id": "r"}

    async def get_run(rid, user):
        return {"status": "done", "answer": {"text": "ok", "ui": []}}

    async def go():
        code = await link(env)
        await env.db.ai_actions.insert_one(act("a1", "PO daging"))
        await show(env)                                                 # bot baru saja meminta PIN …
        monkeypatch.setattr(runtime, "start_run", start)
        monkeypatch.setattr(runtime, "get_run", get_run)
        assert "PIN benar" in await say(env, PIN)                       # … jadi 6 digit polos dikenali sebagai PIN
        for t in (f"PIN: {PIN}", f"pin {PIN} ", f"pin saya {PIN} ya", f"setujui 1 pin {PIN}", PIN):
            await say(env, t)
        texts = [r["text"] async for r in env.db.wa_messages.find({}, {"_id": 0, "text": 1})]
        assert texts and not [t for t in texts if PIN in t or code in t]
        assert not [m for m in asked if m != PIN and PIN in m]          # tidak ikut ke percakapan agen
        assert any(t.startswith("LINK ") for t in texts)                # awalan tetap (hitungan percobaan kode)
    run(go())


def test_migrasi_menyamarkan_pin_lama(env):
    from services.wa_bot.redact import migrate_plaintext_pins

    async def go():
        await env.db.wa_messages.insert_many([
            {"id": "1", "direction": "in", "text": f"PIN {PIN}"}, {"id": "2", "direction": "in", "text": PIN},
            {"id": "3", "direction": "in", "text": "LINK ABCD2345"}, {"id": "4", "direction": "in", "text": "sales 135790 kemarin"},
            {"id": "5", "direction": "out", "text": "Total Rp 135790"}])
        await env.db.ai_sessions.insert_many([
            {"id": "w", "channel": "whatsapp", "user_id": "u", "title": f"pin saya {PIN}",
             "messages": [{"role": "user", "content": [{"type": "text", "text": f"pin saya {PIN}"}]}],
             "display": [{"role": "user", "text": f"pin saya {PIN}"}]}])
        await migrate_plaintext_pins()
        rows = {r["id"]: r["text"] async for r in env.db.wa_messages.find({}, {"_id": 0})}
        assert PIN not in rows["1"] + rows["2"] and "ABCD2345" not in rows["3"]
        assert rows["4"] == "sales 135790 kemarin" and rows["5"] == "Total Rp 135790"      # angka biasa tidak diubah
        assert PIN not in json.dumps(await env.db.ai_sessions.find_one({"id": "w"}, {"_id": 0}), default=str)
    run(go())


def test_migrasi_pin_terpasang_saat_boot():
    import inspect

    import server
    src = inspect.getsource(server)
    assert 'run_migration("wa_pin_redaction", migrate_plaintext_pins, mode=ONCE' in src


# ───────────────────────────── 10 & 18. webhook ─────────────────────────────

def test_token_dan_tanda_tangan_non_ascii_403(env, monkeypatch):
    from core import runtime_config
    monkeypatch.setenv("WHATSAPP_WEBHOOK_SECRET", "abc")
    runtime_config.invalidate()

    async def go():
        async with raw_client() as c:
            r = await c.post("/api/wa/webhook/meta", content=b"{}", headers=[(b"x-hub-signature-256", "sha256=é".encode("latin-1"))])
            assert r.status_code == 403
            q = {"hub.mode": "subscribe", "hub.verify_token": "é", "hub.challenge": "1"}
            assert (await c.get("/api/wa/webhook/meta", params=q)).status_code == 403
            assert (await c.post("/api/wa/webhook", params={"token": "é"}, json={})).status_code == 403
    run(go())


def test_body_raksasa_ditolak_sebelum_tanda_tangan(env, monkeypatch):
    from routers import whatsapp_bot
    from services.wa_bot import service as wa
    hashed = []
    monkeypatch.setattr(wa, "verify_meta_signature", lambda raw, *a: hashed.append(len(raw)) or False)

    async def chunks():                                                 # tanpa Content-Length (chunked)
        for _ in range(whatsapp_bot.META_MAX_BODY // 65536 + 2):
            yield b"x" * 65536

    async def go():
        async with raw_client() as c:
            r = await c.post("/api/wa/webhook/meta", content=b"x" * (whatsapp_bot.META_MAX_BODY + 1))
            assert r.status_code == 413 and r.json()["errors"][0]["code"] == "PAYLOAD_TOO_LARGE"
            assert (await c.post("/api/wa/webhook/meta", content=chunks())).status_code == 413
            assert not hashed
            assert (await c.post("/api/wa/webhook/meta", content=b"x" * 3 * 1024 * 1024)).status_code == 403 and hashed
    run(go())


def _count_processed(monkeypatch):
    from services.wa_bot import service as wa
    n = []

    async def proc(*a, **k):
        n.append(a[4])
    monkeypatch.setattr(wa, "_process", proc)
    return n


def test_replay_meta(env, monkeypatch):
    """Kiriman ulang resmi (Meta mengulang ≤ 7 hari) diterima; salinan lebih tua dari 8 hari & id yang sama ditolak —
    juga sesudah pengguna menghapus datanya."""
    from services.ai import privacy
    n = _count_processed(monkeypatch)

    async def post(c, body, mid, age):
        m = {**text_msg(body, mid), "timestamp": str(int(time.time() - age.total_seconds()))}
        raw = json.dumps(meta_payload([m])).encode()
        r = await c.post("/api/wa/webhook/meta", content=raw, headers={"x-hub-signature-256": sign(raw)})
        assert r.status_code == 200                                     # 200 agar Meta berhenti mengulang
        await settle()

    async def go():
        await link(env, pin=False)
        n.clear()
        async with client() as c:
            await post(c, "tertunda", "t1", timedelta(days=6, hours=23))
            assert n == ["tertunda"]
            await post(c, "basi", "t2", timedelta(days=9))
            assert n == ["tertunda"]
            await post(c, "tertunda", "t1", timedelta(days=6, hours=23))
            assert n == ["tertunda"]
            ln = await env.db.wa_links.find_one({"user_id": USER["id"]}, {"_id": 0})
            await env.db.wa_messages.update_many({"id": "t1"}, {"$set": {"link_id": ln["id"]}})
            await privacy.delete_my_data(USER)
            left = await env.db.wa_messages.find_one({"id": "t1"}, {"_id": 0})
            assert left and not left.get("text") and not left.get("jid") and not left.get("user_id")   # tanpa isi/identitas
            await post(c, "tertunda", "t1", timedelta(days=6, hours=23))
            assert n == ["tertunda"]
    run(go())


def test_perintah_terlambat_tidak_dijalankan(env, approved):
    async def go():
        await link(env)
        await env.db.ai_actions.insert_one(act("a1", "PO daging"))
        await show(env)
        assert "terlambat" in await say(env, "SETUJUI 1", at=time.time() - 3600) and approved == []
    run(go())


def test_kiriman_ganda_serentak_tanpa_galat(env, monkeypatch):
    from services.wa_bot import service as wa
    n = _count_processed(monkeypatch)

    async def go():
        await env.db.wa_messages.create_index("id", unique=True)
        yield_db_ops(monkeypatch)
        ok, err = await race(*[wa.handle_meta_webhook(meta_payload([text_msg("halo", "dup")])) for _ in range(3)])
        await settle()
        assert not err and len(ok) == 3 and len(n) == 1                 # dulu DuplicateKeyError → 500 → Meta mengulang
    run(go())
