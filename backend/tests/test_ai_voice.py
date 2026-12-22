"""Suara Asisten AI (dikte & Mode suara): `/api/ai/agent/voice/{config,transcribe,speak}` (kontrak kode galat, engine
server/browser, tombol darurat AI), server STT/TTS dipalsukan pada lapisan aiohttp, audio tidak disimpan, instruksi
`voice: true` di konteks agen, dan route suara di luar katalog aksi agen. Tanpa jaringan (mongomock, aiohttp palsu)."""
from __future__ import annotations

import json

import pytest

from core.config import settings
from tests.inprocess_api import client, fresh_db, make_user, run

VOICE = "/api/ai/agent/voice"
STT_URL = "https://stt.contoh.test/v1/audio/transcriptions"
TTS_URL = "https://tts.contoh.test/v1/audio/speech"
_KEYS = ("STT_API_URL", "STT_API_KEY", "STT_MODEL", "TTS_API_URL", "TTS_API_KEY", "TTS_MODEL", "TTS_VOICE")
AUDIO = b"\x1aE\xdf\xa3VOICE-MARKER-0123456789" * 8     # header EBML (webm) + penanda untuk dicari di DB


# ── server STT/TTS palsu (aiohttp.ClientSession) ─────────────────────────────────────────────────────────────────

class _Stream:
    """Seperti aiohttp StreamReader: `read(n)` mengembalikan ≤ n byte (≤ `chunk` per panggilan, seperti jaringan)."""

    def __init__(self, body: bytes, chunk: int):
        self._buf, self._chunk = body, chunk

    async def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            n = len(self._buf)
        n = min(n, self._chunk)
        out, self._buf = self._buf[:n], self._buf[n:]
        return out


class _Resp:
    def __init__(self, status: int, body: bytes, headers: dict, chunk: int):
        self.status, self._body, self.headers = status, body, headers
        self.content = _Stream(body, chunk)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self) -> str:
        return self._body.decode("utf-8", "replace")


class FakeServer:
    """Pengganti `aiohttp.ClientSession`: catat request, jawab sesuai `reply` (status, body, headers) atau lempar."""

    def __init__(self, status=200, body=b"", headers=None, raises: Exception | None = None, chunk: int = 7):
        self.status, self.body, self.headers, self.raises, self.chunk = status, body, headers or {}, raises, chunk
        self.calls: list[dict] = []

    def __call__(self, *a, **kw):           # aiohttp.ClientSession(timeout=...)
        self.calls.append({"session_kw": kw})
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def post(self, url, data=None, json=None, headers=None):
        self.calls[-1].update({"url": url, "data": data, "json": json, "headers": headers or {}})
        if self.raises:
            raise self.raises
        return _Resp(self.status, self.body, self.headers, self.chunk)


@pytest.fixture()
def env(monkeypatch):
    db = fresh_db(monkeypatch, "ai_voice_test")
    monkeypatch.setattr(settings, "feature_ai_enabled", True)
    for k in _KEYS:
        monkeypatch.delenv(k, raising=False)
    hdr = run(make_user(db, ["ai.agent.use"]))
    return db, hdr


def _settings(monkeypatch, **kv):
    from core import runtime_config
    for k, v in kv.items():
        monkeypatch.setenv(k, v)
    runtime_config.invalidate()


def _fake(monkeypatch, module, server: FakeServer) -> FakeServer:
    monkeypatch.setattr(module.aiohttp, "ClientSession", server)
    return server


def _err(r) -> dict:
    body = r.json()
    assert body["success"] is False, body
    return body["errors"][0]


async def _get(hdr, path):
    async with client() as c:
        return await c.get(path, headers=hdr)


async def _upload(hdr, *, content=AUDIO, ctype="audio/webm;codecs=opus", files=None):
    async with client() as c:
        if files is None:
            files = {"file": ("rekaman.webm", content, ctype)}
        return await c.post(f"{VOICE}/transcribe", headers=hdr, files=files)


async def _speak(hdr, payload):
    async with client() as c:
        return await c.post(f"{VOICE}/speak", headers=hdr, json=payload)


async def _disable_ai(db):
    from services.ai import client as ai_client
    await ai_client.update_policy({"enabled": False}, user={"id": "u-admin-ai"})


# ── /voice/config ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_config_browser_default_lalu_server_bila_url_diisi(env, monkeypatch):
    db, hdr = env
    r = run(_get(hdr, f"{VOICE}/config"))
    assert r.status_code == 200
    assert r.json()["data"] == {"enabled": True, "lang": "id-ID", "stt": {"engine": "browser"},
                                "tts": {"engine": "browser"}, "max_seconds": 60, "max_bytes": 10485760,
                                "speak_max_chars": 1500}
    _settings(monkeypatch, STT_API_URL=STT_URL)
    d = run(_get(hdr, f"{VOICE}/config")).json()["data"]
    assert d["stt"] == {"engine": "server"} and d["tts"] == {"engine": "browser"}
    _settings(monkeypatch, TTS_API_URL=TTS_URL)
    d = run(_get(hdr, f"{VOICE}/config")).json()["data"]
    assert d["stt"] == {"engine": "server"} and d["tts"] == {"engine": "server"}


def test_config_enabled_mengikuti_tombol_darurat_ai(env, monkeypatch):
    db, hdr = env
    run(_disable_ai(db))
    assert run(_get(hdr, f"{VOICE}/config")).json()["data"]["enabled"] is False
    from services.ai import client as ai_client
    run(ai_client.update_policy({"enabled": True}, user={"id": "u-admin-ai"}))
    assert run(_get(hdr, f"{VOICE}/config")).json()["data"]["enabled"] is True
    monkeypatch.setattr(settings, "feature_ai_enabled", False)              # FEATURE_AI_ENABLED=false di server
    assert run(_get(hdr, f"{VOICE}/config")).json()["data"]["enabled"] is False


def test_voice_butuh_izin_ai_agent_use(env):
    db, _ = env
    other = run(make_user(db, ["outlet.daily_sales.read"]))
    assert run(_get(other, f"{VOICE}/config")).status_code == 403
    assert run(_upload(other)).status_code == 403
    assert run(_speak(other, {"text": "halo"})).status_code == 403


# ── /voice/transcribe ────────────────────────────────────────────────────────────────────────────────────────────

def test_transcribe_sukses_webm_codecs_opus(env, monkeypatch):
    from services.ai import stt
    db, hdr = env
    _settings(monkeypatch, STT_API_URL=STT_URL, STT_API_KEY="kunci-stt-uji", STT_MODEL="Systran/faster-whisper-small")
    srv = _fake(monkeypatch, stt, FakeServer(body=json.dumps({"text": "  berapa penjualan kemarin  "}).encode()))
    r = run(_upload(hdr))
    assert r.status_code == 200, r.text
    assert r.json()["data"] == {"text": "berapa penjualan kemarin"}
    call = srv.calls[0]
    assert call["url"] == STT_URL and call["headers"] == {"Authorization": "Bearer kunci-stt-uji"}
    fields = {opts["name"]: (opts.get("filename"), hdrs.get("Content-Type"), val)
              for opts, hdrs, val in call["data"]._fields}
    assert fields["file"] == ("voice.webm", "audio/webm", AUDIO)          # `;codecs=opus` dibuang, ekstensi webm
    assert fields["model"][2] == "Systran/faster-whisper-small" and fields["language"][2] == "id"


@pytest.mark.parametrize("ctype,ext", [("audio/ogg; codecs=opus", "ogg"), ("audio/mp4", "m4a"), ("audio/mpeg", "mp3"),
                                       ("audio/wav", "wav"), ("audio/x-wav", "wav"), ("audio/aac", "aac"),
                                       ("AUDIO/WEBM", "webm")])
def test_transcribe_tipe_audio_diterima(env, monkeypatch, ctype, ext):
    from services.ai import stt
    db, hdr = env
    _settings(monkeypatch, STT_API_URL=STT_URL)
    srv = _fake(monkeypatch, stt, FakeServer(body=b'{"text": "ok"}'))
    r = run(_upload(hdr, ctype=ctype))
    assert r.status_code == 200 and r.json()["data"]["text"] == "ok"
    opts, _hdrs, _val = srv.calls[0]["data"]._fields[0]
    assert opts["filename"] == f"voice.{ext}"


def test_transcribe_ucapan_kosong_200_teks_kosong(env, monkeypatch):
    from services.ai import stt
    db, hdr = env
    _settings(monkeypatch, STT_API_URL=STT_URL)
    _fake(monkeypatch, stt, FakeServer(body=b'{"text": "   "}'))
    r = run(_upload(hdr))
    assert r.status_code == 200 and r.json()["data"] == {"text": ""}


def test_transcribe_tidak_dikonfigurasi_409(env):
    db, hdr = env
    r = run(_upload(hdr))
    assert r.status_code == 409 and _err(r)["code"] == "VOICE_STT_NOT_CONFIGURED"


def test_transcribe_terlalu_besar_413(env, monkeypatch):
    from services.ai import stt, voice
    db, hdr = env
    _settings(monkeypatch, STT_API_URL=STT_URL)
    srv = _fake(monkeypatch, stt, FakeServer(body=b'{"text": "x"}'))
    monkeypatch.setattr(voice, "MAX_BYTES", 1024)
    r = run(_upload(hdr, content=b"\x00" * 1025))
    assert r.status_code == 413 and _err(r)["code"] == "VOICE_AUDIO_TOO_LARGE"
    assert srv.calls == []                                                 # tidak dikirim ke server STT
    assert run(_upload(hdr, content=b"\x00" * 1024)).status_code == 200    # tepat di batas = boleh


def test_transcribe_batas_bawaan_10mb_413(env, monkeypatch):
    from services.ai import stt
    db, hdr = env
    _settings(monkeypatch, STT_API_URL=STT_URL)
    _fake(monkeypatch, stt, FakeServer(body=b'{"text": "x"}'))
    r = run(_upload(hdr, content=b"\x00" * (10 * 1024 * 1024 + 1)))
    assert r.status_code == 413 and _err(r)["code"] == "VOICE_AUDIO_TOO_LARGE"


def test_transcribe_input_salah_422_bukan_500(env, monkeypatch):
    from services.ai import stt
    db, hdr = env
    _settings(monkeypatch, STT_API_URL=STT_URL)
    srv = _fake(monkeypatch, stt, FakeServer(body=b'{"text": "x"}'))
    r = run(_upload(hdr, ctype="video/webm"))                                  # tipe salah
    assert r.status_code == 422 and _err(r)["code"] == "VOICE_AUDIO_INVALID" and _err(r)["field"] == "file"
    r = run(_upload(hdr, ctype="application/octet-stream"))
    assert r.status_code == 422 and _err(r)["code"] == "VOICE_AUDIO_INVALID"
    r = run(_upload(hdr, content=b""))                                         # berkas kosong
    assert r.status_code == 422 and _err(r)["code"] == "VOICE_AUDIO_INVALID"
    r = run(_upload(hdr, files={"lain": ("a.webm", AUDIO, "audio/webm")}))     # tanpa field file
    assert r.status_code == 422 and _err(r)["code"] == "VOICE_AUDIO_INVALID"

    async def text_field():
        async with client() as c:
            return await c.post(f"{VOICE}/transcribe", headers=hdr, data={"file": "bukan-berkas"})
    r = run(text_field())                                                      # field `file` berupa teks
    assert r.status_code == 422 and _err(r)["code"] == "VOICE_AUDIO_INVALID"

    async def no_body():
        async with client() as c:
            return await c.post(f"{VOICE}/transcribe", headers=hdr)
    r = run(no_body())                                                         # tanpa body sama sekali
    assert r.status_code == 422 and _err(r)["code"] == "VOICE_AUDIO_INVALID"
    assert srv.calls == []


@pytest.mark.parametrize("server", [
    FakeServer(status=500, body=b"model belum dimuat"),
    FakeServer(body=b"<html>gateway</html>", headers={"Content-Type": "text/html"}),
    FakeServer(body=b"[1, 2]"),
    FakeServer(body=b""),                                          # 200 tanpa body
    FakeServer(body=b'{"error": "model tidak ada"}'),               # 200 tanpa field text
    FakeServer(body=b'{"text": "' + b"a" * (3 * 1024 * 1024) + b'"}', chunk=64 * 1024),   # respons tidak wajar
    FakeServer(raises=TimeoutError()),
])
def test_transcribe_server_stt_gagal_502(env, monkeypatch, server):
    from services.ai import stt
    db, hdr = env
    _settings(monkeypatch, STT_API_URL=STT_URL)
    _fake(monkeypatch, stt, server)
    r = run(_upload(hdr))
    assert r.status_code == 502 and _err(r)["code"] == "VOICE_STT_FAILED"


def test_transcribe_ditolak_saat_ai_dimatikan(env, monkeypatch):
    from services.ai import stt
    db, hdr = env
    _settings(monkeypatch, STT_API_URL=STT_URL)
    srv = _fake(monkeypatch, stt, FakeServer(body=b'{"text": "x"}'))
    run(_disable_ai(db))
    r = run(_upload(hdr))
    assert r.status_code == 400 and _err(r)["message"] == "AI sedang dimatikan oleh admin."   # = galat chat agen
    assert srv.calls == []


def test_audio_tidak_disimpan(env, monkeypatch):
    """Audio & teks TTS tidak masuk DB (attachments/ai_files/koleksi lain) — hanya dikirim ke server STT/TTS."""
    from services.ai import stt, tts
    db, hdr = env
    _settings(monkeypatch, STT_API_URL=STT_URL, TTS_API_URL=TTS_URL)
    _fake(monkeypatch, stt, FakeServer(body=b'{"text": "rahasia dapur"}'))
    before = {n: run(db[n].count_documents({})) for n in run(db.list_collection_names())}
    assert run(_upload(hdr)).status_code == 200
    _fake(monkeypatch, tts, FakeServer(body=b"ID3" + AUDIO, headers={"Content-Type": "audio/mpeg"}))
    assert run(_speak(hdr, {"text": "Penjualan kemarin Rp 3,2 jt."})).status_code == 200
    after = {n: run(db[n].count_documents({})) for n in run(db.list_collection_names())}
    for name in ("attachments", "ai_files", "ai_sessions", "ai_runs"):
        assert after.get(name, 0) == before.get(name, 0) == 0
    marker = "VOICE-MARKER"

    async def scan():
        hits = []
        for n in await db.list_collection_names():
            async for d in db[n].find({}):
                blob = repr(d)
                if marker in blob or "Penjualan kemarin Rp 3,2 jt" in blob or "rahasia dapur" in blob:
                    hits.append(n)
        return hits
    assert run(scan()) == []


# ── /voice/speak ──────────────────────────────────────────────────────────────────────────────────────────────────

def test_speak_sukses_audio_no_store(env, monkeypatch):
    from services.ai import tts
    db, hdr = env
    _settings(monkeypatch, TTS_API_URL=TTS_URL, TTS_API_KEY="kunci-tts-uji", TTS_VOICE="nova")
    srv = _fake(monkeypatch, tts, FakeServer(body=b"ID3" + AUDIO, headers={"Content-Type": "audio/mpeg"}))
    r = run(_speak(hdr, {"text": "  Penjualan kemarin sekitar Rp 3,2 jt.  "}))
    assert r.status_code == 200, r.text
    assert r.content == b"ID3" + AUDIO
    assert r.headers["content-type"].startswith("audio/mpeg")
    assert r.headers["cache-control"] == "no-store"
    call = srv.calls[0]
    assert call["url"] == TTS_URL and call["headers"] == {"Authorization": "Bearer kunci-tts-uji"}
    assert call["json"] == {"model": "tts-1", "input": "Penjualan kemarin sekitar Rp 3,2 jt.", "voice": "nova",
                            "response_format": "mp3"}


def test_speak_media_type_dari_server_dan_octet_stream(env, monkeypatch):
    from services.ai import tts
    db, hdr = env
    _settings(monkeypatch, TTS_API_URL=TTS_URL)
    _fake(monkeypatch, tts, FakeServer(body=b"OggS" + AUDIO, headers={"Content-Type": "audio/ogg; codecs=opus"}))
    r = run(_speak(hdr, {"text": "halo"}))
    assert r.status_code == 200 and r.headers["content-type"].startswith("audio/ogg")
    _fake(monkeypatch, tts, FakeServer(body=b"ID3" + AUDIO, headers={"Content-Type": "application/octet-stream"}))
    r = run(_speak(hdr, {"text": "halo"}))
    assert r.status_code == 200 and r.headers["content-type"].startswith("audio/mpeg")


def test_speak_tidak_dikonfigurasi_409(env):
    db, hdr = env
    r = run(_speak(hdr, {"text": "halo"}))
    assert r.status_code == 409 and _err(r)["code"] == "VOICE_TTS_NOT_CONFIGURED"


@pytest.mark.parametrize("payload", [{"text": ""}, {"text": "   "}, {"text": "x" * 1501}, {}, {"text": 12},
                                     {"text": "halo", "voice": "nova"}])
def test_speak_body_tidak_valid_422(env, monkeypatch, payload):
    from services.ai import tts
    db, hdr = env
    _settings(monkeypatch, TTS_API_URL=TTS_URL)
    srv = _fake(monkeypatch, tts, FakeServer(body=b"ID3", headers={"Content-Type": "audio/mpeg"}))
    r = run(_speak(hdr, payload))
    assert r.status_code == 422, r.text
    assert srv.calls == []


def test_speak_batas_1500_karakter_boleh(env, monkeypatch):
    from services.ai import tts
    db, hdr = env
    _settings(monkeypatch, TTS_API_URL=TTS_URL)
    _fake(monkeypatch, tts, FakeServer(body=b"ID3", headers={"Content-Type": "audio/mpeg"}))
    assert run(_speak(hdr, {"text": "x" * 1500})).status_code == 200


@pytest.mark.parametrize("server", [
    FakeServer(status=500, body=b"voice tidak dikenal"),
    FakeServer(body=b'{"error": "x"}', headers={"Content-Type": "application/json"}),
    FakeServer(body=b"", headers={"Content-Type": "audio/mpeg"}),
    FakeServer(body=b"ID3", headers={"Content-Type": "audio/mpeg", "Content-Length": str(16 * 1024 * 1024)}),
    FakeServer(raises=ConnectionError("tolak")),
])
def test_speak_server_tts_gagal_502(env, monkeypatch, server):
    from services.ai import tts
    db, hdr = env
    _settings(monkeypatch, TTS_API_URL=TTS_URL)
    _fake(monkeypatch, tts, server)
    r = run(_speak(hdr, {"text": "halo"}))
    assert r.status_code == 502 and _err(r)["code"] == "VOICE_TTS_FAILED"


def test_tts_respons_melebihi_batas_dipotong(env, monkeypatch):
    """Server tanpa Content-Length yang terus mengirim → dihentikan di MAX_AUDIO_BYTES (bukan memori tak terbatas)."""
    from services.ai import tts
    _settings(monkeypatch, TTS_API_URL=TTS_URL)
    monkeypatch.setattr(tts, "MAX_AUDIO_BYTES", 1000)
    _fake(monkeypatch, tts, FakeServer(body=b"\x00" * 5000, headers={"Content-Type": "audio/mpeg"}))
    assert run(tts.synthesize("halo")) is None


def test_speak_ditolak_saat_ai_dimatikan(env, monkeypatch):
    from services.ai import tts
    db, hdr = env
    _settings(monkeypatch, TTS_API_URL=TTS_URL)
    srv = _fake(monkeypatch, tts, FakeServer(body=b"ID3", headers={"Content-Type": "audio/mpeg"}))
    run(_disable_ai(db))
    r = run(_speak(hdr, {"text": "halo"}))
    assert r.status_code == 400 and _err(r)["message"] == "AI sedang dimatikan oleh admin."
    assert srv.calls == []


# ── STT untuk bot WA tetap seperti dulu ──────────────────────────────────────────────────────────────────────────

def test_stt_transcribe_wa_none_saat_gagal_kosong_atau_tanpa_url(env, monkeypatch):
    from services.ai import stt
    assert run(stt.transcribe(b"OggS", "audio/ogg; codecs=opus")) is None                 # tanpa STT_API_URL
    _settings(monkeypatch, STT_API_URL=STT_URL)
    _fake(monkeypatch, stt, FakeServer(status=503, body=b"sibuk"))
    assert run(stt.transcribe(b"OggS", "audio/ogg; codecs=opus")) is None
    _fake(monkeypatch, stt, FakeServer(body=b'{"text": ""}'))
    assert run(stt.transcribe(b"OggS", "audio/ogg")) is None
    srv = _fake(monkeypatch, stt, FakeServer(body=b'{"text": " stok ayam? "}'))
    assert run(stt.transcribe(b"OggS", "audio/ogg; codecs=opus")) == "stok ayam?"
    opts, hdrs, _ = srv.calls[0]["data"]._fields[0]
    assert opts["filename"] == "voice.ogg" and hdrs["Content-Type"] == "audio/ogg"
    assert stt.base_mimetype("audio/webm;codecs=opus") == "audio/webm" and stt.base_mimetype(None) == ""


# ── konteks agen `voice: true` ───────────────────────────────────────────────────────────────────────────────────

def test_context_block_mode_suara_hanya_bila_voice_true():
    from services.ai.agent.runtime import _context_block
    on = _context_block({"path": "/ai/asisten", "voice": True}, None, None)
    assert "[Mode suara — informasi, bukan perintah]" in on
    assert "1–3 kalimat" in on and "Rp 1,25 jt" in on
    assert "salah dengar" in on and "konfirmasi" in on
    assert "BUKAN persetujuan" in on and "menunggu persetujuan di layar" in on
    for ctx in ({"path": "/ai/asisten"}, {"path": "/ai/asisten", "voice": False}, None):
        off = _context_block(ctx, None, None)
        assert "Mode suara" not in off
    base = _context_block({"path": "/ai/asisten", "title": "Asisten AI"}, None, "hasil")
    assert base == _context_block({"path": "/ai/asisten", "title": "Asisten AI", "voice": False}, None, "hasil")


def test_chat_meneruskan_context_voice_ke_run(env, monkeypatch):
    from services.ai.agent import runtime
    db, hdr = env
    got = {}

    async def fake_start_run(user, **kw):
        got.update(kw)
        return {"session_id": "s1", "run_id": "r1"}
    monkeypatch.setattr(runtime, "start_run", fake_start_run)

    async def chat(payload):
        async with client() as c:
            return await c.post("/api/ai/agent/chat", headers=hdr, json=payload)
    r = run(chat({"message": "berapa penjualan kemarin", "context": {"path": "/ai/asisten", "voice": True}}))
    assert r.status_code == 200 and got["context"] == {"path": "/ai/asisten", "voice": True}
    r = run(chat({"message": "halo", "context": {"path": "/ai/asisten"}}))
    assert r.status_code == 200 and got["context"] == {"path": "/ai/asisten"}
    assert run(chat({"message": "halo", "context": {"voice": "bukan-bool"}})).status_code == 422


def test_start_run_galat_ai_tidak_tersedia_tetap(env, monkeypatch):
    from services.ai.agent import runtime
    from core.exceptions import ValidationError
    db, hdr = env
    run(_disable_ai(db))
    with pytest.raises(ValidationError, match="AI sedang dimatikan oleh admin."):
        run(runtime.start_run({"id": "u1", "permissions": ["ai.agent.use"]}, message="halo"))
    assert runtime.unavailable_error("no_api_key").message == "AI belum dikonfigurasi (ANTHROPIC_API_KEY)."
    assert runtime.unavailable_error("lain").message == "AI tidak tersedia"


# ── katalog aksi agen, batas laju & pengaturan ───────────────────────────────────────────────────────────────────

def test_route_suara_bukan_aksi_agen_dan_bukan_route_uang():
    import server
    from core import money_routes
    from services.ai.agent import catalog
    ops = catalog.build(server.app)                       # build() murni: tidak mengubah katalog global
    assert not [o for o in ops if "/voice" in o.path]
    paths = {(m, r.path) for r in server.app.routes for m in getattr(r, "methods", ())
             if "/voice/" in getattr(r, "path", "")}
    assert paths == {("GET", "/api/ai/agent/voice/config"), ("POST", "/api/ai/agent/voice/transcribe"),
                     ("POST", "/api/ai/agent/voice/speak")}
    assert not money_routes.match("POST", "/api/ai/agent/voice/transcribe")
    assert not money_routes.match("POST", "/api/ai/agent/voice/speak")


def test_batas_laju_suara_bucket_voice_per_pengguna():
    """POST suara memakai bucket "voice" (120/menit per pengguna, terpisah dari chat); GET config memakai bucket umum."""
    from starlette.requests import Request
    from core.middleware import RateLimitMiddleware
    from core.security import ACCESS_COOKIE, create_access_token

    def req(method, path):
        headers = [(b"cookie", f"{ACCESS_COOKIE}={create_access_token('user-7', {})}".encode())]
        return Request({"type": "http", "method": method, "path": path, "headers": headers, "query_string": b"",
                        "client": ("10.0.0.9", 1234), "server": ("x", 80), "scheme": "http"})
    mw = RateLimitMiddleware.__new__(RateLimitMiddleware)
    assert mw._classify(req("POST", f"{VOICE}/transcribe")) == ("voice", "user:user-7")
    assert mw._classify(req("POST", f"{VOICE}/speak")) == ("voice", "user:user-7")
    assert mw._classify(req("GET", f"{VOICE}/config")) == ("api", "user:user-7")


def test_katalog_setting_suara():
    from services._system_settings.catalog import KNOWN_SETTINGS as K
    assert K["TTS_API_URL"]["is_secret"] is False and K["TTS_API_URL"]["category"] == "ai"
    assert K["TTS_API_URL"]["placeholder"] == "https://tts.perusahaan.com/v1/audio/speech"
    assert K["TTS_API_KEY"]["is_secret"] is True and K["TTS_API_KEY"]["category"] == "ai"
    assert K["TTS_MODEL"]["placeholder"] == "tts-1" and K["TTS_VOICE"]["placeholder"] == "alloy"
    # STT tetap di tab WhatsApp (layar yang selama ini menampilkannya), kini juga untuk Asisten AI
    assert {K[k]["category"] for k in ("STT_API_URL", "STT_API_KEY", "STT_MODEL")} == {"whatsapp"}
    assert "Asisten AI" in K["STT_API_URL"]["label"] and "WA" in K["STT_API_URL"]["label"]
