"""Bot WhatsApp lewat Meta WhatsApp Cloud API resmi + balasan suara (rencana §7.4).

- GET /api/wa/webhook/meta: verifikasi `hub.mode=subscribe` + `hub.verify_token` → `hub.challenge` (teks polos).
- POST /api/wa/webhook/meta: `X-Hub-Signature-256` = HMAC-SHA256(META_APP_SECRET, body mentah) wajib valid (selain itu
  403, tidak ada yang diproses); pesan teks/foto/dokumen/voice note dipetakan ke alur bot yang sama (tautan nomor, PIN).
- Balasan suara: hanya bila pesan masuk berupa voice note DAN TTS_API_URL terisi; teks tetap dikirim.
- Gateway (Meta Graph / Evolution) tiruan — tanpa jaringan.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import types

import pytest

from tests.inprocess_api import client, fresh_db, run

SECRET = "app-secret-uji"
VERIFY = "verify-token-uji"
PNID = "1098765432"


async def settle():
    for _ in range(50):
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)


def sign(raw: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()


def meta_payload(messages, *, pnid=PNID, statuses=None):
    value = {"messaging_product": "whatsapp", "metadata": {"display_phone_number": "6281100", "phone_number_id": pnid},
             "contacts": [{"profile": {"name": "Hadi"}, "wa_id": "628111"}]}
    if messages is not None:
        value["messages"] = messages
    if statuses:
        value["statuses"] = statuses
    return {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{"value": value, "field": "messages"}]}]}


def text_msg(body, mid, frm="628111"):
    return {"from": frm, "id": mid, "timestamp": str(int(time.time())), "type": "text", "text": {"body": body}}


@pytest.fixture()
def env(monkeypatch):
    db = fresh_db(monkeypatch, "wa_meta_test")
    for k, v in {"META_APP_SECRET": SECRET, "META_WEBHOOK_VERIFY_TOKEN": VERIFY, "WHATSAPP_PROVIDER": "meta",
                 "META_PHONE_NUMBER_ID": PNID, "META_WHATSAPP_TOKEN": "EAAtest"}.items():
        monkeypatch.setenv(k, v)
    from core import runtime_config
    runtime_config.invalidate()
    run(db.roles.insert_one({"id": "r-own", "permissions": ["ai.wa.use", "ai.agent.use"], "deleted_at": None}))
    run(db.users.insert_one({"id": "u-owner", "full_name": "Pak Hadi", "email": "o@x", "role_ids": ["r-own"],
                             "status": "active", "deleted_at": None}))
    sent = []
    from services import whatsapp_service

    async def fake_send(to, text, **kw):
        sent.append((to, text))
        return {"sent": True}
    monkeypatch.setattr(whatsapp_service, "send_message", fake_send)
    return types.SimpleNamespace(db=db, sent=sent)


USER = {"id": "u-owner", "email": "o@x", "full_name": "Pak Hadi", "role_ids": ["r-own"], "permissions": ["ai.wa.use", "ai.agent.use"]}


# ───────────────────────────── verifikasi langganan (GET) ─────────────────────────────

def test_meta_verify_challenge(env, monkeypatch):
    async def go():
        async with client() as c:
            q = {"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "1158201444"}
            r = await c.get("/api/wa/webhook/meta", params=q)
            assert r.status_code == 200 and r.text == "1158201444" and r.headers["content-type"].startswith("text/plain")
            r = await c.get("/api/wa/webhook/meta", params={**q, "hub.verify_token": "salah"})
            assert r.status_code == 403
            r = await c.get("/api/wa/webhook/meta", params={**q, "hub.mode": "unsubscribe"})
            assert r.status_code == 403
            r = await c.get("/api/wa/webhook/meta", params={**q, "hub.challenge": "<script>"})
            assert r.status_code == 400
            monkeypatch.delenv("META_WEBHOOK_VERIFY_TOKEN")
            from core import runtime_config
            runtime_config.invalidate()
            assert (await c.get("/api/wa/webhook/meta", params=q)).status_code == 403   # belum dikonfigurasi
    run(go())


# ───────────────────────────── pesan masuk (POST) + tanda tangan ─────────────────────────────

def test_meta_signature_valid_invalid_and_link_flow(env):
    from services.wa_bot import service as wa

    async def go():
        code = (await wa.start_link(USER))["code"]
        raw = json.dumps(meta_payload([text_msg(f"LINK {code}", "wamid.A1")])).encode()
        async with client() as c:
            # tanpa / salah tanda tangan / body diubah → 403, tidak ada yang diproses
            assert (await c.post("/api/wa/webhook/meta", content=raw,
                                 headers={"content-type": "application/json"})).status_code == 403
            assert (await c.post("/api/wa/webhook/meta", content=raw,
                                 headers={"x-hub-signature-256": sign(raw, "rahasia-lain")})).status_code == 403
            tampered = raw.replace(b"LINK", b"link")
            assert (await c.post("/api/wa/webhook/meta", content=tampered,
                                 headers={"x-hub-signature-256": sign(raw)})).status_code == 403
            assert await env.db.wa_messages.count_documents({}) == 0 and not env.sent
            # tanda tangan valid → alur tautan nomor yang sama dengan Evolution
            r = await c.post("/api/wa/webhook/meta", content=raw, headers={"x-hub-signature-256": sign(raw),
                                                                           "content-type": "application/json"})
            assert r.status_code == 200 and r.json()["data"]["handled"] == 1
            await settle()
            link = await env.db.wa_links.find_one({"status": "active"})
            assert link["jid"] == "628111@s.whatsapp.net" and link["phone"] == "628111"
            assert env.sent[-1][0] == "628111@s.whatsapp.net" and "Terhubung sebagai" in env.sent[-1][1]
            # pengiriman ulang Meta (id pesan sama) tidak diproses dua kali
            r = await c.post("/api/wa/webhook/meta", content=raw, headers={"x-hub-signature-256": sign(raw)})
            assert r.json()["data"]["handled"] == 0
            # status pengiriman saja → diabaikan
            raw2 = json.dumps(meta_payload(None, statuses=[{"id": "wamid.A1", "status": "read"}])).encode()
            r = await c.post("/api/wa/webhook/meta", content=raw2, headers={"x-hub-signature-256": sign(raw2)})
            assert r.status_code == 200 and r.json()["data"]["handled"] == 0
            # body bukan JSON (bertanda tangan valid) → 400
            assert (await c.post("/api/wa/webhook/meta", content=b"xx",
                                 headers={"x-hub-signature-256": sign(b"xx")})).status_code == 400
    run(go())


def test_meta_webhook_ignored_unless_provider_meta(env, monkeypatch):
    monkeypatch.setenv("WHATSAPP_PROVIDER", "evolution")
    from core import runtime_config
    runtime_config.invalidate()

    async def go():
        raw = json.dumps(meta_payload([text_msg("halo", "wamid.B1")])).encode()
        async with client() as c:
            r = await c.post("/api/wa/webhook/meta", content=raw, headers={"x-hub-signature-256": sign(raw)})
        assert r.status_code == 200 and r.json()["data"]["ignored"] == "provider_bukan_meta"
        await settle()
        assert not env.sent
    run(go())


def test_meta_secret_missing_rejects(env, monkeypatch):
    monkeypatch.delenv("META_APP_SECRET")
    from core import runtime_config
    runtime_config.invalidate()

    async def go():
        raw = json.dumps(meta_payload([text_msg("halo", "wamid.C1")])).encode()
        async with client() as c:
            r = await c.post("/api/wa/webhook/meta", content=raw, headers={"x-hub-signature-256": sign(raw)})
        assert r.status_code == 403
    run(go())


def test_verify_meta_signature_unit():
    from services.wa_bot.service import verify_meta_signature
    raw = b'{"a":1}'
    assert verify_meta_signature(raw, sign(raw), SECRET)
    assert verify_meta_signature(raw, sign(raw).upper().replace("SHA256=", "sha256="), SECRET)
    assert not verify_meta_signature(raw, sign(raw)[7:], SECRET)          # tanpa awalan sha256=
    assert not verify_meta_signature(raw, None, SECRET) and not verify_meta_signature(raw, sign(raw), "")
    assert not verify_meta_signature(raw + b" ", sign(raw), SECRET)


def test_meta_to_messages_mapping():
    from services.wa_bot.service import _text_and_media, meta_to_messages
    p = meta_payload([
        text_msg("sales kemarin?", "w1"),
        {"from": "628111", "id": "w2", "type": "image", "image": {"id": "MID2", "mime_type": "image/jpeg", "caption": "struk"}},
        {"from": "628111", "id": "w3", "type": "document",
         "document": {"id": "MID3", "mime_type": "application/pdf", "filename": "inv.pdf"}},
        {"from": "628111", "id": "w4", "type": "audio", "audio": {"id": "MID4", "mime_type": "audio/ogg; codecs=opus", "voice": True}},
        {"from": "628111", "id": "w5", "type": "interactive", "interactive": {"type": "button_reply",
                                                                             "button_reply": {"id": "b1", "title": "SETUJUI 1"}}},
        {"from": "628111", "id": "w6", "type": "sticker", "sticker": {"id": "S"}},
    ])
    out = meta_to_messages(p, PNID)
    assert [m["key"]["id"] for m in out] == ["w1", "w2", "w3", "w4", "w5"]           # stiker diabaikan
    assert all(m["key"]["remoteJid"] == "628111@s.whatsapp.net" and not m["key"]["fromMe"] for m in out)
    assert _text_and_media(out[0]) == ("sales kemarin?", None)
    assert _text_and_media(out[1])[0] == "struk" and _text_and_media(out[1])[1]["kind"] == "imageMessage"
    assert _text_and_media(out[2])[1]["filename"] == "inv.pdf" and out[2]["_meta"]["media_id"] == "MID3"
    assert _text_and_media(out[3])[1]["kind"] == "audioMessage" and out[3]["_meta"]["mime_type"].startswith("audio/ogg")
    assert _text_and_media(out[4]) == ("SETUJUI 1", None)
    assert meta_to_messages(p, "nomor-lain") == []                                    # phone_number_id lain
    assert meta_to_messages({"object": "page", "entry": []}) == []


# ───────────────────────────── balasan suara ─────────────────────────────

def _voice_env(monkeypatch, *, tts_on: bool):
    from services import whatsapp_service
    from services.ai import stt, tts
    from services.ai.agent import runtime
    audio = []

    async def yes():
        return True

    async def tts_conf():
        return tts_on

    async def transcribe(data, mime):
        return "berapa penjualan kemarin"

    async def fetch(msg):
        return b"OggS", "audio/ogg"

    async def synth(text):
        audio.append(("tts", text))
        return b"ID3audio", "audio/mpeg"

    async def send_audio(to, data, *, mimetype="audio/mpeg"):
        audio.append(("send", to, data, mimetype))
        return {"sent": True}

    async def start_run(user, **kw):
        audio.append(("ctx", kw.get("context", {}).get("title", "")))
        return {"session_id": "s1", "run_id": "r1"}

    async def get_run(run_id, user):
        return {"status": "done", "answer": {"text": "**Penjualan kemarin Rp 71,7 jt**, naik 5%.\n| Toko | Net |\n|---|---|\n| A | 1 |",
                                             "ui": []}}
    monkeypatch.setattr(stt, "configured", yes)
    monkeypatch.setattr(stt, "transcribe", transcribe)
    monkeypatch.setattr(tts, "configured", tts_conf)
    monkeypatch.setattr(tts, "synthesize", synth)
    monkeypatch.setattr(whatsapp_service, "fetch_media", fetch)
    monkeypatch.setattr(whatsapp_service, "send_audio", send_audio)
    monkeypatch.setattr(runtime, "start_run", start_run)
    monkeypatch.setattr(runtime, "get_run", get_run)
    return audio


def _evo_msg(jid, mid, *, audio=False, text=""):
    m = {"audioMessage": {"mimetype": "audio/ogg; codecs=opus", "ptt": True}} if audio else {"conversation": text}
    return {"event": "messages.upsert", "data": {"key": {"remoteJid": jid, "fromMe": False, "id": mid}, "message": m}}


def test_voice_reply_only_when_voice_note_and_tts(env, monkeypatch):
    from services.wa_bot import service as wa
    audio = _voice_env(monkeypatch, tts_on=True)

    async def go():
        await env.db.wa_links.insert_one({"id": "l1", "user_id": "u-owner", "status": "active", "jid": "62822@s.whatsapp.net",
                                          "created_at": "1"})
        await wa.handle_webhook(_evo_msg("62822@s.whatsapp.net", "v1", audio=True))
        await settle()
        sends = [a for a in audio if a[0] == "send"]
        assert len(sends) == 1 and sends[0][1] == "62822@s.whatsapp.net" and sends[0][2] == b"ID3audio"
        spoken = next(a[1] for a in audio if a[0] == "tts")
        assert spoken == "Penjualan kemarin Rp 71,7 jt, naik 5%."              # ringkas, tanpa markdown/tabel
        assert any("voice note" in a[1] for a in audio if a[0] == "ctx")
        assert any("Penjualan kemarin Rp 71,7 jt" in t for _, t in env.sent)  # teks tetap dikirim
        assert await env.db.wa_messages.count_documents({"type": "audio", "direction": "out"}) == 1
        # pesan teks biasa → tanpa audio walau TTS aktif
        audio.clear()
        await wa.handle_webhook(_evo_msg("62822@s.whatsapp.net", "t1", text="sales kemarin?"))
        await settle()
        assert not [a for a in audio if a[0] in ("send", "tts")]
    run(go())


def test_no_voice_reply_without_tts(env, monkeypatch):
    from services.wa_bot import service as wa
    audio = _voice_env(monkeypatch, tts_on=False)

    async def go():
        await env.db.wa_links.insert_one({"id": "l1", "user_id": "u-owner", "status": "active", "jid": "62822@s.whatsapp.net",
                                          "created_at": "1"})
        await wa.handle_webhook(_evo_msg("62822@s.whatsapp.net", "v2", audio=True))
        await settle()
        assert not [a for a in audio if a[0] in ("send", "tts")]
        assert any("Penjualan kemarin" in t for _, t in env.sent)
    run(go())


def test_to_speech_summary():
    from services.wa_bot.render import to_speech
    assert to_speech("# Ringkas\n- **Sales** naik 🎉 [lihat](/x)\n\n```\nkode\n```") == "Ringkas Sales naik lihat"
    long = "Kalimat pertama cukup panjang untuk dibacakan. " * 30
    out = to_speech(long, max_chars=200)
    assert len(out) <= 200 and out.endswith(".")


# ───────────────────────────── adaptor gateway (HTTP tiruan) ─────────────────────────────

class _Resp:
    def __init__(self, status=200, body=None, data=b""):
        self.status, self._body, self._data = status, body, data
        self.content = types.SimpleNamespace(read=self._read)

    async def _read(self, n=-1):
        d, self._data = self._data, b""
        return d

    async def json(self, content_type=None):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def fake_http(monkeypatch, routes):
    """routes: {(METHOD, url_prefix): _Resp}; mencatat semua panggilan."""
    import aiohttp
    calls = []

    class Session:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def _do(self, method, url, **kw):
            calls.append((method, url, kw))
            for (m, prefix), resp in routes.items():
                if m == method and url.startswith(prefix):
                    return resp
            return _Resp(404, {"error": "no route"})

        def get(self, url, **kw):
            return self._do("GET", url, **kw)

        def post(self, url, **kw):
            return self._do("POST", url, **kw)
    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    return calls


def test_gateway_adapters_audio_meta_send_media_and_probe(env, monkeypatch):
    from core import runtime_config
    from services import whatsapp_service as ws

    async def go():
        # Meta: JID bot → nomor saja di field `to`
        calls = fake_http(monkeypatch, {("POST", "https://graph.facebook.com/"): _Resp(200, {"messages": [{"id": "wamid.X"}]})})
        res = await ws._send_meta("628111@s.whatsapp.net", "halo")
        assert res["sent"] and calls[-1][2]["json"]["to"] == "628111"
        # Meta: unduh media masuk (URL sementara → isi)
        calls = fake_http(monkeypatch, {
            ("GET", "https://graph.facebook.com/v18.0/MID4"): _Resp(200, {"url": "https://lookaside.fbsbx.com/m/4",
                                                                          "mime_type": "audio/ogg"}),
            ("GET", "https://lookaside.fbsbx.com/"): _Resp(200, data=b"OggSdata")})
        got = await ws.fetch_media({"_meta": {"media_id": "MID4", "mime_type": "audio/ogg; codecs=opus"}})
        assert got == (b"OggSdata", "audio/ogg") and all(c[2]["headers"]["Authorization"] == "Bearer EAAtest" for c in calls)
        assert await ws.fetch_media({"_meta": {"media_id": "../x"}}) is None
        # Meta: audio belum didukung → bot tetap teks
        assert (await ws.send_audio("628111@s.whatsapp.net", b"x"))["status"] == "not_supported"
        probe = fake_http(monkeypatch, {("GET", f"https://graph.facebook.com/v18.0/{PNID}"): _Resp(200, {"id": PNID})})
        st = await ws.connection_state()
        assert st["provider"] == "meta" and st["state"] == "ok" and probe
        # Evolution: sendWhatsAppAudio (base64) + connectionState
        for k, v in {"WHATSAPP_PROVIDER": "evolution", "EVOLUTION_API_URL": "http://evo:8080", "EVOLUTION_API_KEY": "k",
                     "EVOLUTION_INSTANCE": "erp"}.items():
            monkeypatch.setenv(k, v)
        runtime_config.invalidate()
        calls = fake_http(monkeypatch, {("POST", "http://evo:8080/message/sendWhatsAppAudio/erp"): _Resp(201, {"key": {}}),
                                        ("GET", "http://evo:8080/instance/connectionState/erp"):
                                            _Resp(200, {"instance": {"state": "open"}})})
        res = await ws.send_audio("62822@s.whatsapp.net", b"ID3", mimetype="audio/mpeg")
        assert res["sent"] and calls[-1][2]["json"]["number"] == "62822@s.whatsapp.net"
        assert calls[-1][2]["json"]["audio"] == "SUQz" and calls[-1][2]["json"]["encoding"] is True
        assert (await ws.connection_state())["state"] == "open"
    run(go())


def test_wa_user_gets_clear_message_when_role_disabled(env, monkeypatch):
    """Override peran (AI nonaktif) berlaku juga di bot WA: pengguna diberi tahu, bukan diam."""
    from core.config import settings
    from services.ai import client as ai
    from services.wa_bot import service as wa
    monkeypatch.setattr(settings, "feature_ai_enabled", True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    from core import runtime_config
    runtime_config.invalidate()

    async def go():
        await ai.update_policy({"role_overrides": [{"role_id": "r-own", "enabled": False}]}, user={"id": "adm"})
        await env.db.wa_links.insert_one({"id": "l1", "user_id": "u-owner", "status": "active", "jid": "628111@s.whatsapp.net",
                                          "created_at": "1"})
        raw = json.dumps(meta_payload([text_msg("sales kemarin?", "wamid.R1")])).encode()
        async with client() as c:
            r = await c.post("/api/wa/webhook/meta", content=raw, headers={"x-hub-signature-256": sign(raw)})
            assert r.json()["data"]["handled"] == 1
            await settle()
        assert "dinonaktifkan untuk peran Anda" in env.sent[-1][1]
    run(go())
