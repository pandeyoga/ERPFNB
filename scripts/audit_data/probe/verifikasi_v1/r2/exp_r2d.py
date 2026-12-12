"""R2: reverse_journal paralel; keunikan reversal; JE manual lalu reversal ganda. DB audit_r2d."""
import asyncio, sys
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "harness"))
from boot import App
def short(r,n=150): return f"{r.status_code} {r.text[:n]}"
async def main():
    async with App(db_name="audit_verifikasi_1", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        db=app.db
        fin=await app.client("finance@fnbgroup.id"); fin2=await app.client("finance@fnbgroup.id"); adm=await app.client("admin@fnbgroup.id")
        accs=[a async for a in db.chart_of_accounts.find({"is_postable":True,"deleted_at":None,"active":{"$ne":False}}).limit(2)]
        r=await fin.post("/api/finance/journals/manual", json={"entry_date":"2026-12-10","description":"uji reversal paralel","lines":[
            {"coa_id":accs[0]["id"],"dr":1000,"cr":0},{"coa_id":accs[1]["id"],"dr":0,"cr":1000}]})
        print("D1 JE manual", short(r,100))
        je=r.json()["data"]
        rs=await asyncio.gather(fin.post(f"/api/finance/journals/{je['id']}/reverse", json={"reason":"x"}), fin2.post(f"/api/finance/journals/{je['id']}/reverse", json={"reason":"x"}))
        print("D1 reverse paralel:", [(x.status_code, x.text[:90]) for x in rs])
        n=await db.journal_entries.count_documents({"source_type":"reversal","source_id":je["id"]})
        print("D1 jumlah JE pembalik untuk 1 JE:", n)
        # status JE asli
        o=await db.journal_entries.find_one({"id":je["id"]})
        print("D1 JE asli: status", o["status"], "| reversed", o.get("reversed"))
        # dua JE manual terhapus lunak oleh 'void' tetap terhitung di laporan? neraca saldo include status?
        print("D1 trial: JE status nilai di DB:", sorted({d["status"] async for d in db.journal_entries.find({}, {"status":1})}))
asyncio.run(main())
