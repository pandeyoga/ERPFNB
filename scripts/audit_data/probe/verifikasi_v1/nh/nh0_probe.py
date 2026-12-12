"""Probe: validasi harness + injeksi kegagalan + fakta seed yang dibutuhkan eksperimen R4."""
import asyncio
import json
import os
import time

os.environ.setdefault("AUDIT_WORKDIR", os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(__import__("tempfile").gettempdir(), "erp_audit"), "work_probe"))
from nhlib import *  # noqa


async def main():
    t = time.time()
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot", env=ENV) as app:
        print("boot", round(time.time() - t, 1)); quiet()
        db = app.db
        C = await clients(app)
        X = await ctx(app, C)
        out = {"cfs": X["cfs"], "rst": X["rst"], "banks": [(b["code"], b.get("type")) for b in X["banks"]],
               "coa_exp": X["coa_exp"]["code"], "pms": [(p["code"], p.get("type")) for p in X["pms"]],
               "gl_keys": sorted(X["gl"])[:60]}
        for c in ("employees", "salary_masters", "employee_advances", "vouchers", "reservations", "customers",
                  "rewards", "ar_invoices", "service_charge_periods", "payroll_cycles", "leave_requests",
                  "reimbursements", "budgets", "transfers", "recurring_journals", "report_schedules",
                  "ai_automations", "accounting_periods", "fixed_assets", "redemptions", "reservation_settings",
                  "import_batches", "opname_sessions", "bank_recon_sessions", "number_series"):
            try:
                out[f"n_{c}"] = await db[c].count_documents({})
            except Exception as e:  # noqa: BLE001
                out[f"n_{c}"] = str(e)[:80]
        out["adv_repaying"] = [(a.get("employee_id"), [s.get("period") for s in a.get("schedule", []) if not s.get("paid")])
                               async for a in db.employee_advances.find({"status": "repaying"})][:5]
        out["emp_by_outlet"] = {}
        async for e in db.employees.find({"deleted_at": None}, {"outlet_id": 1, "status": 1}):
            k = f"{e.get('outlet_id')}|{e.get('status')}"
            out["emp_by_outlet"][k] = out["emp_by_outlet"].get(k, 0) + 1
        out["periods"] = sorted([(p["period"], p["status"]) async for p in db.accounting_periods.find({})])[-8:]
        out["payroll"] = [(p.get("period"), p.get("outlet_id"), p.get("status")) async for p in db.payroll_cycles.find({})]
        out["sc"] = [(p.get("period"), p.get("outlet_id"), p.get("status")) async for p in db.service_charge_periods.find({})][:8]
        out["series_sample"] = [(s["code"], s.get("format"), s.get("reset"), s.get("reset_key"), s.get("current_value"))
                                async for s in db.number_series.find({})][:40]
        out["cust_points"] = [(c.get("id")[:8], c.get("total_points"), bool(c.get("password_hash")))
                              async for c in db.customers.find({}).limit(5)]
        out["rewards"] = [(r.get("id")[:8], r.get("points_required"), r.get("stock"), r.get("is_active"), r.get("category"))
                          async for r in db.rewards.find({}).limit(5)]
        out["res_settings"] = [{k: v for k, v in s.items() if k != "_id"} async for s in db.reservation_settings.find({}).limit(1)]
        it = await stocked_item(db, X["cfs"])
        out["stocked_item_cfs"] = (it[0]["code"], it[0].get("unit_default"), it[1]) if it else None
        # injeksi kegagalan berfungsi?
        with fault("audit_probe_coll", "insert_one") as cnt:
            try:
                await db.audit_probe_coll.insert_one({"x": 1})
                out["fault_test"] = "TIDAK terpicu"
            except RuntimeError as e:
                out["fault_test"] = f"terpicu: {e}"
        out["fault_counter"] = cnt
        s, j, ok = await call(C["admin"], "GET", "/api/admin/scheduler/jobs")
        out["jobs"] = str(data(j))[:600]
    print(json.dumps(out, indent=1, default=str, ensure_ascii=False))
    with open(f"{OUT}/nh0_probe.json", "w") as f:
        json.dump(out, f, indent=1, default=str, ensure_ascii=False)

asyncio.run(main())
