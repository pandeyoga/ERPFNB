"""A1 eksperimen DE: E7 credit note disetujui ganda paralel, E9 template WHT 0.5%/1%, E10 WHT tanpa wh_coa_id."""
import asyncio, sys, json
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "harness"))
from boot import App

def body(r):
    try: return r.json()
    except Exception: return r.text[:300]

async def main():
    out = {}
    async with App(db_name="audit_verifikasi_1", seed="snapshot") as app:
        db = app.db
        fin = await app.client("finance@fnbgroup.id")
        adm = await app.client("admin@fnbgroup.id")
        ba = await db.bank_accounts.find_one({"deleted_at": None, "gl_account_id": {"$ne": None}})
        cust = await db.ar_customers.find_one({"deleted_at": None})
        # ---- E7 ----
        r = await fin.post("/api/ar/invoices", json={"customer_id": cust["id"], "customer_name": cust.get("name"), "invoice_date": "2026-12-01",
            "due_date": "2026-12-30", "lines": [{"description": "uji A1 CN", "qty": 1, "unit_price": 1000000}]})
        inv = body(r)["data"]; await fin.post(f"/api/ar/invoices/{inv['id']}/send", json={})
        r = await fin.post("/api/finance/credit-notes", json={"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 300000,
                                                           "reason": "uji A1 approve ganda", "date": "2026-12-10", "settlement": "offset"})
        e7 = {"create": r.status_code}
        if r.status_code >= 400: e7["err"] = body(r)
        cn = body(r).get("data") or {}
        if cn.get("id"):
            e7["cn_status"] = cn.get("status"); e7["cn_total"] = cn.get("total")
            rs = await asyncio.gather(adm.post(f"/api/finance/credit-notes/{cn['id']}/approve", json={}),
                                      adm.post(f"/api/finance/credit-notes/{cn['id']}/approve", json={}))
            e7["approve_codes"] = [x.status_code for x in rs]
            e7["approve_errs"] = [body(x) for x in rs if x.status_code >= 400]
            d = await db.ar_invoices.find_one({"id": inv["id"]})
            e7["invoice_outstanding_after"] = d.get("outstanding"); e7["credited_amount"] = d.get("credited_amount")
            e7["je_count_cn"] = await db.journal_entries.count_documents({"source_id": cn["id"], "deleted_at": None})
            e7["expected_outstanding"] = 1000000 - 300000
        out["E7_credit_note_double_approve"] = e7
        # ---- E9/E10 template WHT ----
        exp = await db.chart_of_accounts.find_one({"code": "5101"}) or await db.chart_of_accounts.find_one({"type": "expense"})
        pph42 = await db.chart_of_accounts.find_one({"code": "2114"})
        vend = await db.vendors.find_one({"deleted_at": None})
        items = [
            {"payee_type": "vendor", "payee_id": vend["id"], "amount": 10000000, "description": "PPh final 0.5% (UI persen)", "gl_debit_id": exp["id"],
             "wh_type": "pph42", "wh_rate": 0.5, "wh_coa_id": pph42["id"]},
            {"payee_type": "vendor", "payee_id": vend["id"], "amount": 10000000, "description": "PPh 1% (UI persen)", "gl_debit_id": exp["id"],
             "wh_type": "pph42", "wh_rate": 1, "wh_coa_id": pph42["id"]},
            {"payee_type": "vendor", "payee_id": vend["id"], "amount": 10000000, "description": "PPh23 2% tanpa COA PPh", "gl_debit_id": exp["id"],
             "wh_type": "pph23", "wh_rate": 2, "wh_coa_id": ""},
        ]
        r = await fin.post("/api/finance/payment-run-templates", json={"name": "Uji A1 WHT", "bank_account_id": ba["id"], "schedule_day": 5, "items": items})
        e9 = {"create_tmpl": r.status_code}
        if r.status_code >= 400: e9["err"] = body(r)
        t = body(r).get("data") or {}
        if t.get("id"):
            e9["stored_rates"] = [it.get("wh_rate") for it in t.get("items", [])]
            r = await fin.post(f"/api/finance/payment-run-templates/{t['id']}/apply", json={"payment_date": "2026-12-10"})
            e9["apply"] = r.status_code
            if r.status_code >= 400: e9["apply_err"] = body(r)
            res = body(r).get("data") or {}
            pays = await db.payment_requests.find({"id": {"$in": res.get("pr_ids", [])}}).to_list(10)
            e9["pays"] = [(p["description"], p["amount"], p.get("wh_rate"), p.get("wh_amount"), p["status"]) for p in pays]
            run_id = res.get("run_id")
            e9["run"] = None
            if run_id:
                run = await db.payment_runs.find_one({"id": run_id})
                e9["run"] = {k: run.get(k) for k in ("status", "total_amount", "wht_total", "net_amount")}
                # approve pays, confirm & post
                for p in pays:
                    if p["status"] != "approved":
                        rr = await adm.post(f"/api/finance/payments/{p['id']}/approve", json={"notes": "ok"})
                        if rr.status_code >= 400: e9.setdefault("approve_errs", []).append(body(rr))
                st = (await db.payment_runs.find_one({"id": run_id}))["status"]
                if st == "draft":
                    rr = await fin.post(f"/api/finance/payment-runs/{run_id}/confirm", json={}); e9["confirm"] = rr.status_code
                    if rr.status_code >= 400: e9["confirm_err"] = body(rr)
                rr = await fin.post(f"/api/finance/payment-runs/{run_id}/post", json={}); e9["post"] = rr.status_code
                if rr.status_code >= 400: e9["post_err"] = body(rr)
                jes = await db.journal_entries.find({"$or": [{"source_id": run_id}, {"source_id": {"$in": [p["id"] for p in pays]}}]}).to_list(10)
                e9["jes"] = [[(l.get("coa_code"), l.get("dr"), l.get("cr")) for l in j["lines"]] for j in jes]
                e9["withholding_tx"] = [(w.get("wh_type"), w.get("wh_rate"), w.get("wh_amount")) async for w in db.withholding_transactions.find({"source_id": {"$in": [p["id"] for p in pays]}})]
        out["E9_template_wht"] = e9
    print(json.dumps(out, indent=1, default=str))

asyncio.run(main())
