"""Ledger persetujuan & hapus data subjek (KP-23; temuan S-20 / K-19; UU 27/2022 tentang Pelindungan Data Pribadi).

Dasar hukum (naskah resmi UU 27/2022, JDIH Kemenkeu — lihat `LEGAL_BASIS`):
- Pasal 20 ayat (2): dasar pemrosesan a) persetujuan eksplisit untuk tujuan tertentu, b) perjanjian / permintaan subjek
  sebelum perjanjian, c) kewajiban hukum pengendali, ...
- Pasal 21-22: persetujuan disertai informasi (legalitas, tujuan, jenis data, retensi, hak) dan dibuat TERTULIS atau
  TEREKAM (boleh elektronik); permintaan yang memuat tujuan lain harus dapat dibedakan jelas — persetujuan per tujuan.
- Pasal 24: pengendali wajib menunjukkan bukti persetujuan → ledger ini (append-only).
- Pasal 9 & 40: subjek berhak menarik persetujuan; pemrosesan dihentikan paling lambat 3 × 24 jam → pengecekan di jalur
  kirim (`is_active`) langsung membaca ledger, sehingga penarikan berlaku seketika.
- Pasal 8 & 43: hak & kewajiban menghapus data; Pasal 16 ayat (2) huruf g: dihapus setelah retensi / atas permintaan,
  "kecuali ditentukan lain oleh peraturan perundang-undangan" → dokumen pajak & uang yang wajib disimpan 10 tahun
  (UU 28/2007 KUP Pasal 28 ayat (11)) TIDAK dihapus (dasar Pasal 20 ayat (2) huruf c).

Model ledger (`consent_ledger`, append-only — modul ini hanya `insert_one`; umur lewat job `data_retention`): satu
peristiwa per baris {subject_type, subject_id, subject_refs, purpose, action grant|withdraw|erase, legal_basis, channel,
evidence, policy_version, recorded_at, seq, recorded_by, outlet_id}. Kontak (telepon/email) TIDAK disimpan polos: kunci
`phone:<hmac>` / `email:<hmac>` (HMAC-SHA256, kunci `PII_HASH_KEY`, bawaan JWT_SECRET). Persetujuan aktif = peristiwa
TERAKHIR untuk tujuan itu (atau `erase`) pada salah satu kunci subjek adalah `grant`. Tidak ada peristiwa = tidak aktif
(fail-closed). Pesan transaksional (poin, reservasi, struk) tidak memerlukan persetujuan pemasaran.

PERLU VERIFIKASI KONSULTAN (UU PDP): masa simpan ledger (bawaan 5 tahun, `RETENTION_CONSENT_LEDGER_DAYS`), apakah
konfirmasi lisan yang dicatat kasir memenuhi "persetujuan terekam" Pasal 22, batas "salinan identitas minimum" pada
dokumen uang, dan dasar pemrosesan data pelamar (dipakai Pasal 20 ayat (2) huruf b).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time
import uuid
from typing import Iterable, Optional

from core.db import get_db
from core.exceptions import ConflictError, NotFoundError, ValidationError, require_fields
from core.clock import now_iso as _now

logger = logging.getLogger("aurora.consent")

POLICY_VERSION = "2026-12-25"
UU_PDP_URL = ("https://jdih.kemenkeu.go.id/download/46c17b53-4a45-411c-9b76-c6799e5769fc/"
              "UU_Nomor_27_Tahun_2022%20Perlindungan%20Data%20Pribadi.pdf")

SUBJECT_TYPES = {"customer": "Pelanggan/member loyalty", "contact": "Kontak pemasaran (WA/email, bukan member)",
                 "job_applicant": "Pelamar kerja"}
ACTIONS = ("grant", "withdraw")          # `erase` hanya lewat erase_subject
CHANNELS = ("web", "kasir", "whatsapp", "admin", "form_publik", "impor", "sistem")
LEGAL_BASIS = {
    "consent": "UU 27/2022 Pasal 20 ayat (2) huruf a — persetujuan eksplisit per tujuan",
    "contract": "UU 27/2022 Pasal 20 ayat (2) huruf b — perjanjian / permintaan subjek sebelum perjanjian",
    "legal_obligation": "UU 27/2022 Pasal 20 ayat (2) huruf c — kewajiban hukum (mis. UU KUP Pasal 28 ayat (11))",
    "subject_request": "UU 27/2022 Pasal 8 & Pasal 43 — permintaan penghapusan oleh subjek",
}
# Teks yang ditampilkan saat meminta persetujuan (Pasal 21 ayat (1): legalitas, tujuan, jenis data, retensi, hak).
PURPOSES: dict[str, dict] = {
    "loyalty_membership": {
        "label": "Keanggotaan loyalty", "legal_basis": "consent", "subject_types": ("customer",),
        "text": "Saya setuju FnB Group memproses nama, nomor HP, email, dan riwayat transaksi saya untuk keanggotaan "
                "loyalty (poin, tier, hadiah) selama keanggotaan aktif. Saya dapat melihat, memperbaiki, menarik "
                "persetujuan, atau meminta penghapusan data kapan saja (UU 27/2022).",
    },
    "marketing_whatsapp": {
        "label": "Promosi lewat WhatsApp", "legal_basis": "consent", "subject_types": ("customer", "contact"),
        "text": "Saya setuju menerima promosi & penawaran FnB Group lewat WhatsApp. Persetujuan dapat ditarik kapan "
                "saja dan tidak mencakup pesan transaksi (poin, reservasi).",
    },
    "marketing_email": {
        "label": "Promosi lewat email", "legal_basis": "consent", "subject_types": ("customer", "contact"),
        "text": "Saya setuju menerima promosi & penawaran FnB Group lewat email. Persetujuan dapat ditarik kapan saja.",
    },
    "recruitment": {
        "label": "Proses rekrutmen", "legal_basis": "contract", "subject_types": ("job_applicant",),
        "text": "Data lamaran (nama, email, telepon, surat lamaran) diproses untuk seleksi kerja atas permintaan "
                "pelamar dan disimpan paling lama 365 hari.",
    },
}
ALL_PURPOSES = "all"                      # dipakai peristiwa `erase` (berlaku untuk semua tujuan)
MARKETING_PURPOSE = {"whatsapp": "marketing_whatsapp", "email": "marketing_email"}


# ── kunci subjek (tanpa PII polos) ─────────────────────────────────────────────────────────────────────────────
def _hash_key() -> bytes:
    key = os.environ.get("PII_HASH_KEY") or os.environ.get("JWT_SECRET") or ""
    if not key:
        raise RuntimeError("PII_HASH_KEY/JWT_SECRET belum diatur")
    return key.encode()


def _hmac(kind: str, value: str) -> str:
    return hmac.new(_hash_key(), f"{kind}:{value}".encode(), hashlib.sha256).hexdigest()


def phone_ref(phone: Optional[str]) -> Optional[str]:
    from services.customer_service import phone_key
    key = phone_key(phone)
    return f"phone:{_hmac('phone', key)}" if key else None


def email_ref(email: Optional[str]) -> Optional[str]:
    e = str(email or "").strip().lower()
    return f"email:{_hmac('email', e)}" if e and "@" in e else None


def _refs(*items: Optional[str]) -> list[str]:
    out: list[str] = []
    for r in items:
        if r and r not in out:
            out.append(r)
    return out


async def _customer_identity(customer_id: str) -> Optional[dict]:
    from services.customer_service import get_customer_identity
    return await get_customer_identity(get_db(), customer_id)


async def _applicant_identity(application_id: str) -> Optional[dict]:
    from services.job_application_service import get_applicant_identity
    return await get_applicant_identity(application_id)


async def resolve_subject(subject_type: str, subject_id: Optional[str] = None, *, phone: Optional[str] = None,
                          email: Optional[str] = None, writable: bool = False) -> tuple[str, list[str]]:
    """(subject_id, subject_refs). Pelanggan/pelamar harus ada (404); kontak cukup telepon/email.
    `writable=True`: subjek yang datanya sudah dihapus tidak bisa diberi persetujuan baru (409 ALREADY_ERASED)."""
    if subject_type not in SUBJECT_TYPES:
        raise ValidationError(f"subject_type harus salah satu: {', '.join(SUBJECT_TYPES)}", field="subject_type")
    if subject_type == "contact":
        refs = _refs(phone_ref(phone), email_ref(email))
        if not refs:
            raise ValidationError("Kontak pemasaran wajib punya nomor HP atau email yang valid", field="phone")
        return refs[0], refs
    if not isinstance(subject_id, str) or not subject_id.strip():
        raise ValidationError("subject_id wajib diisi", field="subject_id")
    if subject_type == "customer":
        ident = await _customer_identity(subject_id)
        if not ident:
            raise NotFoundError("Pelanggan tidak ditemukan")
        refs = _refs(f"customer:{subject_id}", phone_ref(ident.get("phone_key") or ident.get("phone")),
                     email_ref(ident.get("email")), phone_ref(phone), email_ref(email))
    else:
        ident = await _applicant_identity(subject_id)
        if not ident:
            raise NotFoundError("Lamaran tidak ditemukan")
        refs = _refs(f"job_applicant:{subject_id}", email_ref(ident.get("email")), phone_ref(ident.get("phone")))
    if writable and ident.get("erased_at"):
        raise ConflictError("Data subjek ini sudah dihapus", code="ALREADY_ERASED")
    return subject_id, refs


# ── tulis (append-only) ────────────────────────────────────────────────────────────────────────────────────────
def _clean_evidence(evidence) -> dict:
    ev = evidence if isinstance(evidence, dict) else {}
    out = {k: str(ev[k])[:500] for k in ("method", "text_version", "reference", "note") if ev.get(k) not in (None, "")}
    return out


async def _append(*, subject_type: str, subject_id: str, refs: list[str], purpose: str, action: str, legal_basis: str,
                  channel: str, evidence: dict, recorded_by: Optional[str], outlet_id: Optional[str]) -> dict:
    doc = {"id": str(uuid.uuid4()), "subject_type": subject_type, "subject_id": subject_id, "subject_refs": refs,
           "purpose": purpose, "action": action, "legal_basis": legal_basis, "channel": channel,
           "evidence": evidence, "policy_version": POLICY_VERSION, "recorded_at": _now(), "seq": time.time_ns(),
           "recorded_by": recorded_by, "outlet_id": outlet_id}
    await get_db().consent_ledger.insert_one(doc)
    doc.pop("_id", None)
    return doc


async def record(*, subject_type: str, purpose: str, action: str, channel: str, recorded_by: Optional[str],
                 subject_id: Optional[str] = None, phone: Optional[str] = None, email: Optional[str] = None,
                 evidence: Optional[dict] = None, outlet_id: Optional[str] = None) -> dict:
    """Catat pemberian / penarikan persetujuan (peristiwa baru; baris lama tidak diubah)."""
    meta = PURPOSES.get(purpose)
    if not meta:
        raise ValidationError(f"purpose harus salah satu: {', '.join(PURPOSES)}", field="purpose")
    if action not in ACTIONS:
        raise ValidationError("action harus grant atau withdraw", field="action")
    if channel not in CHANNELS:
        raise ValidationError(f"channel harus salah satu: {', '.join(CHANNELS)}", field="channel")
    if subject_type not in meta["subject_types"]:
        raise ValidationError(f"Tujuan {purpose} tidak berlaku untuk subjek {subject_type}", field="purpose")
    ev = _clean_evidence(evidence)
    if action == "grant" and meta["legal_basis"] == "consent":
        # Pasal 22: persetujuan tertulis/terekam atas informasi yang ditampilkan → versi teks & cara wajib dicatat
        if not ev.get("method"):
            raise ValidationError("Bukti persetujuan wajib: evidence.method (mis. centang_form_web, konfirmasi_kasir)",
                                  field="evidence")
        ev.setdefault("text_version", POLICY_VERSION)
    sid, refs = await resolve_subject(subject_type, subject_id, phone=phone, email=email, writable=True)
    return _public(await _append(subject_type=subject_type, subject_id=sid, refs=refs, purpose=purpose, action=action,
                                 legal_basis=meta["legal_basis"], channel=channel, evidence=ev,
                                 recorded_by=recorded_by, outlet_id=outlet_id))


async def record_api(payload, *, user: dict) -> dict:
    """Body API staf: {subject_type, subject_id | phone | email, purpose, action, channel?, evidence?}."""
    require_fields(payload, "subject_type", "purpose", "action")
    if payload.get("action") == "grant" and not isinstance(payload.get("evidence"), dict):
        raise ValidationError("Bukti persetujuan wajib (evidence.method, mis. formulir bertanda tangan)",
                              field="evidence")
    return await record(subject_type=str(payload["subject_type"]), subject_id=payload.get("subject_id"),
                        phone=payload.get("phone"), email=payload.get("email"), purpose=str(payload["purpose"]),
                        action=str(payload["action"]), channel=str(payload.get("channel") or "admin"),
                        evidence=payload.get("evidence"), recorded_by=user.get("id"),
                        outlet_id=payload.get("outlet_id"))


# ── baca ───────────────────────────────────────────────────────────────────────────────────────────────────────
_PUBLIC = ("id", "subject_type", "subject_id", "purpose", "action", "legal_basis", "channel", "evidence",
           "policy_version", "recorded_at", "recorded_by", "outlet_id")


def _public(doc: dict) -> dict:
    return {k: doc.get(k) for k in _PUBLIC}


async def _latest(refs: Iterable[str], purpose: str) -> Optional[dict]:
    refs = [r for r in refs if r]
    if not refs:
        return None
    docs = await get_db().consent_ledger.find(
        {"subject_refs": {"$in": refs}, "purpose": {"$in": [purpose, ALL_PURPOSES]}}, {"_id": 0}
    ).sort("seq", -1).limit(1).to_list(1)
    return docs[0] if docs else None


async def is_active(purpose: str, *, customer_id: Optional[str] = None, phone: Optional[str] = None,
                    email: Optional[str] = None) -> bool:
    """Persetujuan aktif untuk tujuan ini? (fail-closed: tanpa peristiwa / galat → False)."""
    try:
        refs = _refs(phone_ref(phone), email_ref(email))
        if customer_id:
            ident = await _customer_identity(customer_id)
            refs = _refs(f"customer:{customer_id}", *refs,
                         phone_ref((ident or {}).get("phone_key") or (ident or {}).get("phone")),
                         email_ref((ident or {}).get("email")))
        last = await _latest(refs, purpose)
    except Exception:  # noqa: BLE001 — pemasaran tidak dikirim bila ledger tidak terbaca
        logger.exception("consent check failed (purpose=%s)", purpose)
        return False
    return bool(last and last["action"] == "grant")


async def allows_marketing(channel: str, to: str) -> bool:
    """Gerbang kirim pesan pemasaran (`whatsapp_service.send_message` / `email_service.send_email`, purpose=marketing)."""
    purpose = MARKETING_PURPOSE.get(channel)
    if not purpose or not to:
        return False
    if channel == "email":
        return await is_active(purpose, email=to)
    return await is_active(purpose, phone=to)


async def subject_status(subject_type: str, subject_id: Optional[str] = None, *, phone: Optional[str] = None,
                         email: Optional[str] = None, history: bool = True) -> dict:
    sid, refs = await resolve_subject(subject_type, subject_id, phone=phone, email=email)
    events = await get_db().consent_ledger.find({"subject_refs": {"$in": refs}}, {"_id": 0}) \
        .sort("seq", -1).limit(200).to_list(200)
    status = {}
    for purpose, meta in PURPOSES.items():
        if subject_type not in meta["subject_types"]:
            continue
        last = next((e for e in events if e["purpose"] in (purpose, ALL_PURPOSES)), None)
        status[purpose] = {"label": meta["label"], "active": bool(last and last["action"] == "grant"),
                           "last_action": last["action"] if last else None,
                           "recorded_at": last["recorded_at"] if last else None,
                           "channel": last["channel"] if last else None, "legal_basis": meta["legal_basis"]}
    out = {"subject_type": subject_type, "subject_id": sid, "status": status,
           "erased": any(e["action"] == "erase" for e in events)}
    if history:
        out["events"] = [_public(e) for e in events]
    return out


def purposes_catalog() -> dict:
    return {"policy_version": POLICY_VERSION, "legal_basis": LEGAL_BASIS, "source": UU_PDP_URL,
            "purposes": {k: {"label": v["label"], "legal_basis": v["legal_basis"], "text": v["text"],
                             "subject_types": list(v["subject_types"])} for k, v in PURPOSES.items()},
            "subject_types": SUBJECT_TYPES, "channels": list(CHANNELS)}


# ── hapus data subjek ──────────────────────────────────────────────────────────────────────────────────────────
RETAINED = [
    {"data": "Jurnal, invoice, faktur pajak, penjualan harian, pembayaran & nominal DP reservasi",
     "dasar": "UU 28/2007 (KUP) Pasal 28 ayat (11) — simpan 10 tahun; UU 27/2022 Pasal 16 ayat (2) huruf g & Pasal 20 "
              "ayat (2) huruf c"},
    {"data": "Nama tamu pada reservasi yang membawa uang (DP) — salinan identitas minimum dokumen kas",
     "dasar": "UU 28/2007 (KUP) Pasal 28 ayat (11) — perlu verifikasi konsultan"},
    {"data": "Jejak audit (tanpa isi PII) & ledger persetujuan (kunci HMAC, tanpa kontak polos)",
     "dasar": "UU 27/2022 Pasal 24 (bukti persetujuan) & Pasal 16 ayat (2) huruf h (dapat dibuktikan)"},
]


async def erase_subject(payload, *, user: dict) -> dict:
    """Anonimkan PII subjek (pelanggan / pelamar). Dokumen pajak & uang tidak disentuh. Peristiwa `erase` di ledger +
    jejak audit (tanpa nilai PII). Penghapusan ulang → 409 ALREADY_ERASED."""
    from core.audit import log as audit_log
    from core.tx import run_in_transaction
    require_fields(payload, "subject_type", "subject_id", "reason")
    subject_type, subject_id = str(payload["subject_type"]), str(payload["subject_id"])
    reason = str(payload["reason"]).strip()[:500]
    if subject_type not in ("customer", "job_applicant"):
        raise ValidationError("Penghapusan berlaku untuk subject_type customer atau job_applicant", field="subject_type")
    if not reason:
        raise ValidationError("Alasan / dasar permintaan wajib diisi", field="reason")
    if subject_type == "customer":
        ident = await _customer_identity(subject_id)
    else:
        ident = await _applicant_identity(subject_id)
    if not ident:
        raise NotFoundError("Subjek tidak ditemukan")
    if ident.get("erased_at"):
        raise ConflictError("Data subjek ini sudah dihapus", code="ALREADY_ERASED")
    # kunci ledger dihitung SEBELUM kontak dihapus → riwayat & peristiwa erase tetap tertaut (tanpa PII polos)
    _sid, refs = await resolve_subject(subject_type, subject_id)
    uid = user.get("id")
    evidence = _clean_evidence({"method": "permintaan_subjek", "reference": payload.get("request_reference"),
                                "note": reason})

    async def _write() -> dict:
        summary: dict = {}
        if subject_type == "customer":
            from services._reservation.privacy import anonymize_member_reservations
            from services.customer_service import anonymize_customer
            res = await anonymize_member_reservations(member_id=subject_id,
                                                      phone=ident.get("phone_key") or ident.get("phone"),
                                                      erased_by=uid)
            if res["reservation_ids"]:
                # antrean notifikasi reservasi (koleksi bersama) memuat nomor & nama tamu
                await get_db().notification_queue.update_many(
                    {"reservation_id": {"$in": res["reservation_ids"]}},
                    {"$set": {"recipient": None, "message": "[dihapus — UU PDP]"}})
            from services.site_message_service import anonymize_contact
            contacts = await anonymize_contact(phone=ident.get("phone"), email=ident.get("email"), erased_by=uid)
            done = await anonymize_customer(get_db(), subject_id, erased_by=uid)
            if not done:
                raise ConflictError("Data subjek ini sudah dihapus", code="ALREADY_ERASED")
            summary = {"fields": done["fields"], "reservations": {k: v for k, v in res.items()
                                                                  if k != "reservation_ids"}, "site_messages": contacts}
        else:
            from services.job_application_service import anonymize_application
            done = await anonymize_application(subject_id, erased_by=uid)
            if not done:
                raise ConflictError("Data subjek ini sudah dihapus", code="ALREADY_ERASED")
            await get_db().notifications.update_many(
                {"type": "job_application", "link": f"/hr/job-applications?id={subject_id}"},
                {"$set": {"body": "Lamaran (data pelamar dihapus — UU PDP)"}})
            summary = {"fields": done["fields"]}
        await _append(subject_type=subject_type, subject_id=subject_id, refs=refs, purpose=ALL_PURPOSES,
                      action="erase", legal_basis="subject_request", channel="admin", evidence=evidence,
                      recorded_by=uid, outlet_id=None)
        return summary

    summary = await run_in_transaction(_write)
    await audit_log(user_id=uid, entity_type="data_subject", entity_id=f"{subject_type}:{subject_id}",
                    action="erase", before={"pii_fields": summary["fields"]},
                    after={"erased": True, **({"reservations": summary["reservations"]}
                                              if "reservations" in summary else {})},
                    reason=f"UU PDP — {reason}")
    return {"subject_type": subject_type, "subject_id": subject_id, "erased": True, **summary, "retained": RETAINED}
