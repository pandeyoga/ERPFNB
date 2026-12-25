"""Hari kerja per karyawan per bulan, dasar pembagian service charge (M-362, keputusan pemilik 2026-12-25).

Manajer toko mengisi hari kerja timnya lalu mengirimnya ke HR (`draft → submitted`). HR memeriksa, boleh membetulkan
(jejaknya di `changes`), lalu menghitung. Tidak ada angka bawaan: yang kosong berarti belum diisi dan menahan hitungan.
"""
from __future__ import annotations

import uuid
from typing import Optional

from core.audit import log as audit_log
from core.claims import short_lock
from core.clock import period_label, period_now
from core.db import get_db, serialize
from core.exceptions import ConflictError, ValidationError
from services._hr.staff_pay_notices import tell_holders
from services._hr_payroll.proration import active_days, employed_in
from services.hr_constants import _now

COLL = "service_charge_workdays"
REVIEW_PERM = "hr.service_charge.calculate"
STORE_PAGE = "/outlet/workdays"
_BOOKED = ("posting", "posted", "reversing")
_RETURNED = dict.fromkeys(("returned_at", "returned_by", "return_reason"), "")       # dihapus saat toko mengirim lagi


def lock(period: str, outlet_id: str):
    """Satu orang per toko & bulan: menyimpan hari kerja dan mengunci angka untuk dibukukan tidak boleh berselang-seling."""
    return short_lock(f"{COLL}:{period}:{outlet_id}",
                      message="Hari kerja toko ini sedang disimpan orang lain. Coba lagi sebentar.")


def _num(days) -> str:
    return f"{days:g}".replace(".", ",")


def names(rows: list[dict], top: int = 10) -> str:
    more = f", dan {len(rows) - top} lainnya" if len(rows) > top else ""
    return ", ".join(r.get("employee_name") or r["employee_id"] for r in rows[:top]) + more


async def _outlet(outlet_id: str) -> dict:
    o = await get_db().outlets.find_one({"id": outlet_id, "deleted_at": None}, {"_id": 0, "id": 1, "name": 1, "code": 1})
    if not o:
        raise ValidationError("Outlet tidak ditemukan", field="outlet_id")
    return o


async def _staff(period: str, outlet_ids: list[str]) -> list[dict]:
    """Karyawan yang bekerja di toko-toko ini pada bulan itu beserta hari paling banyaknya (menurut tanggal masuk/keluar)."""
    rows = await get_db().employees.find(
        {"deleted_at": None, "outlet_id": {"$in": outlet_ids}, **employed_in(period)},
        {"_id": 0, "id": 1, "full_name": 1, "position": 1, "outlet_id": 1, "status": 1, "join_date": 1, "end_date": 1,
         "termination_date": 1}).sort([("full_name", 1), ("id", 1)]).to_list(None)
    out = []
    for e in rows:
        d = active_days(e, period)
        if d.active:
            out.append({"employee_id": e["id"], "employee_name": e.get("full_name"), "position": e.get("position"),
                        "outlet_id": e["outlet_id"], "max_days": d.active,
                        "note": d.why() or ("cuti" if e.get("status") == "leave" else None)})
    return out


def _sheet(doc: Optional[dict], staff: list[dict]) -> dict:
    """Lembar satu toko: yang tersimpan digabung dengan daftar karyawan SEKARANG (orang baru tampil kosong)."""
    doc = doc or {}
    given = {r["employee_id"]: r for r in doc.get("rows") or []}
    rows = [{**{k: v for k, v in s.items() if k != "outlet_id"}, "days": (given.get(s["employee_id"]) or {}).get("days")}
            for s in staff]
    here = {r["employee_id"] for r in rows}
    return {"status": doc.get("status") or ("empty" if rows else "no_staff"), "rows": rows, "staff": len(rows),
            "missing": sum(r["days"] is None for r in rows), "total_days": sum(r["days"] or 0 for r in rows),
            # pernah diisi, sekarang tidak tercatat di toko ini (pindah/keluar) → tidak ikut dibagi, jadi harus terlihat
            "gone": [r.get("employee_name") for k, r in given.items() if k not in here and r.get("days")],
            "submitted_at": doc.get("submitted_at"), "changes": doc.get("changes") or [],
            "returned_at": doc.get("returned_at"), "return_reason": doc.get("return_reason")}


async def _find(period: str, outlet_id: str) -> Optional[dict]:
    return await get_db()[COLL].find_one({"period": period, "outlet_id": outlet_id, "deleted_at": None}, {"_id": 0})


async def get_sheet(period: str, outlet_id: str) -> dict:
    outlet, doc = await _outlet(outlet_id), await _find(period, outlet_id)
    s = _sheet(doc, await _staff(period, [outlet_id]))
    doc = doc or {}
    people = {doc.get("submitted_by"), doc.get("returned_by"), *(c.get("by") for c in s["changes"])} - {None}
    who = {u["id"]: u.get("full_name") async for u in get_db().users.find(
        {"id": {"$in": list(people)}}, {"_id": 0, "id": 1, "full_name": 1})}
    s["changes"] = [{**c, "by_name": who.get(c.get("by"))} for c in s["changes"]]
    return serialize({"period": period, "outlet_id": outlet_id, "outlet_name": outlet.get("name"), **s,
                      "submitted_by_name": who.get(doc.get("submitted_by")), "returned_by_name": who.get(doc.get("returned_by")),
                      "booked": await _booked(period, outlet_id)})


async def summary(period: str, *, outlet_ids: Optional[list[str]] = None) -> list[dict]:
    """Toko mana yang hari kerjanya sudah dikirim, untuk HR (`outlet_ids` None = semua toko)."""
    db = get_db()
    q: dict = {"deleted_at": None, "status": {"$ne": "inactive"}, **({} if outlet_ids is None else {"id": {"$in": outlet_ids}})}
    outlets = await db.outlets.find(q, {"_id": 0, "id": 1, "name": 1}).sort("name", 1).to_list(None)
    ids = [o["id"] for o in outlets]
    docs = {d["outlet_id"]: d async for d in db[COLL].find(
        {"period": period, "outlet_id": {"$in": ids}, "deleted_at": None}, {"_id": 0})}
    staff: dict = {}
    for s in await _staff(period, ids):
        staff.setdefault(s["outlet_id"], []).append(s)
    out = []
    for o in outlets:
        s = _sheet(docs.get(o["id"]), staff.get(o["id"], []))
        out.append({"outlet_id": o["id"], "outlet_name": o.get("name"),
                    **{k: s[k] for k in ("status", "staff", "missing", "total_days", "submitted_at", "return_reason")}})
    return [serialize(r) for r in out]


async def _booked(period: str, outlet_id: str) -> bool:
    return bool(await get_db().service_charge_periods.find_one(
        {"period": period, "outlet_id": outlet_id, "status": {"$in": list(_BOOKED)}, "deleted_at": None}, {"_id": 1}))


def _clean(value, row: dict) -> Optional[float]:
    """Isian satu orang: kosong, atau kelipatan setengah hari yang tidak melebihi hari ia bekerja di bulan itu."""
    if value is None:
        return None
    name = row.get("employee_name") or row["employee_id"]
    if value * 2 != int(value * 2):
        raise ValidationError(f"Hari kerja {name} harus bulat atau setengah hari (mis. 12 atau 12,5)", field="rows")
    if value > row["max_days"]:
        why = f" ({row['note']})" if row.get("note") and row["note"] != "cuti" else ""
        raise ValidationError(f"Hari kerja {name} paling banyak {row['max_days']} hari{why}", field="rows")
    return int(value) if value == int(value) else value


async def save_sheet(period: str, outlet_id: str, rows: list[dict], *, submit: bool, user: dict, by_hr: bool) -> dict:
    """Simpan isian (hanya baris yang dikirim yang berubah). `submit` = kirim ke HR; sesudah itu hanya HR yang bisa
    membetulkan, dan tiap perubahannya tercatat."""
    if period > period_now():
        raise ValidationError(f"Bulan {period_label(period)} belum berjalan", field="period")
    async with lock(period, outlet_id):
        sheet, doc = await get_sheet(period, outlet_id), await _find(period, outlet_id)
        where = f"{period_label(period)} di {sheet['outlet_name']}"
        sent = sheet["status"] == "submitted"
        if sheet["booked"]:
            raise ConflictError(f"Service charge {where} sudah dibukukan, jadi hari kerjanya tidak bisa diubah. Bila keliru, "
                                "batalkan dulu service charge-nya.", code="WORKDAYS_LOCKED")
        if sent and not by_hr:
            raise ConflictError(f"Hari kerja {where} sudah dikirim ke HR. Bila ada yang keliru, minta HR membetulkannya.",
                                code="WORKDAYS_LOCKED")
        mine = {r["employee_id"]: r for r in sheet["rows"]}
        changes = []
        for r in rows:
            row = mine.get(r["employee_id"])
            if not row:
                raise ValidationError(f"Ada karyawan yang tidak tercatat di {sheet['outlet_name']} pada bulan ini. Muat ulang "
                                      "halaman untuk daftar terbaru.", field="rows")
            new = _clean(r.get("days"), row)
            if new != row["days"]:
                changes.append({"at": _now(), "by": user["id"], "employee_id": row["employee_id"],
                                "employee_name": row["employee_name"], "from": row["days"], "to": new})
                row["days"] = new
        done = sent or submit
        blank = [r for r in sheet["rows"] if r["days"] is None]
        if done and not sheet["rows"]:
            raise ValidationError(f"{sheet['outlet_name']} belum punya karyawan di Master Karyawan", field="rows")
        if done and blank:
            raise ValidationError(f"Hari kerja belum diisi untuk: {names(blank)}. Isi 0 bila tidak bekerja sama sekali.",
                                  field="rows")
        now = _now()
        update: dict = {"status": "submitted" if done else "draft", "updated_at": now, "updated_by": user["id"],
                        "rows": [{k: r[k] for k in ("employee_id", "employee_name", "days")} for r in sheet["rows"]]}
        if done and not sent:
            update.update(submitted_at=now, submitted_by=user["id"])
        await get_db()[COLL].update_one(
            {"period": period, "outlet_id": outlet_id, "deleted_at": None},
            {"$set": update, "$setOnInsert": {"id": str(uuid.uuid4()), "created_at": now, "created_by": user["id"]},
             **({"$unset": _RETURNED} if done and not sent else {}),
             # jejak hanya sesudah dikirim atau bila HR yang mengisi; ketikan toko sebelum mengirim bukan pembetulan
             **({"$push": {"changes": {"$each": changes}}} if changes and (sent or by_hr) else {})}, upsert=True)
    await audit_log(user_id=user["id"], entity_type=COLL, entity_id=f"{period}:{outlet_id}",
                    action="correct" if sent else "submit" if submit else "save", after={"changes": changes})
    if done and not sent and not by_hr:
        await tell_holders(REVIEW_PERM, title=f"Hari kerja {where} sudah dikirim",
                           body=f"{len(sheet['rows'])} orang, {_num(sum(r['days'] for r in sheet['rows']))} hari kerja. Periksa, "
                                "lalu hitung service charge-nya.",
                           link=f"/hr/compensation?tab=service-charge&period={period}&workdays={outlet_id}",
                           source_type=COLL, source_id=f"{period}:{outlet_id}", outlet_id=outlet_id, skip={user["id"]})
    if sent and changes and doc.get("submitted_by") not in (None, user["id"]):
        await _tell_store(doc["submitted_by"], where, changes, period, outlet_id)
    return await get_sheet(period, outlet_id)


async def return_sheet(period: str, outlet_id: str, reason: Optional[str], *, user: dict) -> dict:
    """HR mengembalikan lembar yang sudah dikirim supaya manajer toko membetulkannya. Isiannya tetap; service charge yang
    memakai lembar ini ditahan sampai dikirim lagi dan dihitung ulang."""
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValidationError("Alasan wajib diisi (minimal 5 huruf)", field="reason")
    async with lock(period, outlet_id):
        sheet = await get_sheet(period, outlet_id)
        where = f"{period_label(period)} di {sheet['outlet_name']}"
        if sheet["booked"]:
            raise ConflictError(f"Service charge {where} sudah dibukukan, jadi hari kerjanya terkunci. Bila keliru, batalkan dulu "
                                "service charge-nya.", code="WORKDAYS_LOCKED")
        if sheet["status"] != "submitted":
            raise ConflictError(f"Hari kerja {where} belum dikirim ke HR, jadi masih bisa diubah manajer toko.",
                                code="WORKDAYS_NOT_READY")
        now = _now()
        await get_db()[COLL].update_one({"period": period, "outlet_id": outlet_id, "deleted_at": None}, {"$set": {
            "status": "draft", "returned_at": now, "returned_by": user["id"], "return_reason": reason, "updated_at": now}})
    await audit_log(user_id=user["id"], entity_type=COLL, entity_id=f"{period}:{outlet_id}", action="return", reason=reason)
    await tell_holders("outlet.manager", title=f"Hari kerja {where} dikembalikan HR", body=f"{reason}. Betulkan, lalu kirim lagi.",
                       link=f"{STORE_PAGE}?period={period}", source_type=COLL, source_id=f"{period}:{outlet_id}",
                       outlet_id=outlet_id, skip={user["id"]})
    return await get_sheet(period, outlet_id)


async def _tell_store(user_id: str, where: str, changes: list[dict], period: str, outlet_id: str) -> None:
    from services import notification_service
    text = "; ".join(f"{c['employee_name']}: {'kosong' if c['from'] is None else _num(c['from'])} menjadi {_num(c['to'])} hari"
                     for c in changes[:10])
    await notification_service.push(user_id=user_id, type="info", title=f"HR membetulkan hari kerja {where}", body=text,
                                    link=f"{STORE_PAGE}?period={period}", source_type=COLL,
                                    source_id=f"{period}:{outlet_id}")


async def ready_sheet(period: str, outlet_id: str) -> dict:
    """Lembar yang siap dibagi. Belum lengkap/belum dikirim → 409 menyebut toko & nama yang belum diisi. Toko tanpa
    karyawan lolos dengan daftar kosong: service charge-nya tetap dihitung, tetapi ditahan (M-364)."""
    s = await get_sheet(period, outlet_id)
    where = f"{period_label(period)} di {s['outlet_name']}"
    blank = [r for r in s["rows"] if r["days"] is None]
    if blank:
        raise ConflictError(
            f"Hari kerja {where} belum diisi untuk: {names(blank)}. Minta manajer toko mengisinya di portal Outlet › Hari "
            "Kerja, atau isi sendiri lewat tombol Hari kerja.", code="WORKDAYS_NOT_READY")
    if s["rows"] and s["status"] != "submitted":
        raise ConflictError(f"Hari kerja {where} sudah diisi tetapi belum dikirim ke HR oleh manajer toko.",
                            code="WORKDAYS_NOT_READY")
    over = [r for r in s["rows"] if r["days"] > r["max_days"]]
    if over:
        raise ConflictError(f"Hari kerja {where} melebihi hari bekerjanya menurut tanggal masuk/keluar: "
                            + ", ".join(f"{r['employee_name']} (paling banyak {r['max_days']})" for r in over)
                            + ". Betulkan dulu lewat tombol Hari kerja.", code="WORKDAYS_NOT_READY")
    return s


async def recount_reason(sc: dict) -> Optional[str]:
    """Mengapa hitungan service charge ini tidak lagi sesuai hari kerja yang tercatat (None = masih sesuai)."""
    s = await get_sheet(sc["period"], sc["outlet_id"])
    if s["return_reason"]:
        return (f"Hari kerja {period_label(sc['period'])} di {s['outlet_name']} dikembalikan ke toko dan belum dikirim lagi. "
                "Sesudah dikirim, minta HR hitung ulang.")
    now = {r["employee_id"]: r["days"] for r in s["rows"]}
    if s["status"] == "submitted" and now == {a["employee_id"]: a.get("days_worked") for a in sc.get("allocations") or []}:
        return None
    return (f"Hari kerja {period_label(sc['period'])} di {s['outlet_name']} tidak sama dengan yang dipakai hitungan ini. "
            "Minta HR hitung ulang dulu.")
