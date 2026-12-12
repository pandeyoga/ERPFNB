"""A1 eksperimen DE lanjutan: E2b AR receipt paralel (variasi urutan), E4b write-off draft, E5 qty negatif."""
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
        ba = await db.bank_accounts.find_one({"deleted_at": None, "gl_account_id": {"$ne": None}})
        cust = await db.ar_customers.find_one({"deleted_at": None})
        async def new_inv(price, due="2026-12-05", qty=1, send=True):
            r = await fin.post("/api/ar/invoices", json={"customer_id": cust["id"], "customer_name": cust.get("name"),
                "invoice_date": "2026-12-01", "due_date": due, "lines": [{"description": "uji A1", "qty": qty, "unit_price": price}]})
            d = body(r).get("data") if r.status_code < 400 else None
            if not d: return r.status_code, body(r)
            if send:
                r2 = await fin.post(f"/api/ar/invoices/{d['id']}/send", json={})
            return r.status_code, await db.ar_invoices.find_one({"id": d["id"]})
        # E2b: variasi: A dengan bank_account_id, B tanpa; dan sebaliknya; dan 3 paralel
        variants = {"A_bank_B_default": (True, False), "A_default_B_bank": (False, True), "both_bank": (True, True)}
        e2 = {}
        for name, (ab, bb) in variants.items():
            sc, inv = await new_inv(1000000)
            if sc >= 400: e2[name] = (sc, inv); continue
            pa = {"amount": 300000, "receipt_date": "2026-12-10"}; pb = {"amount": 200000, "receipt_date": "2026-12-10"}
            if ab: pa["bank_account_id"] = ba["id"]
            if bb: pb["bank_account_id"] = ba["id"]
            rs = await asyncio.gather(fin.post(f"/api/ar/invoices/{inv['id']}/receipt", json=pa),
                                      fin.post(f"/api/ar/invoices/{inv['id']}/receipt", json=pb))
            after = await db.ar_invoices.find_one({"id": inv["id"]})
            recs = await db.ar_receipts.find({"invoice_id": inv["id"]}).to_list(10)
            res = {"codes": [x.status_code for x in rs], "total": inv.get("total"), "outstanding_before": inv.get("outstanding"),
                   "outstanding_after": after.get("outstanding"), "paid_amount_after": after.get("paid_amount"),
                   "sum_receipts": sum(float(x["amount"]) for x in recs)}
            res["expected_outstanding"] = round(inv["outstanding"] - res["sum_receipts"], 2)
            res["lost_update"] = abs(res["expected_outstanding"] - after.get("outstanding", 0)) > 1
            if res["lost_update"]:
                r = await fin.post(f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": after["outstanding"], "receipt_date": "2026-12-11"})
                recs = await db.ar_receipts.find({"invoice_id": inv["id"]}).to_list(10)
                res["followup_full_payment"] = r.status_code
                res["total_received_after_followup"] = sum(float(x["amount"]) for x in recs)
            e2[name] = res
        # 3 paralel
        sc, inv = await new_inv(1000000)
        rs = await asyncio.gather(*[fin.post(f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": amt, "receipt_date": "2026-12-10", **({"bank_account_id": ba["id"]} if i % 2 else {})}) for i, amt in enumerate([100000, 200000, 300000])])
        after = await db.ar_invoices.find_one({"id": inv["id"]})
        recs = await db.ar_receipts.find({"invoice_id": inv["id"]}).to_list(10)
        e2["three_parallel"] = {"codes": [x.status_code for x in rs], "outstanding_before": inv.get("outstanding"), "outstanding_after": after.get("outstanding"),
                                "sum_receipts": sum(float(x["amount"]) for x in recs)}
        out["E2b"] = e2
        # E4b: write-off draft
        sc, invd = await new_inv(500000, due="2026-12-02", send=False)
        e4 = {"create": sc, "status_before": invd.get("status") if isinstance(invd, dict) else invd, "je_id_before": invd.get("je_id") if isinstance(invd, dict) else None}
        if isinstance(invd, dict) and invd.get("id"):
            n0 = await db.journal_entries.count_documents({})
            r = await fin.post(f"/api/ar/invoices/{invd['id']}/write-off", json={"reason": "uji A1 draft"})
            d = await db.ar_invoices.find_one({"id": invd["id"]})
            e4.update({"write_off": r.status_code, "status_after": d.get("status"), "outstanding_after": d.get("outstanding"), "je_added": await db.journal_entries.count_documents({}) - n0})
            r = await fin.get(f"/api/ar/invoices/{invd['id']}")
            e4["api_status_after"] = body(r).get("data", {}).get("status")
        out["E4b_writeoff_draft"] = e4
        # E5: qty negatif
        sc, invn = await new_inv(500000, qty=-2, send=True)
        out["E5_negative_qty"] = {"create": sc, "total": invn.get("total") if isinstance(invn, dict) else invn,
                                  "status": invn.get("status") if isinstance(invn, dict) else None, "je_id": bool(invn.get("je_id")) if isinstance(invn, dict) else None}
        # E6: overdue label on draft (list)
        r = await fin.get("/api/ar/invoices", params={"per_page": 200})
        rows = body(r).get("data") or []
        out["E6_status_list"] = sorted({(x.get("status")) for x in rows if isinstance(x, dict)})
    print(json.dumps(out, indent=1, default=str))

asyncio.run(main())
