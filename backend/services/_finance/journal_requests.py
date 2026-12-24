"""Pengajuan jurnal manual — pemisahan tugas pembuat & pemosting (P3; L-42 / A1-15 / E-32, sisa P2-5).

P2-5 memasang SoD di voucher kas/bank, nota, payment run, invoice AR & AP, tetapi JE manual tetap langsung `posted` oleh
pembuatnya: satu orang bisa merekayasa jurnal tanpa pemeriksa. Sekarang:
- posting langsung (`POST /api/finance/journals/manual`) = pembuat memposting sendiri → `enforce_sod(action="post_now")`
  di `post_manual_journal` (pagar BAWAAN sejak SEC-1..3): 403 `APPROVAL_SOD_VIOLATION` kecuali izin eksplisit
  `finance.sod.override` (dicatat audit `sod_override`);
- tanpa izin itu jurnal DIAJUKAN (`submit: true`) → koleksi `manual_journal_requests` berstatus `submitted`, divalidasi
  dengan aturan JE manual yang sama (`prepare_manual_journal`: baris, akun, periode, lingkup toko) tanpa menyentuh buku
  besar;
- pengguna LAIN berizin `finance.journal_entry.post` memposting (`submitted → posting → posted`, klaim `core.claims`):
  jurnal `created_by` = pembuat, `posted_by` = pemosting, `source_id` = id pengajuan (index unik JE → posting ganda/
  bersamaan tetap satu jurnal; penyapu klaim menyelesaikan/melepas `posting` yang macet) — atau menolak (`rejected`,
  alasan wajib). Pembuat yang memosting pengajuannya sendiri tetap kena SoD.
- Jalur lain yang menyusun jurnal memakai pengajuan yang sama: usulan Analisis AI rekonsiliasi di atas batas kecil
  (SEC-2; `link` = baris mutasi yang dipasangkan begitu jurnalnya diposting, `_bank_recon/journal_link.py`), impor
  saldo awal GL (SEC-3), dan jurnal perolehan aset tetap (`fixed_asset_requests.py`; `link` = asetnya).
"""
from __future__ import annotations

import uuid
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition, claimed
from core.db import get_db, serialize
from core.exceptions import ConflictError, ForbiddenError, ValidationError
from core.money import dual
from services._money.spec import mark as money_mark
from core.clock import now_iso as _now
from utils.rupiah import rp

COLL = "manual_journal_requests"
POST_PERM = "finance.journal_entry.post"
SUBMITTED, POSTING, POSTED, REJECTED = "submitted", "posting", "posted", "rejected"
STATUSES = (SUBMITTED, POSTING, POSTED, REJECTED)
_PAYLOAD_KEYS = ("entry_date", "description", "outlet_id", "vendor_id", "lines", "attachment_ids", "reference", "learn",
                 "auto_reverse", "allow_duplicate_evidence")
ASSET_LINK = "fixed_asset"      # `link.type` pengajuan jurnal perolehan aset
_BUSY = "Pengajuan jurnal sudah diposting/ditolak/sedang diproses pengguna lain — muat ulang halaman"


def _name(user: dict) -> Optional[str]:
    return user.get("full_name") or user.get("name") or user.get("email")


async def notify_posters(*, title: str, body: str, outlet_id: Optional[str], exclude: set, source_type: str,
                         source_id: str, link: str = "/finance/journals") -> None:
    """Beri tahu pemegang izin memposting jurnal bahwa ada yang menunggu mereka (pembuatnya tidak diberi tahu)."""
    from core.security import outlet_in_scope, users_with_any_perm
    from services._approval.notifications import _push_approval_notif
    users = await users_with_any_perm([POST_PERM], projection={"_id": 0, "id": 1, "outlet_ids": 1, "role_ids": 1})
    for u in users:
        if u["id"] not in exclude and outlet_in_scope(u, outlet_id):
            await _push_approval_notif(user_id=u["id"], type_="warn", title=title, body=body, entity_type=source_type,
                                       entity_id=source_id, link=link)


def _origin(link: dict):
    """Modul asal pengajuan bertautan: `assert_open` (dokumennya masih menunggu jurnal ini?), `match_posted`, `release`,
    dan — bila jurnalnya bukan JE manual biasa — `post`."""
    if link.get("type") == ASSET_LINK:
        from services import fixed_asset_requests
        return fixed_asset_requests
    from services._bank_recon import journal_link
    return journal_link


async def submit_request(payload: dict, *, user: dict, link: Optional[dict] = None, request_id: Optional[str] = None,
                         notify: bool = True) -> dict:
    """Ajukan JE manual (belum diposting). Validasi = posting langsung, dengan izin & lingkup pembuat.

    `link` (internal) = asal pengajuan yang harus diperbarui saat diposting/ditolak (baris mutasi bank); `notify=False`
    bila pemanggil mengajukan banyak sekaligus dan memberi tahu sekali saja."""
    from services._finance.journals import prepare_manual_journal
    prep = await prepare_manual_journal(payload, user=user)
    clean = {k: payload[k] for k in _PAYLOAD_KEYS if payload.get(k) is not None}
    clean["entry_date"] = prep["entry_date"]
    doc = {
        "id": request_id or str(uuid.uuid4()), "status": SUBMITTED, "payload": clean, "link": link,
        "entry_date": prep["entry_date"], "period": prep["period"], "description": payload.get("description", ""), "outlet_id": payload.get("outlet_id"),
        "lines": prep["lines"], **dual("total", prep["dr_sen"]), **money_mark(COLL), "auto_reverse": bool(payload.get("auto_reverse")),
        "created_by": user["id"], "created_by_name": _name(user), "created_at": _now(), "updated_at": _now(),
        "deleted_at": None,
    }
    await get_db()[COLL].insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="journal_entry", entity_id=doc["id"], action="submit",
                    after={"entry_date": doc["entry_date"], "total": doc["total"], "lines": len(doc["lines"])})
    if notify:
        await notify_posters(title="Jurnal menunggu posting", outlet_id=doc["outlet_id"], exclude={user["id"]},
                             body=f"{doc['description'] or 'Jurnal manual'} · {rp(doc['total'])} · oleh {_name(user)}",
                             source_type="journal_entry", source_id=doc["id"])
    return {**serialize(doc), "submitted": True}


async def request_states(ids: list[str]) -> dict[str, dict]:
    """{id pengajuan: status + jurnalnya} — untuk modul yang menautkan dokumennya ke pengajuan (`link`)."""
    return {r["id"]: r async for r in get_db()[COLL].find(
        {"id": {"$in": ids}, "deleted_at": None},
        {"_id": 0, "id": 1, "status": 1, "journal_entry_id": 1, "journal_doc_no": 1})}


async def open_linked(link_type: str) -> set[tuple[str, str]]:
    """{(baris asal, keterangan jurnal)} pengajuan bertautan `link_type` yang masih menunggu diposting — bagi modul yang tidak
    boleh menawarkan transaksi yang sama dua kali selama menunggu orang kedua."""
    return {(r["link"]["row_id"], r.get("description") or "") async for r in get_db()[COLL].find(
        {"status": {"$in": [SUBMITTED, POSTING]}, "deleted_at": None, "link.type": link_type},
        {"_id": 0, "link": 1, "description": 1})}


async def list_requests(*, user: dict, status: Optional[str] = SUBMITTED, mine: bool = False,
                        limit: int = 100) -> list[dict]:
    """Pengajuan jurnal dalam lingkup toko pengguna (pengajuan tanpa toko = tingkat Group), terbaru dulu.
    `mine` = hanya yang diajukan pengguna ini (pembuat melihat pengajuannya yang ditolak beserta alasannya)."""
    from core.security import scoped_query
    q: dict = {"deleted_at": None}
    if status:
        if status not in STATUSES:
            raise ValidationError(f"status: {' | '.join(STATUSES)}", field="status")
        q["status"] = status
    if mine:
        q["created_by"] = user["id"]
    rows = await get_db()[COLL].find(scoped_query(user, q), {"_id": 0, "payload": 0}).sort(
        "created_at", -1).to_list(limit)
    from services._finance.journals import _enrich_dimensions
    await _enrich_dimensions({"lines": [ln for r in rows for ln in r.get("lines") or []]})   # nama toko per baris
    return [serialize(r) for r in rows]


async def count_waiting(period: str) -> int:
    """Pengajuan jurnal bertanggal `period` yang belum diposting/ditolak (checklist tutup buku)."""
    return await get_db()[COLL].count_documents({"deleted_at": None, "period": period, "status": {"$in": [SUBMITTED, POSTING]}})


async def _load(rid: str, user: dict) -> dict:
    from core.security import load_scoped
    return serialize(await load_scoped(COLL, rid, user, label="Pengajuan jurnal", projection={"_id": 0}))


async def post_request(rid: str, *, user: dict) -> dict:
    """Posting pengajuan oleh pengguna LAIN (SoD). Aturan JE manual dicek ulang dengan izin pemosting."""
    from services._approval.permissions import enforce_sod, log_sod_override
    from services._finance.journals import post_manual_journal
    req = await _load(rid, user)
    sod_override = await enforce_sod("journal_entry", req, user, action="post", log=False)
    link = req.get("link")
    origin = _origin(link) if link else None
    if origin and req.get("status") == SUBMITTED:
        await origin.assert_open(link, rid)
    done: dict = {}   # ditulis `claimed` bersama status akhir `posted` (satu update atomik)
    async with claimed(COLL, rid, SUBMITTED, POSTING, POSTED, message=_BUSY, done_fields=done,
                       set_fields={"posting_by": user["id"]}) as cur:
        if hasattr(origin, "post"):
            je = await origin.post(link, cur, user=user)
            await get_db().journal_entries.update_one({"id": je["id"]}, {"$set": {"created_by": cur["created_by"],
                                                                                  "manual_request_id": rid}})
        else:
            je = await post_manual_journal(cur["payload"], user=user, source_key=rid,
                                           extra_fields={"created_by": cur["created_by"], "manual_request_id": rid},
                                           sod_exempt="pengajuan jurnal: pembuat ≠ pemosting diperiksa di atas")
        done.update({"journal_entry_id": je["id"], "journal_doc_no": je.get("doc_no"), "posted_by": user["id"],
                     "posted_by_name": _name(user), "posted_at": _now()})
    after = await get_db()[COLL].find_one({"id": rid}, {"_id": 0, "payload": 0})
    if sod_override:
        await log_sod_override("journal_entry", req, user, action="post")
    await audit_log(user_id=user["id"], entity_type="journal_entry", entity_id=rid, action="post_request",
                    after={"je_id": je["id"], "doc_no": je.get("doc_no"), "maker": req.get("created_by")})
    warning = await origin.match_posted(link, je, user=user) if origin else None
    return {**serialize(after or {}), "journal": je, **({"peringatan": warning} if warning else {})}


async def reject_request(rid: str, *, user: dict, reason: Optional[str]) -> dict:
    """Tolak pengajuan (alasan wajib). Pembuat boleh menarik pengajuannya sendiri dengan cara yang sama."""
    if not (reason or "").strip():
        raise ValidationError("Alasan penolakan wajib diisi", field="reason")
    from services._finance.journals import _can
    req = await _load(rid, user)
    if req.get("created_by") != user["id"] and not _can(user, POST_PERM):
        raise ForbiddenError("Hanya pemosting jurnal atau pembuat pengajuan yang bisa menolak/menarik pengajuan",
                             code="INSUFFICIENT_PERMISSION")
    out = await _reject(rid, user=user, reason=reason.strip(), link=req.get("link"))
    if req.get("created_by") != user["id"]:      # pembuat harus tahu jurnalnya TIDAK masuk buku besar, beserta sebabnya
        from services._approval.notifications import _push_approval_notif
        await _push_approval_notif(
            user_id=req["created_by"], type_="warn", title="Jurnal Anda ditolak", entity_type="journal_entry",
            entity_id=rid, link="/finance/journals",
            body=f"{req.get('description') or 'Jurnal manual'} · {rp(req.get('total'))} · ditolak {_name(user)}: "
                 f"{reason.strip()}"[:500])
    return out


async def withdraw_for_source(rid: str, *, user: dict, reason: str) -> Optional[str]:
    """Dokumen asal pengajuan dibatalkan (mis. rollback impor saldo awal; wewenangnya sudah diperiksa pemanggil):
    pengajuan yang belum diposting ditarik → None; yang sudah diposting → id jurnalnya, untuk dibalik pemanggil."""
    st = (await request_states([rid])).get(rid) or {}
    if st.get("status") == SUBMITTED:
        await _reject(rid, user=user, reason=reason, link=None)
        return None
    if st.get("status") == POSTING:
        raise ConflictError(_BUSY)
    return st.get("journal_entry_id")


async def _reject(rid: str, *, user: dict, reason: str, link: Optional[dict]) -> dict:
    after = await claim_transition(COLL, rid, SUBMITTED, REJECTED, message=_BUSY, set_fields={
        "rejected_by": user["id"], "rejected_by_name": _name(user), "rejected_at": _now(),
        "rejected_reason": reason[:2000]})
    if link:
        await _origin(link).release(link, rid)
    await audit_log(user_id=user["id"], entity_type="journal_entry", entity_id=rid, action="reject_request",
                    reason=reason)
    after.pop("_id", None)
    after.pop("payload", None)
    return serialize(after)
