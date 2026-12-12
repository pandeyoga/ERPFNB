"""Finance journal entry operations."""
from __future__ import annotations

import re
import logging
import uuid
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime, timezone
from typing import Optional

from core.db import get_db, serialize
from core.exceptions import ConflictError, NotFoundError, ValidationError

logger = logging.getLogger("aurora.finance")


async def _enrich_journal(je: dict) -> dict:
    """Add COA names to a JE dict (mutates in place, returns je)."""
    db = get_db()
    coa_ids = {ln.get("coa_id") for ln in je.get("lines", []) if ln.get("coa_id")}
    if not coa_ids:
        return je
    coa_map = {}
    async for c in db.chart_of_accounts.find({"id": {"$in": list(coa_ids)}}):
        coa_map[c["id"]] = c.get("name", "")
    for ln in je.get("lines", []):
        ln["coa_name"] = coa_map.get(ln.get("coa_id"), "")
    return je


_DIMS = (("dim_outlet", "outlets", "name"), ("dim_brand", "brands", "name"),
         ("dim_vendor", "vendors", "name"), ("dim_employee", "employees", "full_name"))


async def _enrich_dimensions(je: dict) -> dict:
    """Detail view: add `<dim>_name` next to each dimension id (UI showed raw UUID fragments)."""
    db = get_db()
    for key, coll, field in _DIMS:
        ids = {ln.get(key) for ln in je.get("lines", []) if ln.get(key)}
        if not ids:
            continue
        names = {d["id"]: d.get(field) or d.get("name") or "" async for d in db[coll].find({"id": {"$in": list(ids)}}, {"id": 1, field: 1, "name": 1})}
        for ln in je.get("lines", []):
            if ln.get(key):
                ln[f"{key}_name"] = names.get(ln[key], "")
    return je


async def list_journals(
    *,
    period: Optional[str] = None,
    source_type: Optional[str] = None,
    outlet_id: Optional[str] = None,
    dim_outlet: Optional[str] = None,
    coa_id: Optional[str] = None,
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    search: Optional[str] = None,
    page: int = 1,
    per_page: int = 50,
    scope=None,
) -> tuple[list[dict], dict]:
    from services._finance.scope import coerce_scope

    if dim_outlet and not outlet_id:
        outlet_id = dim_outlet
    db = get_db()
    q: dict = {"deleted_at": None}
    scope_match = coerce_scope(scope, outlet_id).entry_match()
    if scope_match:
        q["$and"] = [scope_match]
    if period:
        q["period"] = period
    if source_type:
        q["source_type"] = source_type
    if status:
        q["status"] = status
    if date_from or date_to:
        q["entry_date"] = {}
        if date_from:
            q["entry_date"]["$gte"] = date_from
        if date_to:
            q["entry_date"]["$lte"] = date_to
    if search:
        q["$or"] = [
            {"description": {"$regex": re.escape(search), "$options": "i"}},
            {"je_number": {"$regex": re.escape(search), "$options": "i"}},
        ]
    if coa_id:
        q["lines.coa_id"] = coa_id
    skip = (page - 1) * per_page
    items = await db.journal_entries.find(q).sort([("entry_date", -1), ("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.journal_entries.count_documents(q)
    results = []
    for je in items:
        d = serialize(je)
        await _enrich_journal(d)
        results.append(d)
    return results, {"page": page, "per_page": per_page, "total": total}


async def get_journal(je_id: str) -> dict:
    db = get_db()
    je = await db.journal_entries.find_one({"id": je_id, "deleted_at": None})
    if not je:
        raise NotFoundError("Journal entry tidak ditemukan")
    d = serialize(je)
    await _enrich_journal(d)
    await _enrich_dimensions(d)
    return d


async def post_manual_journal(payload: dict, *, user: dict) -> dict:
    """Create and post a manual journal entry."""
    db = get_db()
    lines = payload.get("lines", [])
    if not lines:
        raise ValidationError("lines wajib")
    total_dr = round(sum(float(ln.get("dr", 0)) for ln in lines), 2)
    total_cr = round(sum(float(ln.get("cr", 0)) for ln in lines), 2)
    if abs(total_dr - total_cr) > 0.01:
        raise ValidationError(f"JE tidak balance: Dr={total_dr} Cr={total_cr}")
    if total_dr <= 0:
        raise ValidationError("JE harus memiliki nilai > 0 — total debit/kredit tidak boleh nol")
    coa_ids = [ln.get("coa_id") for ln in lines if ln.get("coa_id")]
    coa_map = {}
    async for c in db.chart_of_accounts.find({"id": {"$in": coa_ids}}):
        coa_map[c["id"]] = c
    from services._journal._common import normalize_entry_date
    entry_date = normalize_entry_date(payload.get("entry_date") or _biz_today())  # FIN-10: "2019-1-15" bypassed locks
    period = entry_date[:7]  # FIN-01: period is derived from entry_date, never from payload
    from services._period import assert_period_unlocked
    await assert_period_unlocked(period, action="manual journal posting")
    outlet_brand = None
    if payload.get("outlet_id"):
        o = await db.outlets.find_one({"id": payload["outlet_id"]}, {"brand_id": 1})
        if not o:
            raise ValidationError("outlet_id tidak dikenal", field="outlet_id")
        from core.security import enforce_outlet_scope
        enforce_outlet_scope(user, payload["outlet_id"])
        outlet_brand = o.get("brand_id")
    # Bukti & referensi dokumen (foto struk/invoice) — cegah bukti yang sama dibukukan dua kali
    ref = {k: v for k, v in (payload.get("reference") or {}).items()
           if k in ("vendor", "receipt_no", "total", "date", "image_hash", "npwp", "source") and v not in (None, "")}
    if ref.get("image_hash") and not payload.get("allow_duplicate_evidence"):
        dup = await db.journal_entries.find_one({"reference.image_hash": ref["image_hash"], "deleted_at": None,
                                                 "reversed": {"$ne": True}}, {"doc_no": 1})
        if dup:
            raise ConflictError(f"Bukti (foto) yang sama sudah dibukukan di {dup.get('doc_no')}")
    attachment_ids = [a for a in (payload.get("attachment_ids") or []) if isinstance(a, str)][:20]
    if attachment_ids:
        from services import upload_service
        for a in attachment_ids:
            await upload_service.get_attachment(a, user=user)      # ada & boleh diakses pembuat jurnal
    cleaned_lines = []
    for ln in lines:
        dr, cr = float(ln.get("dr", 0) or 0), float(ln.get("cr", 0) or 0)
        if dr < 0 or cr < 0 or (dr and cr) or (not dr and not cr):
            raise ValidationError("Setiap baris harus berisi debit ATAU kredit bernilai positif")
        coa = coa_map.get(ln.get("coa_id"))
        if not coa:
            raise ValidationError(f"COA {ln.get('coa_id')} tidak ditemukan")
        if coa.get("deleted_at") or coa.get("is_postable") is False:
            raise ValidationError(f"COA {coa.get('code')} tidak bisa diposting (header/nonaktif)")
        cleaned_lines.append({
            "coa_id": ln["coa_id"], "coa_code": coa.get("code"), "coa_name": coa.get("name"),
            "dr": round(float(ln.get("dr", 0)), 2), "cr": round(float(ln.get("cr", 0)), 2),
            "memo": ln.get("memo", ""),
            # dimensi tetap terbawa (sebelumnya hilang → jurnal manual tidak muncul di Laba Rugi per toko/brand)
            "dim_outlet": ln.get("dim_outlet") or payload.get("outlet_id") or None,
            "dim_brand": ln.get("dim_brand") or outlet_brand or None,
            "dim_vendor": ln.get("dim_vendor") or payload.get("vendor_id") or None,
            "dim_employee": ln.get("dim_employee") or None,
        })
    from utils.number_series import next_doc_no
    je_no = await next_doc_no("JE")
    je = {
        "id": str(uuid.uuid4()), "je_number": je_no, "doc_no": je_no, "entry_date": entry_date, "period": period,
        "description": payload.get("description", ""), "source_type": "manual",
        "source_id": None, "outlet_id": payload.get("outlet_id"),
        "lines": cleaned_lines, "total_dr": total_dr, "total_cr": total_cr,
        "status": "posted", "posted_at": datetime.now(timezone.utc).isoformat(),
        "posted_by": user["id"], "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": user["id"], "updated_at": datetime.now(timezone.utc).isoformat(),
        "deleted_at": None, "reference": ref or None, "attachment_ids": attachment_ids,
    }
    await db.journal_entries.insert_one(je)
    if attachment_ids:
        await db.attachments.update_many({"id": {"$in": attachment_ids}, "deleted_at": None},
                                         {"$set": {"source_type": "journal_entry", "source_id": je["id"]}})
    learn = payload.get("learn") or {}
    if learn.get("pattern") and learn.get("coa_id"):
        # Belajar: vendor/kata kunci → akun beban yang akhirnya dipakai (setelah dicek/diubah pengguna)
        pat = re.escape(str(learn["pattern"]).lower().strip())[:120]
        await db.categorization_rules.update_one(
            {"pattern": pat}, {"$set": {"gl_account_id": learn["coa_id"], "active": True, "source": "learned",
                                        "updated_at": datetime.now(timezone.utc).isoformat()},
                               "$setOnInsert": {"id": str(uuid.uuid4()), "hit_count": 0,
                                                "created_at": datetime.now(timezone.utc).isoformat()}}, upsert=True)
    if payload.get("auto_reverse"):
        # Jurnal pembalik otomatis (accrual/estimasi): dibalik tanggal 1 periode berikut (audit 30 Nov F3).
        y, m = int(entry_date[:4]), int(entry_date[5:7])
        nxt = f"{y + (m == 12):04d}-{(m % 12) + 1:02d}-01"
        rev = await reverse_journal(je["id"], user=user, reason="Auto-reverse (jurnal pembalik otomatis)", entry_date=nxt)
        await db.journal_entries.update_one({"id": je["id"]}, {"$set": {"auto_reverse": True}})
        je.update({"auto_reverse": True, "reversed": True, "reversal_je_id": rev["id"], "reversal_doc_no": rev.get("doc_no")})
    return serialize(je)


async def reverse_journal(je_id: str, *, user: dict, reason: str = "", allow_sources: tuple = (),
                          entry_date: Optional[str] = None) -> dict:
    """Create reversing journal entry.

    Bawaan hanya JE manual (dokumen sumber lain dibatalkan lewat modulnya). `allow_sources` dipakai modul pemilik
    dokumen (mis. Kas & Bank: cash_voucher/fund_transfer). `entry_date` = tanggal jurnal pembalik (auto-reverse:
    tanggal 1 periode berikut); bawaan hari ini."""
    db = get_db()
    original = await db.journal_entries.find_one({"id": je_id, "deleted_at": None})
    if not original:
        raise NotFoundError("Journal entry tidak ditemukan")
    if original.get("reversed"):
        raise ConflictError("JE sudah pernah di-reverse", code="ALREADY_REVERSED")
    if original.get("source_type") not in ("manual", None, *allow_sources):
        raise ValidationError("Hanya manual JE yang bisa di-reverse")
    if original.get("reconciled_at"):
        # R4-29 / L-43: jurnal yang sudah dicocokkan ke mutasi rekening koran tidak boleh dibalik diam-diam (dulu void
        # voucher terekonsiliasi → mutasi bank tanpa pasangan). Batalkan commit rekonsiliasinya dulu.
        raise ConflictError(f"{original.get('doc_no') or je_id} sudah direkonsiliasi dengan mutasi bank — batalkan "
                            "commit sesi rekonsiliasinya dulu", code="JE_RECONCILED")
    from services._journal._common import normalize_entry_date
    entry_date = normalize_entry_date(entry_date) if entry_date else _biz_today()
    period = entry_date[:7]
    await assert_period_unlocked(period, action="reversal")
    reversed_lines = []
    for ln in original.get("lines", []):
        reversed_lines.append({**ln, "dr": ln.get("cr", 0), "cr": ln.get("dr", 0), "memo": f"REVERSAL: {ln.get('memo', '')}"})
    from utils.number_series import next_doc_no
    rev_id = str(uuid.uuid4())
    # P1-7 (L-27/L-43): klaim `reversed` atomik SEBELUM pembalik dibuat — dua pembatalan bersamaan dulu sama-sama lolos
    # cek di atas dan membuat dua jurnal pembalik; commit rekonsiliasi ∥ pembalikan → satu yang menang.
    claim = await db.journal_entries.update_one(
        {"id": je_id, "deleted_at": None, "reversed": {"$ne": True}, "reconciled_at": None},
        {"$set": {"reversed": True, "reversal_je_id": rev_id, "updated_at": datetime.now(timezone.utc).isoformat()}})
    if not claim.modified_count:
        raise ConflictError("JE sudah/sedang di-reverse atau baru saja direkonsiliasi — muat ulang", code="ALREADY_REVERSED")
    try:
        je_no = await next_doc_no("JER")
    except BaseException:
        await _release_reversal(db, je_id, rev_id)
        raise
    rev_je = {
        "id": rev_id, "je_number": je_no, "doc_no": je_no, "entry_date": entry_date, "period": period,
        "description": f"REVERSAL of {original.get('je_number', je_id)}: {reason}",
        "source_type": "reversal", "source_id": je_id, "outlet_id": original.get("outlet_id"),
        "lines": reversed_lines, "total_dr": original.get("total_cr"), "total_cr": original.get("total_dr"),
        "status": "posted", "posted_at": datetime.now(timezone.utc).isoformat(),
        "posted_by": user["id"], "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": user["id"], "updated_at": datetime.now(timezone.utc).isoformat(), "deleted_at": None,
        "is_reversal": True, "reversal_of": je_id,
    }
    try:
        await db.journal_entries.insert_one(rev_je)
    except BaseException:
        await _release_reversal(db, je_id, rev_id)
        raise
    return serialize(rev_je)


async def _release_reversal(db, je_id: str, rev_id: str) -> None:
    """Pembalik gagal dibuat → lepas klaim `reversed` (hanya di luar transaksi; di dalam transaksi abort yang membereskan)."""
    from core.tx import tx_active
    if not tx_active():
        await db.journal_entries.update_one({"id": je_id, "reversal_je_id": rev_id},
                                            {"$set": {"reversed": False}, "$unset": {"reversal_je_id": ""}})


async def assert_period_unlocked(period: str, *, action: str = "posting") -> None:
    """Convenience re-export used within finance package."""
    from services._period import assert_period_unlocked as _a
    await _a(period, action=action)


async def live_journals_for_source(source_type: str, source_id: str) -> list[dict]:
    """JE hidup (posted, belum dihapus/void) untuk satu dokumen sumber — bukti "efek uang sudah terjadi" bagi penyapu
    klaim (services/claim_sweeper.py; audit data 2026-12-12 L-33 / R2-08). Termasuk JE yang sudah di-reverse."""
    return [serialize(j) async for j in get_db().journal_entries.find(
        {"source_type": source_type, "source_id": source_id, "deleted_at": None, "status": "posted"},
        {"_id": 0, "id": 1, "doc_no": 1, "entry_date": 1, "created_at": 1, "created_by": 1, "posted_by": 1})]
