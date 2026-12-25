"""Jurnal berulang (audit 30 Nov F3d): template jurnal (sewa, amortisasi, penyusutan manual, langganan) yang diposting
otomatis tiap periode oleh job `recurring_journals` (harian 00:10 WIB) atau manual lewat "Posting sekarang".

- Frekuensi: monthly | quarterly | yearly; `day` = tanggal 1–28, atau 0 = akhir bulan.
- Diposting lewat post_manual_journal sebagai **pembuat template** (izin & cakupan toko pembuat berlaku), jadi aturan
  jurnal manual (seimbang, akun postable, periode terkunci) tetap berlaku. Opsi `auto_reverse` membuat jurnal pembalik
  tanggal 1 bulan berikut (accrual).
- Idempoten per (template, periode) — L-42 / A1-16 (audit data 2026-12-12): jurnal diposting dengan kunci
  `recurring:<template>:<YYYY-MM>` (`source_id`, index unik `je_source_unique_partial`), BARU kemudian jadwal dimajukan
  (compare-and-set `next_run_date`). Dulu jadwal diklaim dulu lalu dikembalikan bila galat SESUDAH jurnal tersimpan →
  dijalankan ulang → jurnal ganda; ganti tanggal posting di bulan yang sama juga memposting bulan itu dua kali. Kini
  posting ulang/bersamaan untuk periode yang sama mengembalikan jurnal yang sudah ada. Gagal posting → `last_error`
  dicatat, jadwal tidak maju (dicoba lagi pada run berikutnya).
- Berakhir otomatis setelah `end_date` atau `max_runs`.
- Dua orang (SEC-1): templat baru/diubah berstatus persetujuan `pending` dan TIDAK diposting sampai disetujui SEKALI oleh
  pemegang izin memposting jurnal yang tidak ikut menyusunnya (`approve_template`); sesudah itu job & "Posting sekarang"
  jalan sendiri. Dulu staf pembuat jurnal bisa memposting jurnal apa pun lewat templat buatannya. Isi yang diubah
  (`_CONTENT`) = persetujuan baru; jadwal yang terlewat selama menunggu dikejar sesudah disetujui. `content_rev` naik tiap
  perubahan isi: penyetuju menyebut versi yang ia lihat, job hanya memposting versi yang disetujui.
- Templat sebelum pembaruan ini: `legacy` (ditandai sekali saat boot, `mark_legacy_templates`) — TETAP jalan sampai
  isinya diubah, dan ditandai di layar "belum diperiksa orang kedua". Penanda hilang = dianggap `pending`.
"""
from __future__ import annotations

import calendar
import logging
import uuid
from datetime import date
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition
from core.db import get_db, serialize
from core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from core.money import dual, read_cents
from core.status_labels import moved_on
from services._money.spec import mark as money_mark
from core.clock import now_iso as _now

logger = logging.getLogger("aurora.recurring_journal")
PENDING, APPROVED, REJECTED, LEGACY = "pending", "approved", "rejected", "legacy"     # `approval_status`
RUNNABLE = (APPROVED, LEGACY)
_CONTENT = ("name", "description", "frequency", "day", "start_date", "end_date", "max_runs", "outlet_id", "auto_reverse")
FREQUENCIES = {"monthly": ("Bulanan", 1), "quarterly": ("Kuartalan", 3), "yearly": ("Tahunan", 12)}


def _on(y: int, m: int, day: int) -> date:
    last = calendar.monthrange(y, m)[1]
    return date(y, m, last if day == 0 else min(day, last))


def first_run(start: str, day: int) -> str:
    d = date.fromisoformat(start)
    cand = _on(d.year, d.month, day)
    if cand < d:
        y, m = (d.year + (d.month == 12), d.month % 12 + 1)
        cand = _on(y, m, day)
    return cand.isoformat()


def next_after(run: str, frequency: str, day: int) -> str:
    d = date.fromisoformat(run)
    step = FREQUENCIES[frequency][1]
    idx = d.year * 12 + (d.month - 1) + step
    return _on(idx // 12, idx % 12 + 1, day).isoformat()


async def _validate_lines(lines: list[dict], *, user: dict) -> list[dict]:
    """Aturan baris yang SAMA dengan JE manual (`_finance.journals.validate_manual_lines`): ≥ 2 baris, seimbang dalam
    sen, akun aktif/postable/berjenis sah, akun kontrol hanya dengan izin — template tidak bisa menyimpan baris yang
    kelak ditolak saat diposting."""
    from services._finance.journals import validate_manual_lines
    amounts, coa_map = await validate_manual_lines(lines or [], user=user)
    out = []
    for ln, (d, c) in zip(lines, amounts):
        coa = coa_map[ln["coa_id"]]
        out.append({"coa_id": coa["id"], "coa_code": coa.get("code"), "coa_name": coa.get("name"), **dual("dr", d),
                    **dual("cr", c), "memo": (ln.get("memo") or "").strip()[:200]})  # P3/F1: sen + cermin
    return out


def _content_of(t: dict) -> tuple:
    """Isi templat yang menentukan jurnalnya — beda isi = perlu disetujui lagi."""
    return tuple(t.get(k) or None for k in _CONTENT) + tuple(
        (ln.get("coa_id"), read_cents(ln, "dr"), read_cents(ln, "cr"), (ln.get("memo") or "").strip())
        for ln in t.get("lines") or [])


def _approval_of(t: dict) -> str:
    return t.get("approval_status") or PENDING


def _name(user: dict) -> Optional[str]:
    return user.get("full_name") or user.get("name") or user.get("email")


async def _next_approval(existing: Optional[dict], data: dict, user: dict) -> dict:
    """Status persetujuan sesudah templat disimpan. `edited_by` = penyusun sejak keputusan terakhir; mereka tidak boleh
    menyetujui. Pemegang izin eksplisit `finance.sod.override` langsung disetujui (dicatat, sama dengan jurnal manual)."""
    state = _approval_of(existing) if existing else None
    changed = not existing or _content_of(existing) != _content_of(data)
    if not changed and state in (*RUNNABLE, PENDING):
        return {}
    from services._approval.permissions import has_sod_override
    editors = [] if state in (None, REJECTED, *RUNNABLE) else list(existing.get("edited_by") or [])
    out = {"content_rev": int((existing or {}).get("content_rev") or 0) + 1, "edited_by": sorted({*editors, user["id"]}),
           "rejected_reason": None, "rejected_by": None, "rejected_by_name": None, "rejected_at": None}
    if await has_sod_override(user):
        return {**out, "approval_status": APPROVED, "approved_by": user["id"], "approved_by_name": _name(user),
                "approved_at": _now()}
    return {**out, "approval_status": PENDING, "approved_by": None, "approved_by_name": None, "approved_at": None}


async def save_template(payload: dict, *, user: dict, tid: Optional[str] = None) -> dict:
    db = get_db()
    existing = None
    if tid:
        existing = await db.recurring_journals.find_one({"id": tid, "deleted_at": None})
        if not existing:
            raise NotFoundError("Jurnal berulang")
    data = {**(existing or {}), **{k: v for k, v in payload.items() if k in (
        "name", "description", "lines", "frequency", "day", "start_date", "end_date", "max_runs", "outlet_id",
        "auto_reverse")}}
    if not str(data.get("name") or "").strip():
        raise ValidationError("Nama wajib diisi", field="name")
    data["frequency"] = data.get("frequency") or "monthly"
    if data["frequency"] not in FREQUENCIES:
        raise ValidationError("frequency: monthly | quarterly | yearly", field="frequency")
    try:
        data["day"] = int(data.get("day") if data.get("day") not in (None, "") else 1)
    except (TypeError, ValueError):
        raise ValidationError("Tanggal posting 1–28 atau 0 (akhir bulan)", field="day")
    if not 0 <= data["day"] <= 28:
        raise ValidationError("Tanggal posting 1–28 atau 0 (akhir bulan)", field="day")
    from core.clock import today_str
    start = data.get("start_date") or today_str()
    try:
        date.fromisoformat(start)
        if data.get("end_date"):
            date.fromisoformat(data["end_date"])
    except ValueError:
        raise ValidationError("Format tanggal YYYY-MM-DD", field="start_date")
    data["start_date"] = start
    data["end_date"] = data.get("end_date") or None
    data["max_runs"] = int(data["max_runs"]) if data.get("max_runs") not in (None, "", 0, "0") else None
    data["lines"] = await _validate_lines(data.get("lines") or [], user=user)
    data.update({**dual("amount", sum(ln["dr_sen"] for ln in data["lines"])), **money_mark("recurring_journals")})
    data["auto_reverse"] = bool(data.get("auto_reverse"))
    if data.get("outlet_id"):
        from core.security import enforce_outlet_scope
        enforce_outlet_scope(user, data["outlet_id"])
    schedule_changed = not existing or any(existing.get(k) != data.get(k) for k in ("frequency", "day", "start_date"))
    if schedule_changed:
        base = max(start, existing.get("last_run_date") or "") if existing else start
        nxt = first_run(base, data["day"])
        if existing and existing.get("last_run_date") and nxt <= existing["last_run_date"]:
            nxt = next_after(existing["last_run_date"], data["frequency"], data["day"])
        data["next_run_date"] = nxt
    approval = await _next_approval(existing, data, user)
    data.update({**approval, "updated_at": _now(), "updated_by": user["id"]})
    if existing:
        # Hanya isi & persetujuan yang ditulis (dulu seluruh dokumen: jadwal/riwayat yang baru dimajukan job tertimpa), dan
        # hanya bila isi/persetujuannya belum berubah sejak dibaca.
        fields = {k: data.get(k) for k in (*_CONTENT, *approval, "updated_at", "updated_by")}
        fields.update({"lines": data["lines"], **dual("amount", data["amount_sen"]), **money_mark("recurring_journals")})
        if schedule_changed:
            fields["next_run_date"] = data["next_run_date"]
        res = await db.recurring_journals.update_one(
            {"id": tid, "deleted_at": None, "content_rev": existing.get("content_rev"),
             "approval_status": existing.get("approval_status")}, {"$set": fields})
        if not res.matched_count:
            raise ConflictError(_STALE)
    else:
        data.update({"id": str(uuid.uuid4()), "status": "active", "run_count": 0, "runs": [], "last_run_date": None,
                     "last_error": None, "created_by": user["id"],
                     "created_by_name": _name(user),
                     "created_at": _now(), "deleted_at": None})
        await db.recurring_journals.insert_one(data)
    await audit_log(user_id=user["id"], entity_type="recurring_journal", entity_id=data["id"],
                    action="update" if existing else "create", after={"name": data["name"], "amount": data["amount"],
                                                                      "approval_status": _approval_of(data)})
    if approval.get("approval_status") == APPROVED:
        from services._approval.permissions import log_sod_override
        await log_sod_override("recurring_journal", {**data, "doc_no": data["name"]}, user, action="approve_template")
    elif approval:
        from services._finance.journal_requests import notify_posters
        nominal = f"{data['amount'] or 0:,.0f}".replace(",", ".")
        await notify_posters(title="Jurnal berulang menunggu persetujuan", outlet_id=data.get("outlet_id"),
                             exclude={data["created_by"], *approval["edited_by"]}, source_type="recurring_journal", source_id=data["id"],
                             body=f"{data['name']} · Rp {nominal} · oleh {_name(user)}", link="/finance/recurring-journals")
    return serialize(await db.recurring_journals.find_one({"id": data["id"]}, {"_id": 0}))


_STALE = "Jurnal berulang ini baru saja diubah/diputuskan pengguna lain — muat ulang halaman"


async def _load_for_decision(tid: str, user: dict, rev: Optional[int]) -> dict:
    from core.security import load_scoped
    t = await load_scoped("recurring_journals", tid, user, label="Jurnal berulang", projection={"_id": 0})
    if rev is None:
        raise ValidationError("Sebutkan versi templat yang diperiksa (rev) — muat ulang halaman lalu coba lagi", field="rev")
    if int(t.get("content_rev") or 0) != int(rev):
        raise ConflictError("Isi jurnal berulang ini sudah berubah sejak Anda membukanya — muat ulang dan periksa lagi")
    return t


async def approve_template(tid: str, *, user: dict, rev: Optional[int]) -> dict:
    """Orang kedua menyetujui templat (sekali; berlaku sampai isinya diubah). Baris jurnal dicek ulang dengan izin
    penyetuju — sama dengan memposting pengajuan jurnal."""
    from services._approval.permissions import has_sod_override, log_sod_override
    t = await _load_for_decision(tid, user, rev)
    state = _approval_of(t)
    if state not in (PENDING, LEGACY):
        raise ConflictError("Jurnal berulang ini sudah disetujui" if state == APPROVED else
                            "Jurnal berulang ini ditolak — pembuatnya perlu memperbaiki dan menyimpannya lagi")
    own = user["id"] in {t.get("created_by"), *(t.get("edited_by") or [])}
    if own and not await has_sod_override(user):
        raise ForbiddenError("Anda ikut menyusun jurnal berulang ini, jadi harus disetujui orang lain. Bila tidak ada orang "
                             "lain, tolak supaya pembuatnya memeriksa dan menyimpannya lagi.", code="APPROVAL_SOD_VIOLATION")
    await _validate_lines(t.get("lines") or [], user=user)
    res = await get_db().recurring_journals.update_one(
        {"id": tid, "deleted_at": None, "content_rev": t.get("content_rev"), "approval_status": t.get("approval_status")},
        {"$set": {"approval_status": APPROVED, "approved_by": user["id"], "approved_by_name": _name(user),
                  "approved_at": _now(), "rejected_reason": None, "updated_at": _now()}})
    if not res.matched_count:
        raise ConflictError(_STALE)
    await audit_log(user_id=user["id"], entity_type="recurring_journal", entity_id=tid, action="approve",
                    before={"approval_status": state}, after={"approval_status": APPROVED, "content_rev": rev})
    if own:
        await log_sod_override("recurring_journal", {**t, "doc_no": t.get("name")}, user, action="approve_template")
    return await get_template(tid)


async def reject_template(tid: str, *, user: dict, rev: Optional[int], reason: Optional[str]) -> dict:
    """Tolak templat: tidak diposting lagi sampai diperbaiki & disetujui. Alasan wajib; pembuatnya diberi tahu."""
    if not (reason or "").strip():
        raise ValidationError("Alasan penolakan wajib diisi", field="reason")
    t = await _load_for_decision(tid, user, rev)
    if _approval_of(t) == REJECTED:
        raise ConflictError("Jurnal berulang ini sudah ditolak")
    res = await get_db().recurring_journals.update_one(
        {"id": tid, "deleted_at": None, "content_rev": t.get("content_rev"), "approval_status": t.get("approval_status")},
        {"$set": {"approval_status": REJECTED, "approved_by": None, "approved_by_name": None, "approved_at": None,
                  "rejected_reason": reason.strip()[:2000], "rejected_by": user["id"], "rejected_by_name": _name(user),
                  "rejected_at": _now(), "updated_at": _now()}})
    if not res.matched_count:
        raise ConflictError(_STALE)
    await audit_log(user_id=user["id"], entity_type="recurring_journal", entity_id=tid, action="reject",
                    before={"approval_status": _approval_of(t)}, after={"approval_status": REJECTED}, reason=reason.strip())
    if t.get("created_by") and t["created_by"] != user["id"]:
        from services._approval.notifications import _push_approval_notif
        await _push_approval_notif(user_id=t["created_by"], type_="urgent", title=f"Jurnal berulang ditolak: {t.get('name')}",
                                   body=reason.strip()[:300], entity_type="recurring_journal", entity_id=tid,
                                   link="/finance/recurring-journals")
    return await get_template(tid)


async def mark_legacy_templates() -> int:
    """Migrasi sekali (SEC-1): templat yang sudah ada sebelum aturan dua orang tidak boleh berhenti diam-diam → `legacy`,
    tetap jalan sampai isinya diubah. Dijalankan sekali saja: templat tanpa penanda sesudahnya dianggap `pending`."""
    res = await get_db().recurring_journals.update_many(
        {"approval_status": {"$exists": False}}, {"$set": {"approval_status": LEGACY, "content_rev": 1}})
    return res.modified_count


async def list_templates() -> list[dict]:
    rows = await get_db().recurring_journals.find({"deleted_at": None}, {"_id": 0, "runs": 0}).sort(
        [("status", 1), ("next_run_date", 1)]).to_list(500)
    from core.clock import today_str
    today = today_str()
    for r in rows:
        r["frequency_label"] = FREQUENCIES.get(r.get("frequency"), ("?",))[0]
        r["approval_status"] = _approval_of(r)
        # jadwal yang sudah lewat selama menunggu persetujuan: disebut di layar supaya tidak berhenti diam-diam
        r["held"] = r["approval_status"] not in RUNNABLE and r.get("status") == "active" \
            and bool(r.get("next_run_date")) and r["next_run_date"] <= today
    return [serialize(r) for r in rows]


async def get_template(tid: str) -> dict:
    d = await get_db().recurring_journals.find_one({"id": tid, "deleted_at": None}, {"_id": 0})
    if not d:
        raise NotFoundError("Jurnal berulang")
    return serialize(d)


async def set_status(tid: str, status: str, *, user: dict) -> dict:
    if status not in ("active", "paused"):
        raise ValidationError("status: active | paused")
    t = await get_template(tid)
    if t["status"] == "ended":
        raise ValidationError("Jurnal berulang sudah berakhir — ubah tanggal akhir/maks. posting dulu")
    # P1-7 (G1): aktif ↔ jeda hanya dari aktif/jeda — jeda ∥ job yang mengakhiri template tidak menghidupkannya lagi
    await claim_transition("recurring_journals", tid, ["active", "paused"], status, set_fields={"updated_at": _now()},
                           message="Jurnal berulang sudah berakhir/berubah — muat ulang halaman")
    await audit_log(user_id=user["id"], entity_type="recurring_journal", entity_id=tid, action=status)
    return await get_template(tid)


async def delete_template(tid: str, *, user: dict) -> dict:
    res = await get_db().recurring_journals.update_one({"id": tid, "deleted_at": None},
                                                      {"$set": {"deleted_at": _now(), "status": "ended"}})
    if not res.matched_count:
        raise NotFoundError("Jurnal berulang")
    await audit_log(user_id=user["id"], entity_type="recurring_journal", entity_id=tid, action="delete")
    return {"id": tid, "deleted": True}


async def _actor(t: dict) -> dict:
    """Pengguna pembuat template beserta izinnya (jurnal diposting atas namanya)."""
    # S-12 / R3-02: aturan aktif yang sama dengan login (`load_active_user`); dulu akun tanpa `status` dianggap aktif
    from core.security import USER_PRIVATE_FIELDS, load_active_user
    u = await load_active_user(t.get("created_by"))
    if not u:
        raise ValidationError("Pembuat jurnal berulang sudah nonaktif — minta pengguna lain menyimpan ulang template")
    for k in ("_id", *USER_PRIVATE_FIELDS):
        u.pop(k, None)
    if "*" not in u["permissions"] and "finance.journal_entry.create" not in u["permissions"]:
        raise ValidationError("Pembuat jurnal berulang tidak lagi punya izin membuat jurnal")
    return u


def posting_key(template_id: str, run_date: str) -> str:
    """Kunci idempotensi jurnal berulang: satu jurnal per (template, periode YYYY-MM)."""
    return f"recurring:{template_id}:{run_date[:7]}"


async def _run_one(t: dict, *, actor: Optional[dict] = None) -> dict:
    from services._finance.journals import post_manual_journal
    db = get_db()
    run_date = t["next_run_date"]
    nxt = next_after(run_date, t["frequency"], int(t.get("day") or 0))
    if not await db.recurring_journals.find_one({"id": t["id"], "next_run_date": run_date, "status": "active",
                                                 "approval_status": {"$in": list(RUNNABLE)},
                                                 "content_rev": t.get("content_rev"), "deleted_at": None}, {"_id": 1}):
        return {"skipped": True}  # dijeda/dihapus/diubah/belum disetujui/sudah dimajukan proses lain sejak dibaca
    try:
        user = actor or await _actor(t)
        je = await post_manual_journal({
            "entry_date": run_date, "description": f"{t['name']} (jurnal berulang)" + (
                f" — {t['description']}" if t.get("description") else ""),
            "lines": [{k: ln[k] for k in ("coa_id", "dr", "cr", "memo")} for ln in t["lines"]],
            "outlet_id": t.get("outlet_id"), "auto_reverse": t.get("auto_reverse"),
        }, user=user, source_key=posting_key(t["id"], run_date),
            extra_fields={"recurring_id": t["id"], "recurring_approved_by": t.get("approved_by")},
            sod_exempt=f"jurnal berulang, persetujuan templat: {t['approval_status']}")
    except Exception as e:  # noqa: BLE001 — jadwal tidak maju, galat dicatat, dicoba lagi nanti
        await db.recurring_journals.update_one({"id": t["id"], "next_run_date": run_date}, {"$set": {
            "last_error": str(getattr(e, "message", None) or e)[:300], "last_error_at": _now()}})
        raise
    # Jadwal dimajukan hanya dari tanggal yang baru diposting (CAS). P1-7 (G1): hitungan `$inc` atomik; jurnal yang
    # sudah tercatat di `runs` (posting ulang periode yang sama) tidak dihitung dua kali.
    adv = {"next_run_date": nxt, "last_run_date": run_date, "last_error": None, "last_je_id": je["id"],
           "last_je_doc_no": je.get("doc_no"), "updated_at": _now()}
    after = await db.recurring_journals.find_one_and_update(
        {"id": t["id"], "next_run_date": run_date, "runs.je_id": {"$ne": je["id"]}},
        {"$set": adv, "$inc": {"run_count": 1},
         "$push": {"runs": {"$each": [{"date": run_date, "je_id": je["id"], "doc_no": je.get("doc_no"), "at": _now()}],
                            "$slice": -60}}}, return_document=True)
    if not after:
        after = await db.recurring_journals.find_one_and_update({"id": t["id"], "next_run_date": run_date},
                                                                {"$set": adv}, return_document=True)
    if not after:
        return {"skipped": True, "je_id": je["id"]}  # proses lain sudah memajukan jadwal ini
    count = int(after.get("run_count") or 0)
    ended = (t.get("max_runs") and count >= int(t["max_runs"])) or (t.get("end_date") and nxt > t["end_date"])
    if ended:
        await _end(t["id"])
    return {"je_id": je["id"], "doc_no": je.get("doc_no"), "date": run_date, "replayed": bool(je.get("replayed"))}


async def templates_using_account(coa_id: str) -> int:
    """Jumlah template jurnal berulang yang belum berakhir & memakai akun ini (RESTRICT hapus akun, P2-3)."""
    return await get_db().recurring_journals.count_documents(
        {"deleted_at": None, "status": {"$ne": "ended"}, "lines.coa_id": coa_id})


async def _end(tid: str) -> None:
    """Template mencapai maks. posting / tanggal akhir → `ended` (dari aktif/jeda; sudah berakhir/dihapus → diam)."""
    try:
        await claim_transition("recurring_journals", tid, ["active", "paused"], "ended")
    except ConflictError:
        pass


async def run_now(tid: str, *, user: dict) -> dict:
    """Posting jadwal berikutnya sekarang (tanpa menunggu job)."""
    t = await get_db().recurring_journals.find_one({"id": tid, "deleted_at": None})
    if not t:
        raise NotFoundError("Jurnal berulang")
    if t.get("status") != "active":
        raise ValidationError(moved_on("Jurnal berulang ini", t.get("status"), "tidak bisa diposting"))
    if _approval_of(t) not in RUNNABLE:
        raise ValidationError(
            f"Jurnal berulang ini ditolak: {t.get('rejected_reason') or '-'}. Perbaiki lalu simpan lagi." if
            _approval_of(t) == REJECTED else
            "Jurnal berulang ini belum disetujui orang kedua. Minta pengguna lain yang berwenang memposting jurnal "
            "menyetujuinya di Finance › Jurnal Berulang.", code="RECURRING_NOT_APPROVED")
    from core.clock import date_label, period_now
    if (t.get("next_run_date") or "")[:7] > period_now():
        # jadwal bulan berjalan boleh diposting lebih awal; dulu jadwal bulan-bulan berikutnya juga ikut masuk buku besar
        raise ValidationError(f"Jadwal berikutnya {date_label(t['next_run_date'])} belum tiba — akan diposting otomatis pada "
                              "tanggal itu. Bila perlu dibukukan sekarang, ubah tanggal jadwalnya dulu.",
                              code="RECURRING_NOT_DUE")
    res = await _run_one(t)
    if res.get("skipped"):
        raise ValidationError("Sedang/baru saja diposting — muat ulang")
    await audit_log(user_id=user["id"], entity_type="recurring_journal", entity_id=tid, action="run",
                    after={"journal": res.get("doc_no"), "date": res.get("date")})
    return {**res, "template": await get_template(tid)}


async def run_due(today: Optional[str] = None) -> dict:
    """Job harian: posting semua jadwal yang jatuh tempo (≤ hari ini), termasuk yang terlewat."""
    from core.clock import today_str
    today = today or today_str()
    db = get_db()
    posted, failed = 0, 0
    async for t in db.recurring_journals.find({"status": "active", "deleted_at": None,
                                                "approval_status": {"$in": list(RUNNABLE)},
                                                "next_run_date": {"$lte": today}}, {"_id": 0}):
        for _ in range(24):  # kejar jadwal terlewat, maks. 24 per run
            if not t.get("next_run_date") or t["next_run_date"] > today or t.get("status") != "active" \
                    or _approval_of(t) not in RUNNABLE:
                break
            if t.get("end_date") and t["next_run_date"] > t["end_date"]:
                await _end(t["id"])
                break
            try:
                res = await _run_one(t)
            except Exception as e:  # noqa: BLE001
                failed += 1
                logger.warning("recurring journal %s gagal: %s", t.get("name"), e)
                break
            if res.get("skipped"):
                break
            posted += 1
            t = await db.recurring_journals.find_one({"id": t["id"]}, {"_id": 0})
    return {"posted": posted, "failed": failed}
