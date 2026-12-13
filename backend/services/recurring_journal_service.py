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
"""
from __future__ import annotations

import calendar
import logging
import uuid
from datetime import date, datetime, timezone
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition
from core.db import get_db, serialize
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import dual
from services._money.spec import mark as money_mark

logger = logging.getLogger("aurora.recurring_journal")
FREQUENCIES = {"monthly": ("Bulanan", 1), "quarterly": ("Kuartalan", 3), "yearly": ("Tahunan", 12)}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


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
    data.update({"updated_at": _now(), "updated_by": user["id"]})
    if existing:
        data.pop("_id", None)
        await db.recurring_journals.update_one({"id": tid}, {"$set": data})
    else:
        data.update({"id": str(uuid.uuid4()), "status": "active", "run_count": 0, "runs": [], "last_run_date": None,
                     "last_error": None, "created_by": user["id"],
                     "created_by_name": user.get("full_name") or user.get("name") or user.get("email"),
                     "created_at": _now(), "deleted_at": None})
        await db.recurring_journals.insert_one(data)
    await audit_log(user_id=user["id"], entity_type="recurring_journal", entity_id=data["id"],
                    action="update" if existing else "create", after={"name": data["name"], "amount": data["amount"]})
    return serialize(await db.recurring_journals.find_one({"id": data["id"]}, {"_id": 0}))


async def list_templates() -> list[dict]:
    rows = await get_db().recurring_journals.find({"deleted_at": None}, {"_id": 0, "runs": 0}).sort(
        [("status", 1), ("next_run_date", 1)]).to_list(500)
    for r in rows:
        r["frequency_label"] = FREQUENCIES.get(r.get("frequency"), ("?",))[0]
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
                                                 "deleted_at": None}, {"_id": 1}):
        return {"skipped": True}  # dijeda/dihapus/sudah dimajukan proses lain sejak dibaca
    try:
        user = actor or await _actor(t)
        je = await post_manual_journal({
            "entry_date": run_date, "description": f"{t['name']} (jurnal berulang)" + (
                f" — {t['description']}" if t.get("description") else ""),
            "lines": [{k: ln[k] for k in ("coa_id", "dr", "cr", "memo")} for ln in t["lines"]],
            "outlet_id": t.get("outlet_id"), "auto_reverse": t.get("auto_reverse"),
        }, user=user, source_key=posting_key(t["id"], run_date), extra_fields={"recurring_id": t["id"]})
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
        raise ValidationError(f"Jurnal berulang berstatus {t.get('status')}")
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
                                                "next_run_date": {"$lte": today}}, {"_id": 0}):
        for _ in range(24):  # kejar jadwal terlewat, maks. 24 per run
            if not t.get("next_run_date") or t["next_run_date"] > today or t.get("status") != "active":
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
