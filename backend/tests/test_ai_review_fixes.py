"""Regresi tinjauan kode AI (Des 2026): kebijakan per pengguna, simpan kebijakan, run agen, otomasi, suara.

3. Semua pemanggil Claude membawa `user_id` (batas per pengguna & override peran berlaku) — dijaga pemindai AST.
4/5. Simpan kebijakan berversi (409 bila basi), tombol darurat selalu berhasil, override peran yatim dibuang.
6/7. Persetujuan yang berhasil tidak dilaporkan gagal; satu run per percakapan & satu lanjutan per batch (atomik).
8/11. Jawaban terpotong tidak merusak percakapan; temuan sementara tidak hilang saat batas langkah/galat.
12–14. Notifikasi tertunda tidak dobel, jadwal yang diubah saat run tidak tertimpa, otomasi gagal dikabarkan.
15/16. Usulan `executing` yatim disapu; endpoint suara mematuhi kebijakan peran & batas biaya.
"""
from __future__ import annotations

import ast
import asyncio
import base64
import json
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import anthropic
import pytest

from core.config import settings
from tests.ai_fakes import FakeAnthropic, message_events
from tests.inprocess_api import client, fresh_db, make_user, run
from tests.race import race, yield_db_ops

ADMIN = {"id": "u-admin", "full_name": "Admin"}
BACKEND = Path(__file__).resolve().parents[1]
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()


@pytest.fixture()
def env(monkeypatch):
    db = fresh_db(monkeypatch, "ai_review_fixes")
    monkeypatch.setattr(settings, "feature_ai_enabled", True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    from core import runtime_config
    from services.ai import client as ai
    runtime_config.invalidate()
    monkeypatch.setattr(ai, "_clients", {})
    return db


@pytest.fixture()
def claude(monkeypatch):
    """Model tiruan untuk `ask`/`create`; daftar panggilannya dikembalikan."""
    from services.ai import client as ai
    calls = []

    class Messages:
        async def create(self, **kw):
            calls.append(kw)
            return types.SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5", usage={"input_tokens": 10, "output_tokens": 10},
                                         content=[types.SimpleNamespace(type="text", text='{"vendor_name":"A","total":1000,"gl_code":"5100","summary":"x"}')])
    fake = types.SimpleNamespace(messages=Messages(), beta=types.SimpleNamespace(messages=Messages()))

    async def get_client(key=None):
        return fake
    monkeypatch.setattr(ai, "get_client", get_client)
    return calls


def sdk(monkeypatch, *turns, **kw):
    from services.ai import client as ai
    fake = FakeAnthropic(*turns, **kw)
    monkeypatch.setattr(anthropic, "AsyncAnthropic", fake)
    ai._clients.clear()
    return fake


def text(t):
    return message_events([{"type": "text", "text": t}])


@pytest.fixture()
def cat():
    import server
    from services.ai.agent import catalog, executor
    executor.set_app(server.app)
    catalog.reset()
    catalog.catalog(server.app)
    return catalog


async def agent_user(env, uid="u-a", perms=("ai.agent.use",)):
    from core.security import load_active_user
    await make_user(env, list(perms), uid=uid)
    return await load_active_user(uid)


async def finished(run_id, uid="u-a"):
    from services.ai.agent import runtime
    for _ in range(1500):
        r = await runtime.get_run(run_id, {"id": uid})
        if r["status"] != "running":
            return r
        await asyncio.sleep(0.005)
    raise AssertionError("run menggantung")


# ───────────────────────────── 3. kebijakan per pengguna ─────────────────────────────

CALLS = {"ask", "create", "stream_create"}
# Pemanggil yang memang tanpa pengguna — daftar eksplisit; menambah = keputusan sadar (lewat batas per pengguna).
SYSTEM_CALLERS = {"services/ai/client.py", "services/daily_briefing_service.py"}


def _claude_calls(tree: ast.AST) -> list[ast.Call]:
    """Panggilan `ask/create/stream_create` milik `services.ai.client` (alias modul atau impor langsung, di lingkup mana pun)."""
    modules, funcs = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                if a.name == "client" and (node.module in ("services.ai", "ai") or (node.level and not node.module)):
                    modules.add(a.asname or a.name)
                if (node.module or "").endswith("client") and a.name in CALLS and "http" not in (node.module or ""):
                    funcs.add(a.asname or a.name)
        elif isinstance(node, ast.Import):
            modules.update(a.asname for a in node.names if a.name == "services.ai.client" and a.asname)
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            if (isinstance(f, ast.Attribute) and f.attr in CALLS and isinstance(f.value, ast.Name) and f.value.id in modules) \
                    or (isinstance(f, ast.Name) and f.id in funcs):
                out.append(node)
    return out


def test_semua_pemanggil_claude_membawa_user_id():
    """Pemanggil baru yang lupa `user_id` melewati batas biaya per pengguna & penonaktifan peran — gagal di sini."""
    seen, bad, system = 0, [], set()
    for path in sorted(p for d in ("services", "routers", "core", "scripts") for p in (BACKEND / d).rglob("*.py")):
        rel = path.relative_to(BACKEND).as_posix()
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        for call in _claude_calls(tree):
            seen += 1
            value = next((k.value for k in call.keywords if k.arg == "user_id"), None)
            if value is None or isinstance(value, ast.Constant):
                bad.append(f"{rel}:{call.lineno}")
        if any((isinstance(n, ast.Attribute) and n.attr == "SYSTEM_USER") or (isinstance(n, ast.Name) and n.id == "SYSTEM_USER")
               for n in ast.walk(tree)):
            system.add(rel)
    assert seen >= 15, "pemindai tidak lagi menemukan pemanggil — perbarui _claude_calls"
    assert not bad, f"panggilan Claude tanpa user_id: {bad}"
    assert system == SYSTEM_CALLERS


def test_user_id_wajib_dan_sistem_eksplisit(env, claude):
    from services.ai import client as ai

    async def go():
        for bad in (None, ""):
            with pytest.raises(ValueError):
                await ai.ask(system="s", user="u", feature="t", user_id=bad)
        assert not claude
        await ai.ask(system="s", user="u", feature="t", user_id=ai.SYSTEM_USER)
        await ai.ask(system="s", user="u", feature="t", user_id="u1")
        rows = await env.ai_usage.find({}, {"_id": 0, "user_id": 1}).to_list(9)
        assert [r["user_id"] for r in rows] == [None, "u1"]             # panggilan sistem tidak ditagihkan ke siapa pun
    run(go())


ENDPOINTS = [
    ("/api/ai/extract-receipt", {"image_base64": PNG, "mime_type": "image/png", "use_cache": False}),
    ("/api/ai/categorize", {"description": "beli kentang", "amount": 1000}),
    ("/api/ai/exec-qa", {"question": "berapa penjualan kemarin"}),
]


@pytest.mark.parametrize("path,body", ENDPOINTS, ids=[e[0].rsplit("/", 1)[1] for e in ENDPOINTS])
def test_peran_nonaktif_dan_batas_pengguna_berlaku_di_endpoint_lama(env, claude, path, body):
    from services.ai import client as ai

    async def go():
        hdr = await make_user(env, ["*"], uid="u-x")
        await env.chart_of_accounts.insert_one({"id": "c1", "code": "5100", "name": "Bahan", "type": "expense", "active": True,
                                                "is_postable": True, "deleted_at": None})
        async with client() as c:
            await c.post(path, headers=hdr, json=body)
            assert claude and {u["user_id"] async for u in env.ai_usage.find({})} == {"u-x"}     # biaya tercatat atas namanya
            await ai.update_policy({"role_overrides": [{"role_id": "r-u-x", "enabled": False}]}, user=ADMIN)
            claude.clear()
            await c.post(path, headers=hdr, json=body)
            assert not claude                                            # dulu: tetap memanggil Claude
            await ai.update_policy({"role_overrides": [], "user_monthly_budget_usd": 1}, user=ADMIN)
            await ai.record_usage(feature="agent", user_id="u-x", model="claude-opus-5-5", usage={"output_tokens": 500_000})
            await c.post(path, headers=hdr, json=body)
            assert not claude
    run(go())


# ───────────────────────────── 4 & 5. simpan kebijakan ─────────────────────────────

def test_simpan_basi_409_dan_tidak_menyalakan_ai_lagi(env):
    from services.ai import client as ai

    async def go():
        hdr = await make_user(env, ["ai.agent.admin"], uid="u-adm")
        put = lambda c, body: c.put("/api/ai/policy", headers=hdr, json=body)       # noqa: E731
        async with client() as c:
            seen = (await c.get("/api/ai/policy", headers=hdr)).json()["data"]["version"]
            assert (await put(c, {"enabled": False, "expected_version": seen})).status_code == 200
            r = await put(c, {"alert_pct": 60, "enabled": True, "expected_version": seen})      # tab lain, versi lama
            assert r.status_code == 409 and r.json()["errors"][0]["code"] == "AI_POLICY_STALE"
            r = await put(c, {"alert_pct": 60, "enabled": True})                                # bundel lama tanpa versi
            assert r.status_code == 409 and "muat ulang" in r.json()["errors"][0]["message"]
            p = await ai.get_policy()
            assert p["enabled"] is False and p["alert_pct"] == 80 and p["version"] == seen + 1
            r = await put(c, {"alert_pct": 60, "expected_version": p["version"]})               # hanya field yang berubah
            assert r.status_code == 200 and r.json()["data"]["enabled"] is False
    run(go())


def test_tombol_darurat_selalu_berhasil(env):
    from services.ai import client as ai

    async def go():
        hdr = await make_user(env, ["ai.agent.admin"], uid="u-adm")
        async with client() as c:
            for body in ({"enabled": False, "expected_version": 0},                             # versi basi
                         {"enabled": False, "expected_version": 0, "alert_pct": 55},            # basi + field lain
                         {"enabled": False, "expected_version": None, "quiet_hours": {"start": "25:00"}},
                         {"enabled": False, "alert_pct": 55},                                   # bundel lama: seluruh form
                         {"enabled": False, "expected_version": "kini", "role_overrides": [{"role_id": "tak-ada"}]}):
                p = await ai.update_policy({"enabled": True, "alert_pct": 70, "monthly_budget_usd": 5}, user=ADMIN)
                if body.get("expected_version") == "kini":
                    body = {**body, "expected_version": p["version"]}
                r = await c.put("/api/ai/policy", headers=hdr, json=body)
                assert r.status_code == 200, r.text
                q = await ai.get_policy()
                assert q["enabled"] is False and q["alert_pct"] == 70 and q["role_overrides"] == [], body
        r = await ai.update_policy({"enabled": True}, user=ADMIN)
        r = await ai.update_policy({"enabled": False, "alert_pct": 33}, user=ADMIN, expected_version=r["version"] - 1)
        assert r["ignored_fields"] == ["alert_pct"] and r["alert_pct"] == 70                    # dilaporkan, tidak diam-diam
    run(go())


def test_simpan_bersamaan_tidak_saling_menimpa(env, monkeypatch):
    from services.ai import client as ai

    async def go():
        await ai.update_policy({"alert_pct": 70}, user=ADMIN)
        yield_db_ops(monkeypatch)
        ok, err = await race(ai.update_policy({"enabled": False}, user=ADMIN), ai.update_policy({"alert_pct": 90}, user=ADMIN))
        p = await ai.get_policy()
        assert not err and p["enabled"] is False and p["alert_pct"] == 90 and p["version"] == 3
        ok, err = await race(*[ai.update_policy({"alert_pct": n}, user=ADMIN, expected_version=3) for n in (10, 20)])
        assert len(ok) == 1 and [e.code for e in err] == ["AI_POLICY_STALE"]
        versions = [v["version"] for v in await ai.policy_versions()]
        assert sorted(versions) == [1, 2, 3, 4]                                                 # tiap versi tercatat sekali
    run(go())


def test_override_peran_terhapus_dibuang_saat_simpan(env):
    from services.ai import client as ai

    async def go():
        hdr = await make_user(env, ["*"], uid="u-x")
        async with client() as c:
            r = await c.post("/api/admin/roles", headers=hdr, json={"code": "KASIR_X", "name": "Kasir X", "permissions": []})
            rid = r.json()["data"]["id"]
            p = await ai.update_policy({"role_overrides": [{"role_id": rid, "enabled": False}, {"role_id": "r-u-x", "write_actions_enabled": False}]}, user=ADMIN)
            await env.roles.update_one({"id": rid}, {"$set": {"deleted_at": "2026-12-01T00:00:00+00:00"}})
            form = [{k: o[k] for k in ("role_id", "enabled", "write_actions_enabled")} for o in p["role_overrides"]]
            r = await c.put("/api/ai/policy", headers=hdr, json={"alert_pct": 61, "role_overrides": form, "expected_version": p["version"]})
            assert r.status_code == 200, r.text                                                 # dulu 400 "Peran tidak dikenal"
            assert [o["role_id"] for o in r.json()["data"]["role_overrides"]] == ["r-u-x"]
            v = (await ai.policy_versions())[0]
            assert [d["role_id"] for d in v["dropped_roles"]] == [rid] and set(v["changed"]) == {"alert_pct", "role_overrides"}
            r = await c.put("/api/ai/policy", headers=hdr, json={"role_overrides": [{"role_id": "salah-ketik"}],
                                                                 "expected_version": v["version"]})
            assert r.status_code == 400                                                         # peran baru tetap divalidasi
    run(go())


# ───────────────────────────── 6 & 7. persetujuan & klaim run ─────────────────────────────

async def _actions(env, op, uid, *ids):
    await env.ai_sessions.insert_one({"id": "s1", "user_id": uid, "messages": [], "display": [], "system": "s", "deleted_at": None})
    for i in ids:
        await env.ai_actions.insert_one({
            "id": i, "batch_id": "b1", "session_id": "s1", "run_id": None, "user_id": uid, "op_id": op.id, "method": op.method,
            "path": op.path, "path_params": {}, "query": {}, "body": {}, "original_body": {}, "title": "T", "status": "pending",
            "scope": {}, "idempotency_key": i, "created_at": "1"})


@pytest.fixture()
def exec_ok(monkeypatch):
    from services.ai.agent import executor

    async def call(op, user, **kw):
        return {"status": 200, "data": {"id": "x1"}}
    monkeypatch.setattr(executor, "call", call)


def test_setujui_saat_anggaran_habis_tetap_200(env, cat, exec_ok):
    from services.ai import client as ai

    async def go():
        hdr = await make_user(env, ["*"], uid="u-y")
        await _actions(env, next(o for o in cat.catalog() if o.kind == "write"), "u-y", "a1")
        await ai.update_policy({"user_monthly_budget_usd": 1}, user=ADMIN)
        await ai.record_usage(feature="agent", user_id="u-y", model="claude-opus-5-5", usage={"output_tokens": 100_000})
        async with client() as c:
            r = await c.post("/api/ai/agent/actions/a1/approve", headers=hdr, json={})
        assert r.status_code == 200, r.text                             # dulu 403 padahal aksinya sudah dijalankan
        d = r.json()["data"]
        assert d["followup"] is None and (await env.ai_actions.find_one({"id": "a1"}))["status"] == "done"
        assert (await env.ai_sessions.find_one({"id": "s1"})).get("active_run_id") is None
    run(go())


def test_dua_persetujuan_bersamaan_satu_lanjutan(env, cat, exec_ok, monkeypatch):
    fake = sdk(monkeypatch, *[text(f"J{i}") for i in range(4)], delay=0.002)

    async def go():
        hdr = await make_user(env, ["*"], uid="u-y")
        await _actions(env, next(o for o in cat.catalog() if o.kind == "write"), "u-y", "a1", "a2")
        yield_db_ops(monkeypatch)
        async with client() as c:
            rs = await asyncio.gather(*[c.post(f"/api/ai/agent/actions/{i}/approve", headers=hdr, json={}) for i in ("a1", "a2")])
        assert [r.status_code for r in rs] == [200, 200]
        follow = [f for f in (r.json()["data"]["followup"] for r in rs) if f]
        assert len(follow) == 1
        await finished(follow[0]["run_id"], "u-y")
        assert len(fake.calls) == 1
    run(go())


def test_satu_run_per_percakapan(env, cat, monkeypatch):
    sdk(monkeypatch, *[text(f"Jawaban {i}") for i in range(4)], delay=0.002)
    from core.exceptions import ValidationError
    from services.ai.agent import runtime

    async def go():
        u = await agent_user(env)
        s = await runtime.start_run(u, message="awal")
        await finished(s["run_id"])
        await asyncio.sleep(0.02)
        with monkeypatch.context() as m:
            yield_db_ops(m)
            ok, err = await race(*[runtime.start_run(u, message=f"pertanyaan {x}", session_id=s["session_id"]) for x in "AB"])
            assert len(ok) == 1 and len(err) == 1 and isinstance(err[0], ValidationError)
            await finished(ok[0]["run_id"])
        await asyncio.sleep(0.05)
        s3 = await runtime.start_run(u, message="berikutnya", session_id=s["session_id"])       # klaim dilepas setelah selesai
        await finished(s3["run_id"])
    run(go())


def test_klaim_run_yang_prosesnya_mati_dilepas(env, cat, monkeypatch):
    sdk(monkeypatch, text("OK"))
    from core.exceptions import ValidationError
    from services.ai.agent import runtime
    old = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()

    async def go():
        u = await agent_user(env)
        await env.ai_sessions.insert_one({"id": "s1", "user_id": "u-a", "messages": [], "display": [], "system": "s",
                                          "deleted_at": None, "active_run_id": "mati", "active_run_at": old})
        await env.ai_runs.insert_one({"id": "mati", "session_id": "s1", "user_id": "u-a", "status": "running",
                                      "created_at": old, "heartbeat_at": old, "steps": []})
        s = await runtime.start_run(u, message="halo", session_id="s1")
        await finished(s["run_id"])
        now = datetime.now(timezone.utc).isoformat()
        await env.ai_sessions.update_one({"id": "s1"}, {"$set": {"active_run_id": "baru", "active_run_at": now}})
        with pytest.raises(ValidationError):                             # diklaim proses lain, dokumen run belum tertulis
            await runtime.start_run(u, message="halo", session_id="s1")
    run(go())


# ───────────────────────────── 8 & 11. jawaban terpotong / batas langkah ─────────────────────────────

def _unanswered(messages):
    bad = []
    for i, m in enumerate(messages):
        if m["role"] == "assistant":
            nxt = messages[i + 1]["content"] if i + 1 < len(messages) else []
            got = {b.get("tool_use_id") for b in nxt if isinstance(b, dict) and b.get("type") == "tool_result"}
            bad += [b["id"] for b in m["content"] if b.get("type") == "tool_use" and b["id"] not in got]
            assert m["content"], "pesan asisten kosong ditolak API"
    return bad


@pytest.mark.parametrize("blocks", [
    [{"type": "text", "text": "Saya siapkan usulan."}, {"type": "tool_use", "id": "t1", "name": "propose_actions", "input": {}}],
    [{"type": "tool_use", "id": "t1", "name": "propose_actions", "input": {}}]], ids=["teks+alat", "alat-saja"])
def test_jawaban_terpotong_tidak_merusak_percakapan(env, cat, monkeypatch, blocks):
    fake = sdk(monkeypatch, message_events(blocks, stop_reason="max_tokens"), text("OK"))
    from services.ai.agent import runtime

    async def go():
        u = await agent_user(env)
        s = await runtime.start_run(u, message="buat jurnal 50 baris")
        await finished(s["run_id"])
        await asyncio.sleep(0.02)
        s2 = await runtime.start_run(u, message="lanjutkan", session_id=s["session_id"])
        assert (await finished(s2["run_id"]))["status"] == "done"
        assert _unanswered(fake.calls[1]["messages"]) == []             # API menolak tool_use tanpa tool_result (400)
    run(go())


def test_percakapan_yang_terlanjur_rusak_pulih(env, cat, monkeypatch):
    fake = sdk(monkeypatch, text("OK"))
    from services.ai.agent import runtime

    async def go():
        u = await agent_user(env)
        await env.ai_sessions.insert_one({"id": "s1", "user_id": "u-a", "display": [], "system": "s", "deleted_at": None, "messages": [
            {"role": "user", "content": [{"type": "text", "text": "a"}]},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "ok", "name": "x", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "ok", "content": "1"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "b"}, {"type": "tool_use", "id": "yatim", "name": "x", "input": {}}]}]})
        s = await runtime.start_run(u, message="lanjut", session_id="s1")
        await finished(s["run_id"])
        sent = fake.calls[0]["messages"]
        assert _unanswered(sent) == [] and "ok" in json.dumps(sent)     # pasangan yang utuh tidak dibuang
    run(go())


TEMUAN = "Temuan sementara: penjualan toko Kemang turun 18 persen dibanding minggu lalu karena menu sarapan habis lebih awal."


def _step(i):
    return message_events([{"type": "text", "text": TEMUAN}, {"type": "tool_use", "id": f"t{i}", "name": "app_guide", "input": {"query": "x"}}],
                          stop_reason="tool_use")


@pytest.mark.parametrize("akhir", ["batas langkah", "galat"])
def test_temuan_sementara_tidak_hilang(env, cat, monkeypatch, akhir):
    sdk(monkeypatch, *([_step(i) for i in range(3)] if akhir == "batas langkah" else [_step(0), RuntimeError("putus")]))
    from services.ai import client as ai
    from services.ai.agent import runtime

    async def go():
        u = await agent_user(env)
        await ai.update_policy({"agent_max_steps": 3}, user=ADMIN)
        s = await runtime.start_run(u, message="analisis")
        r = await finished(s["run_id"])
        assert "Temuan sementara" in r["answer"]["text"]
        assert ("batas langkah" if akhir == "batas langkah" else "galat") in r["answer"]["text"]
    run(go())


# ───────────────────────────── 12–14. otomasi & notifikasi ─────────────────────────────

def test_notifikasi_tertunda_tidak_dobel_setelah_proses_mati(env, monkeypatch):
    from core.clock import now_utc
    from services.ai import notify
    sent = []

    async def go():
        await make_user(env, ["*"], uid="u-a")

        async def app(user, msg):
            sent.append("app")
            return True, ""

        async def tele(user, msg):
            if len(sent) < 3 and "mati" not in sent:
                sent.append("mati")
                raise asyncio.CancelledError()                          # deploy di tengah kanal kedua
            sent.append("telegram")
            return True, ""
        monkeypatch.setitem(notify._SENDERS, "app", app)
        monkeypatch.setitem(notify._SENDERS, "telegram", tele)
        await env.ai_notify_queue.insert_one({
            "id": "q", "user_id": "u-a", "status": "queued", "deliver_at": now_utc() - timedelta(minutes=1), "created_at": now_utc(),
            "channels": ["app", "telegram"], "fallback": [], "msg": {"title": "T", "text": "x"}, "attempts": 0})
        for _ in range(3):
            try:
                await notify.flush_due()
            except asyncio.CancelledError:
                pass
            await env.ai_notify_queue.update_one({"id": "q", "status": "sending"}, {"$set": {"claimed_at": now_utc() - timedelta(minutes=11)}})
        q = await env.ai_notify_queue.find_one({"id": "q"})
        assert sent == ["app", "mati", "telegram"]                      # dulu "app" terkirim lagi di tiap percobaan
        assert q["status"] == "sent" and q["result"]["terkirim"] == ["app", "telegram"]
    run(go())


async def _automation(env, **kw):
    from services.ai import automations
    u = await agent_user(env, perms=("*",))
    a = await automations.create({"name": "Pantau", "kind": "kondisi", "schedule": {"freq": "daily", "time": "23:30"},
                                  "condition": {"template": "sales_low", "threshold": 10}, "channels": ["app"], **kw}, u)
    return u, a


def test_jadwal_yang_diubah_saat_run_tidak_tertimpa(env, monkeypatch):
    from services.ai import automations

    async def go():
        u, a = await _automation(env)

        async def slow(_a, _user):
            await automations.update(a["id"], {"schedule": {"freq": "hourly", "time": "00:15"}}, u)
            return False, "aman", 0.0
        monkeypatch.setattr(automations, "_check_condition", slow)
        await automations.run_one(await env.ai_automations.find_one({"id": a["id"]}, {"_id": 0}))
        d = await env.ai_automations.find_one({"id": a["id"]})
        nxt = datetime.fromisoformat(d["next_run_at"])
        assert d["schedule"]["freq"] == "hourly" and nxt - datetime.now(timezone.utc) <= timedelta(hours=1)
    run(go())


def test_otomasi_gagal_dikabarkan_sekali(env, monkeypatch):
    from services.ai import automations

    async def go():
        _, a = await _automation(env)
        load = lambda: env.ai_automations.find_one({"id": a["id"]}, {"_id": 0})     # noqa: E731
        notes = lambda: env.notifications.count_documents({"user_id": "u-a", "title": {"$regex": "gagal"}})     # noqa: E731

        async def boom(_a, _user):
            raise RuntimeError("batas biaya AI Anda tercapai")

        async def fine(_a, _user):
            return False, "aman", 0.0
        monkeypatch.setattr(automations, "_check_condition", boom)
        await automations.run_one(await load())
        n = await env.notifications.find_one({"user_id": "u-a"})
        assert n and "batas biaya" in n["body"] and "Pantau" in n["title"]
        await automations.run_one(await load())
        assert await notes() == 1                                       # rentetan gagal yang sama tidak membanjiri
        monkeypatch.setattr(automations, "_check_condition", fine)
        await automations.run_one(await load())
        monkeypatch.setattr(automations, "_check_condition", boom)
        await automations.run_one(await load())
        assert await notes() == 2
        await automations.run_one({**await load(), "last_status": None}, manual=True)
        assert await notes() == 2                                       # tombol Jalankan sudah menampilkan galatnya
    run(go())


# ───────────────────────────── 15. penyapu usulan aksi ─────────────────────────────

def test_usulan_executing_yatim_disapu(env):
    from core.idempotency import COLLECTION, http_record_id
    from services import claim_sweeper
    from services.ai.agent import actions
    old = "2026-01-01T00:00:00+00:00"

    async def go():
        base = {"status": "executing", "user_id": "u", "session_id": "s", "title": "Buat PO"}
        await env.ai_actions.insert_many([
            {"id": "lama", "batch_id": "b1", "decided_at": old, "idempotency_key": "k1", **base},                     # tanpa claimed_at
            {"id": "selesai", "batch_id": "b2", "claimed_at": old, "idempotency_key": "k2", **base},
            {"id": "jalan", "batch_id": "b3", "claimed_at": old, "idempotency_key": "k3", **base},
            {"id": "baru", "batch_id": "b4", "claimed_at": datetime.now(timezone.utc).isoformat(), "idempotency_key": "k4", **base}])
        lease = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
        await env[COLLECTION].insert_many([{"_id": http_record_id("u", "k2"), "status": "done"},
                                           {"_id": http_record_id("u", "k3"), "status": "running", "lease_until": lease}])
        await claim_sweeper.sweep()
        got = {a["id"]: a async for a in env.ai_actions.find({}, {"_id": 0})}
        assert {i: a["status"] for i, a in got.items()} == {"lama": "failed", "selesai": "done", "jalan": "executing", "baru": "executing"}
        assert "tidak pasti" in got["lama"]["error"] and await actions.batch_settled("b1")
        assert await env.notifications.count_documents({"user_id": "u", "source_id": "lama"}) == 1
    run(go())


# ───────────────────────────── 16. suara ─────────────────────────────

def test_suara_mematuhi_kebijakan_pengguna(env, monkeypatch):
    from core import runtime_config
    from services.ai import client as ai, stt, tts
    monkeypatch.setenv("TTS_API_URL", "http://tts.local/v1/audio/speech")
    monkeypatch.setenv("STT_API_URL", "http://stt.local/v1/audio/transcriptions")
    runtime_config.invalidate()
    used = []

    async def syn(_text):
        used.append("tts")
        return b"abc", "audio/mpeg"

    async def hear(*_a, **_k):
        used.append("stt")
        return "halo"
    monkeypatch.setattr(tts, "synthesize", syn)
    monkeypatch.setattr(stt, "transcribe_strict", hear)

    async def go():
        hdr = await make_user(env, ["ai.agent.use"], uid="u-x")
        async with client() as c:
            async def both():
                r1 = await c.post("/api/ai/agent/voice/speak", headers=hdr, json={"text": "halo"})
                r2 = await c.post("/api/ai/agent/voice/transcribe", headers=hdr, files={"file": ("a.webm", b"x" * 10, "audio/webm")})
                cfg = (await c.get("/api/ai/agent/voice/config", headers=hdr)).json()["data"]
                return r1.status_code, r2.status_code, cfg["enabled"]
            assert await both() == (200, 200, True)
            await ai.update_policy({"role_overrides": [{"role_id": "r-u-x", "enabled": False}]}, user=ADMIN)
            used.clear()
            assert await both() == (403, 403, False)
            await ai.update_policy({"role_overrides": [], "user_monthly_budget_usd": 1}, user=ADMIN)
            await ai.record_usage(feature="agent", user_id="u-x", model="claude-opus-5-5", usage={"output_tokens": 500_000})
            assert await both() == (403, 403, False)
            assert not used
    run(go())
