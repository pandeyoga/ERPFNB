"""Streaming jawaban Asisten AI: `client.stream_create` (gerbang & biaya sama dengan `create`, lewat helper stream SDK
asli di atas event tiruan), draf run di runtime (`agent/live.py`: jawaban final tidak berubah, dokumen tidak
membengkak), fallback penolakan di tengah stream (riwayat aman dikirim ulang), endpoint SSE
`GET /api/ai/agent/runs/{id}/stream` (urutan event, done, header, tanpa gzip, hanya pemilik, lintas worker lewat DB,
detak, klien putus) dan jawaban lanjutan setelah keputusan usulan yang membawa flag suara. Tanpa jaringan (mongomock,
SDK Anthropic tiruan pada lapisan klien)."""
from __future__ import annotations

import ast
import asyncio
import inspect
import json
import textwrap

import anthropic
import pytest

from core.config import settings
from tests.ai_fakes import FakeAnthropic, message_events
from tests.inprocess_api import client, fresh_db, make_user, run

AGENT = "/api/ai/agent"
FINAL = ("Penjualan minggu ini naik 12% dibanding minggu lalu. Toko Kemang menyumbang kenaikan terbesar, "
         "terutama dari menu sarapan.")


@pytest.fixture()
def env(monkeypatch):
    db = fresh_db(monkeypatch, "ai_stream_test")
    monkeypatch.setattr(settings, "feature_ai_enabled", True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    from core import runtime_config
    runtime_config.invalidate()
    from services.ai import client as ai
    monkeypatch.setattr(ai, "_clients", {})
    return db


def _sdk(monkeypatch, fake: FakeAnthropic) -> FakeAnthropic:
    from services.ai import client as ai
    monkeypatch.setattr(anthropic, "AsyncAnthropic", fake)
    ai._clients.clear()                                  # klien SDK di-cache per kunci → pakai tiruan yang baru
    return fake


def _catalog():
    import server
    from services.ai.agent import catalog, executor
    executor.set_app(server.app)
    catalog.reset()
    catalog.catalog(server.app)


async def _wait_run(run_id: str, uid: str) -> dict:
    from services.ai.agent import runtime
    for _ in range(500):
        r = await runtime.get_run(run_id, {"id": uid})
        if r["status"] != "running":
            return r
        await asyncio.sleep(0.01)
    raise AssertionError("run tidak selesai")


def _parse_sse(body: str) -> list[tuple[str, object]]:
    """→ [(nama event | ":" untuk komentar, data JSON | teks komentar)]."""
    out = []
    for raw in body.split("\n\n"):
        if not raw.strip():
            continue
        if raw.startswith(":"):
            out.append((":", raw[1:].strip()))
            continue
        name, data = "message", ""
        for line in raw.split("\n"):
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                data += line[6:]
        out.append((name, json.loads(data)))
    return out


def _apply_text(events) -> str:
    draft = ""
    for name, d in events:
        if name == "text":
            draft = draft[:d["at"]] + d["delta"]
    return draft


# ── client.stream_create ─────────────────────────────────────────────────────────────────────────────────────────

def _called_names(fn) -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    return {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}


def test_stream_create_memanggil_gerbang_yang_sama_dengan_create():
    """Penjaga lintas agen: gerbang (kebijakan, kill switch, anggaran, kunci) & pencatatan yang dipanggil `create()` wajib
    juga dipanggil `stream_create()` — agen memakai jalur streaming, jadi gerbang baru yang hanya ada di `create()`
    akan terlewati. Gagal di sini → panggil fungsi yang sama di `stream_create`."""
    from services.ai import client as ai
    missing = _called_names(ai.create) - _called_names(ai.stream_create)
    assert not missing, f"stream_create belum memanggil: {sorted(missing)}"
    assert {"status", "get_client", "record_usage"} <= _called_names(ai.stream_create)


def test_stream_create_kill_switch_env_dan_kunci(env, monkeypatch):
    from services.ai import client as ai
    fake = _sdk(monkeypatch, FakeAnthropic())
    run(ai.update_policy({"enabled": False}, user={"id": "admin-ai"}))
    with pytest.raises(ai.AIUnavailable) as e:
        run(ai.stream_create(feature="agent", user_id=ai.SYSTEM_USER, messages=[{"role": "user", "content": "halo"}]))
    assert e.value.reason == "ai_disabled_policy"
    run(ai.update_policy({"enabled": True}, user={"id": "admin-ai"}))
    monkeypatch.setattr(settings, "feature_ai_enabled", False)
    with pytest.raises(ai.AIUnavailable) as e:
        run(ai.stream_create(feature="agent", user_id=ai.SYSTEM_USER, messages=[{"role": "user", "content": "halo"}]))
    assert e.value.reason == "ai_disabled_env"
    monkeypatch.setattr(settings, "feature_ai_enabled", True)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    from core import runtime_config
    runtime_config.invalidate()
    with pytest.raises(ai.AIUnavailable) as e:
        run(ai.stream_create(feature="agent", user_id=ai.SYSTEM_USER, messages=[{"role": "user", "content": "halo"}]))
    assert e.value.reason == "no_api_key"
    assert fake.calls == [] and run(env.ai_usage.count_documents({})) == 0


def test_stream_create_teks_mengalir_dan_biaya_dicatat(env, monkeypatch):
    from services.ai import client as ai
    fake = _sdk(monkeypatch, FakeAnthropic(
        message_events([{"type": "text", "text": FINAL}], input_tokens=1000, output_tokens=200),
        message_events([{"type": "text", "text": "Dua."}])))
    got, got_async = [], []

    async def on_async(d):
        got_async.append(d)
    resp = run(ai.stream_create(feature="agent", user_id="u1", on_text=got.append, max_tokens=500,
                                messages=[{"role": "user", "content": "sales?"}]))
    assert "".join(got) == FINAL and len(got) > 3                                   # mengalir per potongan
    assert resp.stop_reason == "end_turn" and ai.text_of(resp) == FINAL             # pesan final = bentuk create()
    run(ai.stream_create(feature="agent", user_id="u1", on_text=on_async, messages=[{"role": "user", "content": "x"}]))
    assert "".join(got_async) == "Dua."
    kw = fake.calls[0]
    assert kw["model"] == ai.DEFAULT_MODEL and kw["fallbacks"] == "default" and ai.FALLBACK_BETA in kw["betas"]
    assert kw["max_tokens"] == 500
    rows = run(env.ai_usage.find({}, {"_id": 0}).sort("ts", 1).to_list(10))
    assert [r["status"] for r in rows] == ["ok", "ok"] and all(r["stream"] is True for r in rows)
    assert rows[0]["feature"] == "agent" and rows[0]["user_id"] == "u1"
    assert rows[0]["input_tokens"] == 1000 and rows[0]["output_tokens"] == 200
    assert rows[0]["cost_usd"] == ai.cost_usd(ai.DEFAULT_MODEL, {"input_tokens": 1000, "output_tokens": 200}) > 0
    assert run(ai.month_usage())["calls"] == 2


def test_stream_create_putus_di_tengah_dan_on_text_gagal(env, monkeypatch):
    """Stream putus → galat diteruskan & dicatat (status error, token input dari pesan sebagian). Galat callback tampilan
    tidak memutus jawaban."""
    from services.ai import client as ai
    _sdk(monkeypatch, FakeAnthropic(message_events([{"type": "text", "text": FINAL}], input_tokens=321),
                                    raise_after=4))
    with pytest.raises(ConnectionError):
        run(ai.stream_create(feature="agent", user_id=ai.SYSTEM_USER, messages=[{"role": "user", "content": "x"}]))
    row = run(env.ai_usage.find_one({}, {"_id": 0}))
    assert row["status"] == "error" and "ConnectionError" in row["error"] and row["input_tokens"] == 321

    _sdk(monkeypatch, FakeAnthropic(message_events([{"type": "text", "text": "Tetap jalan."}])))

    def boom(_):
        raise RuntimeError("UI putus")
    resp = run(ai.stream_create(feature="agent", user_id=ai.SYSTEM_USER, on_text=boom, messages=[{"role": "user", "content": "x"}]))
    assert ai.text_of(resp) == "Tetap jalan."


# ── runtime: draf mengalir, jawaban final tetap ──────────────────────────────────────────────────────────────────

USER = {"id": "u1", "email": "u1@x", "full_name": "Uji", "role_ids": [], "outlet_ids": ["*"],
        "permissions": ["ai.agent.use", "reservations.create"]}


def test_runtime_draf_mengalir_tanpa_mengubah_jawaban_final(env, monkeypatch):
    from services.ai.agent import live, runtime
    _catalog()
    monkeypatch.setattr(live, "PERSIST_S", 0.0)                  # setiap delta disimpan → semua keadaan draf terlihat
    snaps: list[str] = []
    orig = live.LiveRun.persist

    async def spy(self):
        snaps.append(self.text)
        await orig(self)
    monkeypatch.setattr(live.LiveRun, "persist", spy)
    _sdk(monkeypatch, FakeAnthropic(
        message_events([{"type": "text", "text": "Saya cek dulu."},
                        {"type": "tool_use", "id": "tu1", "name": "search_actions",
                         "input": {"query": "sales", "kind": "read"}}], stop_reason="tool_use"),
        message_events([{"type": "text", "text": FINAL}])))

    async def go():
        out = await runtime.start_run(USER, message="sales minggu ini?")
        assert live.get(out["run_id"]) is not None                    # kanal web → draf langsung
        return out, await _wait_run(out["run_id"], "u1")
    out, r = run(go())
    assert r["status"] == "done" and r["answer"]["text"] == FINAL     # jawaban final persis seperti non-streaming
    assert "draft" not in r and live.get(out["run_id"]) is None       # draf dihapus saat selesai
    assert all(e["type"] == "step" for e in r["events"])             # delta tidak di-$push ke events (tidak membengkak)
    s = run(env.ai_sessions.find_one({"id": out["session_id"]}))
    assert s["display"][-1]["text"] == FINAL
    assert [m["role"] for m in s["messages"]] == ["user", "assistant", "user", "assistant"]
    assert s["messages"][1]["content"][1]["type"] == "tool_use"
    assert any(t.startswith("Saya cek") for t in snaps)               # teks pendek sebelum alat sempat tampil …
    i_final = next(i for i, t in enumerate(snaps) if t.startswith("Penjualan"))
    assert i_final > 0 and all(not t.startswith("Saya cek") for t in snaps[i_final:])   # … lalu dibuang
    assert snaps[-1] == FINAL and any(0 < len(t) < len(FINAL) and FINAL.startswith(t) for t in snaps)


def test_runtime_kanal_wa_tanpa_draf(env, monkeypatch):
    from services.ai.agent import live, runtime
    _catalog()
    _sdk(monkeypatch, FakeAnthropic(message_events([{"type": "text", "text": "Halo dari WA."}])))

    async def go():
        out = await runtime.start_run(USER, message="halo", channel="wa")
        assert live.get(out["run_id"]) is None
        return await _wait_run(out["run_id"], "u1")
    assert run(go())["answer"]["text"] == "Halo dari WA."


def test_fallback_di_tengah_stream_riwayat_aman_dikirim_ulang(env, monkeypatch):
    """Model pertama menolak di tengah jawaban → potongan teksnya + blok `fallback` + lanjutan model pengganti. Riwayat
    yang disimpan (dan dikirim ulang ke API) tanpa thinking/tool_use sebelum batas; blok `fallback` memakai nama field
    kabel `from` (bukan `from_`); tool_use model yang menolak tidak dijalankan."""
    from services.ai.agent import runtime, tools
    _catalog()
    ran = []
    orig_run_tool = tools.run_tool

    async def spy_tool(name, args, ctx):
        ran.append(name)
        return await orig_run_tool(name, args, ctx)
    monkeypatch.setattr(tools, "run_tool", spy_tool)
    fb = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-4-8"},
          "trigger": {"type": "refusal", "category": "cyber"}}
    fake = _sdk(monkeypatch, FakeAnthropic(
        message_events([{"type": "thinking", "thinking": "", "signature": "sig-a"},
                        {"type": "text", "text": "Bagian awal jawaban "},
                        {"type": "tool_use", "id": "tu-x", "name": "search_actions", "input": {"query": "x"}},
                        fb,
                        {"type": "text", "text": "dan lanjutannya."}], model="claude-opus-4-8"),
        message_events([{"type": "text", "text": "Jawaban berikutnya."}])))

    async def go():
        out = await runtime.start_run(USER, message="cek keamanan jaringan kasir")
        await _wait_run(out["run_id"], "u1")
        out2 = await runtime.start_run(USER, message="lanjut", session_id=out["session_id"])
        await _wait_run(out2["run_id"], "u1")
        return out
    out = run(go())
    s = run(env.ai_sessions.find_one({"id": out["session_id"]}))
    blocks = s["messages"][1]["content"]
    assert [b["type"] for b in blocks] == ["text", "fallback", "text"]
    assert blocks[1]["from"] == {"model": "claude-opus-5-5"} and "from_" not in blocks[1]
    assert ran == [] and s["display"][1]["text"] == "Bagian awal jawaban dan lanjutannya."
    assert fake.calls[1]["messages"][1]["content"] == blocks            # dikirim ulang apa adanya (append-only)


def test_echo_safe_pasangan_alat_server_dipertahankan():
    from services.ai.agent.runtime import _echo_safe
    head = [{"type": "server_tool_use", "id": "s1", "name": "web_search"},
            {"type": "web_search_tool_result", "tool_use_id": "s1", "content": []},
            {"type": "server_tool_use", "id": "s2", "name": "web_search"},          # tanpa hasil → dibuang
            {"type": "redacted_thinking", "data": "x"}, {"type": "text", "text": "a"}]
    tail = [{"type": "fallback", "from": {"model": "a"}, "to": {"model": "b"}}, {"type": "thinking", "thinking": ""},
            {"type": "tool_use", "id": "t", "name": "x", "input": {}}]
    assert [b.get("id") or b["type"] for b in _echo_safe(head + tail)] == [
        "s1", "web_search_tool_result", "text", "fallback", "thinking", "t"]
    pre = [tail[0], {"type": "text", "text": "x"}]                               # fallback sebelum keluaran: utuh
    assert _echo_safe(pre) == pre and _echo_safe(head) == head


# ── endpoint SSE ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_stream_endpoint_urutan_event_header_dan_done(env, monkeypatch):
    from services.ai.agent import live
    _catalog()
    hdr = run(make_user(env, ["ai.agent.use"], uid="u-sse"))
    monkeypatch.setattr(live, "COALESCE_S", 0.0)
    gate = asyncio.Event()                     # model baru "menulis" setelah klien SSE tersambung
    _sdk(monkeypatch, FakeAnthropic(
        message_events([{"type": "text", "text": "Saya cek dulu."},
                        {"type": "tool_use", "id": "tu1", "name": "search_actions",
                         "input": {"query": "sales", "kind": "read"}}], stop_reason="tool_use"),
        message_events([{"type": "text", "text": FINAL}], chunk=9), delay=0.01, gate=gate))
    orig_sse = live.sse

    async def sse_spy(run_doc, **kw):
        async for chunk in orig_sse(run_doc, **kw):
            yield chunk
            gate.set()
    monkeypatch.setattr(live, "sse", sse_spy)

    async def go():
        async with client() as c:
            r = await c.post(f"{AGENT}/chat", headers=hdr, json={"message": "sales minggu ini?"})
            rid = r.json()["data"]["run_id"]
            s = await c.get(f"{AGENT}/runs/{rid}/stream", headers={**hdr, "Accept-Encoding": "gzip"})
            return rid, s
    rid, s = run(go())
    assert s.status_code == 200 and s.headers["content-type"].startswith("text/event-stream")
    assert s.headers["cache-control"] == "no-cache" and s.headers["x-accel-buffering"] == "no"
    assert "content-encoding" not in s.headers                       # tidak di-gzip (GZip melewati event-stream)
    evs = _parse_sse(s.text)
    assert evs[0] == (":", "stream")
    names = [n for n, _ in evs]
    assert names[-1] == "done" and evs[-1][1] == {"status": "done", "error": None}
    assert names.count("done") == 1 and "error" not in names
    steps = [d for n, d in evs if n == "step"]
    assert steps and steps[0]["i"] == 0 and steps[0]["label"].startswith("Mencari aksi")
    texts = [d for n, d in evs if n == "text"]
    assert len(texts) >= 3                                              # mengalir, bukan sekali di akhir
    assert _apply_text(evs) == FINAL                                     # draf akhir = jawaban final
    assert names.index("step") < max(i for i, n in enumerate(names) if n == "text")
    r = run(_wait_run(rid, "u-sse"))
    assert r["answer"]["text"] == FINAL and "draft" not in r


def test_stream_endpoint_hanya_pemilik_dan_run_dikenal(env, monkeypatch):
    _catalog()
    owner = run(make_user(env, ["ai.agent.use"], uid="u-own"))
    other = run(make_user(env, ["ai.agent.use"], uid="u-lain"))
    noperm = run(make_user(env, ["sales.view"], uid="u-tanpa"))
    _sdk(monkeypatch, FakeAnthropic(message_events([{"type": "text", "text": "Halo."}])))

    async def go():
        async with client() as c:
            rid = (await c.post(f"{AGENT}/chat", headers=owner, json={"message": "halo"})).json()["data"]["run_id"]
            await _wait_run(rid, "u-own")
            return (rid, await c.get(f"{AGENT}/runs/{rid}/stream", headers=other),
                    await c.get(f"{AGENT}/runs/tidak-ada/stream", headers=owner),
                    await c.get(f"{AGENT}/runs/{rid}/stream", headers=noperm),
                    await c.get(f"{AGENT}/runs/{rid}/stream", headers=owner))
    rid, r_other, r_unknown, r_noperm, r_owner = run(go())
    assert r_other.status_code == 404 and r_unknown.status_code == 404      # bukan pemilik = tidak ada
    assert r_noperm.status_code == 403
    evs = _parse_sse(r_owner.text)                                          # run selesai → langsung done
    assert [n for n, _ in evs] == [":", "done"] and evs[-1][1]["status"] == "done"


def test_sse_lintas_worker_dari_db_detak_dan_putus(env, monkeypatch):
    """Run dikerjakan worker lain (tidak ada LiveRun di proses ini): SSE mem-poll `ai_runs` (draf + langkah) sampai
    selesai; detak `: ping` saat diam; klien putus → aliran berhenti tanpa `done`."""
    from services.ai.agent import live, runtime
    monkeypatch.setattr(live, "DB_POLL_S", 0.01)
    monkeypatch.setattr(live, "HEARTBEAT_S", 0.05)
    now = runtime._now()
    doc = {"id": "r-x", "session_id": "s-x", "user_id": "u1", "status": "running", "events": [], "created_at": now,
           "heartbeat_at": now, "draft": {"text": "Penjualan", "v": 1}}
    run(env.ai_runs.insert_one(dict(doc)))

    async def writer():
        await asyncio.sleep(0.12)                                            # diam → detak
        await env.ai_runs.update_one({"id": "r-x"}, {"$push": {"events": {"type": "step", "label": "Membaca data"}},
                                                     "$set": {"draft": {"text": "Penjualan naik 12%.", "v": 2}}})
        await asyncio.sleep(0.05)
        await env.ai_runs.update_one({"id": "r-x"}, {"$set": {"status": "done"}, "$unset": {"draft": ""}})

    async def no():
        return False

    async def go():
        r = await runtime.get_run("r-x", {"id": "u1"})
        w = asyncio.create_task(writer())
        out = [c async for c in live.sse(r, is_disconnected=no)]
        await w
        return out
    evs = _parse_sse("".join(run(go())))
    names = [n for n, _ in evs]
    assert ("text", {"at": 0, "delta": "Penjualan"}) in evs and ("text", {"at": 9, "delta": " naik 12%."}) in evs
    assert ("step", {"i": 0, "label": "Membaca data"}) in evs and (":", "ping") in evs
    assert names[-1] == "done" and evs[-1][1]["status"] == "done"

    async def yes():
        return True

    async def gone():
        await env.ai_runs.update_one({"id": "r-x"}, {"$set": {"status": "running", "heartbeat_at": runtime._now()}})
        r = await runtime.get_run("r-x", {"id": "u1"})
        return [c async for c in live.sse(r, is_disconnected=yes)]
    assert "done" not in [n for n, _ in _parse_sse("".join(run(gone())))]


def test_sse_run_mati_tanpa_detak_ditutup_interrupted(env, monkeypatch):
    from services.ai.agent import live, runtime
    monkeypatch.setattr(live, "DB_POLL_S", 0.01)
    old = "2020-01-01T00:00:00+00:00"
    run(env.ai_sessions.insert_one({"id": "s-d", "user_id": "u1", "display": [], "deleted_at": None}))
    run(env.ai_runs.insert_one({"id": "r-d", "session_id": "s-d", "user_id": "u1", "status": "running", "events": [],
                                "created_at": old, "heartbeat_at": old, "draft": {"text": "Sebagian", "v": 3}}))

    async def no():
        return False

    async def go():
        r = await env.ai_runs.find_one({"id": "r-d"}, {"_id": 0})     # snapshot sebelum ditandai interrupted
        return [c async for c in live.sse(r, is_disconnected=no)]
    evs = _parse_sse("".join(run(go())))
    assert evs[-1][0] == "done" and evs[-1][1]["status"] == "interrupted"
    assert "draft" not in run(env.ai_runs.find_one({"id": "r-d"}))


# ── jawaban lanjutan setelah keputusan usulan membawa flag suara ─────────────────────────────────────────────────

def _propose_turn():
    return message_events([{"type": "tool_use", "id": "tu-p", "name": "propose_actions", "input": {
        "summary": "Reservasi baru", "actions": [{"op_id": "post_reservations", "title": "Reservasi 4 orang",
                                                   "body": {"pax": 4}}]}}], stop_reason="tool_use")


@pytest.mark.parametrize("voice", [True, False])
def test_followup_setelah_keputusan_membawa_voice(env, monkeypatch, voice):
    from services.ai.agent.runtime import VOICE_MODE_NOTE
    _catalog()
    hdr = run(make_user(env, ["ai.agent.use", "reservations.create"], uid="u-v"))
    fake = _sdk(monkeypatch, FakeAnthropic(
        _propose_turn(), message_events([{"type": "text", "text": "Usulan menunggu persetujuan di layar."}]),
        message_events([{"type": "text", "text": "Baik, reservasi dibatalkan."}])))

    async def go():
        async with client() as c:
            ctx = {"voice": True} if voice else {"path": "/ai"}
            r = await c.post(f"{AGENT}/chat", headers=hdr, json={"message": "buat reservasi 4 orang", "context": ctx})
            rid = r.json()["data"]["run_id"]
            await _wait_run(rid, "u-v")
            act = await env.ai_actions.find_one({"run_id": rid})
            d = await c.post(f"{AGENT}/actions/{act['id']}/reject", headers=hdr, json={"reason": "batal"})
            follow = d.json()["data"]["followup"]
            fr = await _wait_run(follow["run_id"], "u-v")
            return rid, fr
    rid, fr = run(go())
    assert run(env.ai_runs.find_one({"id": rid}))["voice"] is voice
    assert fr["voice"] is voice and fr["answer"]["text"] == "Baik, reservasi dibatalkan."
    ctx_text = fake.calls[2]["messages"][-1]["content"][0]["text"]
    assert "[Hasil persetujuan aksi sebelumnya]" in ctx_text and "DITOLAK" in ctx_text.upper()
    assert (VOICE_MODE_NOTE in ctx_text) is voice


def test_pemandu_tahu_fitur_suara():
    """Pengetahuan Pemandu (app_guide.json dari tour, scripts/gen_ai_guide.py) memuat langkah dikte & Mode suara."""
    from services.ai.agent import tools
    for q in ("bagaimana cara voice chat dengan AI pakai mikrofon", "cara bicara pakai suara ke asisten"):
        tours = tools.guide_search(q, {"*"})["tour"]
        assert tours and tours[0]["tour_id"] == "ai-assistant"
        steps = " ".join(tours[0]["langkah"])
        assert "Dikte dengan mikrofon" in steps and "Mode suara" in steps and "kartu usulan" in steps


def test_jalur_stream_tidak_pernah_dikompres_termasuk_galat(monkeypatch):
    """Respons galat jalur SSE (tanpa login → 401) juga tanpa Content-Encoding: dulu GZip backend mengompres galat JSON
    kecil sehingga uji deploy (`deploy-e2e.sh`: curl tanpa login + Accept-Encoding) melihat 'respons SSE dikompresi'.
    Jalur lain tetap dikompres seperti biasa."""
    from tests.inprocess_api import client, fresh_db, run
    fresh_db(monkeypatch, "sse_nogzip")

    async def go():
        async with client() as c:
            s = await c.get(f"{AGENT}/runs/e2e/stream", headers={"Accept-Encoding": "gzip, zstd"})
            o = await c.get(f"{AGENT}/runs/e2e", headers={"Accept-Encoding": "gzip, zstd"})
            return s, o
    s, o = run(go())
    assert s.status_code == 401 and "content-encoding" not in s.headers
    assert o.status_code == 401 and o.headers.get("content-encoding") == "gzip"     # kontrol: jalur biasa tetap gzip
