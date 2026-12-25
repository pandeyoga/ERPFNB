"""Pengajuan Saya (employee self-service, audit 30 Nov F2 / K5): cuti, kasbon, reimburse, lembur, slip gaji.

Semua untuk karyawan yang tertaut ke akun pengguna (employees.user_id atau email sama). Pengajuan masuk ke alur
persetujuan: kasbon → approval engine yang sudah ada; reimburse → HR/Finance (`hr.reimburse.approve`); lembur →
atasan/HR (`hr.overtime.approve`). Reimburse yang disetujui dibayar Finance (status "paid"). Cuti memakai
/api/hr/leaves (pengguna non-HR otomatis hanya melihat cutinya sendiri).
"""
from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition
from core.db import get_db, serialize
from core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from core.money import HALF_UP, dual, to_cents
from services._money.spec import mark as money_mark
from core.security import ensure_doc_scope, users_with_any_perm
from core.status_labels import moved_on
from utils.number_series import next_doc_no
from core.clock import date_label, now_iso as _now
from services._hr.request_notices import tell_employee
from utils.rupiah import rp

logger = logging.getLogger("aurora.self_service")

REIMBURSE_CATEGORIES = {
    "transport": "Transport & parkir", "makan": "Makan & konsumsi", "belanja": "Belanja operasional",
    "kesehatan": "Kesehatan", "komunikasi": "Pulsa & komunikasi", "lainnya": "Lainnya",
}
MAX_REIMBURSE = 50_000_000
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


async def employee_of(user: dict) -> Optional[dict]:
    """Data karyawan milik pengguna ini — L-46 / A3-11 (E-52): tautan resmi `employees.user_id` diutamakan; email
    hanya cadangan bila TEPAT SATU karyawan ber-email itu dan karyawan itu belum tertaut ke akun lain. Dulu `$or`
    user_id/email + `find_one` memilih dokumen acak → slip/kasbon orang lain bisa tampil."""
    db = get_db()
    linked = await db.employees.find({"deleted_at": None, "user_id": user["id"]}, {"_id": 0}).to_list(2)
    if len(linked) == 1:
        return linked[0]
    if linked:   # tautan ganda (data lama, index unik belum terpasang) → jangan menebak
        logger.warning("employees.user_id ganda untuk user %s — tautkan ulang di Master Karyawan", user["id"])
        return None
    email = (user.get("email") or "").strip()
    if not email:
        return None
    by_email = await db.employees.find(
        {"deleted_at": None, "email": {"$regex": f"^{re.escape(email)}$", "$options": "i"}}, {"_id": 0}).to_list(2)
    if len(by_email) == 1 and by_email[0].get("user_id") in (None, "", user["id"]):
        return by_email[0]
    return None


async def _require_employee(user: dict) -> dict:
    emp = await employee_of(user)
    if not emp:
        raise ValidationError("Akun Anda belum tertaut ke data karyawan — minta HR memilih akun Anda di "
                              "SDM › Karyawan › Edit › Akun login.",
                              code="EMPLOYEE_NOT_LINKED")
    return emp


async def hr_contacts() -> list[str]:
    """Nama orang HR (`hr.write`) yang bisa menautkan akun ke data karyawan, maks. 3 — admin penuh hanya bila tidak ada
    HR. Dipakai layar Pengajuan Saya agar pengguna yang belum tertaut tahu siapa yang dihubungi (M-339)."""
    proj = {"_id": 0, "id": 1, "full_name": 1}
    admins = {u["id"] for u in await users_with_any_perm((), projection=proj)}
    users = [u for u in await users_with_any_perm(("hr.write",), projection=proj) if u.get("full_name")]
    hr = [u for u in users if u["id"] not in admins]
    return sorted(u["full_name"] for u in hr or users)[:3]


async def profile(user: dict) -> dict:
    emp = await employee_of(user)
    if not emp:
        return {"tertaut": False, "karyawan": None, "hubungi": await hr_contacts()}
    keep = ("id", "code", "full_name", "position", "outlet_id", "brand_id", "join_date", "status")
    return {"tertaut": True, "karyawan": {k: emp.get(k) for k in keep}}


# ---------------- kasbon (employee advances — layanan HR yang sudah ada) ----------------

async def my_advances(user: dict) -> list[dict]:
    emp = await employee_of(user)
    if not emp:
        return []
    rows = await get_db().employee_advances.find({"employee_id": emp["id"], "deleted_at": None}, {"_id": 0}) \
        .sort([("advance_date", -1), ("created_at", -1)]).to_list(100)
    return [serialize(r) for r in rows]


async def cancel_my_advance(adv_id: str, *, user: dict) -> dict:
    """Tarik kasbon sendiri selama belum diputuskan (dulu hanya reimburse dan lembur yang bisa)."""
    from services import hr_service
    emp = await _require_employee(user)
    return await hr_service.cancel_own_advance(adv_id, employee_id=emp["id"], user=user)


async def request_advance(user: dict, *, principal: float, terms_months: int, reason: str) -> dict:
    from services import hr_service
    emp = await _require_employee(user)
    if not (reason or "").strip():
        raise ValidationError("Alasan kasbon wajib diisi", field="reason")
    doc = await hr_service.create_advance({"employee_id": emp["id"], "principal": principal, "terms_months": terms_months,
                                           "reason": reason.strip()}, user=user)
    return await hr_service.submit_advance_for_approval(doc["id"], user=user)


# ---------------- reimburse ----------------

async def request_reimbursement(user: dict, *, date: str, category: str, amount: float, description: str,
                                attachment_ids: list[str] | None = None) -> dict:
    emp = await _require_employee(user)
    if category not in REIMBURSE_CATEGORIES:
        raise ValidationError(f"Kategori tidak dikenal: {category}", field="category")
    if not amount or amount <= 0 or amount > MAX_REIMBURSE:
        raise ValidationError(f"Nominal harus > 0 dan ≤ Rp{MAX_REIMBURSE:,.0f}".replace(",", "."), field="amount")
    if not (description or "").strip():
        raise ValidationError("Keterangan wajib diisi", field="description")
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise ValidationError("Tanggal harus YYYY-MM-DD", field="date")
    doc = {"id": str(uuid.uuid4()), "doc_no": await next_doc_no("RB"), "employee_id": emp["id"],
           "employee_name": emp.get("full_name"), "user_id": user["id"], "outlet_id": emp.get("outlet_id"),
           "date": date, "category": category, **dual("amount", to_cents(amount, rounding=HALF_UP)),   # P3/F5: sen
           "description": description.strip(),
           "attachment_ids": list(attachment_ids or []), "status": "submitted", "submitted_at": _now(),
           "decided_by": None, "decided_at": None, "decision_note": None, "paid_at": None,
           "created_at": _now(), "updated_at": _now(), "deleted_at": None, **money_mark("reimbursements")}
    await get_db().reimbursements.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="reimbursement", entity_id=doc["id"], action="submit")
    return serialize(doc)


async def list_reimbursements(*, user_id: str | None = None, status: str | None = None, limit: int = 200,
                              outlet_ids: list[str] | None = None) -> list[dict]:
    """`outlet_ids` = lingkup toko penyetuju (None = semua; S-08/S-09)."""
    q: dict = {"deleted_at": None}
    if user_id:
        q["user_id"] = user_id
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    if status:
        q["status"] = {"$in": status.split(",")}
    rows = await get_db().reimbursements.find(q, {"_id": 0}).sort("created_at", -1).to_list(limit)
    return [serialize(r) for r in rows]


async def count_open_reimbursements(employee_id: str) -> int:
    """Reimburse karyawan yang belum selesai (menunggu putusan / disetujui tetapi belum dibayar)."""
    return await get_db().reimbursements.count_documents(
        {"employee_id": employee_id, "deleted_at": None, "status": {"$in": ["submitted", "approved", "paying"]}})


async def _load_for_decision(coll: str, doc_id: str, user: dict, *, label: str, self_msg: str) -> dict:
    """Muat pengajuan untuk diputuskan. S-09 (sisa BOCOR P1-16): lingkup toko dicek SEBELUM status — dulu status
    ("sekarang approved") dijawab sebelum cek lingkup, sehingga id dari toko lain membocorkan keberadaan & status
    dokumennya; sekarang di luar lingkup = 404 yang sama dengan id tak dikenal. Pengajuan milik pemanggil sendiri tetap
    dijawab SELF_APPROVAL (bukan kebocoran: dokumennya sendiri)."""
    d = await get_db()[coll].find_one({"id": doc_id, "deleted_at": None}, {"_id": 0})
    if d and d.get("user_id") == user["id"]:
        raise ForbiddenError(self_msg, code="SELF_APPROVAL")
    d = ensure_doc_scope(user, d, label=label)
    if d["status"] != "submitted":
        raise ValidationError(moved_on("Pengajuan ini", d["status"], "tidak bisa diputuskan lagi"))
    return d


async def decide_reimbursement(rid: str, *, user: dict, approve: bool, note: str | None = None) -> dict:
    db = get_db()
    await _load_for_decision("reimbursements", rid, user, label="Reimburse",
                             self_msg="Tidak boleh menyetujui pengajuan sendiri")
    if not approve and not (note or "").strip():
        raise ValidationError("Alasan penolakan wajib diisi", field="note")
    status = "approved" if approve else "rejected"
    # P1-7 (G1): putusan atomik dari `submitted` — dulu setujui ∥ tolak ∥ batal oleh karyawan sama-sama lolos cek,
    # putusan terakhir menimpa (reimburse "disetujui" lalu berubah "ditolak"/"dibatalkan" setelah dibayar Finance).
    await claim_transition("reimbursements", rid, "submitted", status,
                           set_fields={"decided_by": user["id"], "decided_at": _now(), "decision_note": note},
                           message="Pengajuan sudah diputuskan/dibatalkan pengguna lain — muat ulang", code="INVALID_STATE")
    await audit_log(user_id=user["id"], entity_type="reimbursement", entity_id=rid, action=status)
    doc = serialize(await db.reimbursements.find_one({"id": rid}, {"_id": 0}))
    await tell_employee("reimbursement", doc, approved=approve, actor=user, reason=note,
                        detail=f"{rp(doc.get('amount'))}, {doc.get('description') or ''}".rstrip(", "))
    return doc


# Pengajuan karyawan yang bisa dibatalkan pemiliknya (G6: nama koleksi dari peta konstanta, bukan string bebas).
_CANCELLABLE = {"reimbursements": "reimbursements", "overtime_requests": "overtime_requests"}


async def cancel_my(collection: str, rid: str, *, user: dict) -> dict:
    db = get_db()
    coll = _CANCELLABLE.get(collection)
    if coll is None:
        raise ValidationError(f"Jenis pengajuan tidak dikenal: {collection}")
    d = await db[coll].find_one({"id": rid, "deleted_at": None})
    if not d or d.get("user_id") != user["id"]:
        raise NotFoundError("Pengajuan")
    if d["status"] != "submitted":
        raise ValidationError("Hanya pengajuan yang belum diputuskan yang bisa dibatalkan")
    await claim_transition(coll, rid, "submitted", "cancelled", extra_filter={"user_id": user["id"]},
                           message="Pengajuan sudah diputuskan — tidak bisa dibatalkan", code="INVALID_STATE")
    return serialize(await db[coll].find_one({"id": rid}, {"_id": 0}))


# ---------------- lembur ----------------

def _hours(start: str, end: str) -> float:
    if not TIME_RE.match(start or "") or not TIME_RE.match(end or ""):
        raise ValidationError("Jam harus HH:MM", field="start_time")
    s = int(start[:2]) * 60 + int(start[3:])
    e = int(end[:2]) * 60 + int(end[3:])
    if e == s:
        raise ValidationError("Jam mulai dan jam selesai lembur sama. Isi jam selesainya", field="end_time")
    if e < s:
        e += 24 * 60                                   # lewat tengah malam
    h = round((e - s) / 60, 2)
    if h > 12:
        raise ValidationError("Lembur maksimal 12 jam per pengajuan", field="end_time")
    return h


_LIVE_OVERTIME = {"submitted": "menunggu persetujuan", "approved": "sudah disetujui"}


def _span(d: dict) -> tuple[datetime, datetime]:
    """Awal–akhir lembur sebagai waktu utuh (jam selesai ≤ jam mulai = lewat tengah malam)."""
    start = datetime.strptime(f"{d['date']} {d['start_time']}", "%Y-%m-%d %H:%M")
    return start, start + timedelta(hours=_hours(d["start_time"], d["end_time"]))


async def _overlapping(doc: dict, *, statuses=tuple(_LIVE_OVERTIME)) -> list[dict]:
    """Lembur karyawan yang sama yang masih hidup dan jamnya beririsan dengan `doc`, dari yang tertua (IJ-4)."""
    start, end = _span(doc)
    days = [(start + timedelta(days=n)).strftime("%Y-%m-%d") for n in (-1, 0, 1)]
    rows = await get_db().overtime_requests.find(
        {"employee_id": doc["employee_id"], "deleted_at": None, "status": {"$in": list(statuses)},
         "date": {"$in": days}, "id": {"$ne": doc["id"]}}, {"_id": 0}).sort([("created_at", 1), ("id", 1)]).to_list(None)
    return [r for r in rows if _span(r)[0] < end and start < _span(r)[1]]


def _overtime_label(d: dict) -> str:
    return f"{d['doc_no']} ({date_label(d['date'])}, {d['start_time']}–{d['end_time']})"


def _refuse_overlap(other: dict) -> None:
    exit_ = "batalkan pengajuan itu dulu" if other["status"] == "submitted" else "minta HR memeriksanya bila keliru"
    raise ConflictError(f"Jam ini bertumpuk dengan lembur Anda yang {_LIVE_OVERTIME[other['status']]}: "
                        f"{_overtime_label(other)}. Ubah jamnya, atau {exit_}.", code="OVERTIME_OVERLAP", field="start_time")


async def request_overtime(user: dict, *, date: str, start_time: str, end_time: str, reason: str) -> dict:
    emp = await _require_employee(user)
    if not (reason or "").strip():
        raise ValidationError("Alasan lembur wajib diisi", field="reason")
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except (TypeError, ValueError):
        raise ValidationError("Tanggal harus YYYY-MM-DD", field="date")
    doc = {"id": str(uuid.uuid4()), "doc_no": await next_doc_no("OT"), "employee_id": emp["id"],
           "employee_name": emp.get("full_name"), "user_id": user["id"], "outlet_id": emp.get("outlet_id"),
           "date": date, "start_time": start_time, "end_time": end_time, "hours": _hours(start_time, end_time),
           "reason": reason.strip(), "status": "submitted", "submitted_at": _now(), "decided_by": None,
           "decided_at": None, "decision_note": None, "created_at": _now(), "updated_at": _now(), "deleted_at": None}
    if twins := await _overlapping(doc):
        _refuse_overlap(twins[0])
    doc["created_at"] = _now()
    await get_db().overtime_requests.insert_one(doc)
    # Klik ganda: dua permintaan bisa sama-sama lolos cek di atas → yang belakangan menarik diri
    if older := [t for t in await _overlapping(doc) if (t["created_at"], t["id"]) < (doc["created_at"], doc["id"])]:
        await claim_transition("overtime_requests", doc["id"], "submitted", "cancelled", set_fields={"deleted_at": _now()})
        _refuse_overlap(older[0])
    await audit_log(user_id=user["id"], entity_type="overtime", entity_id=doc["id"], action="submit")
    return serialize(doc)


async def list_overtime(*, user_id: str | None = None, status: str | None = None, period: str | None = None,
                        limit: int = 300, outlet_ids: list[str] | None = None) -> list[dict]:
    """`outlet_ids` = lingkup toko pembaca (None = semua). S-08: manajer toko hanya melihat lembur tokonya."""
    q: dict = {"deleted_at": None}
    if user_id:
        q["user_id"] = user_id
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    if status:
        q["status"] = {"$in": status.split(",")}
    if period:
        q["date"] = {"$regex": f"^{re.escape(period)}"}
    rows = await get_db().overtime_requests.find(q, {"_id": 0}).sort("date", -1).to_list(limit)
    return [serialize(r) for r in rows]


async def decide_overtime(oid: str, *, user: dict, approve: bool, note: str | None = None) -> dict:
    # S-08 (keputusan pemilik): lembur diputus manajer yang berwenang atas toko karyawan; toko lain = 404
    req = await _load_for_decision("overtime_requests", oid, user, label="Lembur",
                                   self_msg="Tidak boleh menyetujui lembur sendiri")
    if not approve and not (note or "").strip():
        raise ValidationError("Alasan penolakan wajib diisi", field="note")
    if approve and (paid := await _overlapping(req, statuses=("approved",))):      # jam yang sama tidak dibayar dua kali
        raise ConflictError(f"Jamnya bertumpuk dengan lembur karyawan ini yang sudah disetujui: {_overtime_label(paid[0])}. "
                            "Tolak pengajuan ini.", code="OVERTIME_OVERLAP")
    status = "approved" if approve else "rejected"
    # S-08 / P1-2: lembur disetujui = komponen payroll → transisi atomik (dua manajer/klik ganda → satu keputusan)
    doc = await claim_transition("overtime_requests", oid, "submitted", status, set_fields={
        "decided_by": user["id"], "decided_at": _now(), "decision_note": note},
        message="Pengajuan lembur sudah diputuskan pengguna lain — muat ulang daftar")
    await audit_log(user_id=user["id"], entity_type="overtime", entity_id=oid, action=status)
    doc.pop("_id", None)
    await tell_employee("overtime", doc, approved=approve, actor=user, reason=note,
                        detail=f"{date_label(doc['date'])}, {doc['start_time']}–{doc['end_time']}")
    return serialize(doc)


async def overtime_summary(period: str, *, outlet_ids: list[str] | None = None) -> list[dict]:
    """Jam lembur disetujui per karyawan untuk periode (YYYY-MM) — masukan penggajian. `outlet_ids` = lingkup pembaca."""
    out: dict[str, dict] = {}
    for r in await list_overtime(status="approved", period=period, limit=5000, outlet_ids=outlet_ids):
        e = out.setdefault(r["employee_id"], {"employee_id": r["employee_id"], "employee_name": r.get("employee_name"),
                                              "jam": 0.0, "jumlah": 0})
        e["jam"] = round(e["jam"] + r["hours"], 2)
        e["jumlah"] += 1
    return sorted(out.values(), key=lambda x: -x["jam"])


# ---------------- lembur → payroll (S-08 / KP-08, P1-2) ----------------
# Lembur yang DISETUJUI manajer toko berlingkup dibayar lewat payroll (keputusan pemilik). Payroll mengambil lembur
# disetujui yang belum dibayar (`payroll_cycle_id` kosong) bertanggal ≤ akhir periode, menguncinya ke siklus secara
# atomik (sekali saja), melepasnya bila payroll dibatalkan, dan menandai lunas saat payroll diposting.

async def overtime_for_payroll(employee_ids: list[str], *, until_date: str) -> list[dict]:
    """Lembur disetujui & belum terkunci ke payroll mana pun, tanggal ≤ `until_date` (catch-up bulan lalu ikut)."""
    if not employee_ids:
        return []
    q = {"deleted_at": None, "status": "approved", "employee_id": {"$in": list(employee_ids)},
         "payroll_cycle_id": None, "date": {"$lte": until_date}}
    rows = await get_db().overtime_requests.find(q, {"_id": 0}).sort([("date", 1), ("start_time", 1)]).to_list(None)
    return [serialize(r) for r in rows]


async def claim_overtime_for_payroll(ids: list[str], *, cycle_id: str, period: str) -> int:
    """Kunci lembur ke siklus payroll — hanya yang masih bebas (compare-and-set). Return jumlah yang terkunci."""
    if not ids:
        return 0
    res = await get_db().overtime_requests.update_many(
        {"id": {"$in": list(ids)}, "status": "approved", "payroll_cycle_id": None, "deleted_at": None},
        {"$set": {"payroll_cycle_id": cycle_id, "payroll_period": period, "updated_at": _now()}})
    return res.modified_count


async def release_overtime_for_payroll(cycle_id: str) -> int:
    """Payroll dibatalkan → lembur yang belum dibayar kembali bebas (bisa masuk payroll berikutnya)."""
    res = await get_db().overtime_requests.update_many(
        {"payroll_cycle_id": cycle_id, "paid_in_payroll": {"$ne": True}},
        {"$set": {"payroll_cycle_id": None, "payroll_period": None, "updated_at": _now()}})
    return res.modified_count


async def mark_overtime_paid(cycle_id: str) -> int:
    """Payroll diposting → lembur siklus itu ditandai dibayar (di dalam transaksi posting)."""
    res = await get_db().overtime_requests.update_many(
        {"payroll_cycle_id": cycle_id, "paid_in_payroll": {"$ne": True}},
        {"$set": {"paid_in_payroll": True, "paid_at": _now(), "updated_at": _now()}})
    return res.modified_count


# ---------------- slip gaji ----------------

PAYSLIP_STATUSES = ("approved", "posting", "posted", "paid")   # draft & dibatalkan tidak dibuka ke karyawan


async def my_payslips(user: dict) -> list[dict]:
    emp = await employee_of(user)
    if not emp:
        return []
    out = []
    async for c in get_db().payroll_cycles.find({"deleted_at": None, "employees.employee_id": emp["id"],
                                                 "status": {"$in": list(PAYSLIP_STATUSES)}},
                                                {"_id": 0, "id": 1, "doc_no": 1, "period": 1, "payroll_date": 1,
                                                 "status": 1, "employees": 1}).sort("period", -1):
        e = next((x for x in c.get("employees", []) if x.get("employee_id") == emp["id"]), {})
        out.append({"cycle_id": c["id"], "doc_no": c.get("doc_no"), "period": c.get("period"),
                    "payroll_date": c.get("payroll_date"), "status": c.get("status"),
                    "net_pay": e.get("take_home") or e.get("net_pay") or e.get("take_home_pay")})
    return out


async def my_payslip(user: dict, cycle_id: str) -> dict:
    from services._hr_payroll.payslip import get_payroll_payslip_data
    emp = await _require_employee(user)
    data = await get_payroll_payslip_data(cycle_id, emp["id"])
    if data["slip"]["status"] not in PAYSLIP_STATUSES:
        raise ConflictError("Slip gaji ini belum disetujui HR — tersedia setelah payroll-nya disetujui")
    oid = (data.get("employee") or {}).get("outlet_id") or emp.get("outlet_id")
    outlet = await get_db().outlets.find_one({"id": oid}, {"_id": 0, "name": 1}) if oid else None
    data["outlet_name"] = (outlet or {}).get("name")
    return data
