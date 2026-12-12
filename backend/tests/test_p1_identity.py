"""P1-4 identitas orang (audit data 2026-12-12): L-17 / A3-07 (kueri E-24), L-46 / A3-11 (kueri E-52).

Tanpa jaringan (mongomock, aplikasi in-process). Tiap tes gagal di kode lama:
- cuti tersimpan dengan `users.id` sebagai `employee_id` (bukan karyawan nyata, tanpa outlet), `days_count` dari klien,
  karyawan bisa melewati kuota sendiri dengan `allow_over_quota`;
- tautan akun ↔ karyawan lewat `$or` user_id/email + `find_one` → slip/kasbon orang lain bisa tampil;
- email karyawan tidak dinormalkan/unik, `user_id` boleh dipakai dua karyawan.
"""
import pytest

from tests.inprocess_api import client, fresh_db, make_user, run


@pytest.fixture()
def db(monkeypatch):
    mdb = fresh_db(monkeypatch, "p1identity")
    import server  # noqa: F401
    return mdb


async def _outlet(db, oid="o1"):
    await db.outlets.insert_one({"id": oid, "code": oid.upper(), "name": oid, "deleted_at": None})


async def _employee(c, admin, *, code, outlet_id="o1", **kw) -> dict:
    """Karyawan lewat produsen asli (Master Data → POST /api/master/employees)."""
    r = await c.post("/api/master/employees", headers=admin,
                     json={"code": code, "full_name": f"Karyawan {code}", "outlet_id": outlet_id, **kw})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_leave_from_web_client_is_stored_on_linked_employee(db):
    """Halaman Cuti mengirim `employee_id = users.id` (frontend LeaveRequests.jsx). Server memetakan ke employees.id
    karyawan tertaut + outlet karyawan, menghitung hari dari tanggal; daftar & ringkasan dengan users.id tetap
    menemukannya. Kode lama: employee_id = users.id, outlet kosong, days_count = kiriman klien."""
    async def go():
        await _outlet(db)
        admin = await make_user(db, ["*"])
        staff = await make_user(db, ["hr.leave.create"], email="staf@contoh.com", outlet_ids=["o1"])
        uid = staff["X-Test-User"]
        async with client() as c:
            emp = await _employee(c, admin, code="E1", user_id=uid)
            r = await c.post("/api/hr/leaves", headers=staff, json={
                "employee_id": uid, "leave_type": "annual", "start_date": "2026-12-01", "end_date": "2026-12-05",
                "days_count": 1, "outlet_id": "o-lain"})
            lst = await c.get("/api/hr/leaves", headers=staff)
            lst_admin = await c.get("/api/hr/leaves", headers=admin, params={"employee_id": uid})
            lid = r.json()["data"]["id"]
            await c.post(f"/api/hr/leaves/{lid}/submit", headers=staff)
            await c.post(f"/api/hr/leaves/{lid}/approve", headers=admin, json={})
            summ = await c.get(f"/api/hr/leaves/summary/{uid}", headers=staff)
        return emp, r, lst, lst_admin, summ

    emp, r, lst, lst_admin, summ = run(go())
    assert r.status_code == 200, r.text
    doc = r.json()["data"]
    assert doc["employee_id"] == emp["id"] and doc["outlet_id"] == "o1"          # kode lama: users.id, "o-lain"
    assert float(doc["days_count"]) == 5                                         # kode lama: 1
    assert [d["id"] for d in lst.json()["data"]["items"]] == [doc["id"]]
    assert [d["id"] for d in lst_admin.json()["data"]["items"]] == [doc["id"]]
    assert summ.json()["data"]["annual"]["used"] == 5


def test_leave_for_unlinked_account_is_rejected(db):
    async def go():
        await _outlet(db)
        staff = await make_user(db, ["hr.leave.create"], email="belum-tertaut@contoh.com", outlet_ids=["o1"])
        async with client() as c:
            r = await c.post("/api/hr/leaves", headers=staff, json={"leave_type": "annual", "start_date": "2026-12-01"})
        return r.status_code, r.json()["errors"][0]["code"], await db.leave_requests.count_documents({})

    assert run(go()) == (400, "EMPLOYEE_NOT_LINKED", 0)                         # kode lama: 200, cuti yatim


def test_quota_override_only_for_leave_approver_and_days_not_client_editable(db):
    async def go():
        await _outlet(db)
        admin = await make_user(db, ["*"])
        hr = await make_user(db, ["hr.leave.approve", "hr.leave.read"], email="hr@contoh.com")
        staff = await make_user(db, ["hr.leave.create"], email="staf@contoh.com", outlet_ids=["o1"])
        async with client() as c:
            emp = await _employee(c, admin, code="E1", user_id=staff["X-Test-User"])
            long = {"leave_type": "annual", "start_date": "2026-03-01", "end_date": "2026-03-20", "allow_over_quota": True}
            by_staff = await c.post("/api/hr/leaves", headers=staff, json=long)
            by_hr = await c.post("/api/hr/leaves", headers=hr, json={**long, "employee_id": emp["id"]})
            short = await c.post("/api/hr/leaves", headers=staff, json={
                "leave_type": "personal", "start_date": "2026-05-04", "end_date": "2026-05-04"})
            lid = short.json()["data"]["id"]
            p1 = await c.patch(f"/api/hr/leaves/{lid}", headers=staff, json={"days_count": 0.5, "notes": "x"})
            p2 = await c.patch(f"/api/hr/leaves/{lid}", headers=staff, json={"end_date": "2026-05-06"})
        return by_staff, by_hr, p1, p2

    by_staff, by_hr, p1, p2 = run(go())
    assert by_staff.status_code == 400                                          # kode lama: 200 (20 hari > kuota 12)
    assert by_hr.status_code == 200 and float(by_hr.json()["data"]["days_count"]) == 20
    assert float(p1.json()["data"]["days_count"]) == 1                          # kode lama: 0.5 dari klien
    assert float(p2.json()["data"]["days_count"]) == 3


def test_employee_of_uses_official_link_not_ambiguous_email(db):
    """E-52: dua karyawan ber-email sama (data lama) → tidak menebak; tautan user_id diutamakan; email milik karyawan
    yang sudah tertaut ke akun lain tidak dipakai."""
    from services.self_service import employee_of

    async def go():
        await db.employees.insert_many([
            {"id": "e-a", "email": "kembar@contoh.com", "user_id": None, "deleted_at": None},
            {"id": "e-b", "email": "Kembar@contoh.com", "user_id": None, "deleted_at": None},
            {"id": "e-c", "email": "lain@contoh.com", "user_id": "u-lain", "deleted_at": None},
            {"id": "e-d", "email": "tunggal@contoh.com", "user_id": None, "deleted_at": None},
            {"id": "e-e", "email": "x@contoh.com", "user_id": "u-link", "deleted_at": None},
        ])
        return [((await employee_of(u)) or {}).get("id") for u in (
            {"id": "u1", "email": "kembar@contoh.com"},
            {"id": "u2", "email": "lain@contoh.com"},
            {"id": "u3", "email": "Tunggal@Contoh.com"},
            {"id": "u-link", "email": "tunggal@contoh.com"},
        )]

    assert run(go()) == [None, None, "e-d", "e-e"]                              # kode lama: e-a/e-b acak, e-c


def test_master_employee_email_normalized_unique_and_user_link_unique(db):
    async def go():
        await _outlet(db)
        admin = await make_user(db, ["*"])
        u1 = (await make_user(db, ["hr.leave.create"], email="satu@contoh.com"))["X-Test-User"]
        out = {}
        async with client() as c:
            e1 = await _employee(c, admin, code="E1", email="  Budi@Contoh.COM ", user_id=u1)
            out["email"] = e1["email"]
            for name, body in (("dup_email", {"code": "E2", "email": "BUDI@contoh.com"}),
                               ("dup_user", {"code": "E3", "user_id": u1}),
                               ("ghost_user", {"code": "E4", "user_id": "u-tidak-ada"})):
                r = await c.post("/api/master/employees", headers=admin,
                                 json={"full_name": "X", "outlet_id": "o1", **body})
                out[name] = r.status_code
            e5 = await _employee(c, admin, code="E5")
            r = await c.patch(f"/api/master/employees/{e5['id']}", headers=admin, json={"user_id": u1})
            out["patch_dup_user"] = r.status_code
            r = await c.patch(f"/api/master/employees/{e1['id']}", headers=admin, json={"email": "budi@contoh.com"})
            out["patch_self_same"] = r.status_code
        return out

    o = run(go())
    assert o["email"] == "budi@contoh.com"
    assert o["dup_email"] == 409 and o["dup_user"] == 409 and o["ghost_user"] == 400   # kode lama: 200 semua
    assert o["patch_dup_user"] == 409 and o["patch_self_same"] == 200


def test_employee_identity_migration_maps_legacy_leave_and_is_idempotent(db):
    """Data lama (dibuat kode sebelum P1-4): cuti ber-employee_id users.id, email huruf besar."""
    from services.data_migrations import employee_identity

    async def go():
        await db.users.insert_many([
            {"id": "u1", "email": "Staf@Contoh.com", "status": "active", "deleted_at": None},
            {"id": "u2", "email": "yatim@contoh.com", "status": "active", "deleted_at": None},
        ])
        await db.employees.insert_one({"id": "e1", "email": " STAF@contoh.com", "user_id": "u1", "outlet_id": "o1",
                                       "deleted_at": None})
        await db.leave_requests.insert_many([
            {"id": "l1", "employee_id": "u1", "outlet_id": None, "days_count": 2, "deleted_at": None},
            {"id": "l2", "employee_id": "u2", "outlet_id": None, "days_count": 1, "deleted_at": None},
            {"id": "l3", "employee_id": "e1", "outlet_id": "o1", "days_count": 1, "deleted_at": None},
        ])
        first = await employee_identity()
        second = await employee_identity()
        docs = {d["id"]: d async for d in db.leave_requests.find({}, {"_id": 0})}
        u1 = await db.users.find_one({"id": "u1"})
        e1 = await db.employees.find_one({"id": "e1"})
        idx = await db.employees.index_information()
        return first, second, docs, u1["email"], e1["email"], idx

    first, second, docs, u_email, e_email, idx = run(go())
    assert first["leave_mapped"] == 1 and first["leave_unlinked"] == 1
    assert docs["l1"]["employee_id"] == "e1" and docs["l1"]["outlet_id"] == "o1" and docs["l1"]["employee_id_legacy"] == "u1"
    assert docs["l2"]["employee_id"] == "u2" and docs["l3"]["employee_id"] == "e1"
    assert u_email == "staf@contoh.com" and e_email == "staf@contoh.com"
    assert "employees_user_id_unique" in idx and "employees_email_unique" in idx
    assert second["leave_mapped"] == 0 and second["users_email_normalized"] == 0
