"""Pengajuan jurnal manual — pemisahan tugas pembuat & pemosting (P3; L-42 / A1-15 / E-32, sisa P2-5).

P2-5 memasang SoD di voucher kas/bank, nota, payment run, invoice AR & AP, tetapi JE manual tetap langsung `posted` oleh
pembuatnya: satu orang bisa merekayasa jurnal tanpa pemeriksa. Sekarang:
- posting langsung (`POST /api/finance/journals/manual`) = pembuat memposting sendiri → `enforce_sod(action="post_now")`
  di `post_manual_journal(sod=True)`: 403 `APPROVAL_SOD_VIOLATION` kecuali izin eksplisit `finance.sod.override`
  (dicatat audit `sod_override`);
- tanpa izin itu jurnal DIAJUKAN (`submit: true`) → koleksi `manual_journal_requests` berstatus `submitted`, divalidasi
  dengan aturan JE manual yang sama (`prepare_manual_journal`: baris, akun, periode, lingkup toko) tanpa menyentuh buku
  besar;
- pengguna LAIN berizin `finance.journal_entry.post` memposting (`submitted → posting → posted`, klaim `core.claims`):
  jurnal `created_by` = pembuat, `posted_by` = pemosting, `source_id` = id pengajuan (index unik JE → posting ganda/
  bersamaan tetap satu jurnal; penyapu klaim menyelesaikan/melepas `posting` yang macet) — atau menolak (`rejected`,
  alasan wajib). Pembuat yang memosting pengajuannya sendiri tetap kena SoD.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition, claimed
from core.db import get_db, serialize
from core.exceptions import ForbiddenError, ValidationError
from core.money import dual
from services._money.spec import mark as money_mark

COLL = "manual_journal_requests"
SUBMITTED, POSTING, POSTED, REJECTED = "submitted", "posting", "posted", "rejected"
STATUSES = (SUBMITTED, POSTING, POSTED, REJECTED)
_PAYLOAD_KEYS = ("entry_date", "description", "outlet_id", "vendor_id", "lines", "attachment_ids", "reference", "learn",
                 "auto_reverse", "allow_duplicate_evidence")
_BUSY = "Pengajuan jurnal sudah diposting/ditolak/sedang diproses pengguna lain — muat ulang halaman"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _name(user: dict) -> Optional[str]:
    return user.get("full_name") or user.get("name") or user.get("email")


async def submit_request(payload: dict, *, user: dict) -> dict:
    """Ajukan JE manual (belum diposting). Validasi = posting langsung, dengan izin & lingkup pembuat."""
    from services._finance.journals import prepare_manual_journal
    prep = await prepare_manual_journal(payload, user=user)
    clean = {k: payload[k] for k in _PAYLOAD_KEYS if payload.get(k) is not None}
    clean["entry_date"] = prep["entry_date"]
    doc = {
        "id": str(uuid.uuid4()), "status": SUBMITTED, "payload": clean, "entry_date": prep["entry_date"],
        "period": prep["period"], "description": payload.get("description", ""), "outlet_id": payload.get("outlet_id"),
        "lines": prep["lines"], **dual("total", prep["dr_sen"]), **money_mark(COLL), "auto_reverse": bool(payload.get("auto_reverse")),
        "created_by": user["id"], "created_by_name": _name(user), "created_at": _now(), "updated_at": _now(),
        "deleted_at": None,
    }
    await get_db()[COLL].insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="journal_entry", entity_id=doc["id"], action="submit",
                    after={"entry_date": doc["entry_date"], "total": doc["total"], "lines": len(doc["lines"])})
    return {**serialize(doc), "submitted": True}


async def list_requests(*, user: dict, status: Optional[str] = SUBMITTED, limit: int = 100) -> list[dict]:
    """Pengajuan jurnal dalam lingkup toko pengguna (pengajuan tanpa toko = tingkat Group), terbaru dulu."""
    from core.security import scoped_query
    q: dict = {"deleted_at": None}
    if status:
        if status not in STATUSES:
            raise ValidationError(f"status: {' | '.join(STATUSES)}", field="status")
        q["status"] = status
    rows = await get_db()[COLL].find(scoped_query(user, q), {"_id": 0, "payload": 0}).sort(
        "created_at", -1).to_list(limit)
    return [serialize(r) for r in rows]


async def _load(rid: str, user: dict) -> dict:
    from core.security import load_scoped
    return serialize(await load_scoped(COLL, rid, user, label="Pengajuan jurnal", projection={"_id": 0}))


async def post_request(rid: str, *, user: dict) -> dict:
    """Posting pengajuan oleh pengguna LAIN (SoD). Aturan JE manual dicek ulang dengan izin pemosting."""
    from services._approval.permissions import enforce_sod, log_sod_override
    from services._finance.journals import post_manual_journal
    req = await _load(rid, user)
    sod_override = await enforce_sod("journal_entry", req, user, action="post", log=False)
    done: dict = {}   # ditulis `claimed` bersama status akhir `posted` (satu update atomik)
    async with claimed(COLL, rid, SUBMITTED, POSTING, POSTED, message=_BUSY, done_fields=done,
                       set_fields={"posting_by": user["id"]}) as cur:
        je = await post_manual_journal(cur["payload"], user=user, source_key=rid,
                                       extra_fields={"created_by": cur["created_by"], "manual_request_id": rid})
        done.update({"journal_entry_id": je["id"], "journal_doc_no": je.get("doc_no"), "posted_by": user["id"],
                     "posted_by_name": _name(user), "posted_at": _now()})
    after = await get_db()[COLL].find_one({"id": rid}, {"_id": 0, "payload": 0})
    if sod_override:
        await log_sod_override("journal_entry", req, user, action="post")
    await audit_log(user_id=user["id"], entity_type="journal_entry", entity_id=rid, action="post_request",
                    after={"je_id": je["id"], "doc_no": je.get("doc_no"), "maker": req.get("created_by")})
    return {**serialize(after or {}), "journal": je}


async def reject_request(rid: str, *, user: dict, reason: Optional[str]) -> dict:
    """Tolak pengajuan (alasan wajib). Pembuat boleh menarik pengajuannya sendiri dengan cara yang sama."""
    if not (reason or "").strip():
        raise ValidationError("Alasan penolakan wajib diisi", field="reason")
    from services._finance.journals import _can
    req = await _load(rid, user)
    if req.get("created_by") != user["id"] and not _can(user, "finance.journal_entry.post"):
        raise ForbiddenError("Hanya pemosting jurnal atau pembuat pengajuan yang bisa menolak/menarik pengajuan",
                             code="INSUFFICIENT_PERMISSION")
    after = await claim_transition(COLL, rid, SUBMITTED, REJECTED, message=_BUSY, set_fields={
        "rejected_by": user["id"], "rejected_by_name": _name(user), "rejected_at": _now(),
        "rejected_reason": reason.strip()[:2000]})
    await audit_log(user_id=user["id"], entity_type="journal_entry", entity_id=rid, action="reject_request",
                    reason=reason)
    after.pop("_id", None)
    after.pop("payload", None)
    return serialize(after)
