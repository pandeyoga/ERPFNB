"""Finance journal entry operations."""
from __future__ import annotations

import re
import logging
import uuid
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime, timezone
from typing import Optional

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import dual, from_cents, read_cents
from services._finance import cash_balances
from services._money.spec import mark as money_mark
from utils.rupiah import rp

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


CONTROL_ACCOUNT_PERM = "finance.journal_entry.control_account"


def _can(user: dict, perm: str) -> bool:
    perms = set((user or {}).get("permissions") or [])
    return "*" in perms or perm in perms


async def validate_manual_lines(lines, *, user: dict,
                                allow_control_accounts: bool = False) -> tuple[list[tuple[int, int]], dict[str, dict]]:
    """Aturan baris JE manual & template jurnal berulang (L-42 / A1-16). Mengembalikan ([(dr_sen, cr_sen)], {coa_id: akun})."""
    from services import master_refs
    from services._journal._common import _to_sen
    from services.coa_classification import control_accounts
    if not isinstance(lines, list) or len(lines) < 2:
        raise ValidationError("Jurnal manual minimal dua baris (debit & kredit)", field="lines")
    amounts: list[tuple[int, int]] = []
    for i, ln in enumerate(lines):
        if not isinstance(ln, dict):
            raise ValidationError(f"Baris {i + 1} tidak valid", field=f"lines[{i}]")
        dr, cr = _to_sen(ln.get("dr")), _to_sen(ln.get("cr"))
        if dr < 0 or cr < 0 or (dr and cr) or (not dr and not cr):
            raise ValidationError(f"Baris {i + 1}: isi debit ATAU kredit bernilai positif", field=f"lines[{i}]")
        if not ln.get("coa_id"):
            raise ValidationError(f"Baris {i + 1}: akun (coa_id) wajib", field=f"lines[{i}].coa_id")
        amounts.append((dr, cr))
    dr_sen, cr_sen = sum(a[0] for a in amounts), sum(a[1] for a in amounts)
    if dr_sen != cr_sen:  # sen integer, tanpa toleransi float (dulu ± 0,01)
        raise ValidationError(f"Jurnal tidak seimbang: debit {rp(from_cents(dr_sen), 2)}, kredit {rp(from_cents(cr_sen), 2)}.", field="lines",
                              code="JE_UNBALANCED")
    coa_map = await master_refs.require_refs("chart_of_accounts", [ln["coa_id"] for ln in lines], field="lines",
                                             postable=True)
    ctl = await control_accounts()
    hit = [cid for cid in coa_map if cid in ctl]
    if hit and not (allow_control_accounts or _can(user, CONTROL_ACCOUNT_PERM)):
        names = ", ".join(f"{coa_map[c].get('code')} ({ctl[c]})" for c in hit)
        raise ValidationError(f"Akun kontrol buku pembantu tidak boleh dijurnal manual: {names}. Catat lewat modulnya "
                              "(invoice/receipt AR, hutang & payment, GR/opname/penyesuaian stok) agar buku pembantu = "
                              "GL, atau minta izin 'Jurnal manual ke akun kontrol'.", field="lines",
                              code="COA_CONTROL_ACCOUNT")
    return amounts, coa_map


async def prepare_manual_journal(payload: dict, *, user: dict, allow_control_accounts: bool = False) -> dict:
    """Validasi & normalisasi JE manual TANPA menulis apa pun — dipakai posting langsung dan pengajuan jurnal
    (`_finance/journal_requests.py`): baris, akun, periode terbuka (+ periode pembalik otomatis), toko dalam lingkup,
    vendor, bukti ganda, lampiran yang bisa diakses `user`. Aturan lengkap di `post_manual_journal`."""
    from services import master_refs
    from services._journal._common import normalize_entry_date
    from services._period import assert_period_unlocked as _unlocked
    db = get_db()
    lines = payload.get("lines") or []
    amounts, coa_map = await validate_manual_lines(lines, user=user, allow_control_accounts=allow_control_accounts)
    entry_date = normalize_entry_date(payload.get("entry_date") or _biz_today())  # FIN-10: "2019-1-15" bypassed locks
    period = entry_date[:7]  # FIN-01: period is derived from entry_date, never from payload
    await _unlocked(period, action="manual journal posting")
    rev_date = None
    if payload.get("auto_reverse"):
        # Jurnal pembalik otomatis (accrual/estimasi): tanggal 1 periode berikut (audit 30 Nov F3). A1-16: divalidasi
        # dulu — tanggal terlalu jauh / periode tertutup → ditolak tanpa jurnal apa pun tersimpan.
        y, m = int(entry_date[:4]), int(entry_date[5:7])
        rev_date = normalize_entry_date(f"{y + (m == 12):04d}-{(m % 12) + 1:02d}-01")
        await _unlocked(rev_date[:7], action="auto-reverse")
    outlet = await master_refs.require_ref("outlets", payload.get("outlet_id"), field="outlet_id")
    if outlet:
        from core.security import enforce_outlet_scope
        enforce_outlet_scope(user, payload["outlet_id"])
    outlet_brand = (outlet or {}).get("brand_id")
    await master_refs.require_refs("outlets", [ln.get("dim_outlet") for ln in lines], field="lines.dim_outlet")
    await master_refs.require_ref("vendors", payload.get("vendor_id"), field="vendor_id")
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
    for ln, (dr, cr) in zip(lines, amounts):
        coa = coa_map[ln["coa_id"]]
        cleaned_lines.append({
            "coa_id": ln["coa_id"], "coa_code": coa.get("code"), "coa_name": coa.get("name"),
            **dual("dr", dr), **dual("cr", cr),  # P3/F1: sen + cermin rupiah
            "memo": ln.get("memo", ""),
            # dimensi tetap terbawa (sebelumnya hilang → jurnal manual tidak muncul di Laba Rugi per toko/brand)
            "dim_outlet": ln.get("dim_outlet") or payload.get("outlet_id") or None,
            "dim_brand": ln.get("dim_brand") or outlet_brand or None,
            "dim_vendor": ln.get("dim_vendor") or payload.get("vendor_id") or None,
            "dim_employee": ln.get("dim_employee") or None,
        })
    return {"entry_date": entry_date, "period": period, "rev_date": rev_date, "reference": ref or None,
            "attachment_ids": attachment_ids, "lines": cleaned_lines,
            "dr_sen": sum(a[0] for a in amounts), "cr_sen": sum(a[1] for a in amounts)}


async def post_manual_journal(payload: dict, *, user: dict, source_key: Optional[str] = None,
                              extra_fields: Optional[dict] = None, allow_control_accounts: bool = False,
                              sod_exempt: Optional[str] = None) -> dict:
    """Create and post a manual journal entry.

    L-42 / A1-16 (audit data 2026-12-12) — aturan JE manual setara jalur otomatis (`_journal/_common._post_journal`):
    - ≥ 2 baris, tiap baris debit XOR kredit > 0, seimbang PERSIS dalam sen integer (dulu float ± 0,01);
    - akun ada, aktif, postable (bukan header) & berjenis sah (`master_refs.require_refs`, dulu akun nonaktif lolos);
    - tidak ke akun kontrol buku pembantu (piutang/hutang/persediaan, `coa_classification.control_accounts`) kecuali izin
      `finance.journal_entry.control_account` atau pemanggil internal yang menulis buku pembantunya sekaligus
      (`allow_control_accounts`, mis. impor saldo awal) — dulu GL kontrol bisa digeser tanpa dokumen pembantu;
    - periode terbuka; auto-reverse divalidasi SEBELUM menulis (tanggal pembalik > 1 bulan ke depan dulu membuat jurnal
      asli tersimpan tanpa pembalik), jurnal + pembalik dalam satu transaksi; tercatat di audit_log.
    `source_key` (internal, mis. jurnal berulang per template+periode) = kunci idempotensi: disimpan sebagai `source_id`
    (index unik `je_source_unique_partial`); posting kedua dengan kunci sama mengembalikan jurnal yang sudah ada
    (`replayed: True`), tidak membuat jurnal ganda.
    Dua orang (P3 / L-42 sisa A1-15; SEC-1..3): BAWAAN fungsi ini menganggap `user` = pembuat sekaligus pemosting →
    `enforce_sod(action="post_now")`, 403 `APPROVAL_SOD_VIOLATION` kecuali izin eksplisit `finance.sod.override` (dicatat
    audit `sod_override`); tanpa izin itu jurnal diajukan lewat `_finance/journal_requests.py`. Dulu pagar ini harus
    diminta (`sod=True`) sehingga jurnal berulang, Analisis AI rekonsiliasi dan impor saldo awal lolos. Pemanggil yang
    orang keduanya SUDAH terjamin di tempat lain menulis alasannya di `sod_exempt="…"`; jalur baru tanpa alasan = ditolak."""
    from core.tx import run_in_transaction, tx_active
    from pymongo.errors import DuplicateKeyError
    db = get_db()
    if source_key:
        existing = await db.journal_entries.find_one({"source_type": "manual", "source_id": source_key,
                                                      "deleted_at": None})
        if existing:
            return {**serialize(existing), "replayed": True}
    sod_override = False
    if not (sod_exempt or "").strip():
        from services._approval.permissions import enforce_sod
        sod_override = await enforce_sod("journal_entry", {"created_by": user["id"]}, user, action="post_now",
                                         log=False)
    prep = await prepare_manual_journal(payload, user=user, allow_control_accounts=allow_control_accounts)
    entry_date, period, rev_date = prep["entry_date"], prep["period"], prep["rev_date"]
    attachment_ids, cleaned_lines = prep["attachment_ids"], prep["lines"]
    now = datetime.now(timezone.utc).isoformat()
    je = {
        "id": str(uuid.uuid4()), "entry_date": entry_date, "period": period,
        "description": payload.get("description", ""), "source_type": "manual",
        "source_id": source_key or None, "outlet_id": payload.get("outlet_id"),
        "lines": cleaned_lines, **dual("total_dr", prep["dr_sen"]), **dual("total_cr", prep["cr_sen"]),
        **money_mark("journal_entries"),
        "status": "posted", "posted_at": now, "posted_by": user["id"], "created_at": now,
        "created_by": user["id"], "updated_at": now,
        "deleted_at": None, "reference": prep["reference"], "attachment_ids": attachment_ids,
        **(extra_fields or {}),
    }
    out: dict = {}

    async def _write() -> None:
        from utils.number_series import next_doc_no
        je.pop("_id", None)
        out.clear()
        je["je_number"] = je["doc_no"] = await next_doc_no("JE")
        await db.journal_entries.insert_one(je)
        out["inserted"] = True
        if rev_date:
            rev = await reverse_journal(je["id"], user=user, reason="Auto-reverse (jurnal pembalik otomatis)",
                                        entry_date=rev_date)
            await db.journal_entries.update_one({"id": je["id"]}, {"$set": {"auto_reverse": True}})
            out["rev"] = rev
        if attachment_ids:
            await db.attachments.update_many({"id": {"$in": attachment_ids}, "deleted_at": None},
                                             {"$set": {"source_type": "journal_entry", "source_id": je["id"]}})

    try:
        await run_in_transaction(_write)
    except BaseException as e:
        if out.get("inserted") and not tx_active():  # fallback tanpa transaksi: jangan tinggalkan jurnal setengah jadi
            await db.journal_entries.delete_one({"id": je["id"], "reversed": {"$ne": True}})
        if source_key and isinstance(e, DuplicateKeyError):  # kunci dipakai proses lain bersamaan → jurnal pemenang
            existing = await db.journal_entries.find_one({"source_type": "manual", "source_id": source_key,
                                                          "deleted_at": None})
            if existing:
                return {**serialize(existing), "replayed": True}
        raise
    await cash_balances.refresh_screens()
    learn = payload.get("learn") or {}
    if learn.get("pattern") and learn.get("coa_id"):
        # Belajar: vendor/kata kunci → akun beban yang akhirnya dipakai (setelah dicek/diubah pengguna)
        pat = re.escape(str(learn["pattern"]).lower().strip())[:120]
        await db.categorization_rules.update_one(
            {"pattern": pat}, {"$set": {"gl_account_id": learn["coa_id"], "active": True, "source": "learned",
                                        "updated_at": datetime.now(timezone.utc).isoformat()},
                               "$setOnInsert": {"id": str(uuid.uuid4()), "hit_count": 0,
                                                "created_at": datetime.now(timezone.utc).isoformat()}}, upsert=True)
    rev = out.get("rev")
    if rev:
        je.update({"auto_reverse": True, "reversed": True, "reversal_je_id": rev["id"],
                   "reversal_doc_no": rev.get("doc_no")})
    await audit_log(user_id=user["id"], entity_type="journal_entry", entity_id=je["id"], action="post_manual",
                    after={"doc_no": je["doc_no"], "entry_date": entry_date, "total": je["total_dr"],
                           "lines": len(cleaned_lines), "source_id": je["source_id"],
                           "reversal_doc_no": (rev or {}).get("doc_no")})
    if sod_override:
        from services._approval.permissions import log_sod_override
        await log_sod_override("journal_entry", je, user, action="post_now")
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
    if original.get("source_type") in ("payment_request", "payment_run") and original["source_type"] not in allow_sources:
        raise ValidationError("Jurnal ini milik Payment yang sudah dibayar. Buka halaman Payment-nya lalu pilih Ajukan "
                              "pembatalan; jurnalnya dibalik saat disahkan")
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
    # P3/F1: sisi ditukar dalam sen (`read_cents`: field `_sen`, atau nilai lama bila belum dimigrasi)
    reversed_lines = [{**ln, **dual("dr", read_cents(ln, "cr")), **dual("cr", read_cents(ln, "dr")),
                       "memo": f"REVERSAL: {ln.get('memo', '')}"} for ln in original.get("lines", [])]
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
        "description": f"Pembalik {original.get('doc_no') or original.get('je_number') or 'jurnal'}: {reason}",
        "source_type": "reversal", "source_id": je_id, "outlet_id": original.get("outlet_id"),
        "lines": reversed_lines, **dual("total_dr", sum(ln["dr_sen"] for ln in reversed_lines)),
        **dual("total_cr", sum(ln["cr_sen"] for ln in reversed_lines)), **money_mark("journal_entries"),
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
    # L-42 / A1-16: jejak siapa membalik & alasannya (dulu hanya di deskripsi jurnal pembalik)
    await audit_log(user_id=user["id"], entity_type="journal_entry", entity_id=je_id, action="reverse", reason=reason,
                    after={"reversal_je_id": rev_id, "reversal_doc_no": je_no, "entry_date": entry_date})
    await cash_balances.refresh_screens()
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


async def live_journals_for_source(source_type: str, source_id: str, *, with_credits: bool = False) -> list[dict]:
    """JE hidup (posted, belum dihapus/void) untuk satu dokumen sumber — bukti "efek uang sudah terjadi" bagi penyapu
    klaim (services/claim_sweeper.py; audit data 2026-12-12 L-33 / R2-08). Termasuk JE yang sudah di-reverse.
    `with_credits` → kunci `credit_cents`: nominal tiap baris kredit (integer sen, urutan baris saat diposting)."""
    fields = {"_id": 0, "id": 1, "doc_no": 1, "entry_date": 1, "created_at": 1, "created_by": 1, "posted_by": 1}
    if with_credits:
        fields["lines"] = 1
    out = []
    async for j in get_db().journal_entries.find(
            {"source_type": source_type, "source_id": source_id, "deleted_at": None, "status": "posted"}, fields):
        lines = j.pop("lines", None) or []
        row = serialize(j)
        if with_credits:
            row["credit_cents"] = [c for c in (read_cents(ln, "cr") for ln in lines) if c]
        out.append(row)
    return out


async def account_has_postings(coa_id: str) -> bool:
    """Akun COA sudah dipakai jurnal (belum dihapus) — dasar RESTRICT hapus akun & kunci jenis/header (Master Data)."""
    return bool(await get_db().journal_entries.find_one({"lines.coa_id": coa_id, "deleted_at": None}, {"_id": 1}))
