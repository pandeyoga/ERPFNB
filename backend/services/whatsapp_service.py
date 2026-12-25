"""Phase 12C \u2014 WhatsApp messaging service.

Provider-switched WhatsApp send. Supported providers (selected via
`WHATSAPP_PROVIDER` setting):

- **fonnte** (default, easiest for Indonesia, single token)
- **twilio** (Sandbox or paid, requires TWILIO_ACCOUNT_SID + TWILIO_AUTH_TOKEN + TWILIO_WHATSAPP_FROM)
- **meta**  (Cloud API, requires META_WHATSAPP_TOKEN + META_PHONE_NUMBER_ID)
- **evolution** (Evolution API self-hosted, gateway tidak resmi — juga dipakai bot Asisten AI dua arah;
  requires EVOLUTION_API_URL + EVOLUTION_API_KEY + EVOLUTION_INSTANCE)
- **disabled** (explicit no-op)

If `WHATSAPP_PROVIDER` is unset OR the active provider's required keys are
missing, the service gracefully no-ops and returns
`{sent: False, status: "not_configured"}` so callers can persist meaningful
audit logs without crashing.

NEVER raises \u2014 all errors are returned in the result dict.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Optional

import aiohttp

from core.runtime_config import get_setting

logger = logging.getLogger("aurora.whatsapp")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _normalize_phone(phone: str) -> str:
    """Normalize an Indonesian-friendly phone to international '+62...' format.

    Accepts: '08xxx', '+628xxx', '628xxx', '8xxx', 'whatsapp:+...' (Twilio).
    Returns digits only with leading '+' when international.
    """
    p = (phone or "").strip()
    if not p:
        return p
    # Twilio-formatted address
    if p.lower().startswith("whatsapp:"):
        return p
    # Strip non-digits except leading '+'
    has_plus = p.startswith("+")
    digits = re.sub(r"\D", "", p)
    if not digits:
        return p
    # Indonesian heuristic: '0...' \u2192 '62...'
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    elif digits.startswith("620"):            # "+62 (0)812…" / "62 0812…"
        digits = "62" + digits[3:]
    elif digits.startswith("8") and not has_plus:
        digits = "62" + digits
    return "+" + digits


# Penyedia → setting yang wajib terisi (labelnya dari katalog setting)
_REQUIRED = {
    "fonnte": ("FONNTE_API_TOKEN",),
    "evolution": ("EVOLUTION_API_URL", "EVOLUTION_API_KEY", "EVOLUTION_INSTANCE"),
    "twilio": ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_WHATSAPP_FROM"),
    "meta": ("META_WHATSAPP_TOKEN", "META_PHONE_NUMBER_ID"),
}


async def _provider() -> str:
    return str(await get_setting("WHATSAPP_PROVIDER", default="") or "").strip().lower()


async def _missing(provider: str) -> list[str]:
    return [k for k in _REQUIRED[provider] if not await get_setting(k)]


async def is_configured() -> bool:
    """Return True if any provider is fully configured."""
    provider = await _provider()
    return provider in _REQUIRED and not await _missing(provider)


async def _hint(provider: str) -> Optional[str]:
    """Apa yang kurang supaya WhatsApp aktif, untuk layar Integrations (R5). None = sudah lengkap."""
    from services._system_settings.catalog import KNOWN_SETTINGS

    def label(key: str) -> str:
        return KNOWN_SETTINGS[key]["label"]
    field = label("WHATSAPP_PROVIDER")
    if provider in _REQUIRED:
        missing = [label(k) for k in await _missing(provider)]
        return f"Belum lengkap untuk {provider}. Isi: {', '.join(missing)}." if missing else None
    ready = next(iter([p for p in _REQUIRED if not await _missing(p)]), None)
    now = "masih kosong" if not provider else "diisi disabled (dimatikan)" if provider == "disabled" else f"berisi \"{provider}\" yang tidak dikenal"
    if ready:
        return f"Data {ready} sudah lengkap, tetapi {field} {now}. Isi {field} dengan {ready}."
    return f"{field} {now}. Isi dengan salah satu: {', '.join(_REQUIRED)}."


async def get_provider_info() -> dict:
    provider = await _provider()
    return {"provider": provider or "unset", "configured": await is_configured(), "hint": await _hint(provider)}


_REASONS = (   # potongan jawaban penyedia → sebab & jalan keluarnya untuk staf
    ("token", "Token WhatsApp salah atau sudah diganti. Minta admin memperbaruinya di Integrations › WhatsApp."),
    ("disconnected", "HP pengirim WhatsApp tidak tersambung. Minta admin menyambungkannya lagi di Fonnte."),
    ("quota", "Kuota pesan WhatsApp habis. Minta admin menambah paket Fonnte."),
    ("target", "Nomor tujuan tidak bisa menerima WhatsApp. Periksa nomornya."),
)


def explain(result: dict) -> Optional[str]:
    """Hasil `send_message` yang gagal → kalimat untuk staf (sebab + jalan keluar), tanpa nomor maupun token."""
    if result.get("sent"):
        return None
    status, err = result.get("status"), str(result.get("error") or "")
    if status in ("not_configured", "unknown_provider"):
        return "WhatsApp belum aktif."
    if status == "error":
        return "Layanan WhatsApp tidak menjawab."
    low = err.lower()
    return next((text for key, text in _REASONS if key in low), f"Ditolak layanan WhatsApp: {err[:120] or status}")


# ---------------------------------------------------------------------------
# Send dispatch
# ---------------------------------------------------------------------------
async def send_message(
    to: str,
    text: str,
    *,
    media_url: Optional[str] = None,
    purpose: str = "transactional",
) -> dict:
    """Send a WhatsApp message to `to` (phone number).

    `purpose="marketing"` (promosi/penawaran) hanya terkirim bila nomor tujuan punya persetujuan `marketing_whatsapp`
    yang aktif di ledger persetujuan (KP-23; UU 27/2022 Pasal 20 ayat (2) huruf a & Pasal 40) — tanpa persetujuan:
    `status="no_consent"`, tidak ada panggilan ke penyedia. Pesan transaksional (poin, reservasi, bot) tidak diblokir.

    Returns:
        {sent, status, provider, provider_message_id?, error?, to}

    Always returns a dict; never raises.
    """
    if not to or not text:
        return {"sent": False, "status": "skipped", "error": "missing to or text", "to": to}
    if purpose == "marketing":
        from services import consent_service
        if not await consent_service.allows_marketing("whatsapp", to):
            return {"sent": False, "status": "no_consent", "error": "tanpa persetujuan marketing_whatsapp", "to": to}

    provider = ((await get_setting("WHATSAPP_PROVIDER")) or "").strip().lower()
    if not provider or provider == "disabled":
        return {"sent": False, "status": "not_configured", "provider": provider or "unset", "to": to}

    normalized = to if "@" in to else _normalize_phone(to)   # JID WhatsApp (…@s.whatsapp.net / …@lid) dikirim apa adanya

    try:
        if provider == "evolution":
            return await _send_evolution(normalized, text)
        if provider == "fonnte":
            return await _send_fonnte(normalized, text, media_url=media_url)
        if provider == "twilio":
            return await _send_twilio(normalized, text, media_url=media_url)
        if provider == "meta":
            return await _send_meta(normalized, text, media_url=media_url)
    except Exception as e:  # noqa: BLE001
        logger.warning("whatsapp send_message failed: %s", type(e).__name__)
        return {"sent": False, "status": "error", "provider": provider, "error": type(e).__name__, "to": normalized}

    return {"sent": False, "status": "unknown_provider", "provider": provider, "to": normalized}


# ---------------------------------------------------------------------------
# Fonnte (https://docs.fonnte.com/)
# ---------------------------------------------------------------------------
async def _send_fonnte(to: str, text: str, *, media_url: Optional[str] = None) -> dict:
    token = ((await get_setting("FONNTE_API_TOKEN")) or "").strip()
    if not token:
        return {"sent": False, "status": "not_configured", "provider": "fonnte", "to": to}
    # Fonnte expects digits without '+'. `countryCode` bawaannya 62 (nomor diawali 0 diganti 62); "0" = nomor dikirim apa
    # adanya, dipakai untuk nomor luar negeri yang sudah lengkap dengan kode negaranya.
    target = to.lstrip("+")
    payload: dict[str, Any] = {"target": target, "message": text, "countryCode": "62" if target.startswith("62") else "0"}
    if media_url:
        payload["url"] = media_url
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://api.fonnte.com/send",
                data=payload,
                headers={"Authorization": token},
            ) as resp:
                data = await resp.json(content_type=None)
                data = data if isinstance(data, dict) else {}
                ok = data.get("status") is True
                ids = data.get("id")                     # satu nomor tujuan → daftar berisi satu id
                return {
                    "sent": ok,
                    "status": "ok" if ok else "fonnte_error",
                    "provider": "fonnte",
                    "provider_message_id": (ids[0] if isinstance(ids, list) and ids else ids) if ok else None,
                    "error": None if ok else str(data.get("reason") or f"HTTP {resp.status}").replace(token, "***")[:300],
                    "to": to,
                }
    except Exception as e:  # noqa: BLE001 — jenis galatnya saja: isinya tidak boleh membawa token/nomor ke log
        logger.warning("fonnte send failed: %s", type(e).__name__)
        return {"sent": False, "status": "error", "provider": "fonnte", "error": type(e).__name__, "to": to}


# ---------------------------------------------------------------------------
# Twilio (https://www.twilio.com/docs/whatsapp/api)
# ---------------------------------------------------------------------------
async def _send_twilio(to: str, text: str, *, media_url: Optional[str] = None) -> dict:
    sid = await get_setting("TWILIO_ACCOUNT_SID")
    token = await get_setting("TWILIO_AUTH_TOKEN")
    from_addr = await get_setting("TWILIO_WHATSAPP_FROM")
    if not (sid and token and from_addr):
        return {"sent": False, "status": "not_configured", "provider": "twilio", "to": to}
    # Twilio expects 'whatsapp:+...' addresses
    twilio_to = to if to.lower().startswith("whatsapp:") else f"whatsapp:{to}"
    twilio_from = from_addr if from_addr.lower().startswith("whatsapp:") else f"whatsapp:{from_addr}"
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    data: dict[str, Any] = {"From": twilio_from, "To": twilio_to, "Body": text}
    if media_url:
        data["MediaUrl"] = media_url
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        auth = aiohttp.BasicAuth(login=sid, password=token)
        async with aiohttp.ClientSession(timeout=timeout, auth=auth) as session:
            async with session.post(url, data=data) as resp:
                body = await resp.json(content_type=None)
                ok = resp.status in (200, 201)
                return {
                    "sent": ok,
                    "status": "ok" if ok else "twilio_error",
                    "provider": "twilio",
                    "provider_message_id": (body or {}).get("sid") if ok else None,
                    "error": None if ok else (body.get("message") if isinstance(body, dict) else str(body))[:300],
                    "to": to,
                }
    except Exception as e:  # noqa: BLE001
        logger.exception("twilio send failed")
        return {"sent": False, "status": "error", "provider": "twilio", "error": str(e)[:300], "to": to}


# ---------------------------------------------------------------------------
# Meta WhatsApp Cloud API
# (https://developers.facebook.com/docs/whatsapp/cloud-api/reference/messages)
# ---------------------------------------------------------------------------
async def _send_meta(to: str, text: str, *, media_url: Optional[str] = None) -> dict:
    token = await get_setting("META_WHATSAPP_TOKEN")
    phone_id = await get_setting("META_PHONE_NUMBER_ID")
    if not (token and phone_id):
        return {"sent": False, "status": "not_configured", "provider": "meta", "to": to}
    # Meta wants international digits (no '+') in the `to` field; JID bot (628…@s.whatsapp.net) → nomor saja
    target = to.split("@", 1)[0].split(":", 1)[0].lstrip("+")
    url = f"https://graph.facebook.com/v18.0/{phone_id}/messages"
    payload: dict[str, Any] = {
        "messaging_product": "whatsapp",
        "to": target,
        "type": "text",
        "text": {"body": text},
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, json=payload, headers=headers) as resp:
                body = await resp.json(content_type=None)
                ok = resp.status in (200, 201) and isinstance(body, dict) and "messages" in body
                msg_id = None
                if ok:
                    msgs = body.get("messages") or []
                    msg_id = (msgs[0] or {}).get("id") if msgs else None
                return {
                    "sent": ok,
                    "status": "ok" if ok else "meta_error",
                    "provider": "meta",
                    "provider_message_id": msg_id,
                    "error": None if ok else str(body)[:300],
                    "to": to,
                }
    except Exception as e:  # noqa: BLE001
        logger.exception("meta send failed")
        return {"sent": False, "status": "error", "provider": "meta", "error": str(e)[:300], "to": to}


# ---------------------------------------------------------------------------
# Evolution API v2 (https://doc.evolution-api.com/v2) — self-hosted, dipakai bot Asisten AI
# ---------------------------------------------------------------------------
async def _evo() -> tuple[str, str, str]:
    url = ((await get_setting("EVOLUTION_API_URL")) or "").rstrip("/")
    return url, (await get_setting("EVOLUTION_API_KEY")) or "", (await get_setting("EVOLUTION_INSTANCE")) or ""


def _evo_number(to: str) -> str:
    return to if "@" in to else to.lstrip("+")


async def _evo_post(path: str, payload: dict, *, timeout: int = 30) -> tuple[int, Any]:
    url, key, inst = await _evo()
    if not (url and key and inst):
        return 0, {"error": "not_configured"}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
        async with session.post(f"{url}{path.format(instance=inst)}", json=payload, headers={"apikey": key}) as resp:
            return resp.status, await resp.json(content_type=None)


async def _send_evolution(to: str, text: str) -> dict:
    try:
        status, body = await _evo_post("/message/sendText/{instance}", {"number": _evo_number(to), "text": text})
    except Exception as e:  # noqa: BLE001 — gateway mati/tidak terjangkau: cukup peringatan, bukan traceback
        logger.warning("evolution send failed: %s", e)
        return {"sent": False, "status": "error", "provider": "evolution", "error": str(e)[:300], "to": to}
    if status == 0:
        return {"sent": False, "status": "not_configured", "provider": "evolution", "to": to}
    ok = status in (200, 201)
    return {"sent": ok, "status": "ok" if ok else "evolution_error", "provider": "evolution",
            "provider_message_id": ((body or {}).get("key") or {}).get("id") if ok and isinstance(body, dict) else None,
            "error": None if ok else str(body)[:300], "to": to}


async def send_media(to: str, data: bytes, *, filename: str, mimetype: str, caption: str = "") -> dict:
    """Kirim file/gambar (laporan PDF/Excel, grafik PNG). Saat ini hanya provider evolution; lainnya → not_supported.
    Tidak pernah melempar galat."""
    import base64
    provider = ((await get_setting("WHATSAPP_PROVIDER")) or "").strip().lower()
    if provider != "evolution":
        return {"sent": False, "status": "not_supported", "provider": provider or "unset", "to": to}
    mediatype = "image" if mimetype.startswith("image/") else "document"
    payload = {"number": _evo_number(to), "mediatype": mediatype, "mimetype": mimetype, "caption": caption[:1000],
               "media": base64.b64encode(data).decode(), "fileName": filename}
    try:
        status, body = await _evo_post("/message/sendMedia/{instance}", payload, timeout=90)
    except Exception as e:  # noqa: BLE001
        logger.warning("evolution sendMedia failed: %s", e)
        return {"sent": False, "status": "error", "provider": "evolution", "error": str(e)[:300], "to": to}
    ok = status in (200, 201)
    return {"sent": ok, "status": "ok" if ok else "evolution_error", "provider": "evolution",
            "error": None if ok else str(body)[:300], "to": to}


async def send_audio(to: str, data: bytes, *, mimetype: str = "audio/mpeg") -> dict:
    """Kirim audio sebagai voice note (balasan suara bot). Provider evolution: `POST /message/sendWhatsAppAudio/{instance}`
    (audio base64, `encoding: true` = gateway mengubah ke voice note opus); provider lain → not_supported (bot tetap
    membalas teks). Tidak pernah melempar galat; audio tidak disimpan."""
    import base64
    provider = ((await get_setting("WHATSAPP_PROVIDER")) or "").strip().lower()
    if provider != "evolution":
        return {"sent": False, "status": "not_supported", "provider": provider or "unset", "to": to}
    payload = {"number": _evo_number(to), "audio": base64.b64encode(data).decode(), "encoding": True}
    try:
        status, body = await _evo_post("/message/sendWhatsAppAudio/{instance}", payload, timeout=90)
    except Exception as e:  # noqa: BLE001
        logger.warning("evolution sendWhatsAppAudio failed: %s", e)
        return {"sent": False, "status": "error", "provider": "evolution", "error": str(e)[:300], "to": to}
    if status == 0:
        return {"sent": False, "status": "not_configured", "provider": "evolution", "to": to}
    ok = status in (200, 201)
    return {"sent": ok, "status": "ok" if ok else "evolution_error", "provider": "evolution",
            "error": None if ok else str(body)[:300], "to": to, "mimetype": mimetype}


async def connection_state(timeout: int = 6) -> dict:
    """Cek koneksi gateway (kartu kesehatan AI/WA; tanpa mengirim pesan). evolution: `GET /instance/connectionState`
    (state open = tersambung ke WhatsApp); meta: baca Phone Number ID di Graph API; lainnya: hanya status konfigurasi.
    → {provider, configured, state: open|close|connecting|ok|error|not_checked, detail?}. Tidak pernah melempar galat."""
    provider = ((await get_setting("WHATSAPP_PROVIDER")) or "").strip().lower() or "unset"
    configured = await is_configured()
    out: dict[str, Any] = {"provider": provider, "configured": configured, "state": "not_checked"}
    if not configured:
        return out
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            if provider == "evolution":
                url, key, inst = await _evo()
                async with session.get(f"{url}/instance/connectionState/{inst}", headers={"apikey": key}) as resp:
                    body = await resp.json(content_type=None)
                    st = ((body or {}).get("instance") or {}).get("state") if isinstance(body, dict) else None
                    out.update(state=str(st or ("error" if resp.status >= 300 else "unknown")), http=resp.status)
            elif provider == "meta":
                token, pid = await get_setting("META_WHATSAPP_TOKEN"), await get_setting("META_PHONE_NUMBER_ID")
                async with session.get(f"https://graph.facebook.com/v18.0/{pid}",
                                       headers={"Authorization": f"Bearer {token}"}) as resp:
                    out.update(state="ok" if resp.status == 200 else "error", http=resp.status)
    except Exception as e:  # noqa: BLE001 — gateway mati/tidak terjangkau
        out.update(state="error", detail=type(e).__name__)
    return out


_META_MEDIA_MAX = 25 * 1024 * 1024


async def _fetch_meta_media(media_id: str, mime_hint: Optional[str]) -> Optional[tuple[bytes, str]]:
    """Media pesan masuk Meta: GET /{media-id} (URL sementara) → unduh dengan token yang sama. None bila gagal."""
    token = await get_setting("META_WHATSAPP_TOKEN")
    if not token or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", str(media_id or "")):
        return None
    hdr = {"Authorization": f"Bearer {token}"}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
            async with session.get(f"https://graph.facebook.com/v18.0/{media_id}", headers=hdr) as resp:
                meta = await resp.json(content_type=None)
                if resp.status != 200 or not isinstance(meta, dict) or not meta.get("url"):
                    return None
            async with session.get(meta["url"], headers=hdr) as resp:
                if resp.status != 200:
                    return None
                buf = bytearray()
                while True:
                    chunk = await resp.content.read(64 * 1024)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > _META_MEDIA_MAX:
                        return None
    except Exception:  # noqa: BLE001
        logger.warning("meta media download failed", exc_info=True)
        return None
    mime = (meta.get("mime_type") or mime_hint or "application/octet-stream").split(";")[0].strip()
    return bytes(buf), mime


async def fetch_media(message: dict) -> Optional[tuple[bytes, str]]:
    """Ambil isi media pesan masuk (foto/dokumen/suara) → (bytes, mimetype). Evolution (base64 di webhook atau
    getBase64FromMediaMessage) atau Meta Cloud API (`message["_meta"]` dari `wa_bot.meta_to_messages`). None bila gagal."""
    import base64
    if isinstance(message.get("_meta"), dict):
        m = message["_meta"]
        return await _fetch_meta_media(m.get("media_id"), m.get("mime_type"))
    inner = message.get("message") or {}
    b64 = inner.get("base64") or message.get("base64")        # bila webhook_base64 aktif di Evolution
    mime = None
    for k in ("imageMessage", "documentMessage", "documentWithCaptionMessage", "videoMessage", "audioMessage"):
        node = inner.get(k) or {}
        node = (node.get("message") or {}).get("documentMessage") or node if k == "documentWithCaptionMessage" else node
        if node:
            mime = node.get("mimetype")
            break
    if not b64:
        try:
            status, body = await _evo_post("/chat/getBase64FromMediaMessage/{instance}",
                                           {"message": {"key": message.get("key") or {}}, "convertToMp4": False}, timeout=60)
        except Exception:  # noqa: BLE001
            logger.exception("evolution getBase64 failed")
            return None
        if status not in (200, 201) or not isinstance(body, dict):
            return None
        b64 = body.get("base64")
        mime = body.get("mimetype") or mime
    if not b64:
        return None
    try:
        return base64.b64decode(b64.split(",", 1)[-1]), (mime or "application/octet-stream").split(";")[0]
    except Exception:  # noqa: BLE001
        return None
