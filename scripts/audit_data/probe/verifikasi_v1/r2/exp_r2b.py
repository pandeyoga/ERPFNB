"""R2 eksperimen lanjutan: smart_import (sales_transactions/sales_lines), adjustment approved-tak-terposting,
payment cancel vs mark_paid, number_series via master. DB audit_r2 (in-process). Hanya baca/tulis DB harness."""
import asyncio, sys, uuid
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "harness"))
from boot import App


def short(r, n=170):
    try:
        return f"{r.status_code} {r.text[:n]}"
    except Exception:
        return str(r)[:n]


def csv_for(outlet_name, day, receipts):
    head = "Date,Time,Receipt Number,Outlet,Sales Type,Payment Method,Gross Sales,Discounts,Refunds,Net Sales,Gratuity,Tax,Total Collected"
    rows = [head]
    for i, (rno, total) in enumerate(receipts):
        net = total / 1.1
        rows.append(f"{day},{10 + i}:15,{rno},{outlet_name},Dine In,Cash,{net:.0f},0,0,{net:.0f},0,{total - net:.0f},{total}")
    return ("imp_" + uuid.uuid4().hex[:6] + ".csv", "\n".join(rows).encode())


async def upload(client, name, data, outlet_id):
    r = await client.post("/api/imports/upload", files={"file": (name, data, "text/csv")}, data={"outlet_id": outlet_id})
    return r


async def main():
    async with App(db_name="audit_verifikasi_1", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        db = app.db
        outlets = {o["code"]: o for o in [x async for x in db.outlets.find({})]}
        CFS = outlets["CFS"]["id"]; CFSN = outlets["CFS"]["name"]
        adm = await app.client("admin@fnbgroup.id")
        fin = await app.client("finance@fnbgroup.id")
        mgr = await app.client("cfs.manager@fnbgroup.id")
        item2 = await db.items.find_one({"code": "ITM-002"})

        # ---------- S1: impor -> daily_sales -> submit -> rollback batch: detail dihapus, resmi tetap ----------
        D1 = "2026-10-05"
        n, d = csv_for(CFSN, D1, [("S1-1", 110000), ("S1-2", 220000)])
        r = await upload(adm, n, d, CFS)
        print("S1 preview", r.status_code, (r.json().get("data") or {}).get("target"), [(x["date"], x["verdict"]) for x in (r.json().get("data") or {}).get("days", [])])
        b = r.json()["data"]
        rc = await adm.post(f"/api/imports/{b['id']}/commit", json={})
        print("S1 commit", short(rc, 120))
        ds = await db.daily_sales.find_one({"outlet_id": CFS, "sales_date": D1, "deleted_at": None})
        ntx = await db.sales_transactions.count_documents({"outlet_id": CFS, "business_date": D1, "deleted_at": None})
        nln = await db.sales_lines.count_documents({"outlet_id": CFS, "business_date": D1, "deleted_at": None})
        print("S1 daily_sales", ds and (ds["status"], ds["grand_total"], ds["transaction_count"]), "| tx", ntx, "lines", nln)
        if ds:
            rs = await adm.post(f"/api/outlet/daily-sales/{ds['id']}/submit")
            print("S1 submit", short(rs, 100))
            rv = await fin.post(f"/api/outlet/daily-sales/{ds['id']}/validate")
            print("S1 validate", short(rv, 100))
            rr = await adm.post(f"/api/imports/{b['id']}/rollback", json={})
            print("S1 rollback", short(rr, 80))
            ds2 = await db.daily_sales.find_one({"id": ds["id"]})
            ntx2 = await db.sales_transactions.count_documents({"outlet_id": CFS, "business_date": D1, "deleted_at": None})
            ntx3 = await db.sales_transactions.count_documents({"outlet_id": CFS, "business_date": D1})
            print("S1 sesudah rollback: daily_sales", ds2["status"], ds2["grand_total"], ds2["transaction_count"], "je", bool(ds2.get("journal_entry_id")),
                  "| tx aktif", ntx2, "(soft-deleted total", ntx3, ")", "| import_batch.status", (await db.import_batches.find_one({"id": b["id"]}))["status"])

        # ---------- S2: dua batch tumpang-tindih di-commit bersamaan -> transaksi ganda ----------
        D2 = "2026-10-06"
        na, da = csv_for(CFSN, D2, [("S2-1", 100000), ("S2-2", 200000)])
        nb, dbb = csv_for(CFSN, D2, [("S2-1", 100000), ("S2-2", 200000), ("S2-3", 300000)])
        ra = await upload(adm, na, da, CFS); rb = await upload(adm, nb, dbb, CFS)
        ba, bb = ra.json()["data"], rb.json()["data"]
        print("S2 preview A/B verdict:", [x["verdict"] for x in ba["days"]], [x["verdict"] for x in bb["days"]])
        res = await asyncio.gather(adm.post(f"/api/imports/{ba['id']}/commit", json={}), adm.post(f"/api/imports/{bb['id']}/commit", json={}))
        print("S2 commit paralel", [x.status_code for x in res])
        rows = [t async for t in db.sales_transactions.find({"outlet_id": CFS, "business_date": D2, "deleted_at": None})]
        from collections import Counter
        cnt = Counter(t["receipt_no"] for t in rows)
        ds = await db.daily_sales.find_one({"outlet_id": CFS, "sales_date": D2, "deleted_at": None})
        print("S2 transaksi aktif", len(rows), "per nota", dict(cnt), "| daily_sales grand_total", ds and ds["grand_total"], "(benar: 600000)")
        # urutan berurutan sebagai pembanding
        D2b = "2026-10-07"
        na, da = csv_for(CFSN, D2b, [("S2b-1", 100000), ("S2b-2", 200000)])
        nb, dbb = csv_for(CFSN, D2b, [("S2b-1", 100000), ("S2b-2", 200000), ("S2b-3", 300000)])
        ra = await upload(adm, na, da, CFS); rb = await upload(adm, nb, dbb, CFS)
        ba, bb = ra.json()["data"], rb.json()["data"]
        await adm.post(f"/api/imports/{ba['id']}/commit", json={})
        await adm.post(f"/api/imports/{bb['id']}/commit", json={})
        rows = [t async for t in db.sales_transactions.find({"outlet_id": CFS, "business_date": D2b, "deleted_at": None})]
        ds = await db.daily_sales.find_one({"outlet_id": CFS, "sales_date": D2b, "deleted_at": None})
        print("S2b berurutan: transaksi aktif", len(rows), "| daily_sales", ds and ds["grand_total"], "(benar 600000)")

        # ---------- S3: hari ter-close di antara pratinjau & commit -> transaksi tersimpan, daily_sales tidak ----------
        D3 = "2026-10-08"
        n3, d3 = csv_for(CFSN, D3, [("S3-1", 100000), ("S3-2", 50000)])
        r3 = await upload(adm, n3, d3, CFS); b3 = r3.json()["data"]
        await db.daily_close_records.insert_one({"id": str(uuid.uuid4()), "outlet_id": CFS, "close_date": D3, "status": "closed", "deleted_at": None})
        rc = await adm.post(f"/api/imports/{b3['id']}/commit", json={})
        j = rc.json()
        print("S3 commit", rc.status_code, "hari:", [(x.get("status"), (x.get("error") or "")[:70]) for x in (j.get("data") or {}).get("result", {}).get("days", [])])
        ntx = await db.sales_transactions.count_documents({"outlet_id": CFS, "business_date": D3, "deleted_at": None})
        ds = await db.daily_sales.find_one({"outlet_id": CFS, "sales_date": D3, "deleted_at": None})
        print("S3 transaksi tersimpan", ntx, "| daily_sales", ds, "| batch.status", (await db.import_batches.find_one({"id": b3["id"]}))["status"])
        n3b, d3b = csv_for(CFSN, D3, [("S3-1", 100000), ("S3-2", 50000)])
        # file sama isinya (nota sama) tapi hash beda -> semua 'sudah diimpor'
        r3b = await upload(adm, n3b, d3b + b"\n", CFS); b3b = r3b.json()["data"]
        print("S3 impor ulang file serupa: verdict", [x["verdict"] for x in b3b["days"]], "dup", b3b.get("duplicates"))

        # ---------- X5b: adjustment disetujui lengkap tetapi gagal posting ----------
        cnt0 = await db.inventory_movements.count_documents({})
        r = await adm.post("/api/inventory/adjustments", json={"outlet_id": CFS, "reason": "buang", "lines": [
            {"item_id": item2["id"], "item_name": item2["name"], "qty_delta": -999999, "unit": "kg", "unit_cost": 0}]})
        print("X5b create", short(r, 60))
        adj = r.json()["data"]
        ra = await fin.post(f"/api/inventory/adjustments/{adj['id']}/approve", json={})
        print("X5b approve (tier 1, 1 langkah) ->", short(ra, 260))
        a = await db.adjustments.find_one({"id": adj["id"]})
        print("X5b DB: status", a["status"], "| journal_entry_id", a.get("journal_entry_id"), "| movements", await db.inventory_movements.count_documents({"ref_id": adj["id"]}), "| approved_at", bool(a.get("approved_at")))
        ra2 = await fin.post(f"/api/inventory/adjustments/{adj['id']}/approve", json={})
        print("X5b approve ulang ->", short(ra2, 160))
        rl = await fin.get("/api/inventory/adjustments", params={"status": "approved"})
        print("X5b muncul di daftar 'approved':", adj["id"] in rl.text)

        # ---------- X9: cancel_payment saat 'paying' (mark_paid sedang jalan) ----------
        from auditpaths import BACKEND; sys.path.insert(0, str(BACKEND))
        from services import payment_service, journal_service
        gl = await db.chart_of_accounts.find_one({"is_postable": True, "type": "expense", "deleted_at": None}) or await db.chart_of_accounts.find_one({"is_postable": True, "deleted_at": None})
        ba_ = await db.bank_accounts.find_one({"gl_account_id": {"$ne": None}, "deleted_at": None})
        r = await fin.post("/api/finance/payments", json={"payee_type": "other", "payee_text": "Uji R2", "amount": 100000, "description": "uji cancel race",
                                                         "gl_debit_id": gl["id"], "bank_account_id": ba_["id"]})
        pay = r.json()["data"]
        await fin.post(f"/api/finance/payments/{pay['id']}/submit")
        pm = await db.payment_requests.find_one({"id": pay["id"]})
        print("X9 setelah submit:", pm["status"])
        for who in (adm,):
            rr = await who.post(f"/api/finance/payments/{pay['id']}/approve", json={})
        pm = await db.payment_requests.find_one({"id": pay["id"]})
        print("X9 setelah approve:", pm["status"])
        if pm["status"] == "approved":
            orig = journal_service._post_journal

            async def slow(*a, **k):
                await asyncio.sleep(0.3)
                return await orig(*a, **k)
            journal_service._post_journal = slow
            try:
                t1 = asyncio.create_task(fin.post(f"/api/finance/payments/{pay['id']}/mark-paid", json={}))
                await asyncio.sleep(0.1)
                st_mid = (await db.payment_requests.find_one({"id": pay["id"]}))["status"]
                t2 = asyncio.create_task(fin.post(f"/api/finance/payments/{pay['id']}/cancel", json={"reason": "batal saat jalan"}))
                r1, r2 = await asyncio.gather(t1, t2)
            finally:
                journal_service._post_journal = orig
            pm = await db.payment_requests.find_one({"id": pay["id"]})
            n_je = await db.journal_entries.count_documents({"source_type": "payment_request", "source_id": pay["id"], "deleted_at": None})
            print("X9 status tengah:", st_mid, "| mark-paid", r1.status_code, "| cancel", r2.status_code, "| akhir:", pm["status"], "| cancelled_by terisi:", bool(pm.get("cancelled_by")), "| JE", n_je)

        # ---------- X10: number_series lewat master generik ----------
        rl = await adm.get("/api/master/number-series")
        items = (rl.json().get("data") or {})
        items = items.get("items") if isinstance(items, dict) else items
        pr = next((x for x in items if x.get("code") == "PR"), None) if items else None
        print("X10 number-series via master:", rl.status_code, "| PR current_value", pr and pr.get("current_value"))
        if pr:
            ru = await adm.put(f"/api/master/number-series/{pr['id']}", json={**{k: v for k, v in pr.items() if k not in ("_id",)}, "current_value": 3})
            print("X10 PUT current_value=3 ->", short(ru, 100))
            from utils.number_series import next_doc_no
            print("X10 nomor berikut:", await next_doc_no("PR"), "| sudah ada PR-2612-0003?", bool(await db.purchase_requests.find_one({"doc_no": "PR-2612-0003"})))


if __name__ == "__main__":
    asyncio.run(main())
