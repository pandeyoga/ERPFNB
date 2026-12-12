"""Eksperimen A3 (in-process, mongomock, DB audit_verifikasi_2). Tidak mencetak nilai rahasia.
E1 attachment privat tersaji tanpa auth via /uploads + daftar lintas pengguna
E2 audit_log menyimpan password_hash saat buat user
E3 service charge: dua calculate bersamaan -> 2 dokumen periode yang sama
E4 cuti dari UI: employee_id = users.id (bukan employees.id)
"""
import asyncio, sys, secrets, json
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "harness"))
from boot import App

async def main():
    out = {}
    async with App(db_name="audit_verifikasi_2", seed="snapshot") as app:
        db = app.db
        # ---------- E1 ----------
        hro = await app.client("hr.officer@fnbgroup.id")
        pdf = b"%PDF-1.4\n% slip gaji uji\n" + b"x" * 200
        r = await hro.post("/api/uploads", files={"file": ("slip_uji.pdf", pdf, "application/pdf")},
                           data={"category": "general", "description": "uji audit"})
        out["E1_upload_status"] = r.status_code
        fid = r.json().get("data", {}).get("id") if r.status_code == 200 else None
        other = await app.client("cfs.manager@fnbgroup.id")
        r2 = await other.get("/api/uploads/list", params={"per_page": 200})
        items = r2.json().get("data", []) if r2.status_code == 200 else []
        mine = [i for i in items if i.get("id") == fid]
        out["E1_list_by_other_user_status"] = r2.status_code
        out["E1_other_user_sees_item"] = bool(mine)
        out["E1_storage_path_exposed"] = bool(mine and mine[0].get("storage_path"))
        r3 = await other.get(f"/api/uploads/{fid}")
        out["E1_api_get_by_other_user_status"] = r3.status_code
        anon = await app.client(None)
        if mine and mine[0].get("storage_path"):
            r4 = await anon.get("/uploads/" + mine[0]["storage_path"])
            out["E1_static_get_anonymous_status"] = r4.status_code
            out["E1_static_body_equals_upload"] = (r4.content == pdf)
        # ---------- E2 ----------
        adm = await app.client("admin@fnbgroup.id")
        pw = "Aa1!" + secrets.token_urlsafe(16)
        r = await adm.post("/api/admin/users", json={"email": "audit.a3.uji@fnbgroup.id", "full_name": "Uji A3",
                                                      "password": pw, "role_ids": []})
        out["E2_create_user_status"] = r.status_code
        uid = r.json().get("data", {}).get("id") if r.status_code == 200 else None
        exe = await app.client("executive@fnbgroup.id")
        r = await exe.get("/api/admin/audit-log", params={"entity_type": "user", "entity_id": uid})
        out["E2_audit_log_read_by_executive_status"] = r.status_code
        rows = r.json().get("data", []) if r.status_code == 200 else []
        out["E2_rows"] = len(rows)
        out["E2_password_hash_key_present_in_response"] = any("password_hash" in (x.get("after") or {}) for x in rows)
        out["E2_hash_looks_bcrypt"] = any(str((x.get("after") or {}).get("password_hash", "")).startswith("$2") for x in rows)
        # ---------- E3 ----------
        outlet = await db.outlets.find_one({"deleted_at": None, "code": {"$exists": True}})
        period = "2026-08"
        await db.service_charge_periods.delete_many({"period": period, "outlet_id": outlet["id"]})
        before = await db.service_charge_periods.count_documents({"period": period, "outlet_id": outlet["id"]})
        rs = await asyncio.gather(*[hro.post("/api/hr/service-charges/calculate",
                                             json={"period": period, "outlet_id": outlet["id"]}) for _ in range(2)])
        out["E3_calc_statuses"] = [x.status_code for x in rs]
        docs = await db.service_charge_periods.find({"period": period, "outlet_id": outlet["id"]}).to_list(10)
        out["E3_docs_before"] = before
        out["E3_docs_after"] = len(docs)
        out["E3_doc_nos_identical"] = len({d.get("doc_no") for d in docs}) == 1 and len(docs) > 1
        hrm = await app.client("hr.manager@fnbgroup.id")
        ap = []
        for d in docs:
            a = await hrm.post(f"/api/hr/service-charges/{d['id']}/approve")
            ap.append(a.status_code)
        out["E3_approve_statuses"] = ap
        # SoD: hr.manager bisa calculate sendiri lalu approve sendiri?
        out["E3_note"] = "calculate oleh hr.officer, approve oleh hr.manager"
        # ---------- E4 ----------
        me = (await hro.get("/api/auth/me")).json().get("data", {})
        r = await hro.post("/api/hr/leaves", json={"leave_type": "annual", "start_date": "2026-12-20",
                                                   "end_date": "2026-12-21", "days_count": 2, "notes": "uji",
                                                   "employee_id": me.get("id")})
        out["E4_create_leave_status"] = r.status_code
        if r.status_code == 200:
            lv = r.json()["data"]
            emp = await db.employees.find_one({"id": lv.get("employee_id")})
            out["E4_employee_id_is_users_id"] = lv.get("employee_id") == me.get("id")
            out["E4_employee_id_found_in_employees"] = emp is not None
            out["E4_outlet_id"] = lv.get("outlet_id")
        else:
            out["E4_err"] = r.text[:200]
    print(json.dumps(out, indent=1, default=str))

asyncio.run(main())
