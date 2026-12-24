"""Job Application Service

Handle job applications from public careers page.
Store applications and notify HR team.
"""
import html
import logging
import re
import uuid
from typing import Optional

from core.db import get_db, serialize
from core.exceptions import ValidationError
from core.security import (attach_outlet_scope, get_user_permissions, has_group_scope, load_scoped,
                           scoped_query)
from core.clock import now_iso as _now

logger = logging.getLogger("aurora.job_application")


async def create_application(data: dict) -> dict:
    """Create job application from public form submission.
    
    Args:
        data: {
            job_id: str (optional - can apply without specific job),
            name: str (required),
            email: str (required),
            phone: str (optional),
            message: str (optional - cover letter),
            cv_url: str (optional - uploaded CV file URL),
        }
    
    Returns:
        Created application document
    """
    db = get_db()
    
    # Validate required fields
    if not data.get("name") or not data.get("email"):
        raise ValueError("Name and email are required")
    
    # Judul lowongan dari domain lowongan (job_listings). Dulu mencari koleksi `jobs` yang tidak pernah ada —
    # sehingga semua lamaran tersimpan "General Application" (audit B7).
    from services import job_listing_service
    job = await job_listing_service.get_listing(data.get("job_id"))
    job_title = job.get("title") if job else None
    
    # Create application document
    application = {
        "id": str(uuid.uuid4()),
        "job_id": data.get("job_id"),
        "job_title": job_title or "General Application",
        "job_dept": (job or {}).get("department"),
        "name": data["name"],
        "email": data["email"],
        "phone": data.get("phone"),
        "message": data.get("message"),
        "cv_url": data.get("cv_url"),
        "status": "new",  # new, reviewed, shortlisted, rejected, hired
        "source": "website",
        "applied_at": _now(),
        "created_at": _now(),
        "updated_at": _now(),
        "reviewed_at": None,
        "reviewed_by": None,
        "notes": "",
    }
    
    await db.job_applications.insert_one(application)
    
    # S-20 / R3-14: log aplikasi tidak memuat PII pelamar (nama/email) — cukup id
    logger.info("Job application created: %s", application["id"])

    # KP-23: catat dasar pemrosesan di ledger persetujuan — UU 27/2022 Pasal 20 ayat (2) huruf b (permintaan pelamar
    # sebelum perjanjian kerja; perlu dikonfirmasi konsultan). Gagal mencatat tidak menggagalkan lamaran.
    try:
        from services import consent_service
        await consent_service.record(subject_type="job_applicant", subject_id=application["id"], purpose="recruitment",
                                     action="grant", channel="form_publik", evidence={"method": "form_lamaran_publik"},
                                     recorded_by="public")
    except Exception:  # noqa: BLE001
        logger.exception("consent ledger write failed for application %s", application["id"])
    
    # Send notification to HR
    await _notify_hr_new_application(application, job)
    
    return serialize(application)


_SCOPE_FIELDS = ("outlet_id",)
STATUSES = ("new", "reviewed", "shortlisted", "rejected", "hired")
RECRUITMENT_PERMS = ("hr.recruitment.read", "hr.recruitment.manage")
_EMAIL_RE = re.compile(r"^[^@\s<>\"']+@[^@\s<>\"']+\.[^@\s<>\"']+$")


async def _hr_recipients() -> list[dict]:
    """Pengguna aktif yang perannya diberi izin rekrutmen (SEC-13) dan berlingkup Group — lamaran tidak punya toko (dokumen
    tingkat Group), jadi PII pelamar tidak dikirim ke akun yang dibatasi per toko (sisa BOCOR P1-16). Dulu hanya peran
    berkode HR/HR_MANAGER, sehingga HR Officer yang memproses lamaran tidak pernah diberi tahu. Peran serba boleh (`*`)
    tidak ikut dikabari."""
    db = get_db()
    role_ids = [r["id"] async for r in db.roles.find({"permissions": {"$in": list(RECRUITMENT_PERMS)}, "deleted_at": None},
                                                       {"_id": 0, "id": 1})]
    if not role_ids:
        return []
    out = []
    async for u in db.users.find({"role_ids": {"$in": role_ids}, "status": "active", "deleted_at": None},
                                 {"_id": 0, "password_hash": 0}):
        u["permissions"] = sorted(await get_user_permissions(u))
        await attach_outlet_scope(u)
        if has_group_scope(u):
            out.append(u)
    return out


def _application_email_html(application: dict) -> str:
    """Isi email HR — semua nilai dari form publik di-escape (nama/pesan pelamar bisa berisi HTML)."""
    e = lambda v: html.escape(str(v or "-"))  # noqa: E731
    msg = f"<p><strong>Pesan:</strong><br>{e(application.get('message'))}</p>" if application.get("message") else ""
    return (
        '<div style="font-family: Arial, sans-serif;">'
        "<h2>Lamaran kerja baru</h2>"
        f"<p><strong>Posisi:</strong> {e(application.get('job_title'))}</p>"
        f"<p><strong>Pelamar:</strong> {e(application.get('name'))}</p>"
        f"<p><strong>Email:</strong> {e(application.get('email'))}</p>"
        f"<p><strong>Telepon:</strong> {e(application.get('phone'))}</p>"
        f"<p><strong>Dikirim:</strong> {e(application.get('applied_at'))}</p>"
        f"{msg}"
        f"<p>Buka menu HR → Job Applications di ERP (ID lamaran {e(application.get('id'))}).</p>"
        "</div>"
    )


async def _notify_hr_new_application(application: dict, listing: Optional[dict] = None):
    """Notifikasi in-app + email ke HR.

    Email (audit 2026-12-12, sisa P1): dulu memanggil `send_email(to="…", body_html=…, template=…)` — argumen yang tidak
    ada (tanda tangan: `send_email(to: list[str], subject, html, *, purpose)`), jadi TypeError tertelan dan email HR tidak
    pernah terkirim. Sekarang: alamat `application_email` lowongan, bila kosong → email pengguna HR tingkat Group."""
    db = get_db()
    hr_users = await _hr_recipients()
    for user in hr_users:
        await db.notifications.insert_one({
            "id": str(uuid.uuid4()),
            "user_id": user["id"],
            "type": "job_application",
            "title": "Lamaran kerja baru",
            "body": f"{application['name']} melamar sebagai {application['job_title']}",
            "link": f"/hr/job-applications?id={application['id']}",
            "read_at": None,
            "created_at": _now(),
        })
    logger.info("Notified %d HR users about new application %s", len(hr_users), application["id"])

    listing_email = str((listing or {}).get("application_email") or "").strip()
    to = [listing_email] if _EMAIL_RE.match(listing_email) else \
        sorted({u["email"] for u in hr_users if _EMAIL_RE.match(str(u.get("email") or ""))})
    if not to:
        logger.warning("Email HR lamaran %s tidak dikirim: tidak ada alamat penerima", application["id"])
        return None
    try:
        from services import email_service
        res = await email_service.send_email(
            to, f"Lamaran kerja baru: {application['job_title']}"[:200], _application_email_html(application),
            purpose="transactional")
        if (res or {}).get("status") == "failed":
            logger.error("Email HR lamaran %s gagal: %s", application["id"], (res or {}).get("error"))
        return res
    except Exception:  # noqa: BLE001 — email tidak boleh menggagalkan lamaran publik
        logger.exception("Email HR lamaran %s gagal", application["id"])
        return None


# ── Baca/ubah untuk HR: satu jalur ber-lingkup (P1-16 / S-09 sisa BOCOR) ──────────────────────────────────────────
# Lamaran tidak punya toko → dokumen tingkat Group: pengguna yang dibatasi per toko tidak melihat apa pun (daftar kosong,
# per-id 404). Bila kelak lamaran membawa `outlet_id`, lingkup toko berlaku otomatis.

async def _departments(job_ids) -> dict[str, str]:
    """{id lowongan: departemen} — lamaran lama belum menyimpan `job_dept`."""
    from services import job_listing_service
    return await job_listing_service.departments_of(sorted({str(i) for i in job_ids if i}))


async def _with_department(rows: list[dict]) -> list[dict]:
    dept = await _departments(r.get("job_id") for r in rows if not r.get("job_dept"))
    return [{**r, "job_dept": r.get("job_dept") or dept.get(str(r.get("job_id")))} for r in rows]


async def _list_query(*, status=None, job_id=None, department=None, q=None) -> dict:
    query: dict = {}
    if status:
        query["status"] = str(status)
    if job_id:
        query["job_id"] = str(job_id)
    if department:
        from services import job_listing_service
        ids = await job_listing_service.ids_in_department(str(department))
        query["$and"] = [{"$or": [{"job_dept": str(department)}, {"job_dept": None, "job_id": {"$in": ids}}]}]
    if q:
        rx = {"$regex": re.escape(str(q)), "$options": "i"}
        query["$or"] = [{"name": rx}, {"email": rx}, {"job_title": rx}]
    return query


async def list_applications(user: dict, *, status: Optional[str] = None, job_id: Optional[str] = None,
                            department: Optional[str] = None, q: Optional[str] = None,
                            limit: int = 50, offset: int = 0) -> dict:
    """Daftar lamaran (lingkup pembaca) + hitungan per status dengan filter yang sama kecuali status."""
    db = get_db()
    base = await _list_query(status=status, job_id=job_id, department=department, q=q)
    query = scoped_query(user, base, _SCOPE_FIELDS)
    rows = await db.job_applications.find(query, {"_id": 0}).sort("applied_at", -1).skip(offset).limit(limit).to_list(limit)
    total = await db.job_applications.count_documents(query)
    no_status = scoped_query(user, {k: v for k, v in base.items() if k != "status"}, _SCOPE_FIELDS)
    status_counts = {r["_id"]: r["count"] async for r in db.job_applications.aggregate(
        [{"$match": no_status}, {"$group": {"_id": "$status", "count": {"$sum": 1}}}]) if r.get("_id")}
    return {"items": [serialize(a) for a in await _with_department(rows)], "status_counts": status_counts, "total": total,
            "limit": limit, "offset": offset}


async def get_application(user: dict, application_id: str) -> dict:
    """Satu lamaran; di luar lingkup / tidak ada → 404 (tidak membocorkan keberadaannya)."""
    doc = await load_scoped("job_applications", application_id, user, fields=_SCOPE_FIELDS, label="Lamaran", include_deleted=True)
    return serialize((await _with_department([doc]))[0])


async def update_application(user: dict, application_id: str, *, status: Optional[str] = None,
                             notes: Optional[str] = None, reviewer: Optional[str] = None) -> dict:
    """Ubah status/catatan lamaran — lingkup dicek DULU (404), baru validasi status."""
    await get_application(user, application_id)
    upd: dict = {"updated_at": _now()}
    if status is not None:
        if status not in STATUSES:
            raise ValidationError(f"Status tidak valid: {status}. Pilihan: {', '.join(STATUSES)}", field="status")
        upd["status"] = status
        if status != "new":
            upd["reviewed_at"] = _now()
            upd["reviewed_by"] = user.get("id")
    if notes is not None:
        upd["notes"] = str(notes)[:5000]
    if reviewer is not None:
        upd["reviewer"] = str(reviewer)[:200]
    await get_db().job_applications.update_one({"id": application_id}, {"$set": upd})
    logger.info("Application %s updated (status=%s)", application_id, upd.get("status", "-"))
    return await get_application(user, application_id)


async def update_application_status(user: dict, application_id: str, status: str, notes: Optional[str] = None) -> dict:
    if not status:
        raise ValidationError("Status wajib diisi", field="status")
    return await update_application(user, application_id, status=status, notes=notes or None)


async def get_application_stats(user: dict) -> dict:
    """Statistik per status dalam lingkup pembaca."""
    result = await get_db().job_applications.aggregate(
        [{"$match": scoped_query(user, {}, _SCOPE_FIELDS)}, {"$group": {"_id": "$status", "count": {"$sum": 1}}}]
    ).to_list(100)
    stats = {s: 0 for s in STATUSES}
    for item in result:
        if item["_id"] in stats:
            stats[item["_id"]] = item["count"]
    stats["total"] = sum(stats.values())
    return stats


# ── Hapus data subjek (UU 27/2022 PDP; KP-23 / S-20) ─────────────────────────────────────────────────────────────
APPLICANT_PII_FIELDS = ("name", "email", "phone", "message", "cv_url", "address", "notes")


async def get_applicant_identity(application_id: str) -> Optional[dict]:
    return await get_db().job_applications.find_one({"id": application_id}, {"_id": 0, "id": 1, "email": 1,
                                                                             "phone": 1, "erased_at": 1})


async def anonymize_application(application_id: str, *, erased_by: str) -> Optional[dict]:
    """Anonimkan PII pelamar; status & posisi dilamar tetap (statistik rekrutmen). None bila sudah terhapus/tidak ada."""
    now = _now()
    set_fields = {f: None for f in APPLICANT_PII_FIELDS}
    set_fields.update({"name": "Data dihapus", "erased_at": now, "erased_by": erased_by, "updated_at": now})
    res = await get_db().job_applications.update_one({"id": application_id, "erased_at": None}, {"$set": set_fields})
    return {"fields": list(APPLICANT_PII_FIELDS)} if res.modified_count else None
