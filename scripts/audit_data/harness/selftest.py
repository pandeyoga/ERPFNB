import asyncio, sys, time
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from boot import App
async def main():
    t = time.time()
    async with App(db_name="audit_selftest", seed="snapshot") as app:
        print("boot", round(time.time()-t, 1), "s")
        c = await app.client("finance@fnbgroup.id")
        r = await c.get("/api/auth/me"); print("me", r.status_code)
        o = await app.client("cfs.manager@fnbgroup.id")
        r = await o.get("/api/auth/me"); print("outlet me", r.status_code)
        # interleave check: two coroutines doing find->insert
        coll = app.db.audit_probe if False else app.db["journal_entries"]
        order = []
        async def w(i):
            await app.db.users.find_one({}); order.append(i); await app.db.users.find_one({}); order.append(i)
        await asyncio.gather(w(1), w(2))
        print("interleave order", order)
        print("colls", len(await app.db.list_collection_names()))
asyncio.run(main())
