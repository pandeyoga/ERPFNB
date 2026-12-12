"""R2: hapus master (soft-delete) yang masih direferensi -> tidak ada RESTRICT. DB audit_r2 (in-process)."""
import asyncio, sys, uuid
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "harness"))
from boot import App

def short(r, n=150):
    return f"{r.status_code} {r.text[:n]}"

async def main():
    async with App(db_name="audit_verifikasi_1", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        db = app.db
        adm = await app.client("admin@fnbgroup.id")
        fin = await app.client("finance@fnbgroup.id")
        # vendor dengan AP terbuka
        ap = await db.ap_ledgers.find_one({"status": {"$in": ["open", "partial"]}, "balance": {"$gt": 0}, "deleted_at": None})
        v = await db.vendors.find_one({"id": ap["vendor_id"]})
        r = await adm.delete(f"/api/master/vendors/{v['id']}")
        print("C1 hapus vendor dengan AP terbuka (saldo", ap["balance"], ") ->", short(r, 60))
        r = await fin.get("/api/ap/ledger") if False else None
        # bagaimana AP aging memperlakukan vendor terhapus?
        # bank account dipakai
        pm = await db.payment_methods.find_one({"bank_account_id": {"$ne": None}, "deleted_at": None})
        ba = await db.bank_accounts.find_one({"deleted_at": None, "gl_account_id": {"$ne": None}})
        n_ref = await db.payment_methods.count_documents({"bank_account_id": ba["id"], "deleted_at": None})
        r = await adm.delete(f"/api/master/bank-accounts/{ba['id']}")
        print("C2 hapus bank account (dirujuk", n_ref, "payment_method) ->", short(r, 60))
        # item dengan stok
        mv = await db.inventory_movements.aggregate([{"$match": {"deleted_at": None}}, {"$group": {"_id": "$item_id", "q": {"$sum": "$qty"}}}, {"$match": {"q": {"$gt": 0}}}, {"$limit": 1}]).to_list(1)
        it = mv[0]
        r = await adm.delete(f"/api/master/items/{it['_id']}")
        print("C3 hapus item dengan stok", it["q"], "->", short(r, 60))
        # employee dengan kasbon repaying / salary master
        adv = await db.employee_advances.find_one({"status": "repaying", "deleted_at": None}) or await db.employee_advances.find_one({"deleted_at": None})
        if adv:
            r = await adm.delete(f"/api/master/employees/{adv['employee_id']}")
            print("C4 hapus karyawan dengan kasbon", adv["status"], "->", short(r, 60))
        emp = await db.employees.find_one({"deleted_at": None})
        sm = await db.salary_masters.find_one({"employee_id": emp["id"], "deleted_at": None})
        r = await adm.delete(f"/api/master/employees/{emp['id']}")
        print("C5 hapus karyawan dengan salary master ->", short(r, 60), "| salary_master yatim:", bool(await db.salary_masters.find_one({"employee_id": emp["id"], "deleted_at": None})))
        # outlet dengan stok & user
        o = await db.outlets.find_one({"code": "BKY"})
        nu = await db.users.count_documents({"outlet_ids": o["id"]})
        r = await adm.delete(f"/api/master/outlets/{o['id']}")
        print("C6 hapus outlet BKY (dirujuk user", nu, ", gerakan stok", await db.inventory_movements.count_documents({"outlet_id": o["id"]}), ") ->", short(r, 60))
        # payment_method dipakai daily_sales
        pmx = await db.payment_methods.find_one({"code": "QRIS", "deleted_at": None}) or await db.payment_methods.find_one({"deleted_at": None})
        r = await adm.delete(f"/api/master/payment-methods/{pmx['id']}")
        print("C7 hapus payment method", pmx.get("code"), "->", short(r, 60))
        # akibat di jalur tulis: post GR ke vendor terhapus, daily sales validate dgn PM terhapus
        gr = await adm.post("/api/procurement/grs", json={"vendor_id": v["id"], "outlet_id": o["id"], "lines": [{"item_id": it["_id"], "item_name": "x", "qty_received": 1, "unit": "kg", "unit_cost": 1}]})
        print("C8 GR ke vendor terhapus ->", short(gr, 110))
        # akibat: pembayaran ke vendor terhapus yang punya AP: create_payment dengan gr_id
        gl = await db.chart_of_accounts.find_one({"is_postable": True, "deleted_at": None})
        pr = await fin.post("/api/finance/payments", json={"payee_type": "vendor", "payee_id": v["id"], "amount": 1000, "description": "uji", "gl_debit_id": gl["id"], "bank_account_id": ba["id"], "gr_id": ap.get("gr_id")})
        print("C9 buat payment ke vendor terhapus + bank terhapus ->", short(pr, 120))

asyncio.run(main())
