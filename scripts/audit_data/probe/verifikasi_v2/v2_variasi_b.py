"""Verifikator adversarial V2 — variasi lanjutan (in-process, mongomock, DB audit_verifikasi_2).

V3b E-13  SC>0 dibuat lewat PRODUSEN ASLI (daily sales draft→submit→validate), lalu calculate bersamaan oleh
          hr.officer + hr.manager → approve → post keduanya → payroll (dibuat hr.officer, disetujui hr.manager)
          → rasio service_share per karyawan vs alokasi satu dokumen; jumlah jurnal SC.
V4b E-25  payroll outlet A dibuat hr.officer, approve+post hr.manager (lolos SoD) → karyawan dipindah ke B →
          payroll B → approve+post → karyawan yang sama di dua payroll POSTED.
V4c E-25  dua payroll outlet SAMA bersamaan (uji indeks unik parsial di mongomock; MongoDB 7 menegakkannya).
Tidak mencetak nilai rahasia apa pun.
"""
import asyncio
import json
import sys

import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "harness"))
from boot import App  # noqa: E402

from auditpaths import REPO, BACKEND, WORK, work  # noqa: E402
OUT = work("verifikasi_v2") + "/v2_variasi_b.json"


async def _outlets_with_sm(db):
    sm_emp = set(await db.salary_masters.distinct("employee_id", {"deleted_at": None}))
    by_outlet, bad = {}, set()
    async for e in db.employees.find({"deleted_at": None, "status": {"$in": ["active", "leave"]}}):
        o = e.get("outlet_id")
        if not o:
            continue
        if e["id"] in sm_emp:
            by_outlet.setdefault(o, []).append(e)
        else:
            bad.add(o)
    return sorted((o for o in by_outlet if o not in bad), key=lambda k: -len(by_outlet[k])), by_outlet


async def v3b(app, S, out):
    db = app.db
    admin, fin, hro, hrm = S["admin"], S["fin"], S["hro"], S["hrm"]
    outs, by_outlet = await _outlets_with_sm(db)
    used = set(await db.payroll_cycles.distinct("period"))
    pm = await db.payment_methods.find_one({"deleted_at": None, "active": {"$ne": False}})
    tmpl = await db.daily_sales.find_one({"status": "validated", "deleted_at": None, "revenue_buckets.0": {"$exists": True}})
    res = {"outlet_kandidat": len(outs), "pm_ada": bool(pm), "template_ada": bool(tmpl)}
    bucket = dict((tmpl or {}).get("revenue_buckets", [{}])[0])
    bucket["amount"] = 10_000_000
    chosen = None
    for p in ("2026-06", "2026-07", "2026-08", "2026-09", "2026-05", "2025-07", "2025-06"):
        if p in used:
            continue
        for o in outs[:3]:
            if await db.service_charge_periods.count_documents({"period": p, "outlet_id": o}):
                continue
            payload = {"outlet_id": o, "sales_date": f"{p}-14", "revenue_buckets": [bucket],
                       "service_charge": 1_000_000, "tax_amount": 0,
                       "payment_breakdown": [{"payment_method_id": pm["id"], "amount": 11_000_000}],
                       "transaction_count": 50, "notes": "v2 uji SC"}
            r = await admin.post("/api/outlet/daily-sales/draft", json=payload)
            if r.status_code != 200:
                res.setdefault("draft_gagal", []).append([p, r.status_code, r.text[:160]])
                continue
            ds = r.json()["data"]["id"]
            sb = await admin.post(f"/api/outlet/daily-sales/{ds}/submit")
            va = await fin.post(f"/api/outlet/daily-sales/{ds}/validate")
            res["daily_sales"] = [r.status_code, sb.status_code, va.status_code, va.text[:160] if va.status_code != 200 else ""]
            if va.status_code == 200:
                chosen = (o, p)
                break
        if chosen:
            break
    if not chosen:
        out["V3b_E13"] = res
        return
    o, p = chosen
    res["periode"] = p
    rs = await asyncio.gather(hro.post("/api/hr/service-charges/calculate", json={"period": p, "outlet_id": o}),
                              hrm.post("/api/hr/service-charges/calculate", json={"period": p, "outlet_id": o}))
    docs = await db.service_charge_periods.find({"period": p, "outlet_id": o, "deleted_at": None}).to_list(10)
    res["calculate_bersamaan"] = {"status": [x.status_code for x in rs], "dokumen": len(docs),
                                  "doc_no_sama": len({d.get("doc_no") for d in docs}) == 1,
                                  "distributable": [d.get("distributable") for d in docs]}
    res["approve"] = [(await hrm.post(f"/api/hr/service-charges/{d['id']}/approve")).status_code for d in docs]
    res["post"] = [(await hrm.post(f"/api/hr/service-charges/{d['id']}/post")).status_code for d in docs]
    posted = await db.service_charge_periods.find({"period": p, "outlet_id": o, "status": "posted"}).to_list(10)
    res["sc_posted"] = len(posted)
    res["jurnal_sc"] = await db.journal_entries.count_documents(
        {"source_type": "service_charge", "source_id": {"$in": [d["id"] for d in docs]}, "deleted_at": None})
    pr = await hro.post("/api/hr/payroll", json={"period": p, "outlet_id": o})
    res["payroll_create"] = [pr.status_code, pr.text[:200] if pr.status_code != 200 else ""]
    if pr.status_code == 200 and posted:
        cyc = pr.json()["data"]
        alloc = {a["employee_id"]: float(a.get("amount") or 0) for a in posted[0].get("allocations", [])}
        ratios = [round(e.get("service_share", 0) / alloc[e["employee_id"]], 3)
                  for e in cyc.get("employees", []) if alloc.get(e["employee_id"], 0) > 0]
        res["rasio_service_share_vs_satu_dokumen"] = sorted(set(ratios))
        res["karyawan_dibandingkan"] = len(ratios)
        res["source_refs_sc"] = len((cyc.get("source_refs") or {}).get("service_charge_ids") or [])
        res["total_variable_pay_payroll"] = cyc.get("total_allowances")
        res["distributable_satu_dokumen"] = posted[0].get("distributable")
        ap = await hrm.post(f"/api/hr/payroll/{cyc['id']}/approve")
        po = await hrm.post(f"/api/hr/payroll/{cyc['id']}/post")
        res["payroll_approve_post"] = [ap.status_code, po.status_code, po.text[:160] if po.status_code != 200 else ""]
    out["V3b_E13"] = res


async def v4b(app, S, out):
    db = app.db
    admin, hro, hrm = S["admin"], S["hro"], S["hrm"]
    outs, by_outlet = await _outlets_with_sm(db)
    used = set(await db.payroll_cycles.distinct("period"))
    p = next(x for x in ("2026-03", "2026-04", "2026-02", "2026-01", "2025-12", "2025-05") if x not in used)
    res = {"periode": p, "outlet_kandidat": len(outs)}
    if len(outs) < 2:
        out["V4b_E25"] = {**res, "catatan": "butuh >= 2 outlet"}
        return
    A, B = outs[0], outs[1]
    pa = await hro.post("/api/hr/payroll", json={"period": p, "outlet_id": A})
    res["A_create"] = pa.status_code
    if pa.status_code != 200:
        res["A_err"] = pa.text[:200]
        out["V4b_E25"] = res
        return
    cid = pa.json()["data"]["id"]
    ap = await hrm.post(f"/api/hr/payroll/{cid}/approve")
    po = await hrm.post(f"/api/hr/payroll/{cid}/post")
    res["A_approve_post"] = [ap.status_code, po.status_code, po.text[:160] if po.status_code != 200 else ""]
    x = by_outlet[A][0]
    mv = await admin.patch(f"/api/master/employees/{x['id']}", json={"outlet_id": B})
    res["pindah_outlet"] = mv.status_code
    pb = await hro.post("/api/hr/payroll", json={"period": p, "outlet_id": B})
    res["B_create"] = [pb.status_code, pb.text[:200] if pb.status_code != 200 else ""]
    if pb.status_code == 200:
        bid = pb.json()["data"]["id"]
        ap2 = await hrm.post(f"/api/hr/payroll/{bid}/approve")
        po2 = await hrm.post(f"/api/hr/payroll/{bid}/post")
        res["B_approve_post"] = [ap2.status_code, po2.status_code, po2.text[:160] if po2.status_code != 200 else ""]
        n = 0
        async for c in db.payroll_cycles.find({"period": p, "status": "posted", "deleted_at": None}):
            if any(e["employee_id"] == x["id"] for e in c.get("employees", [])):
                n += 1
        res["karyawan_pindah_di_payroll_posted"] = n
        res["jurnal_payroll_periode"] = await db.journal_entries.count_documents(
            {"source_type": {"$regex": "payroll"}, "source_id": {"$in": [cid, bid]}, "deleted_at": None})
    # V4c: dua payroll outlet SAMA bersamaan (outlet C, periode baru)
    p3 = next(x for x in ("2025-04", "2025-03", "2025-02") if x not in used)
    C = outs[2] if len(outs) > 2 else B
    g = await asyncio.gather(hro.post("/api/hr/payroll", json={"period": p3, "outlet_id": C}),
                             hro.post("/api/hr/payroll", json={"period": p3, "outlet_id": C}))
    res["V4c_outlet_sama_bersamaan"] = {"periode": p3, "status": [r.status_code for r in g],
                                        "siklus_aktif": await db.payroll_cycles.count_documents(
                                            {"period": p3, "outlet_id": C, "deleted_at": None})}
    idx = await db.payroll_cycles.index_information()
    res["indeks_payroll_unik_ada_di_harness"] = "payroll_period_outlet_active_unique" in idx
    out["V4b_E25"] = res


async def main():
    out = {}
    async with App(db_name="audit_verifikasi_2", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        S = {"admin": await app.client("admin@fnbgroup.id"), "fin": await app.client("finance@fnbgroup.id"),
             "hro": await app.client("hr.officer@fnbgroup.id"), "hrm": await app.client("hr.manager@fnbgroup.id")}
        for name, fn in (("V3b", v3b), ("V4b", v4b)):
            try:
                await fn(app, S, out)
            except Exception as e:  # noqa: BLE001
                import traceback
                out[name + "_error"] = f"{type(e).__name__}: {e}"[:300]
                out[name + "_trace"] = traceback.format_exc()[-900:]
            print(name, "selesai", flush=True)
    json.dump(out, open(OUT, "w"), indent=1, default=str, ensure_ascii=False)
    print(json.dumps(out, indent=1, default=str, ensure_ascii=False))


asyncio.run(main())
