import asyncio, sys
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "harness"))
from boot import App
async def main():
    async with App(db_name="audit_r2p", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        db=app.db
        for o in [x async for x in db.outlets.find({"deleted_at":None})][:9]:
            ds=[d["sales_date"] async for d in db.daily_sales.find({"outlet_id":o["id"],"deleted_at":None},{"sales_date":1})]
            print(o["code"], len(ds), min(ds) if ds else None, max(ds) if ds else None)
        print([ (p["period"],p["status"]) async for p in db.accounting_periods.find({}).sort("period",-1).limit(6)])
        print(await db.sales_transactions.count_documents({}), await db.daily_close_records.count_documents({}))
asyncio.run(main())
