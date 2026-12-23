"""Bot WhatsApp Asisten AI (owner & manager) — gateway Evolution API (keputusan D2), MVP.

- Menghubungkan nomor: di aplikasi (Asisten AI → WhatsApp) pengguna menekan Hubungkan (mengisi nomor WA-nya) → kode 8
  karakter berlaku 10 menit → kirim "LINK ABCD2345" dari WhatsApp ke nomor bot. Pengirim (JID nomor HP atau @lid)
  ditautkan ke akun itu. S-28 / R3-18: kode terikat nomor yang diisi (nomor lain ditolak walau kodenya benar), maks.
  5 percobaan per nomor per jam, kode dikunci setelah 5 kode salah dari nomornya, kedaluwarsa 10 menit.
- Percakapan memakai agen yang sama dengan web (izin = akun ERP); sesi channel "whatsapp" per nomor.
- Lampiran foto/PDF/Excel diunduh dari gateway → lampiran ERP → dibaca agen (OCR, Impor Cerdas, dll.).
- Persetujuan aksi lewat balasan: "SETUJUI 1" / "TOLAK 1" / "SETUJUI SEMUA", butuh PIN (berlaku 15 menit) — D3;
  aksi bernilai > Rp10 jt atau yang nominalnya tidak bisa dipastikan hanya disetujui lewat aplikasi (`limits.py`).
- Nomor usulan mengacu daftar yang ditampilkan ke pengguna (`wa_links.shown_actions`) dan tidak pernah dipakai ulang dalam
  satu percakapan: "SETUJUI 2" selalu usulan yang tadi ditampilkan sebagai nomor 2, atau "sudah diproses".
- Semua pesan masuk/keluar dicatat (wa_messages) tanpa PIN/kode tautan (`redact.py`); admin bisa mencabut akses (wa_links).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.db import get_db
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.runtime_config import get_setting
from core.security import hash_password, load_active_user, run_hash, verify_password

from . import limits, render
from .redact import BARE_PIN, LINK_CMD as _LINK_CMD, PIN_CMD, redact, redact_log
from core.clock import now_local, now_utc as _now

logger = logging.getLogger("aurora.wa_bot")
LINK_TTL = timedelta(minutes=10)
LINK_CODE_LEN = 8                   # S-28: 32⁸ ≈ 10¹² (dulu 6 digit = 10⁶)
LINK_MAX_TRIES = 5                  # S-28: percobaan LINK per nomor/JID per jam, dan kode salah per tautan terikat
LINK_TRY_WINDOW = timedelta(hours=1)
PIN_TTL = timedelta(minutes=15)     # juga batas umur pesan PIN/SETUJUI: yang sampai lebih lambat tidak dijalankan
# Pesan Meta yang lebih tua dari ini ditolak (tanda tangan webhook tidak kedaluwarsa, jadi salinan lama bisa dikirim ulang).
# Meta mengulang pengiriman webhook yang gagal sampai 7 hari → 8 hari agar kiriman resmi yang tertunda tetap diterima.
# Di dalam jendela ini kiriman ganda dicegah id pesan (`wa_messages`, retensi minimum 30 hari; `privacy.delete_my_data`
# menyisakan id-nya).
REPLAY_WINDOW = timedelta(days=8)
CLOCK_SKEW = timedelta(seconds=5)   # toleransi beda jam server dengan jam pesan WhatsApp
RUN_TIMEOUT_S = 480
PERM = "ai.wa.use"
VOICE_NOTE_HINT = (" · Pesan ini dari voice note dan jawaban juga dibacakan sebagai audio: mulai dengan 1–3 kalimat ringkas "
                   "yang enak diucapkan (tanpa tabel/emoji, angka dibulatkan); nama/angka penting yang mungkin salah "
                   "dengar dikonfirmasi dulu sebelum mengusulkan aksi. Persetujuan tetap lewat PIN + SETUJUI, bukan suara.")
HELP = ("*Asisten AI — WhatsApp*\n"
        "• Tanya apa saja: _sales kemarin per toko_, _PO yang menunggu persetujuan_, _buatkan laporan PDF bulan ini_\n"
        "• Kirim foto struk/invoice, PDF, atau file Excel/CSV (ekspor POS, GoFood, mutasi bank) untuk dibaca & diimpor\n"
        "• *PIN 123456* — buka persetujuan 15 menit\n"
        "• *SETUJUI 1* / *TOLAK 1* / *SETUJUI SEMUA* — putuskan usulan aksi (nomor sesuai daftar yang dikirim)\n"
        "• *BARU* — mulai percakapan baru · *BANTUAN* — pesan ini")


def _iso(dt: Optional[datetime] = None) -> str:
    return (dt or _now()).isoformat()


def _code_hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def _phone_key(phone: Optional[str]) -> Optional[str]:
    from services.customer_service import phone_key
    return phone_key(phone)


def _mask(phone: Optional[str]) -> Optional[str]:
    return f"{phone[:4]}••••{phone[-3:]}" if phone and len(phone) > 7 else phone


async def _load_user(user_id: str) -> Optional[dict]:
    """Pengguna aktif untuk bot WA, otomasi & inbox AI. S-12 / R3-02: aturan yang sama dengan login
    (`core.security.load_active_user`: belum dihapus + status active) — dulu hanya `is_active`/`active`, sehingga
    pengguna yang dinonaktifkan lewat dialog Edit (PATCH status) tetap dilayani."""
    return await load_active_user(user_id)


def _can(user: dict) -> bool:
    p = set(user.get("permissions") or [])
    return "*" in p or PERM in p


# ---------------------------------------------------------------- akun (dari aplikasi)

async def my_status(user: dict) -> dict:
    from services import whatsapp_service
    link = await get_db().wa_links.find_one({"user_id": user["id"], "status": {"$in": ["active", "pending"]}}, {"_id": 0},
                                            sort=[("created_at", -1)])
    return {"configured": await whatsapp_service.is_configured(),
            "provider": ((await get_setting("WHATSAPP_PROVIDER")) or "").lower() or None,
            "bot_number": await get_setting("WHATSAPP_BOT_NUMBER"),
            "status": (link or {}).get("status") or "none", "phone": _mask((link or {}).get("phone")),
            "pin_set": bool((link or {}).get("pin_hash")), "notify": (link or {}).get("notify", True),
            "linked_at": (link or {}).get("linked_at"), "code_expires_at": (link or {}).get("code_expires_at")
            if (link or {}).get("status") == "pending" else None}


async def start_link(user: dict, *, phone: Optional[str] = None) -> dict:
    """Kode tautan baru (S-28 / R3-18): 8 karakter CSPRNG (`utils.codes`), berlaku `LINK_TTL`. `phone` (nomor WA
    pengguna) mengikat kode ke nomor itu — kode yang sama dari nomor lain ditolak. Tanpa `phone` (nomor tersembunyi/@lid)
    kode tidak terikat; batas percobaan per JID tetap berlaku."""
    from utils.codes import secure_code
    bind = None
    if phone not in (None, ""):
        bind = _phone_key(str(phone))
        if not bind or not 10 <= len(bind) <= 15:
            raise ValidationError("Nomor WhatsApp tidak valid — contoh 0812xxxxxxx atau 62812xxxxxxx", field="phone")
    db = get_db()
    await db.wa_links.update_many({"user_id": user["id"], "status": "pending"}, {"$set": {"status": "expired"}})
    code = secure_code(LINK_CODE_LEN)
    exp = _now() + LINK_TTL
    active = await db.wa_links.find_one({"user_id": user["id"], "status": "active"}, {"_id": 0, "pin_hash": 1, "notify": 1})
    await db.wa_links.insert_one({"id": str(uuid.uuid4()), "user_id": user["id"], "status": "pending",
                                  "code_hash": _code_hash(code), "code_expires_at": _iso(exp), "jid": None, "phone": None,
                                  "bind_phone": bind, "link_fail": 0,
                                  "pin_hash": (active or {}).get("pin_hash"), "notify": (active or {}).get("notify", True),
                                  "session_id": None, "created_at": _iso(), "deleted_at": None})
    bot = await get_setting("WHATSAPP_BOT_NUMBER")
    return {"code": code, "expires_at": _iso(exp), "bot_number": bot, "bind_phone": _mask(bind),
            "instruction": f"Kirim pesan WhatsApp: LINK {code}" + (f" ke nomor {bot}" if bot else " ke nomor bot")
            + (f" dari nomor {_mask(bind)}" if bind else "")}


async def set_pin(user: dict, pin: str) -> dict:
    if not re.fullmatch(r"\d{6}", str(pin or "")):
        raise ValidationError("PIN harus 6 digit angka")
    if len(set(pin)) == 1 or pin in ("123456", "654321", "012345"):
        raise ValidationError("PIN terlalu mudah ditebak")
    r = await get_db().wa_links.update_many({"user_id": user["id"], "status": {"$in": ["active", "pending"]}},
                                            {"$set": {"pin_hash": await run_hash(hash_password, pin), "pin_verified_at": None,
                                                      "pin_fail": 0}})
    if not r.matched_count:
        raise ValidationError("Hubungkan WhatsApp dulu")
    return await my_status(user)


async def update_me(user: dict, *, notify: Optional[bool] = None) -> dict:
    if notify is not None:
        await get_db().wa_links.update_many({"user_id": user["id"], "status": "active"}, {"$set": {"notify": bool(notify)}})
    return await my_status(user)


async def _audit(user_id: Optional[str], link_id: Optional[str], action: str, **after) -> None:
    """S-19 / R3-15: siklus hidup tautan WA (kanal yang bertindak atas nama pengguna) masuk jejak audit."""
    from core.audit import log as audit_log
    try:
        await audit_log(user_id=user_id, entity_type="wa_link", entity_id=link_id or user_id or "-", action=action,
                        after=after or None)
    except Exception:  # noqa: BLE001 — audit tidak boleh memutus alur bot
        logger.warning("audit wa_link gagal", exc_info=True)


async def unlink(user: dict) -> None:
    r = await get_db().wa_links.update_many({"user_id": user["id"], "status": {"$in": ["active", "pending"]}},
                                            {"$set": {"status": "revoked", "revoked_at": _iso(), "revoked_by": user["id"]}})
    if r.modified_count:
        await _audit(user["id"], None, "wa_unlink", by=user["id"])


async def revoke_for_user(user_id: str, *, reason: str, by: Optional[str] = None) -> int:
    """S-12 / R3-02: pengguna dinonaktifkan → semua tautan WA-nya dicabut (pemilik koleksi wa_links)."""
    r = await get_db().wa_links.update_many(
        {"user_id": user_id, "status": {"$in": ["active", "pending"]}},
        {"$set": {"status": "revoked", "revoked_at": _iso(), "revoked_by": by, "revoked_reason": reason}})
    if r.modified_count:
        await _audit(by, None, "wa_revoke", target_user_id=user_id, reason=reason)
    return r.modified_count


async def list_links() -> list[dict]:
    db = get_db()
    rows = await db.wa_links.find({"status": {"$in": ["active", "pending"]}},
                                  {"_id": 0, "code_hash": 0, "pin_hash": 0, "shown_actions": 0}).sort("created_at", -1).to_list(500)
    names = {u["id"]: u.get("full_name") or u.get("email") async for u in db.users.find(
        {"id": {"$in": [r["user_id"] for r in rows]}}, {"id": 1, "full_name": 1, "email": 1})}
    for r in rows:
        r["user_name"] = names.get(r["user_id"])
        r["phone"] = _mask(r.get("phone"))
        r["messages_7d"] = await db.wa_messages.count_documents({"link_id": r["id"], "created_at": {"$gte": _iso(_now() - timedelta(days=7))}})
    return rows


async def revoke(link_id: str, admin: dict) -> None:
    db = get_db()
    # P1-7 (G1): cabut hanya tautan aktif/menunggu. Dulu tanpa syarat status — cabut ∥ "LINK 123456" bisa
    # menimpa urutan (tautan yang baru dicabut aktif lagi, atau tautan "replaced" tercatat dicabut dua kali).
    r = await db.wa_links.update_one({"id": link_id, "status": {"$in": ["active", "pending"]}},
                                     {"$set": {"status": "revoked", "revoked_at": _iso(), "revoked_by": admin["id"]}})
    if not r.modified_count:
        if not await db.wa_links.find_one({"id": link_id}, {"_id": 1}):
            raise NotFoundError("Tautan WhatsApp")
        return                                                  # sudah dicabut/diganti — tidak ada yang berubah
    await _audit(admin["id"], link_id, "wa_revoke")


async def _activate_link(code: str, jid: str, phone: Optional[str]) -> Optional[dict]:
    """Tukar kode tautan → tautan aktif secara atomik (P1-7/G1). Dulu baca → `update_many(replaced)` → `update_one(active)`
    tanpa syarat: kode yang sama dikirim dua kali / dari dua nomor bersamaan sama-sama lolos (satu kode, dua nomor),
    atau dua tautan saling mengganti sehingga keduanya "replaced". Sekarang: klaim pending→active dengan syarat kode &
    masa berlaku, lalu normalisasi "yang terbaru menang" — tautan aktif lain untuk nomor/akun yang sama diganti."""
    db = get_db()
    now = _iso()
    pk = _phone_key(phone)
    # S-28: kode terikat nomor → hanya nomor itu (nomor pengirim tak terbaca = tidak cocok); kode yang sudah 5× salah
    # dari nomornya terkunci.
    bound = [{"bind_phone": None}] + ([{"bind_phone": pk}] if pk else [])
    link = await db.wa_links.find_one_and_update(
        {"status": "pending", "code_hash": _code_hash(code), "code_expires_at": {"$gt": now},
         "$or": bound, "link_fail": {"$not": {"$gte": LINK_MAX_TRIES}}},
        {"$set": {"status": "active", "jid": jid, "phone": phone, "linked_at": now, "code_hash": None}},
        return_document=ReturnDocument.AFTER)
    if not link:
        if pk:   # kode salah dari nomor yang punya kode terikat → hitung; ke-5 mengunci kode itu
            await db.wa_links.update_many({"status": "pending", "bind_phone": pk}, {"$inc": {"link_fail": 1}})
            await db.wa_links.update_many({"status": "pending", "bind_phone": pk, "link_fail": {"$gte": LINK_MAX_TRIES}},
                                          {"$set": {"status": "expired", "expired_reason": "too_many_attempts"}})
        return None
    link.pop("_id", None)
    flt = {"status": "active", "$or": [{"jid": jid}, {"user_id": link["user_id"]}]}
    actives = await db.wa_links.find(flt, {"_id": 0, "id": 1, "linked_at": 1}).to_list(50)
    newest = max(actives, key=lambda x: (str(x.get("linked_at") or ""), x["id"]))["id"] if actives else link["id"]
    others = [a["id"] for a in actives if a["id"] != newest]
    if others:
        await db.wa_links.update_many({"id": {"$in": others}, "status": "active"},
                                      {"$set": {"status": "replaced", "revoked_at": now}})
    return link if newest == link["id"] else None


# ---------------------------------------------------------------- kirim

async def _log(link: Optional[dict], jid: str, direction: str, kind: str, text: str, msg_id: Optional[str] = None) -> bool:
    """Catat pesan (PIN/kode tautan disamarkan); untuk pesan masuk juga mencegah proses ganda (id pesan gateway unik)."""
    db = get_db()
    text = redact_log(text) if direction == "in" else redact(text)
    doc = {"id": msg_id or str(uuid.uuid4()), "link_id": (link or {}).get("id"), "user_id": (link or {}).get("user_id"),
           "jid": jid, "direction": direction, "type": kind, "text": (text or "")[:2000], "created_at": _iso()}
    if msg_id and await db.wa_messages.find_one({"id": msg_id}, {"_id": 1}):
        return False
    try:
        await db.wa_messages.insert_one(doc)
    except DuplicateKeyError:                                   # kiriman ganda yang datang bersamaan
        return False
    return True


async def send_text(link: Optional[dict], jid: str, text: str) -> bool:
    """Kirim teks (dipecah per batas WA). True bila semua bagian diterima gateway."""
    from services import whatsapp_service
    ok = True
    for part in render.chunks(text):
        res = await whatsapp_service.send_message(jid, part)
        ok = ok and bool((res or {}).get("sent"))
        await _log(link, jid, "out", "text", part)
        await asyncio.sleep(0.4)
    return ok


async def send_to_user(user: dict, *, title: str, text: str, run_id: Optional[str] = None) -> tuple[bool, str]:
    """Kirim hasil (otomasi / notifikasi Asisten AI) ke WhatsApp tertaut pengguna → (berhasil, alasan gagal).
    `run_id` = jawaban agen lengkap (teks + file laporan + grafik)."""
    link = await get_db().wa_links.find_one({"user_id": user["id"], "status": "active"}, {"_id": 0})
    if not link or not link.get("jid"):
        return False, "WhatsApp belum ditautkan"
    if run_id:
        ok = await _deliver_run(link, user, link["jid"], run_id)
    else:
        ok = await send_text(link, link["jid"], f"🔔 *{title}*\n{render.to_whatsapp(text)}")
    return ok, "" if ok else "gateway WhatsApp gagal mengirim"


async def _send_voice(link: dict, jid: str, answer_md: str) -> bool:
    """Balasan suara untuk voice note (TTS_API_URL terisi): ringkasan jawaban → audio → gateway. Teks tetap terkirim
    lebih dulu; kegagalan suara tidak mengulang teks. Audio tidak disimpan."""
    from services import whatsapp_service
    from services.ai import tts
    if not await tts.configured():
        return False
    speech = render.to_speech(answer_md)
    if not speech:
        return False
    out = await tts.synthesize(speech)
    if not out:
        return False
    audio, mime = out
    res = await whatsapp_service.send_audio(jid, audio, mimetype=mime or "audio/mpeg")
    await _log(link, jid, "out", "audio", f"[suara] {speech[:300]}")
    return bool(res.get("sent"))


async def _send_file(link: dict, jid: str, data: bytes, filename: str, mimetype: str, caption: str = "") -> None:
    from services import whatsapp_service
    res = await whatsapp_service.send_media(jid, data, filename=filename, mimetype=mimetype, caption=caption)
    await _log(link, jid, "out", "media", f"[{filename}] {caption}")
    if not res.get("sent"):
        await send_text(link, jid, f"File {filename} siap, tetapi tidak bisa dikirim lewat WA ({res.get('status')}). "
                                   "Unduh dari aplikasi: Asisten AI → Percakapan.")


async def notify(user_id: str, title: str, body: Optional[str] = None) -> None:
    """Notifikasi proaktif (urgent/peringatan) ke WA pengguna yang menautkan nomor & mengizinkan notifikasi."""
    try:
        link = await get_db().wa_links.find_one({"user_id": user_id, "status": "active", "notify": {"$ne": False}}, {"_id": 0})
        if link and link.get("jid"):
            await send_text(link, link["jid"], f"🔔 *{title}*" + (f"\n{body}" if body else ""))
    except Exception:  # noqa: BLE001
        logger.warning("wa notify gagal", exc_info=True)


# ---------------------------------------------------------------- webhook

def _sender(msg: dict) -> tuple[Optional[str], Optional[str]]:
    """→ (jid untuk membalas, nomor HP bila diketahui). JID bisa @s.whatsapp.net atau @lid (nomor tersembunyi)."""
    key = msg.get("key") or {}
    jid = key.get("remoteJid") or msg.get("remoteJid")
    phone = None
    for cand in (jid, key.get("senderPn"), key.get("remoteJidAlt"), key.get("participantPn"), msg.get("senderPn")):
        if cand and str(cand).endswith("@s.whatsapp.net"):
            phone = str(cand).split("@")[0].split(":")[0]
            break
    return jid, phone


def _sent_at(msg: dict) -> Optional[datetime]:
    """Waktu pesan dikirim menurut WhatsApp (`messageTimestamp` detik; Evolution bisa mengirim objek Long). None = tak ada."""
    ts = msg.get("messageTimestamp")
    if isinstance(ts, dict):
        ts = ts.get("low")
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _pin_in(text: str, link: Optional[dict]) -> Optional[str]:
    """PIN dalam pesan: "PIN 135790", atau 6 digit polos bila bot baru saja meminta PIN (pesan pertama sesudahnya)."""
    m = PIN_CMD.match(text or "")
    if m:
        return m.group(1)
    asked = (link or {}).get("pin_prompt_at")
    m = BARE_PIN.match(text or "")
    return m.group(1) if m and asked and datetime.fromisoformat(asked) > _now() - PIN_TTL else None


def _text_and_media(msg: dict) -> tuple[str, Optional[dict]]:
    m = msg.get("message") or {}
    if "ephemeralMessage" in m:
        m = (m["ephemeralMessage"] or {}).get("message") or m
    text = m.get("conversation") or (m.get("extendedTextMessage") or {}).get("text") or ""
    for k in ("imageMessage", "documentMessage", "documentWithCaptionMessage"):
        node = m.get(k)
        if node:
            if k == "documentWithCaptionMessage":
                node = (node.get("message") or {}).get("documentMessage") or node
            return (text or node.get("caption") or "").strip(), {"kind": k, "mimetype": node.get("mimetype"),
                                                                 "filename": node.get("fileName") or node.get("title")}
    if m.get("audioMessage"):
        return "", {"kind": "audioMessage"}
    return text.strip(), None


async def handle_webhook(payload: dict) -> dict:
    ev = str(payload.get("event") or "").lower().replace("_", ".")
    if ev not in ("messages.upsert",):
        return {"ok": True, "ignored": ev or "tanpa event"}
    data = payload.get("data")
    msgs = data if isinstance(data, list) else (data.get("messages") if isinstance(data, dict) and "messages" in data else [data])
    handled = 0
    for msg in msgs or []:
        if not isinstance(msg, dict):
            continue
        key = msg.get("key") or {}
        jid, phone = _sender(msg)
        if key.get("fromMe") or not jid or jid.endswith("@g.us") or jid.startswith("status@"):
            continue
        text, media = _text_and_media(msg)
        db = get_db()
        link = await db.wa_links.find_one({"status": "active", "$or": [{"jid": jid}, *([{"phone": phone}] if phone else [])]}, {"_id": 0})
        if not await _log(link, jid, "in", (media or {}).get("kind") or "text", text, msg_id=key.get("id")):
            continue                                            # pesan yang sama dikirim ulang oleh gateway
        handled += 1
        asyncio.create_task(_safe(_process(link, jid, phone, msg, text, media)))
    return {"ok": True, "handled": handled}


# ---------------------------------------------------------------- Meta WhatsApp Cloud API (resmi)

def verify_meta_signature(raw: bytes, header: Optional[str], app_secret: str) -> bool:
    """`X-Hub-Signature-256: sha256=<hex>` = HMAC-SHA256(app secret, body mentah). Perbandingan waktu-konstan."""
    if not header or not app_secret or not str(header).startswith("sha256="):
        return False
    want = hmac.new(app_secret.encode("utf-8"), raw or b"", hashlib.sha256).hexdigest()
    return secret_equal(want, str(header)[7:].strip().lower())


def secret_equal(a: str, b: str) -> bool:
    """Perbandingan waktu-konstan yang aman untuk teks apa pun — `hmac.compare_digest(str, str)` melempar TypeError bila ada
    huruf non-ASCII, sehingga token/tanda tangan ngawur menjawab 500, bukan 403."""
    return hmac.compare_digest(str(a).encode("utf-8", "surrogatepass"), str(b).encode("utf-8", "surrogatepass"))


def _meta_inner(m: dict) -> Optional[tuple[dict, Optional[dict]]]:
    """Pesan Meta → (isi bergaya Evolution untuk alur yang sama, info media Meta) atau None (jenis tidak didukung)."""
    t = m.get("type")
    if t == "text":
        return {"conversation": (m.get("text") or {}).get("body") or ""}, None
    if t == "interactive":                                     # balasan tombol/daftar → teks pilihannya
        it = m.get("interactive") or {}
        rep = it.get("button_reply") or it.get("list_reply") or {}
        return {"conversation": rep.get("title") or rep.get("id") or ""}, None
    if t == "button":
        return {"conversation": (m.get("button") or {}).get("text") or ""}, None
    node = m.get(t) if t in ("image", "document", "audio") else None
    if not isinstance(node, dict) or not node.get("id"):
        return None
    media = {"media_id": str(node["id"]), "mime_type": node.get("mime_type")}
    if t == "image":
        return {"imageMessage": {"mimetype": node.get("mime_type"), "caption": node.get("caption")}}, media
    if t == "document":
        return {"documentMessage": {"mimetype": node.get("mime_type"), "fileName": node.get("filename"),
                                    "caption": node.get("caption")}}, media
    return {"audioMessage": {"mimetype": node.get("mime_type"), "ptt": bool(node.get("voice"))}}, media


def meta_to_messages(payload: dict, phone_number_id: Optional[str] = None) -> list[dict]:
    """Payload webhook Meta (`object=whatsapp_business_account`, entry[].changes[].value.messages[]) → daftar pesan
    berbentuk Evolution (`key.remoteJid` = <wa_id>@s.whatsapp.net) agar memakai alur bot yang sama (tautan nomor, PIN,
    usulan aksi). Status pengiriman (`value.statuses`) & nomor bisnis lain (phone_number_id berbeda) diabaikan."""
    out: list[dict] = []
    if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
        return out
    for entry in payload.get("entry") or []:
        changes = entry.get("changes") if isinstance(entry, dict) else None
        for ch in changes or []:
            if not isinstance(ch, dict) or ch.get("field") != "messages":
                continue
            val = ch.get("value") or {}
            pid = str((val.get("metadata") or {}).get("phone_number_id") or "")
            if phone_number_id and pid and pid != str(phone_number_id):
                continue
            for m in val.get("messages") or []:
                if not isinstance(m, dict):
                    continue
                frm = re.sub(r"\D", "", str(m.get("from") or ""))
                inner = _meta_inner(m)
                if not frm or not m.get("id") or inner is None:
                    continue
                conv, media = inner
                msg = {"key": {"remoteJid": f"{frm}@s.whatsapp.net", "fromMe": False, "id": str(m["id"])[:200]},
                       "message": conv, "source": "meta", "messageTimestamp": m.get("timestamp")}
                if media:
                    msg["_meta"] = media
                out.append(msg)
    return out


async def handle_meta_webhook(payload: dict) -> dict:
    """Webhook resmi Meta (tanda tangan sudah diverifikasi router). Diproses hanya bila WHATSAPP_PROVIDER=meta — balasan
    dikirim lewat provider aktif, jadi pesan Meta saat provider lain aktif tidak dijawab dari nomor yang salah."""
    provider = ((await get_setting("WHATSAPP_PROVIDER")) or "").strip().lower()
    if provider != "meta":
        return {"ok": True, "ignored": "provider_bukan_meta"}
    msgs = meta_to_messages(payload, await get_setting("META_PHONE_NUMBER_ID"))
    oldest = _now() - REPLAY_WINDOW
    fresh = [m for m in msgs if (_sent_at(m) or oldest) >= oldest]
    if len(fresh) < len(msgs):
        logger.warning("webhook Meta: %d pesan lebih tua dari %d hari diabaikan", len(msgs) - len(fresh), REPLAY_WINDOW.days)
    msgs = fresh
    if not msgs:
        return {"ok": True, "handled": 0}
    return await handle_webhook({"event": "messages.upsert", "data": msgs})


async def health() -> dict:
    """Ringkas untuk kartu kesehatan AI/WA: nomor tertaut & lalu lintas pesan 24 jam."""
    db = get_db()
    since = _iso(_now() - timedelta(hours=24))
    last_in = await db.wa_messages.find_one({"direction": "in"}, {"_id": 0, "created_at": 1}, sort=[("created_at", -1)])
    return {"tertaut": await db.wa_links.count_documents({"status": "active"}),
            "masuk_24j": await db.wa_messages.count_documents({"direction": "in", "created_at": {"$gte": since}}),
            "keluar_24j": await db.wa_messages.count_documents({"direction": "out", "created_at": {"$gte": since}}),
            "pesan_masuk_terakhir": (last_in or {}).get("created_at")}


async def links_of_user(user_id: str, *, projection: Optional[dict] = None, limit: Optional[int] = None) -> list[dict]:
    """Tautan WhatsApp milik pengguna (fungsi baca resmi — ekspor & hapus "data saya", UU PDP)."""
    return await get_db().wa_links.find({"user_id": user_id}, projection).to_list(limit)


async def _link_tries(jid: str) -> int:
    """Jumlah pesan LINK dari JID ini dalam `LINK_TRY_WINDOW` (pesan yang sedang diproses sudah tercatat di wa_messages)."""
    since = _iso(_now() - LINK_TRY_WINDOW)
    return await get_db().wa_messages.count_documents(
        {"jid": jid, "direction": "in", "created_at": {"$gte": since},
         "text": {"$regex": r"^\s*(link|hubungkan|tautkan)\s", "$options": "i"}})


async def _safe(coro) -> None:
    try:
        await coro
    except Exception:  # noqa: BLE001
        logger.exception("wa bot gagal memproses pesan")


async def _process(link: Optional[dict], jid: str, phone: Optional[str], msg: dict, text: str, media: Optional[dict]) -> None:
    db = get_db()
    m = _LINK_CMD.match(text or "")
    if m:
        if await _link_tries(jid) > LINK_MAX_TRIES:   # S-28: batas percobaan per nomor/JID (kode tidak diperiksa)
            await send_text(None, jid, "Terlalu banyak percobaan kode. Coba lagi dalam 1 jam, lalu buat kode baru di "
                                       "aplikasi: Asisten AI → WhatsApp.")
            return
        pend = await _activate_link(m.group(2), jid, phone)
        if not pend:
            await send_text(None, jid, "Kode tidak valid atau sudah kedaluwarsa. Buat kode baru di aplikasi: Asisten AI → WhatsApp.")
            return
        await _audit(pend["user_id"], pend["id"], "wa_link", phone=_mask(phone))
        user = await _load_user(pend["user_id"])
        await send_text({**pend, "status": "active"}, jid,
                        f"✅ Terhubung sebagai *{(user or {}).get('full_name') or 'pengguna'}*.\n"
                        + ("" if pend.get("pin_hash") else "Atur PIN 6 digit di aplikasi (Asisten AI → WhatsApp) untuk menyetujui aksi.\n")
                        + "\n" + HELP)
        return
    if not link:
        # S-12: nomor yang tautannya dicabut karena akunnya dinonaktifkan → beri tahu jelas (tanpa layanan apa pun)
        if await db.wa_links.find_one({"jid": jid, "status": "revoked", "revoked_reason": "user_disabled"}, {"_id": 1}):
            await send_text(None, jid, "Akun Anda tidak punya akses bot WhatsApp. Hubungi admin.")
            return
        recent = await db.wa_messages.find_one({"jid": jid, "direction": "out", "created_at": {"$gte": _iso(_now() - timedelta(hours=6))}})
        if not recent:
            await send_text(None, jid, "Nomor ini belum terhubung ke ERP. Buka aplikasi → Asisten AI → WhatsApp → Hubungkan, "
                                       "lalu kirim kode yang muncul (LINK ABCD2345).")
        return
    user = await _load_user(link["user_id"])
    if not user or not _can(user):
        await send_text(link, jid, "Akun Anda tidak punya akses bot WhatsApp. Hubungi admin.")
        return
    await db.wa_links.update_one({"id": link["id"]}, {"$set": {"last_seen_at": _iso(), "pin_prompt_at": None}})
    cmd = (text or "").strip()
    low = cmd.lower()
    if low in ("bantuan", "help", "menu", "?"):
        await send_text(link, jid, HELP)
        return
    if low in ("baru", "reset", "mulai baru"):
        await db.wa_links.update_one({"id": link["id"]}, {"$set": {"session_id": None}, "$unset": {"shown_actions": ""}})
        await send_text(link, jid, "Percakapan baru dimulai. Silakan bertanya.")
        return
    pin = _pin_in(cmd, link)
    am = re.match(r"^(setujui|approve|ya|tolak|reject)\s+(semua|all|\d{1,3})(?:\s+(.*))?$", low)
    if pin or am:
        sent_at = _sent_at(msg)
        if sent_at and sent_at < _now() - PIN_TTL:              # kiriman tertunda: keadaan mungkin sudah berubah
            await send_text(link, jid, "Pesan Anda terlambat sampai, jadi tidak dijalankan. Kirim ulang bila masih perlu.")
        elif pin:
            await _verify_pin(link, jid, pin)
        else:
            await _decide(link, user, jid, am.group(1) in ("setujui", "approve", "ya"), am.group(2),
                          redact(am.group(3) or ""), sent_at=sent_at)
        return
    cmd = redact(cmd)                                           # PIN yang terselip di kalimat tidak sampai ke agen
    if media and media.get("kind") == "audioMessage":
        from services.ai import stt
        if not await stt.configured():
            await send_text(link, jid, "Pesan suara belum didukung — ketik pertanyaan Anda, ya.")
            return
        from services import whatsapp_service
        got = await whatsapp_service.fetch_media(msg)
        heard = await stt.transcribe(got[0], got[1]) if got else None
        if not heard:
            await send_text(link, jid, "Maaf, pesan suara tidak terdengar jelas. Coba ulangi atau ketik pesannya.")
            return
        heard = redact(heard)
        await send_text(link, jid, f"🎙️ _{heard[:300]}_")
        await _ask_agent(link, user, jid, msg, heard, None, voice=True)
        return
    await _ask_agent(link, user, jid, msg, cmd, media)


async def _verify_pin(link: dict, jid: str, pin: str) -> None:
    db = get_db()
    if not link.get("pin_hash"):
        await send_text(link, jid, "PIN belum diatur. Atur di aplikasi: Asisten AI → WhatsApp.")
        return
    # S-28 / R3-18: jatah percobaan diambil ATOMIK sebelum bcrypt — dulu `pin_fail` dibaca dari dokumen lama lalu `$inc`
    # setelah verifikasi, sehingga tebakan paralel bisa melewati batas 5.
    slot = await db.wa_links.find_one_and_update({"id": link["id"], "pin_fail": {"$not": {"$gte": 5}}},
                                                 {"$inc": {"pin_fail": 1}}, return_document=ReturnDocument.AFTER)
    if not slot:
        await send_text(link, jid, "PIN salah 5 kali — persetujuan lewat WA dikunci. Atur ulang PIN di aplikasi.")
        return
    if await run_hash(verify_password, pin, slot.get("pin_hash") or link["pin_hash"]):
        await db.wa_links.update_one({"id": link["id"]}, {"$set": {"pin_verified_at": _iso(), "pin_fail": 0}})
        await send_text(link, jid, "🔓 PIN benar — persetujuan aktif 15 menit. Balas *SETUJUI <nomor>* / *TOLAK <nomor>*.")
    else:
        await send_text(link, jid, "PIN salah.")


async def _pending(link: dict) -> list[dict]:
    if not link.get("session_id"):
        return []
    from services.ai.agent.actions import pending_for_session
    return await pending_for_session(link["session_id"])


# ---------------------------------------------------------------- nomor usulan (daftar yang ditampilkan)

async def _shown_items(link_id: str, session_id: Optional[str]) -> list[dict]:
    """Daftar bernomor yang sudah ditampilkan di percakapan ini: [{no, id, at}] (`at` = pertama kali ditampilkan)."""
    doc = await get_db().wa_links.find_one({"id": link_id}, {"_id": 0, "shown_actions": 1})
    cur = (doc or {}).get("shown_actions") or {}
    return list(cur.get("items") or []) if session_id and cur.get("session_id") == session_id else []


async def _number(link_id: str, session_id: str, pend: list[dict]) -> list[dict]:
    """Beri nomor usulan yang belum pernah ditampilkan, simpan petanya, kembalikan seluruh daftar.

    Usulan yang masih menunggu mempertahankan nomornya dan nomor yang sudah diputuskan tidak dipakai lagi dalam percakapan
    yang sama — balasan yang dikirim sebelum daftar baru sampai tidak bisa mengenai usulan lain. Tulis dengan syarat `rev`
    (dua daftar yang dikirim bersamaan tidak saling menimpa)."""
    db = get_db()
    for _ in range(5):
        doc = await db.wa_links.find_one({"id": link_id}, {"_id": 0, "shown_actions": 1})
        cur = (doc or {}).get("shown_actions") or {}
        items = list(cur.get("items") or []) if cur.get("session_id") == session_id else []
        known = {i["id"] for i in items}
        new = [a for a in pend if a["id"] not in known]
        if not new:
            return items
        last, at = max((i["no"] for i in items), default=0), _iso()
        items += [{"no": last + n, "id": a["id"], "at": at} for n, a in enumerate(new, 1)]
        items = items[-200:]
        r = await db.wa_links.update_one({"id": link_id, "shown_actions.rev": cur.get("rev")},
                                         {"$set": {"shown_actions": {"session_id": session_id, "items": items,
                                                                     "rev": uuid.uuid4().hex}}})
        if r.matched_count:
            return items
    raise ConflictError("Daftar usulan sedang berubah — coba lagi")


def _rupiah(amount: float) -> str:
    return f"Rp {amount:,.0f}".replace(",", ".")


async def _send_list(link: dict, user: dict, jid: str) -> None:
    """Kirim daftar usulan yang menunggu (bernomor) dan simpan peta nomornya."""
    pend = await _pending(link)
    if not pend:
        return
    no = {i["id"]: i["no"] for i in await _number(link["id"], link["session_id"], pend)}
    lines = ["*Usulan menunggu persetujuan:*"]
    for a in sorted(pend, key=lambda x: no[x["id"]]):
        v = await limits.assess(a, user)
        lines.append(f"{no[a['id']]}. {a['title']} — risiko {a['risk']}" + (f" (≈ {_rupiah(v.amount)})" if v.amount else "")
                     + (" · setujui di aplikasi" if v.app_only else ""))
    lines.append("Balas *PIN <6 digit>* lalu *SETUJUI <nomor>* / *TOLAK <nomor>* / *SETUJUI SEMUA*. "
                 "Aksi > Rp10 jt atau yang nominalnya tidak pasti disetujui lewat aplikasi.")
    await get_db().wa_links.update_one({"id": link["id"]}, {"$set": {"pin_prompt_at": _iso()}})
    await send_text(link, jid, "\n".join(lines))


_STATUS_LABEL = {"done": "sudah dijalankan", "failed": "sudah dijalankan tetapi gagal", "rejected": "sudah ditolak",
                 "cancelled": "sudah dibatalkan", "executing": "sedang dijalankan", "simulated": "sudah disimulasikan"}


async def _pick(link: dict, user: dict, jid: str, which: str, sent_at: Optional[datetime]) -> list[tuple[int, dict]]:
    """Usulan yang dimaksud balasan pengguna → [(nomor, usulan)] yang masih menunggu; kosong = sudah dijawab ke pengguna."""
    from services.ai.agent import actions
    items = await _shown_items(link["id"], link.get("session_id"))
    pend = await _pending(link)
    if not items:                                               # belum pernah ada daftar → tampilkan dulu, jangan menebak
        if pend:
            await _send_list(link, user, jid)
        else:
            await send_text(link, jid, "Tidak ada usulan yang menunggu di percakapan ini.")
        return []
    if sent_at:                                                 # daftar yang tampil sesudah pesan dikirim tidak dihitung
        items = [i for i in items if datetime.fromisoformat(i["at"]) <= sent_at + CLOCK_SKEW]
    waiting = {a["id"]: a for a in pend}
    left = [i for i in items if i["id"] in waiting]
    if which in ("semua", "all"):
        if left:
            return [(i["no"], waiting[i["id"]]) for i in left]
        await send_text(link, jid, "Semua usulan di daftar terakhir sudah diproses.")
    else:
        item = next((i for i in items if i["no"] == int(which)), None)
        if item and item["id"] in waiting:
            return [(item["no"], waiting[item["id"]])]
        rest = f" Yang masih menunggu: {', '.join(str(i['no']) for i in left)}." if left else ""
        if item:
            done = next(iter(await actions.get_many_for_user([item["id"]], user)), None) or {}
            await send_text(link, jid, f"Usulan {item['no']} ({done.get('title') or 'usulan'}) "
                                       f"{_STATUS_LABEL.get(done.get('status'), 'sudah diproses')} — sudah diproses, "
                                       f"tidak ada yang dijalankan.{rest}")
        else:
            await send_text(link, jid, f"Nomor {int(which)} tidak ada di daftar terakhir.{rest}")
    if {a["id"] for a in pend} - {i["id"] for i in items}:      # usulan baru yang belum sempat ditampilkan
        await _send_list(link, user, jid)
    return []


async def _within_limit(link: dict, user: dict, jid: str, picks: list[tuple[int, dict]]) -> list[tuple[int, dict]]:
    """Saring usulan yang boleh disetujui lewat WA; sisanya diberitahukan harus lewat aplikasi."""
    ok, big, unsure = [], [], []
    for no, a in picks:
        v = await limits.assess(a, user)
        (ok if not v.app_only else big if v.amount else unsure).append((no, a))
    where = "harus disetujui lewat aplikasi (Pusat Persetujuan → tab Usulan AI): "
    for rows, why in ((big, "Aksi bernilai di atas Rp10 jt "), (unsure, "Aksi yang nominalnya tidak bisa dipastikan ")):
        if rows:
            await send_text(link, jid, why + where + ", ".join(f"{no}. {a['title']}" for no, a in rows))
    return ok


async def _decide(link: dict, user: dict, jid: str, approve: bool, which: str, reason: str, *,
                  sent_at: Optional[datetime] = None) -> None:
    from services.ai.agent import actions, runtime
    link = await get_db().wa_links.find_one({"id": link["id"]}, {"_id": 0}) or link      # sesi & PIN terkini
    picks = await _pick(link, user, jid, which, sent_at)
    if not picks:
        return
    if approve:
        ver = link.get("pin_verified_at")
        if not ver or datetime.fromisoformat(ver) < _now() - PIN_TTL:
            await get_db().wa_links.update_one({"id": link["id"]}, {"$set": {"pin_prompt_at": _iso()}})
            await send_text(link, jid, "Untuk menyetujui, balas *PIN <6 digit>* dulu (berlaku 15 menit).")
            return
        picks = await _within_limit(link, user, jid, picks)
        if not picks:
            return
    last = None
    lines = []
    for no, a in picks:
        name = f"{no}. {a['title']}"
        try:
            res = await (actions.approve(a["id"], user) if approve else actions.reject(a["id"], user, reason=reason or "via WhatsApp"))
        except Exception as e:  # noqa: BLE001
            lines.append(f"❌ {name} — {str(e)[:150]}")
            continue
        if res.get("already_decided"):                          # keputusan lain (aplikasi / pesan bersamaan) masuk duluan
            lines.append(f"⏹️ {name} — sudah diproses")
            continue
        last = res
        lines.append(f"{'✅' if last['status'] == 'done' else '❌' if last['status'] == 'failed' else '⏹️'} {name}"
                     + (f" — {last.get('error')}" if last.get("status") == "failed" else ""))
    await send_text(link, jid, "\n".join(lines))
    follow = await runtime.continue_after_decisions(last, user) if last else None
    if follow:
        await _deliver_run(link, user, jid, follow["run_id"])
        return
    shown = {i["id"] for i in await _shown_items(link["id"], link.get("session_id"))}
    if any(a["id"] not in shown for a in await _pending(link)):
        await _send_list(link, user, jid)


async def _ask_agent(link: dict, user: dict, jid: str, msg: dict, text: str, media: Optional[dict], *,
                     voice: bool = False) -> None:
    from services import upload_service, whatsapp_service
    from services.ai.agent import runtime
    from services.ai.client import AIPolicyDenied
    db = get_db()
    attachments = []
    if media:
        got = await whatsapp_service.fetch_media(msg)
        if not got:
            await send_text(link, jid, "Lampiran tidak bisa diunduh dari WhatsApp. Coba kirim ulang.")
            return
        data, mime = got
        ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "application/pdf": ".pdf"}.get(mime, "")
        name = media.get("filename") or f"wa-{now_local():%Y%m%d-%H%M%S}{ext}"
        try:
            att = await upload_service.save_upload(file_bytes=data, filename=name, content_type=mime, user=user,
                                                   category="general", source_type="whatsapp")
            attachments.append(att["id"])
        except ValidationError as e:
            await send_text(link, jid, f"Lampiran ditolak: {e}")
            return
    try:
        out = await runtime.start_run(user, message=text or ("(lampiran tanpa pesan)" if attachments else ""),
                                      session_id=link.get("session_id"), attachments=attachments,
                                      context={"path": "WhatsApp",
                                               "title": "Chat WhatsApp di HP — jawab ringkas (≤ 15 baris), tabel kecil, "
                                                        "tanpa tombol tautan; file & grafik dikirim terpisah"
                                                        + (VOICE_NOTE_HINT if voice else "")},
                                      channel="whatsapp")
    except (ValidationError, AIPolicyDenied) as e:      # AI mati / peran dinonaktifkan / batas anggaran → pesan jelas
        await send_text(link, jid, str(e))
        return
    if out["session_id"] != link.get("session_id"):
        await db.wa_links.update_one({"id": link["id"]}, {"$set": {"session_id": out["session_id"]},
                                                         "$unset": {"shown_actions": ""}})
        link["session_id"] = out["session_id"]
    await _deliver_run(link, user, jid, out["run_id"], voice=voice)


async def _deliver_run(link: dict, user: dict, jid: str, run_id: str, *, voice: bool = False) -> bool:
    """Kirim jawaban run (teks, file, grafik, daftar usulan). `voice` = pesan masuk berupa voice note → bila server TTS
    dikonfigurasi, ringkasan jawaban juga dikirim sebagai audio. True bila teks jawaban terkirim."""
    from services.ai.agent import runtime
    t0 = _now()
    told = False
    while True:
        r = await runtime.get_run(run_id, user)
        if r["status"] != "running":
            break
        if not told and (_now() - t0).total_seconds() > 25:
            await send_text(link, jid, "⏳ Sedang dikerjakan…")
            told = True
        if (_now() - t0).total_seconds() > RUN_TIMEOUT_S:
            await send_text(link, jid, "Permintaan ini lama — hasilnya bisa dilihat di aplikasi (Asisten AI → Percakapan).")
            return False
        await asyncio.sleep(1.5)
    ans = r.get("answer") or {}
    ok = False
    if ans.get("text"):
        ok = await send_text(link, jid, render.to_whatsapp(ans["text"]))
        if voice:
            try:
                await _send_voice(link, jid, ans["text"])
            except Exception:  # noqa: BLE001 — suara hanya pelengkap teks
                logger.warning("balasan suara WA gagal", exc_info=True)
    from services.ai.library import get_file_record
    for u in ans.get("ui") or []:
        if u.get("type") == "file":
            f = await get_file_record(u.get("file_id"))
            if f:
                from core.object_storage import get_object
                data, _ = await get_object(f["storage_path"])
                await _send_file(link, jid, data, f["filename"], f.get("content_type") or "application/octet-stream")
        elif u.get("type") == "chart":
            try:
                png = render.chart_png(u["spec"])
                await _send_file(link, jid, png, "grafik.png", "image/png", u["spec"].get("title") or "")
            except Exception:  # noqa: BLE001
                logger.warning("render grafik WA gagal", exc_info=True)
    if any(u.get("type") == "action" for u in ans.get("ui") or []):
        await _send_list(link, user, jid)
    return ok
