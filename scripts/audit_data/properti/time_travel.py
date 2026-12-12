"""R6 — perjalanan waktu (time-machine): tepi WIB/UTC. Jalankan: $PY prop/time_travel.py"""
import sys,os,asyncio,json,datetime as dt
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "harness"))
import time_machine
from boot import App
from auditpaths import work
CASES=[("2026-12-31 16:30 UTC = 23:30 WIB 31 Des","2026-12-31T16:30:00+00:00","2026-12-31"),
("2026-12-31 17:30 UTC = 00:30 WIB 1 Jan 2027","2026-12-31T17:30:00+00:00","2027-01-01"),
("2026-11-30 17:30 UTC = 00:30 WIB 1 Des","2026-11-30T17:30:00+00:00","2026-12-01"),
("2027-01-31 17:30 UTC = 00:30 WIB 1 Feb","2027-01-31T17:30:00+00:00","2027-02-01"),
("2028-02-28 17:30 UTC = 00:30 WIB 29 Feb 2028","2028-02-28T17:30:00+00:00","2028-02-29"),
("2028-02-29 17:30 UTC = 00:30 WIB 1 Mar 2028","2028-02-29T17:30:00+00:00","2028-03-01")]
CASES.sort(key=lambda c:c[1])
async def main():
    async with App(db_name="audit_r6",seed="snapshot",yield_ops=False,env={"RATE_LIMIT_LOGIN":"100000","RATE_LIMIT_API":"1000000","RATE_LIMIT_BYPASS_LOOPBACK":"true"}) as app:
        res=[]
        for label,iso,wib in CASES:
            with time_machine.travel(dt.datetime.fromisoformat(iso),tick=False):
                c=await app.client("finance@fnbgroup.id")
                row={"kasus":label,"tanggal_WIB_seharusnya":wib}
                r=await c.post("/api/ar/invoices",json={"customer_name":"PT Waktu","channel":"direct","due_date":"2029-12-31","lines":[{"description":"x","qty":1,"unit_price":100000,"discount":0,"include_ppn":False,"ppn_rate":0}],"auto_post":True})
                j=r.json().get("data") or {}
                row["ar_status"]=r.status_code; row["ar_msg"]=str(r.json().get("errors"))[:160] if r.status_code!=200 else None; row["ar_invoice_date"]=j.get("invoice_date"); row["ar_period"]=j.get("period"); row["ar_no"]=j.get("invoice_no")
                if j.get("id"):
                    je=await app.db.journal_entries.find_one({"source_id":j["id"]})
                    row["je_entry_date"]=je and je["entry_date"]; row["je_period"]=je and je["period"]; row["je_doc_no"]=je and je["doc_no"]
                    rr=await c.post(f"/api/ar/invoices/{j['id']}/receipt",json={"amount":1000})
                    rj=rr.json().get("data") or {}
                    row["receipt_date"]=rj.get("receipt_date"); row["receipt_status"]=rr.status_code
                    wo=await c.post(f"/api/ar/invoices/{j['id']}/write-off",json={"reason":"uji waktu"})
                    wj=await app.db.journal_entries.find_one({"source_type":"ar_write_off","source_id":j["id"]})
                    row["writeoff_je_date"]=wj and wj["entry_date"]
                h=await c.get("/api/home/summary"); row["home"]=h.status_code
                from core import clock
                row["clock_today"]=clock.today_str(); row["clock_period"]=clock.period_now()
                res.append(row)
        json.dump(res,open(os.path.join(work('properti'),'time_travel.json'),'w'),indent=1,default=str)
        for r in res: print(json.dumps(r,default=str,ensure_ascii=False))
asyncio.run(main())
