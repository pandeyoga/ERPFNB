"""/api/wa — bot WhatsApp Asisten AI (Evolution API, atau Meta WhatsApp Cloud API resmi).

- POST /api/wa/webhook?token=<WHATSAPP_WEBHOOK_SECRET> — dipanggil gateway Evolution (event MESSAGES_UPSERT); tanpa login.
- GET  /api/wa/webhook/meta — verifikasi langganan webhook Meta (`hub.mode=subscribe`, `hub.verify_token` =
  META_WEBHOOK_VERIFY_TOKEN → balas `hub.challenge` apa adanya).
- POST /api/wa/webhook/meta — pesan masuk Meta; WAJIB `X-Hub-Signature-256` = HMAC-SHA256(META_APP_SECRET, body mentah),
  selain itu 403. Pesan teks/foto/dokumen/voice note masuk alur bot yang sama (aksi tetap usulan + PIN).
- Ukuran body webhook dibatasi di aplikasi sebelum diurai / tanda tangan dihitung (413), tidak bergantung pada proxy.
- /api/wa/me, /link, /pin — pengguna menautkan nomornya sendiri (izin ai.wa.use).
- /api/wa/links, /test — admin AI (ai.agent.admin): daftar nomor terhubung, cabut akses, kirim pesan uji.
"""
import json
import re

from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import Field

from core.config import settings
from core.exceptions import AuroraException, ForbiddenError, ValidationError, ok_envelope
from core.runtime_config import get_setting
from core.security import require_perm
from models.ai_in import WaMeIn, WaPinIn, WaTestIn
from models.money_in import BodyIn, Short
from services.wa_bot import service as wa

router = APIRouter(prefix="/api/wa", tags=["whatsapp-bot"])
USE, ADMIN = "ai.wa.use", "ai.agent.admin"
META_MAX_BODY = 4 * 1024 * 1024         # Meta: payload webhook maksimal 3 MB (media diunduh terpisah lewat Graph)
# Evolution bisa menyertakan media base64 (4/3 ukuran asli) di webhook: batas unggah ERP + ruang untuk amplop JSON
EVOLUTION_MAX_BODY = max(40, settings.max_upload_mb * 4 // 3 + 4) * 1024 * 1024


async def _read_body(request: Request, limit: int) -> bytes:
    """Body mentah, berhenti begitu melewati `limit` (Content-Length diperiksa dulu; tanpa header/tidak jujur → dihitung)."""
    too_big = AuroraException("Body webhook terlalu besar", code="PAYLOAD_TOO_LARGE", status_code=413)
    declared = request.headers.get("content-length") or ""
    if declared.isdigit() and int(declared) > limit:
        raise too_big
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise too_big
    return bytes(buf)


def _json(raw: bytes) -> dict:
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:                  # termasuk UnicodeDecodeError & JSONDecodeError
        raise ValidationError("Body bukan JSON")
    return payload if isinstance(payload, dict) else {}


@router.post("/webhook", summary="Webhook pesan masuk dari Evolution API")
async def webhook(request: Request, token: str = Query("")):
    secret = await get_setting("WHATSAPP_WEBHOOK_SECRET")
    if not secret:
        raise ForbiddenError("Webhook WhatsApp belum dikonfigurasi (WHATSAPP_WEBHOOK_SECRET)")
    if not wa.secret_equal(token, str(secret)):
        raise ForbiddenError("Token webhook salah")
    return ok_envelope(await wa.handle_webhook(_json(await _read_body(request, EVOLUTION_MAX_BODY))))


_CHALLENGE = re.compile(r"^[A-Za-z0-9_.-]{1,200}$")


@router.get("/webhook/meta", summary="Verifikasi webhook Meta WhatsApp Cloud API (hub.challenge)",
            response_class=PlainTextResponse)
async def meta_verify(hub_mode: str = Query("", alias="hub.mode"), hub_verify_token: str = Query("", alias="hub.verify_token"),
                      hub_challenge: str = Query("", alias="hub.challenge")):
    token = await get_setting("META_WEBHOOK_VERIFY_TOKEN")
    if not token:
        raise ForbiddenError("Webhook Meta belum dikonfigurasi (META_WEBHOOK_VERIFY_TOKEN)")
    if hub_mode != "subscribe" or not wa.secret_equal(hub_verify_token, str(token)):
        raise ForbiddenError("Token verifikasi webhook Meta salah")
    if not _CHALLENGE.match(hub_challenge or ""):
        raise ValidationError("hub.challenge tidak valid", field="hub.challenge")
    return PlainTextResponse(hub_challenge)


@router.post("/webhook/meta", summary="Webhook pesan masuk Meta WhatsApp Cloud API (tanda tangan X-Hub-Signature-256)")
async def meta_webhook(request: Request):
    secret = await get_setting("META_APP_SECRET")
    if not secret:
        raise ForbiddenError("Webhook Meta belum dikonfigurasi (META_APP_SECRET)")
    raw = await _read_body(request, META_MAX_BODY)
    if not wa.verify_meta_signature(raw, request.headers.get("x-hub-signature-256"), str(secret)):
        raise ForbiddenError("Tanda tangan webhook Meta tidak valid")
    return ok_envelope(await wa.handle_meta_webhook(_json(raw)))


@router.get("/me", summary="Status WhatsApp saya")
async def me(user: dict = Depends(require_perm(USE))):
    return ok_envelope(await wa.my_status(user))


class WaLinkIn(BodyIn):
    phone: Optional[Short] = Field(None, description="Nomor WhatsApp pengguna (0812… / 62812…): kode hanya berlaku dari "
                                                     "nomor ini (S-28). Kosong = nomor tersembunyi (@lid), kode tidak terikat")


@router.post("/link", summary="Buat kode untuk menghubungkan nomor WhatsApp")
async def link(payload: Optional[WaLinkIn] = None, user: dict = Depends(require_perm(USE))):
    return ok_envelope(await wa.start_link(user, phone=(payload.phone if payload else None)))


@router.post("/pin", summary="Atur PIN persetujuan lewat WhatsApp")
async def pin(payload: WaPinIn, user: dict = Depends(require_perm(USE))):
    return ok_envelope(await wa.set_pin(user, payload.pin or ""))


@router.patch("/me", summary="Ubah pengaturan WhatsApp saya")
async def update_me(payload: WaMeIn, user: dict = Depends(require_perm(USE))):
    return ok_envelope(await wa.update_me(user, notify=payload.notify))


@router.delete("/me", summary="Putuskan WhatsApp saya")
async def unlink(user: dict = Depends(require_perm(USE))):
    await wa.unlink(user)
    return ok_envelope({"unlinked": True})


@router.get("/links", summary="Daftar nomor WhatsApp terhubung (admin)")
async def links(user: dict = Depends(require_perm(ADMIN))):
    return ok_envelope(await wa.list_links())


@router.delete("/links/{link_id}", summary="Cabut akses nomor WhatsApp (admin)")
async def revoke(link_id: str, user: dict = Depends(require_perm(ADMIN))):
    await wa.revoke(link_id, user)
    return ok_envelope({"revoked": True})


@router.post("/test", summary="Kirim pesan uji WhatsApp (admin)")
async def test(payload: WaTestIn, user: dict = Depends(require_perm(ADMIN))):
    from services import whatsapp_service
    to, text = payload.to or "", payload.text or "Tes dari FnB Group ERP ✅"
    if not to:
        raise ValidationError("Nomor tujuan wajib diisi")
    return ok_envelope(await whatsapp_service.send_message(to, text))
