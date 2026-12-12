"""A1 eksperimen DE: E1 payment run pay_ids ganda, E2 AR receipt paralel, E3 periode lama tak terdaftar, E4 write-off draft."""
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
        # ---------- E1 payment run duplicate pay_ids ----------
        ba = await db.bank_accounts.find_one({"deleted_at": None, "gl_account_id": {"$ne": None}})
        exp = await db.chart_of_accounts.find_one({"type": "expense", "is_postable": {"$ne": False}, "active": {"$ne": False}})
        if not exp:
            exp = await db.chart_of_accounts.find_one({"type": "expense"})
        r = await fin.post("/api/finance/payments", json={"payee_type": "other", "payee_text": "Uji A1", "amount": 1000000,
             "description": "uji payment run ganda", "gl_debit_id": exp["id"], "bank_account_id": ba["id"],
             "request_date": "2026-12-10"})
        e1 = {"create_pay": r.status_code}
        if r.status_code >= 400:
            e1["create_err"] = body(r)
            r = await fin.post("/api/finance/payments", json={"payee_type": "vendor", "payee_text": "Uji A1", "amount": 1000000,
                 "description": "uji payment run ganda", "gl_debit_id": exp["id"], "bank_account_id": ba["id"], "request_date": "2026-12-10"})
            e1["create_pay2"] = r.status_code; e1["create_err2"] = body(r) if r.status_code >= 400 else None
        pay = body(r).get("data", {}) if r.status_code < 400 else {}
        pid = pay.get("id")
        if pid:
            r = await fin.post(f"/api/finance/payments/{pid}/submit", json={}); e1["submit"] = (r.status_code, body(r).get("data", {}).get("status") if r.status_code < 400 else body(r))
            d = await db.payment_requests.find_one({"id": pid})
            if d["status"] != "approved":
                r = await adm.post(f"/api/finance/payments/{pid}/approve", json={"notes": "ok"}); e1["approve"] = r.status_code
                d = await db.payment_requests.find_one({"id": pid})
            e1["pay_status"] = d["status"]
            if d["status"] != "approved":  # fallback state setup
                await db.payment_requests.update_one({"id": pid}, {"$set": {"status": "approved"}}); e1["status_forced"] = True
            r = await fin.post("/api/finance/payment-runs", json={"payment_date": "2026-12-10", "bank_account_id": ba["id"], "pay_ids": [pid, pid]})
            e1["create_run"] = r.status_code
            run = body(r).get("data", {}) if r.status_code < 400 else {}
            e1["run_err"] = None if r.status_code < 400 else body(r)
            if run.get("id"):
                e1["run_total_amount"] = run.get("total_amount"); e1["run_pay_ids"] = run.get("pay_ids")
                r = await fin.post(f"/api/finance/payment-runs/{run['id']}/confirm", json={}); e1["confirm"] = r.status_code
                if r.status_code >= 400: e1["confirm_err"] = body(r)
                r = await fin.post(f"/api/finance/payment-runs/{run['id']}/post", json={}); e1["post"] = r.status_code
                if r.status_code >= 400: e1["post_err"] = body(r)
                je = await db.journal_entries.find_one({"source_type": "payment_run", "source_id": run["id"]})
                if je:
                    e1["je_lines"] = [(l.get("coa_code"), l.get("dr"), l.get("cr")) for l in je.get("lines", [])]
                    e1["je_total_dr"] = sum(float(l.get("dr") or 0) for l in je["lines"])
                d = await db.payment_requests.find_one({"id": pid}); e1["pay_status_after"] = d["status"]
        out["E1_payment_run_dup"] = e1

        # ---------- E2 AR receipt paralel ----------
        inv = await db.ar_invoices.find_one({"status": "sent", "deleted_at": None, "outstanding": {"$gt": 300000}})
        e2 = {"invoice_no": inv.get("invoice_no"), "outstanding_before": inv.get("outstanding")}
        a = round(inv["outstanding"] * 0.3, 0); b = round(inv["outstanding"] * 0.2, 0)
        rs = await asyncio.gather(
            fin.post(f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": a, "receipt_date": "2026-12-10", "bank_account_id": ba["id"]}),
            fin.post(f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": b, "receipt_date": "2026-12-10", "bank_account_id": ba["id"]}))
        e2["status_codes"] = [x.status_code for x in rs]
        e2["amounts"] = [a, b]
        after = await db.ar_invoices.find_one({"id": inv["id"]})
        recs = await db.ar_receipts.find({"invoice_id": inv["id"]}).to_list(100)
        e2["outstanding_after"] = after.get("outstanding"); e2["paid_amount_after"] = after.get("paid_amount")
        e2["sum_receipts_all"] = sum(float(x.get("amount", 0)) for x in recs)
        e2["expected_outstanding"] = round(inv["outstanding"] - a - b, 2)
        # follow-up: try paying the (wrong) remaining outstanding
        if after.get("outstanding", 0) > e2["expected_outstanding"] + 1:
            r = await fin.post(f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": after["outstanding"], "receipt_date": "2026-12-10", "bank_account_id": ba["id"]})
            e2["followup_pay_full_status"] = r.status_code
            recs = await db.ar_receipts.find({"invoice_id": inv["id"]}).to_list(100)
            e2["total_received_vs_invoice_total"] = (sum(float(x.get("amount", 0)) for x in recs), inv.get("total"))
        out["E2_ar_receipt_parallel"] = e2

        # ---------- E3 periode lama tidak terdaftar ----------
        e3 = {"periods_before": sorted([(p["period"], p["status"]) async for p in db.accounting_periods.find({})])}
        for per in ("2026-06", "2026-09"):
            r = await fin.post(f"/api/finance/periods/{per}/close", json={"reason": "uji A1"})
            e3[f"close_{per}"] = r.status_code if r.status_code < 400 else (r.status_code, body(r))
        e3["periods_after_close"] = sorted([(p["period"], p["status"]) async for p in db.accounting_periods.find({})])
        cash = await db.chart_of_accounts.find_one({"id": ba["gl_account_id"]})
        r = await fin.post("/api/finance/journals/manual", json={"entry_date": "2026-07-15", "description": "uji A1 posting ke periode lama",
            "lines": [{"coa_id": exp["id"], "dr": 123456, "cr": 0}, {"coa_id": cash["id"], "dr": 0, "cr": 123456}]})
        e3["manual_je_2026_07"] = r.status_code if r.status_code < 400 else (r.status_code, body(r))
        r = await fin.post("/api/finance/journals/manual", json={"entry_date": "2026-06-15", "description": "kontrol: periode closed",
            "lines": [{"coa_id": exp["id"], "dr": 1, "cr": 0}, {"coa_id": cash["id"], "dr": 0, "cr": 1}]})
        e3["manual_je_2026_06_control"] = r.status_code
        e3["periods_final"] = sorted([(p["period"], p["status"]) async for p in db.accounting_periods.find({})])
        out["E3_period_gap"] = e3

        # ---------- E4 write-off draft ----------
        cust = await db.ar_customers.find_one({"deleted_at": None})
        r = await fin.post("/api/ar/invoices", json={"customer_id": cust["id"], "invoice_date": "2026-12-01", "due_date": "2026-12-05",
            "items": [{"description": "uji", "qty": 1, "unit_price": 500000}]})
        e4 = {"create": r.status_code}
        invd = body(r).get("data", {}) if r.status_code < 400 else {}
        if r.status_code >= 400: e4["create_err"] = body(r)
        if invd.get("id"):
            e4["status_before"] = invd.get("status"); e4["outstanding_before"] = invd.get("outstanding")
            n_je0 = await db.journal_entries.count_documents({"source_id": invd["id"]})
            r = await fin.post(f"/api/ar/invoices/{invd['id']}/write-off", json={"reason": "uji A1"})
            e4["write_off"] = r.status_code if r.status_code < 400 else (r.status_code, body(r))
            d = await db.ar_invoices.find_one({"id": invd["id"]})
            e4["status_after"] = d.get("status"); e4["outstanding_after"] = d.get("outstanding")
            e4["je_count_for_invoice"] = (n_je0, await db.journal_entries.count_documents({"$or": [{"source_id": invd["id"]}, {"source_id": {"$regex": invd["id"]}}]}))
            e4["wo_je_any"] = await db.journal_entries.count_documents({"source_type": {"$regex": "write"}})
        # write-off on sent invoice → JE?
        inv2 = await db.ar_invoices.find_one({"status": "sent", "deleted_at": None, "id": {"$ne": inv["id"]}})
        if inv2:
            n0 = await db.journal_entries.count_documents({})
            r = await fin.post(f"/api/ar/invoices/{inv2['id']}/write-off", json={"reason": "uji A1 sent"})
            d = await db.ar_invoices.find_one({"id": inv2["id"]})
            e4["sent_write_off"] = (r.status_code, d.get("status"), d.get("outstanding"), "je_added", await db.journal_entries.count_documents({}) - n0)
        out["E4_writeoff"] = e4
    print(json.dumps(out, indent=1, default=str))

asyncio.run(main())
