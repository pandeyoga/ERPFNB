import sys,asyncio,json
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "harness"))
from boot import App
async def main():
    async with App(db_name="audit_r6",seed="snapshot",yield_ops=False,env={"RATE_LIMIT_LOGIN":"100000","RATE_LIMIT_API":"1000000","RATE_LIMIT_BYPASS_LOOPBACK":"true"}) as app:
        c=await app.client("finance@fnbgroup.id")
        body={"customer_name":"PT Uji","channel":"direct","invoice_date":"2026-12-01","due_date":"2026-12-31","lines":[{"description":"x","qty":2,"unit_price":100000,"discount":0,"include_ppn":True,"ppn_rate":11}],"auto_post":True}
        r=await c.post("/api/ar/invoices",json=body); j=r.json(); print(r.status_code,json.dumps(j)[:700])
        iid=j["data"]["id"]
        r=await c.post(f"/api/ar/invoices/{iid}/receipt",json={"receipt_date":"2026-12-02","amount":50000}); print(r.status_code,json.dumps(r.json())[:400])
        print(list(app.db.ar_receipts.find({}).limit(0)) if False else '')
        inv=await app.db.ar_invoices.find_one({"id":iid}); print({k:inv.get(k) for k in ("status","total","outstanding","paid_amount","amount_paid")})
        print([ (j['source_type'],j.get('source_id')==iid) async for j in app.db.journal_entries.find({"source_id":iid})])
        je=await app.db.journal_entries.find_one({"source_id":iid}); print(list(je.keys()))
asyncio.run(main())
