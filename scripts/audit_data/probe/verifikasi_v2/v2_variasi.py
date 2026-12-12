"""Verifikator adversarial V2 — variasi eksperimen (in-process, mongomock, DB audit_verifikasi_2).

Tujuan: mencoba MEMBANTAH/mempersempit temuan A3/R3/R6 dengan variasi peran (bawaan produksi vs kustom),
urutan (berurutan vs bersamaan), dan efek hilir (payroll). Tidak mencetak nilai rahasia apa pun.

V1  E-01   pengguna TANPA peran: daftar lampiran + storage_path; direktori /uploads tidak bisa di-list
V2  E-04   aksi user selain create (update, reset) tidak membawa password_hash; pembaca bawaan
V3  E-13   SC ganda: kontrol berurutan (1 dok) vs bersamaan oleh 2 pengguna berbeda → approve+post → payroll
V4  E-25   karyawan pindah outlet setelah payroll outlet A → payroll outlet B memuatnya lagi; grup vs outlet bersamaan
V5  E-17   lembur RST diajukan lewat produsen asli (/api/me/overtime) → cfs.manager (OUTLET_MANAGER@CFS) melihat & menyetujui
V6  E-24   pengguna yang TERTAUT ke karyawan tetap menyimpan users.id; allow_over_quota dari non-HR
V7  R6-01  pengguna tanpa peran membaca approval-state PR RST & kasbon
V8  R3-01  peran bawaan lain (INVENTORY_STAFF@CFS) + filter outlet_id eq RST di pins
"""
import asyncio
import json
import secrets
import string
import sys

import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "harness"))
from boot import App  # noqa: E402

CFS = RST = None   # id outlet acak per seed: diisi setelah boot lewat app.bind_outlets

from auditpaths import REPO, BACKEND, WORK, work  # noqa: E402
OUT = work("verifikasi_v2") + "/v2_variasi.json"


def pw() -> str:
    return "Aa1#" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(14))


async def mk(app, admin, email, role_codes=(), outlet_ids=None):
    rids = []
    for code in role_codes:
        r = await app.db.roles.find_one({"code": code, "deleted_at": None})
        rids.append(r["id"])
    p = pw()
    r = await admin.post("/api/admin/users", json={"email": email, "full_name": email.split("@")[0], "password": p,
                                                   "role_ids": rids, "outlet_ids": outlet_ids or []})
    assert r.status_code == 200, r.text[:300]
    return await app.client(email, p), r.json()["data"]["id"]


async def v1(app, S, out):
    noperm, _ = await mk(app, S["admin"], "v2.noperm@fnbgroup.id")
    pdf = b"%PDF-1.4\n% rekening koran uji v2\n" + b"y" * 100
    up = await S["cfs"].post("/api/uploads", files={"file": ("rk.pdf", pdf, "application/pdf")},
                             data={"category": "bank_statement"})
    fid = up.json()["data"]["id"]
    lst = await noperm.get("/api/uploads/list", params={"per_page": 200})
    items = lst.json().get("data") or []
    mine = [i for i in items if i.get("id") == fid]
    anon = await app.client()
    sp = mine[0]["storage_path"] if mine else ""
    d1 = await anon.get("/uploads/aurora-erpfnb/private/")
    d2 = await anon.get("/uploads/" + sp.rsplit("/", 1)[0] + "/")
    st = await anon.get("/uploads/" + sp) if sp else None
    cats = await app.db.attachments.distinct("category")
    out["V1_E01"] = {"upload": up.status_code, "list_noperm": lst.status_code, "noperm_lihat_item": bool(mine),
                     "storage_path_ada": bool(sp), "anon_dir_listing_private": d1.status_code,
                     "anon_dir_listing_bulan": d2.status_code, "anon_get_file": getattr(st, "status_code", None),
                     "isi_sama": bool(st is not None and st.content == pdf),
                     "lampiran_di_snapshot": await app.db.attachments.count_documents({}), "kategori_snapshot": cats}


async def v2(app, S, out):
    admin = S["admin"]
    c, uid = await mk(app, admin, "v2.hashuji@fnbgroup.id")
    await admin.patch(f"/api/admin/users/{uid}", json={"full_name": "V2 Hash Uji 2"})
    await admin.post(f"/api/admin/users/{uid}/reset-password", json={"new_password": pw()})
    rows = await app.db.audit_log.find({"entity_type": "user", "entity_id": uid}).to_list(20)
    per_action = {}
    for r in rows:
        has = any(isinstance(r.get(k), dict) and "password_hash" in r[k] for k in ("before", "after"))
        per_action[r["action"]] = per_action.get(r["action"], False) or has
    readers = []
    for role in await app.db.roles.find({"deleted_at": None}).to_list(None):
        if "admin.audit_log.read" in (role.get("permissions") or []) or "*" in (role.get("permissions") or []):
            readers.append(role["code"])
    fin = await app.client("finance@fnbgroup.id")
    rf = await fin.get("/api/admin/audit-log", params={"entity_type": "user", "entity_id": uid})
    out["V2_E04"] = {"hash_per_aksi": per_action, "peran_pembaca_di_snapshot": sorted(readers),
                     "finance_baca": rf.status_code,
                     "finance_lihat_hash": any("password_hash" in (x.get("after") or {}) for x in (rf.json().get("data") or [])),
                     "audit_user_create_lain_berhash": await app.db.audit_log.count_documents(
                         {"entity_type": "user", "after.password_hash": {"$exists": True}})}


async def _pick_sc_target(db):
    # outlet+periode dengan daily_sales validated ber-service charge, tanpa SC & tanpa payroll di periode itu
    cand = {}
    async for d in db.daily_sales.find({"status": "validated", "deleted_at": None}):
        sc = float(d.get("service_charge_amount") or d.get("service_charge") or 0)
        if sc <= 0:
            continue
        k = (d["outlet_id"], str(d.get("sales_date", ""))[:7])
        cand[k] = cand.get(k, 0) + sc
    for (o, p), v in sorted(cand.items(), key=lambda x: -x[1]):
        if await db.service_charge_periods.count_documents({"period": p, "outlet_id": o}):
            continue
        if await db.payroll_cycles.count_documents({"period": p, "deleted_at": None}):
            continue
        return o, p, v
    return None, None, 0


async def v3(app, S, out):
    db = app.db
    hro, hrm = S["hro"], S["hrm"]
    o, p, v = await _pick_sc_target(db)
    res = {"outlet": o, "period": p, "sc_harian_total": v}
    if not o:
        out["V3_E13"] = {**res, "catatan": "tidak ada target"}
        return
    # kontrol: berurutan oleh satu pengguna pada outlet LAIN periode sama → harus 1 dokumen
    other = await db.outlets.find_one({"id": {"$ne": o}, "deleted_at": None, "code": {"$exists": True}})
    s1 = await hro.post("/api/hr/service-charges/calculate", json={"period": p, "outlet_id": other["id"]})
    s2 = await hro.post("/api/hr/service-charges/calculate", json={"period": p, "outlet_id": other["id"]})
    res["kontrol_berurutan"] = {"status": [s1.status_code, s2.status_code],
                                "dokumen": await db.service_charge_periods.count_documents({"period": p, "outlet_id": other["id"]})}
    # bersamaan oleh DUA pengguna berbeda (hr.officer + hr.manager)
    rs = await asyncio.gather(hro.post("/api/hr/service-charges/calculate", json={"period": p, "outlet_id": o}),
                              hrm.post("/api/hr/service-charges/calculate", json={"period": p, "outlet_id": o}))
    docs = await db.service_charge_periods.find({"period": p, "outlet_id": o}).to_list(10)
    res["bersamaan"] = {"status": [x.status_code for x in rs], "dokumen": len(docs),
                        "doc_no_sama": len({d.get("doc_no") for d in docs}) == 1,
                        "distributable": [d.get("distributable") for d in docs]}
    ap, po = [], []
    for d in docs:
        ap.append((await hrm.post(f"/api/hr/service-charges/{d['id']}/approve")).status_code)
    for d in docs:
        r = await hrm.post(f"/api/hr/service-charges/{d['id']}/post")
        po.append([r.status_code, r.text[:160] if r.status_code != 200 else ""])
    res["approve"], res["post"] = ap, po
    posted = await db.service_charge_periods.find({"period": p, "outlet_id": o, "status": "posted"}).to_list(10)
    res["posted"] = len(posted)
    res["je_sc"] = await db.journal_entries.count_documents({"source_type": {"$regex": "service"}, "source_id": {"$in": [d["id"] for d in docs]}})
    # efek hilir: payroll outlet o periode p
    pr = await hrm.post("/api/hr/payroll", json={"period": p, "outlet_id": o})
    res["payroll_create"] = [pr.status_code, pr.text[:200] if pr.status_code != 200 else ""]
    if pr.status_code == 200 and posted:
        cyc = pr.json()["data"]
        alloc = {a["employee_id"]: float(a.get("amount") or 0) for a in posted[0].get("allocations", [])}
        cmp_ = []
        for e in cyc.get("employees", []):
            if e["employee_id"] in alloc and alloc[e["employee_id"]] > 0:
                cmp_.append(round(e.get("service_share", 0) / alloc[e["employee_id"]], 3))
        res["rasio_service_share_vs_satu_dokumen"] = sorted(set(cmp_))
        res["karyawan_dibandingkan"] = len(cmp_)
        res["payroll_sc_ids"] = len(cyc.get("service_charge_ids") or cyc.get("sc_ids") or [])
    out["V3_E13"] = res


async def v4(app, S, out):
    db = app.db
    hrm = S["hrm"]
    periods = set(await db.payroll_cycles.distinct("period"))
    p = next(x for x in ("2026-03", "2026-04", "2026-02", "2026-01", "2025-12") if x not in periods)
    # outlet A dengan karyawan bergaji master
    sm_emp = set(await db.salary_masters.distinct("employee_id", {"deleted_at": None}))
    by_outlet = {}
    async for e in db.employees.find({"deleted_at": None, "status": {"$in": ["active", "leave", "probation"]}}):
        if e["id"] in sm_emp and e.get("outlet_id"):
            by_outlet.setdefault(e["outlet_id"], []).append(e)
    outs = sorted(by_outlet, key=lambda k: -len(by_outlet[k]))
    res = {"period": p, "outlet_kandidat": len(outs)}
    if len(outs) < 2:
        out["V4_E25"] = {**res, "catatan": "butuh >= 2 outlet dengan karyawan ber-salary master"}
        return
    A, B = outs[0], outs[1]
    # pastikan semua karyawan B punya salary master (create_payroll menolak bila ada yang belum)
    pa = await hrm.post("/api/hr/payroll", json={"period": p, "outlet_id": A})
    res["payroll_A"] = [pa.status_code, pa.text[:200] if pa.status_code != 200 else ""]
    if pa.status_code != 200:
        out["V4_E25"] = res
        return
    cid = pa.json()["data"]["id"]
    ap = await hrm.post(f"/api/hr/payroll/{cid}/approve")
    pp = await hrm.post(f"/api/hr/payroll/{cid}/post")
    res["payroll_A_approve_post"] = [ap.status_code, pp.status_code, pp.text[:160] if pp.status_code != 200 else ""]
    x = by_outlet[A][0]
    adm = S["admin"]
    mv = await adm.patch(f"/api/master/employees/{x['id']}", json={"outlet_id": B})
    res["pindah_outlet"] = mv.status_code
    pb = await hrm.post("/api/hr/payroll", json={"period": p, "outlet_id": B})
    res["payroll_B"] = [pb.status_code, pb.text[:200] if pb.status_code != 200 else ""]
    if pb.status_code == 200:
        ids_b = {e["employee_id"] for e in pb.json()["data"].get("employees", [])}
        a_doc = await db.payroll_cycles.find_one({"id": cid})
        ids_a = {e["employee_id"] for e in a_doc.get("employees", [])}
        res["karyawan_di_dua_payroll"] = len(ids_a & ids_b)
        res["status_A"] = a_doc.get("status")
    # bersamaan: payroll grup (outlet kosong) vs payroll outlet pada periode baru
    p2 = next(x for x in ("2025-11", "2025-10", "2025-09") if x not in periods and x != p)
    g = await asyncio.gather(hrm.post("/api/hr/payroll", json={"period": p2}),
                             hrm.post("/api/hr/payroll", json={"period": p2, "outlet_id": B}))
    res["bersamaan_grup_vs_outlet"] = {"period": p2, "status": [r.status_code for r in g],
                                       "siklus_aktif": await db.payroll_cycles.count_documents({"period": p2, "deleted_at": None})}
    s = await asyncio.gather(*[hrm.post("/api/hr/payroll", json={"period": "2025-08"}) for _ in range(1)])
    s2 = await hrm.post("/api/hr/payroll", json={"period": "2025-08", "outlet_id": B})
    res["berurutan_grup_lalu_outlet"] = [s[0].status_code, s2.status_code]
    out["V4_E25"] = res


async def v5(app, S, out):
    db = app.db
    emp = await db.employees.find_one({"outlet_id": RST, "deleted_at": None, "email": {"$nin": [None, ""]}})
    res = {}
    if not emp:
        emp = await db.employees.find_one({"outlet_id": RST, "deleted_at": None})
        await db.employees.update_one({"id": emp["id"]}, {"$set": {"email": "v2.rst.staff@fnbgroup.id"}})
        emp["email"] = "v2.rst.staff@fnbgroup.id"
        res["catatan"] = "email karyawan RST diisi agar employee_of() menautkan (jalur tautan bawaan)"
    exists = await db.users.find_one({"email": emp["email"].lower()})
    if exists:
        await db.employees.update_one({"id": emp["id"]}, {"$set": {"email": "v2.rst.staff@fnbgroup.id"}})
        emp["email"] = "v2.rst.staff@fnbgroup.id"
    staff, staff_uid = await mk(app, S["admin"], emp["email"].lower(), ["OUTLET_STAFF"], [RST])
    r = await staff.post("/api/me/overtime", json={"date": "2026-12-05", "start_time": "17:00", "end_time": "20:00",
                                                   "reason": "uji v2"})
    res["ajukan"] = r.status_code
    oid = r.json()["data"]["id"] if r.status_code == 200 else None
    ot = await db.overtime_requests.find_one({"id": oid}) if oid else {}
    res["outlet_lembur_RST"] = (ot or {}).get("outlet_id") == RST
    cfs = S["cfs"]
    lst = await cfs.get("/api/hr/overtime")
    rows = lst.json().get("data") or []
    res["cfs_manager_list"] = lst.status_code
    res["cfs_manager_lihat_lembur_RST"] = any(x.get("id") == oid for x in rows)
    res["outlet_dalam_daftar"] = sorted({x.get("outlet_id") for x in rows if x.get("outlet_id")})[:10]
    ap = await cfs.post(f"/api/hr/overtime/{oid}/approve", json={"note": "v2"})
    res["cfs_manager_approve"] = ap.status_code
    res["status_akhir"] = (await db.overtime_requests.find_one({"id": oid}) or {}).get("status")
    cfs_user = await db.users.find_one({"email": "cfs.manager@fnbgroup.id"})
    res["cfs_manager_outlet_ids"] = cfs_user.get("outlet_ids")
    # V6 (E-24) memakai pengguna tertaut yang sama
    me = (await staff.get("/api/auth/me")).json()["data"]
    lv = await staff.post("/api/hr/leaves", json={"leave_type": "annual", "start_date": "2026-12-22",
                                                  "end_date": "2026-12-23", "days_count": 2, "notes": "v2",
                                                  "employee_id": me["id"]})
    res6 = {"tertaut_employee_of": True, "create": lv.status_code}
    if lv.status_code == 200:
        d = lv.json()["data"]
        res6["employee_id_users_id"] = d.get("employee_id") == staff_uid
        res6["employee_id_ada_di_employees"] = bool(await db.employees.find_one({"id": d.get("employee_id")}))
        res6["outlet_id"] = d.get("outlet_id")
    lv2 = await staff.post("/api/hr/leaves", json={"leave_type": "annual", "start_date": "2027-01-04",
                                                   "end_date": "2027-01-05", "days_count": 60, "allow_over_quota": True,
                                                   "notes": "v2 kuota", "employee_id": me["id"]})
    res6["over_quota_non_hr"] = lv2.status_code
    res6["days_count_tersimpan"] = (lv2.json().get("data") or {}).get("days_count") if lv2.status_code == 200 else None
    lv3 = await staff.post("/api/hr/leaves", json={"leave_type": "annual", "start_date": "2027-02-01",
                                                   "end_date": "2027-02-02", "notes": "v2 id karyawan",
                                                   "employee_id": emp["id"]})
    res6["kirim_employees_id_non_hr"] = lv3.status_code
    out["V5_E17"] = res
    out["V6_E24"] = res6


async def v7(app, S, out):
    noperm = S["noperm"]
    pr = await app.db.purchase_requests.find_one({"outlet_id": RST, "deleted_at": None})
    adv = await app.db.employee_advances.find_one({"deleted_at": None})
    a = await noperm.get(f"/api/procurement/prs/{pr['id']}/approval-state") if pr else None
    b = await noperm.get(f"/api/procurement/prs/{pr['id']}") if pr else None
    c = await noperm.get(f"/api/hr/advances/{adv['id']}/approval-state") if adv else None
    keys = sorted(((a.json().get("data") or {}) if a is not None and a.status_code == 200 else {}).keys())
    out["V7_R601"] = {"pr_approval_state_noperm": getattr(a, "status_code", None), "kunci": keys,
                      "pr_detail_noperm": getattr(b, "status_code", None),
                      "kasbon_approval_state_noperm": getattr(c, "status_code", None),
                      "kasbon_ada_nominal": bool(c is not None and c.status_code == 200 and
                                                 any(k in json.dumps(c.json().get("data")) for k in ("amount", "principal")))}


async def v8(app, S, out):
    inv, _ = await mk(app, S["admin"], "v2.invstaff@fnbgroup.id", ["INVENTORY_STAFF"], [CFS])
    async def pin(filters=None):
        sq = {"dataset": "inventory_movements", "fields": ["outlet_id", "movement_date", "qty"], "limit": 200}
        if filters:
            sq["filters"] = filters
        spec = {"type": "bar", "title": "v2", "x_key": "outlet_id", "series": [{"key": "qty"}], "source_query": sq}
        r = await inv.post("/api/ai/agent/pins", json={"spec": spec})
        rows = ((r.json().get("data") or {}).get("spec") or {}).get("data") or []
        return r.status_code, sorted({x.get("outlet_id") for x in rows if x.get("outlet_id")}), len(rows)
    ctrl = await pin()
    eq = await pin([{"field": "outlet_id", "op": "eq", "value": RST}])
    out["V8_R301"] = {"peran": "INVENTORY_STAFF@CFS (bawaan)", "kontrol": ctrl, "filter_eq_RST": eq,
                      "bocor": any(o != CFS for o in eq[1])}


async def main():
    out = {}
    async with App(db_name="audit_verifikasi_2", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        app.bind_outlets(globals(), "CFS", "RST")
        S = {"admin": await app.client("admin@fnbgroup.id"), "cfs": await app.client("cfs.manager@fnbgroup.id"),
             "hro": await app.client("hr.officer@fnbgroup.id"), "hrm": await app.client("hr.manager@fnbgroup.id")}
        S["noperm"], _ = await mk(app, S["admin"], "v2.noperm2@fnbgroup.id")
        for name, fn in (("V1", v1), ("V2", v2), ("V3", v3), ("V4", v4), ("V5", v5), ("V7", v7), ("V8", v8)):
            try:
                await fn(app, S, out)
            except Exception as e:  # noqa: BLE001
                import traceback
                out[name + "_error"] = f"{type(e).__name__}: {e}"[:300]
                out[name + "_trace"] = traceback.format_exc()[-800:]
            print(name, "selesai", flush=True)
    json.dump(out, open(OUT, "w"), indent=1, default=str, ensure_ascii=False)
    print(json.dumps(out, indent=1, default=str, ensure_ascii=False))


asyncio.run(main())
