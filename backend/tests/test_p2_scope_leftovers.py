"""Sisa BOCOR lingkup dari P1 gelombang 2 (P1-16 / S-09) + email HR lamaran — audit data 2026-12-12, P2 (C6).

- Pengetahuan AI (`services/ai/knowledge.py`): memori perusahaan, dokumen, catatan riset dulu terlihat lintas toko/pengguna;
  memori pribadi orang lain dijawab 403 (membocorkan keberadaannya).
- Lamaran kerja (`job_application_service`, `/api/hr/job-applications`, `/api/hr/applications`): tanpa lingkup.
- `decide_reimbursement` / `decide_overtime`: status dokumen toko lain dijawab sebelum cek lingkup.
- Email HR lamaran: `send_email(body_html=…, template=…)` — argumen yang tidak ada, email tidak pernah terkirim.
Tanpa jaringan (mongomock).
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import ForbiddenError, NotFoundError

GROUP = {"id": "u-g", "email": "g@contoh.com", "permissions": ["ai.agent.use", "ai.knowledge.manage"], "outlet_ids": ["*"]}
MGR_A = {"id": "u-ma", "email": "ma@contoh.com", "permissions": ["ai.agent.use", "ai.knowledge.manage"],
         "outlet_ids": ["o-a"]}
STAFF_A = {"id": "u-sa", "email": "sa@contoh.com", "permissions": ["ai.agent.use"], "outlet_ids": ["o-a"]}
STAFF_B = {"id": "u-sb", "email": "sb@contoh.com", "permissions": ["ai.agent.use"], "outlet_ids": ["o-b"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p2_scope_leftovers"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    run(mdb.outlets.insert_many([{"id": o, "code": o.upper(), "name": o, "active": True, "deleted_at": None}
                                 for o in ("o-a", "o-b")]))
    from services import upload_service
    files = {"sop-a": ("sop_toko_a.txt", b"# SOP Toko A\n\nKunci brankas toko A disimpan manajer shift malam."),
             "sop-g": ("sop_group.txt", b"# SOP Group\n\nSemua toko wajib setor kas harian ke rekening pusat.")}

    async def meta(att_id, user=None):
        return {"id": att_id, "filename": files[att_id][0], "content_type": "text/plain"}

    async def data(att_id, user=None):
        return files[att_id][1]
    monkeypatch.setattr(upload_service, "get_attachment", meta)
    monkeypatch.setattr(upload_service, "get_attachment_bytes", data)
    return mdb


# ── pengetahuan AI ───────────────────────────────────────────────────────────────────────────────────────────────────
def test_memori_perusahaan_berlingkup_toko_dan_pribadi_404(db):
    from services.ai import knowledge as kb

    async def go():
        m_a = await kb.save_memory(MGR_A, content="Toko A tutup jam 22", kind="aturan", scope="perusahaan")
        m_g = await kb.save_memory(GROUP, content="Target food cost 32%", kind="target", scope="perusahaan")
        own = await kb.save_memory(STAFF_A, content="Saya suka laporan dalam juta", kind="preferensi")
        assert {m["content"] for m in await kb.list_memories(STAFF_A)} == {"Toko A tutup jam 22", "Target food cost 32%",
                                                                         "Saya suka laporan dalam juta"}
        assert {m["content"] for m in await kb.list_memories(STAFF_B)} == {"Target food cost 32%"}   # bukan toko A
        assert {m["content"] for m in await kb.list_memories(GROUP)} == {"Toko A tutup jam 22", "Target food cost 32%"}
        for mid in (m_a["id"], own["id"]):                         # tak terlihat → 404 (dulu 403 = bocor keberadaan)
            with pytest.raises(NotFoundError):
                await kb.delete_memory(STAFF_B, mid)
        with pytest.raises(NotFoundError):
            await kb.save_memory(STAFF_B, memory_id=own["id"], content="dibajak")
        with pytest.raises(ForbiddenError):                        # pengelola toko A tidak mengubah memori tingkat Group
            await kb.delete_memory(MGR_A, m_g["id"])
        await kb.delete_memory(MGR_A, m_a["id"])
    run(go())


def test_catatan_riset_dan_dokumen_tidak_lintas_toko(db):
    from routers import ai_knowledge as router
    from services.ai import knowledge as kb

    async def go():
        n_a = await kb.save_research(STAFF_A, topic="Harga sewa ruko toko A", summary="Sewa toko A naik 15% tahun depan")
        await kb.save_research(GROUP, topic="Margin semua toko", summary="Margin konsolidasi turun 3 poin")
        await db.ai_research_notes.insert_one({"id": "lama", "topic": "Catatan lama", "summary": "Rahasia lama toko",
                                               "created_by": "u-x", "tokens": ["rahasia", "lama", "toko"],
                                               "created_at": "2026-01-01", "deleted_at": None})
        topics = lambda rows: {r["topic"] for r in rows}  # noqa: E731
        assert topics(await kb.list_research(STAFF_A)) == {"Harga sewa ruko toko A"}
        assert topics(await kb.list_research(MGR_A)) == {"Harga sewa ruko toko A"}
        assert topics(await kb.list_research(STAFF_B)) == set()
        assert topics(await kb.list_research(GROUP)) == {"Harga sewa ruko toko A", "Margin semua toko", "Catatan lama"}
        for q in ("sewa toko", "margin konsolidasi", "rahasia lama"):
            assert (await kb.search(q, user=STAFF_B))["hasil"] == [], q
        assert (await kb.search("sewa toko", user=STAFF_A))["hasil"][0]["topik"] == "Harga sewa ruko toko A"
        assert (await router.search(q="sewa toko", user=STAFF_B))["data"]["hasil"] == []
        assert (await router.research(user=STAFF_B))["data"] == []
        with pytest.raises(NotFoundError):
            await kb.delete_research(STAFF_B, n_a["id"])

        d_a = await kb.add_document(MGR_A, attachment_id="sop-a", category="SOP")
        d_g = await kb.add_document(GROUP, attachment_id="sop-g", category="SOP")
        assert {d["id"] for d in await kb.list_documents(STAFF_B)} == {d_g["id"]}
        assert {d["id"] for d in await kb.list_documents(STAFF_A)} == {d_a["id"], d_g["id"]}
        with pytest.raises(NotFoundError):
            await kb.get_document(STAFF_B, d_a["id"])
        with pytest.raises(NotFoundError):
            await router.get_doc(d_a["id"], user=STAFF_B)
        assert (await kb.search("brankas manajer shift", user=STAFF_B))["hasil"] == []
        assert (await kb.search("brankas manajer shift", user=STAFF_A))["hasil"][0]["doc_id"] == d_a["id"]
        assert (await kb.search("setor kas rekening pusat", user=STAFF_B))["hasil"][0]["doc_id"] == d_g["id"]
        with pytest.raises(ForbiddenError):
            await kb.delete_document(MGR_A, d_g["id"])
    run(go())


def test_alat_agen_search_knowledge_memakai_lingkup_pengguna(db):
    from services.ai import knowledge as kb
    from services.ai.agent import tools

    async def go():
        await kb.save_research(STAFF_A, topic="UMK toko A", summary="Upah toko A disesuaikan 6%")
        ctx = tools.ToolContext(user=STAFF_B, session={"id": "s1"}, run_id="r1", scope={})
        out, err = await tools.run_tool("search_knowledge", {"query": "upah toko"}, ctx)
        assert not err and "6%" not in out
    run(go())


# ── lamaran kerja + email HR ─────────────────────────────────────────────────────────────────────────────────────────
async def _hr_users(db):
    await db.roles.insert_one({"id": "r-hrm", "code": "HR_MANAGER", "deleted_at": None,
                               "permissions": ["hr.read", "hr.write", "hr.recruitment.read", "hr.recruitment.manage"]})
    for uid, outlets in (("u-hr-g", ["*"]), ("u-hr-a", ["o-a"])):
        await db.users.insert_one({"id": uid, "email": f"{uid}@contoh.com", "role_ids": ["r-hrm"], "outlet_ids": outlets,
                                   "status": "active", "deleted_at": None})
    hr_g = {"id": "u-hr-g", "permissions": ["hr.read", "hr.write", "hr.recruitment.read", "hr.recruitment.manage"],
            "outlet_ids": ["*"]}
    hr_a = {"id": "u-hr-a", "permissions": ["hr.read", "hr.write", "hr.recruitment.read", "hr.recruitment.manage"],
            "outlet_ids": ["o-a"]}
    return hr_g, hr_a


@pytest.fixture()
def mails(monkeypatch):
    from services import email_service
    sent = []

    async def fake_send(to, subject, html, *, text=None, attachments=None, cc=None, bcc=None, reply_to=None,
                        purpose="transactional"):                 # tanda tangan asli — argumen asing = TypeError
        sent.append({"to": list(to), "subject": subject, "html": html, "purpose": purpose})
        return {"status": "mocked", "to": list(to)}
    monkeypatch.setattr(email_service, "send_email", fake_send)
    return sent


def test_email_hr_lamaran_terkirim_dengan_isi_di_escape(db, mails):
    from services import job_application_service as jas
    from services import job_listing_service

    async def go():
        await _hr_users(db)
        job = await job_listing_service.create_listing({"title": "Barista", "application_email": "rekrut@contoh.com",
                                                        "is_active": True, "deleted_at": None})
        app = await jas.create_application({"job_id": job["id"], "name": "<b>Budi</b>", "email": "budi@contoh.com",
                                            "message": "<script>alert(1)</script>"})
        assert len(mails) == 1 and mails[0]["to"] == ["rekrut@contoh.com"] and mails[0]["purpose"] == "transactional"
        assert "Barista" in mails[0]["subject"] and app["id"] in mails[0]["html"]
        assert "<script>" not in mails[0]["html"] and "&lt;script&gt;" in mails[0]["html"]
        assert "&lt;b&gt;Budi&lt;/b&gt;" in mails[0]["html"]
        # tanpa email lowongan → HR tingkat Group saja (HR toko tidak menerima PII pelamar)
        await jas.create_application({"name": "Sari", "email": "sari@contoh.com"})
        assert mails[1]["to"] == ["u-hr-g@contoh.com"]
        notif = {n["user_id"] async for n in db.notifications.find({"type": "job_application"})}
        assert notif == {"u-hr-g"}
    run(go())


def test_lamaran_kerja_tingkat_group_tidak_terlihat_hr_toko(db, mails):
    from models.hr_in import ApplicationStatusIn, JobApplicationUpdateIn   # P3 / G9: body bermodel
    from routers import hr as hr_router
    from services import job_application_service as jas

    async def go():
        hr_g, hr_a = await _hr_users(db)
        app = await jas.create_application({"name": "Sari", "email": "sari@contoh.com", "phone": "0812"})
        lst = await hr_router.list_job_applications(status=None, job_id=None, department=None, q=None, page=1,
                                                    per_page=20, user=hr_a)
        assert lst["data"]["items"] == [] and lst["data"]["total"] == 0 and lst["data"]["status_counts"] == {}
        lst = await hr_router.list_applications(status=None, page=1, per_page=50, user=hr_a)
        assert lst["data"]["items"] == []
        assert (await hr_router.get_application_stats(user=hr_a))["data"]["total"] == 0
        for call in (hr_router.get_job_application(app["id"], user=hr_a),
                     hr_router.get_application(app["id"], user=hr_a),
                     hr_router.update_job_application(app["id"], JobApplicationUpdateIn(status="rejected", notes="x"),
                                                      user=hr_a),
                     hr_router.update_application(app["id"], ApplicationStatusIn(status="hired"), user=hr_a)):
            with pytest.raises(NotFoundError):
                await call
        assert (await db.job_applications.find_one({"id": app["id"]}))["status"] == "new"
        lst = await hr_router.list_job_applications(status=None, job_id=None, department=None, q="sari", page=1,
                                                    per_page=20, user=hr_g)
        assert [a["id"] for a in lst["data"]["items"]] == [app["id"]] and lst["data"]["status_counts"] == {"new": 1}
        out = await hr_router.update_job_application(app["id"], JobApplicationUpdateIn(status="reviewed", notes="ok"),
                                                     user=hr_g)
        assert out["data"]["status"] == "reviewed" and out["data"]["reviewed_by"] == "u-hr-g"
    run(go())


# ── keputusan reimburse/lembur: lingkup sebelum status ───────────────────────────────────────────────────────────────
def test_putusan_reimburse_lembur_toko_lain_404_bukan_status(db):
    """Dulu manajer toko B yang menebak id reimburse/lembur toko A mendapat "sekarang approved" (bukan 404)."""
    from seed import seed_production as sp
    from services import self_service as ss

    emp = {"id": "u-emp", "email": "budi@contoh.com", "permissions": [], "role_ids": [], "outlet_ids": ["o-a"]}
    hr_g = {"id": "u-hr-g", "permissions": ["hr.reimburse.approve", "hr.overtime.approve"], "outlet_ids": ["*"]}
    mgr_b = {"id": "u-mgr-b", "permissions": ["hr.reimburse.approve", "hr.overtime.approve"], "outlet_ids": ["o-b"]}

    async def go():
        await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
        await db.employees.insert_one({"id": "e1", "code": "EMP-1", "full_name": "Budi", "email": "budi@contoh.com",
                                       "outlet_id": "o-a", "status": "active", "deleted_at": None})
        rb = await ss.request_reimbursement(emp, date="2026-12-01", category="transport", amount=50_000,
                                            description="Parkir")
        ot = await ss.request_overtime(emp, date="2026-12-05", start_time="18:00", end_time="20:00", reason="Event")
        for fn, did in ((ss.decide_reimbursement, rb["id"]), (ss.decide_overtime, ot["id"])):
            with pytest.raises(NotFoundError):                        # masih submitted → 404 untuk toko B
                await fn(did, user=mgr_b, approve=True)
            await fn(did, user=hr_g, approve=True)
            with pytest.raises(NotFoundError):                        # sudah diputuskan → tetap 404, bukan status
                await fn(did, user=mgr_b, approve=False, note="x")
            with pytest.raises(NotFoundError):
                await fn("id-tidak-ada", user=mgr_b, approve=True)
        assert (await db.reimbursements.find_one({"id": rb["id"]}))["decided_by"] == "u-hr-g"
    run(go())
