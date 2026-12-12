"""R6 — Uji stateful Hypothesis atas AR (invoice -> kirim -> receipt -> write-off -> retry). Jalankan: python3 scripts/audit_data/properti/test_ar_stateful.py"""
import sys,asyncio,json,os,time
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "harness"))
from boot import App
from hypothesis import settings, strategies as st, HealthCheck, Phase
from hypothesis.stateful import RuleBasedStateMachine, rule, initialize, invariant, precondition, Bundle, run_state_machine_as_test
LOOP=asyncio.new_event_loop(); asyncio.set_event_loop(LOOP)
run=LOOP.run_until_complete
APP=App(db_name="audit_r6",seed="snapshot",yield_ops=False,env={"RATE_LIMIT_LOGIN":"100000","RATE_LIMIT_API":"1000000","RATE_LIMIT_BYPASS_LOOPBACK":"true"})
run(APP.__aenter__()); C=run(APP.client("finance@fnbgroup.id")); DB=APP.db
AMTS=st.sampled_from([0,0.01,1,1000,50000,100000,224000,224000.01,500000,-1000])
VIOL=[]
class AR(RuleBasedStateMachine):
    invs=Bundle("invs")
    def __init__(s):
        super().__init__(); s.log=[]; s.touched=set()
    @rule(target=invs, price=st.sampled_from([1000,100000,333333]), qty=st.sampled_from([1,2,3]), auto=st.booleans())
    def create(s,price,qty,auto):
        r=run(C.post("/api/ar/invoices",json={"customer_name":"PT Uji","channel":"direct","invoice_date":"2026-12-01","due_date":"2026-12-31","lines":[{"description":"x","qty":qty,"unit_price":price,"discount":0,"include_ppn":True,"ppn_rate":11}],"auto_post":auto}))
        s.log.append(("create",price,qty,auto,r.status_code)); assert r.status_code<500,(r.status_code,r.text[:200])
        iid=r.json()["data"]["id"]; s.touched.add(iid); return iid
    @rule(i=invs)
    def send(s,i):
        r=run(C.post(f"/api/ar/invoices/{i}/send",json={})); s.log.append(("send",i[:4],r.status_code)); assert r.status_code<500,r.text[:200]
    @rule(i=invs,a=AMTS,dup=st.booleans())
    def receipt(s,i,a,dup):
        for _ in range(2 if dup else 1):
            r=run(C.post(f"/api/ar/invoices/{i}/receipt",json={"receipt_date":"2026-12-02","amount":a,"reference":"R"}))
            s.log.append(("receipt",i[:4],a,dup,r.status_code)); assert r.status_code<500,r.text[:200]
    @rule(i=invs)
    def writeoff(s,i):
        r=run(C.post(f"/api/ar/invoices/{i}/write-off",json={"reason":"uji"})); s.log.append(("writeoff",i[:4],r.status_code)); assert r.status_code<500,r.text[:200]
    @invariant()
    def inv_ok(s):
        for iid in s.touched:
            inv=run(DB.ar_invoices.find_one({"id":iid})); tot=inv["total_amount"]; paid=inv.get("paid_amount",0); out=inv["outstanding"]
            rec=sum(x["amount"] for x in run(DB.ar_receipts.find({"invoice_id":iid,"deleted_at":None}).to_list(100))) if True else 0
            assert out>=-0.005,("outstanding<0",out,s.log)
            assert paid<=tot+0.0151,("paid>total",paid,tot,s.log)
            if inv["status"]!="written_off": assert abs(out-(tot-paid))<0.02,("outstanding!=total-paid",tot,paid,out,inv["status"],s.log)
            assert rec<=tot+0.0151,("sum receipts>total",rec,tot,s.log)
            assert abs(rec-paid)<0.02 or inv["status"]=="written_off",("sum receipts!=paid",rec,paid,s.log)
            assert not (inv["status"]=="paid" and out>0.005),("paid but outstanding",s.log)
    @invariant()
    def wo_je(s):
        for iid in s.touched:
            inv=run(DB.ar_invoices.find_one({"id":iid}))
            if inv["status"]=="written_off":
                assert run(DB.journal_entries.count_documents({"source_type":"ar_write_off","source_id":iid}))==1,("write-off tanpa JE",s.log)
    @invariant()
    def je_ok(s):
        seen={}
        for je in run(DB.journal_entries.find({"deleted_at":None}).to_list(100000)):
            dr=sum(l.get("dr",0) for l in je["lines"]); cr=sum(l.get("cr",0) for l in je["lines"])
            assert abs(dr-cr)<0.01 and abs(je["total_dr"]-je["total_cr"])<0.01,("JE tidak seimbang",je["doc_no"],dr,cr,s.log)
            k=(je["source_type"],je.get("source_id"))
            if je.get("status")=="posted" and je["source_id"] and not je.get("reversal_of"):
                assert k not in seen or je.get("source_type") in ("manual",),("JE ganda utk sumber",k,s.log)
                seen[k]=1
if __name__=="__main__":
    t=time.time()
    try:
        run_state_machine_as_test(AR,settings=settings(max_examples=40,stateful_step_count=16,deadline=None,suppress_health_check=list(HealthCheck),database=None))
        n=run(DB.ar_receipts.count_documents({})); w=run(DB.ar_invoices.count_documents({"status":"written_off"})); print("stat: receipts",n,"writeoff",w)
        print("LULUS: tidak ada pelanggaran invarian dalam batas contoh",round(time.time()-t))
    except BaseException as e:
        print("PELANGGARAN:",type(e).__name__); print(str(e)[:2500])
    run(APP.__aexit__(None,None,None))
