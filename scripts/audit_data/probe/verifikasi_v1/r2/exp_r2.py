"""R2 eksperimen relasi & siklus hidup (in-process, mongomock, DB audit_r2). Jalankan:
  venv/bin/python exp_r2.py  
Hanya DB harness; tidak ada rahasia dicetak. Tiap eksperimen mencetak baris 'X<n> ...'."""
import asyncio, sys, uuid, json, traceback
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "harness"))
from boot import App


def short(r, n=170):
    try:
        return f"{r.status_code} {r.text[:n]}"
    except Exception:
        return str(r)[:n]


async def main():
    async with App(db_name="audit_verifikasi_1", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        db = app.db
        outlets = {o["code"]: o["id"] async for o in db.outlets.find({})}
        CFS = outlets["CFS"]
        vendor = await db.vendors.find_one({"deleted_at": None})
        item = await db.items.find_one({"code": "ITM-001"})
        item2 = await db.items.find_one({"code": "ITM-002"})
        proc = await app.client("procurement@fnbgroup.id")
        adm = await app.client("admin@fnbgroup.id")
        fin = await app.client("finance@fnbgroup.id")
        mgr = await app.client("cfs.manager@fnbgroup.id")

        def line(it, qty=2, cost=10000):
            return {"item_id": it["id"], "item_name": it["name"], "qty": qty, "unit": it.get("unit_default") or "kg",
                    "unit_cost": cost, "est_cost": cost}

        # ---------- X1: referensi tak dicek saat tulis (PO) ----------
        r = await proc.post("/api/procurement/pos", json={
            "vendor_id": "ghost-vendor", "outlet_id": "ghost-outlet",
            "lines": [{"item_id": "ghost-item", "item_name": "Hantu", "qty": 1, "unit": "pcs", "unit_cost": 1000}]})
        print("X1 PO vendor/outlet/item fiktif ->", short(r, 120))
        r = await mgr.post("/api/procurement/prs", json={"outlet_id": CFS, "lines": [
            {"item_id": "ghost-item", "item_name": "Hantu", "qty": 1, "unit": "pcs", "est_cost": 1000}]})
        print("X1b PR outlet/item fiktif ->", short(r, 120))

        # ---------- X2: PR -> PO -> cancel: PR tetap 'converted' ----------
        r = await mgr.post("/api/procurement/prs", json={"outlet_id": CFS, "lines": [line(item)]})
        pr = r.json()["data"]; print("X2 PR dibuat", pr["status"], pr["doc_no"])
        ra = await adm.post(f"/api/procurement/prs/{pr['id']}/approve", json={})
        print("X2 approve PR", short(ra, 100))
        prs = await db.purchase_requests.find_one({"id": pr["id"]})
        print("X2 PR status setelah approve:", prs["status"])
        r = await proc.post("/api/procurement/pos", json={"vendor_id": vendor["id"], "outlet_id": CFS, "pr_ids": [pr["id"]],
                                                          "lines": [line(item)]})
        po = r.json()["data"]; print("X2 PO dibuat", po["status"], po["doc_no"])
        print("X2 PR status setelah jadi PO:", (await db.purchase_requests.find_one({"id": pr["id"]}))["status"])
        rc = await adm.post(f"/api/procurement/pos/{po['id']}/cancel", json={"reason": "salah vendor"})
        print("X2 cancel PO", short(rc, 100))
        print("X2 PR status setelah PO cancel:", (await db.purchase_requests.find_one({"id": pr["id"]}))["status"],
              "| converted_to_po_ids:", (await db.purchase_requests.find_one({"id": pr["id"]}))["converted_to_po_ids"])
        r = await proc.post("/api/procurement/pos", json={"vendor_id": vendor["id"], "outlet_id": CFS, "pr_ids": [pr["id"]],
                                                          "lines": [line(item)]})
        print("X2 buat PO lagi dari PR yang sama ->", short(r, 160))

        # ---------- X3: PR draft jalan buntu ----------
        r = await mgr.post("/api/procurement/prs", json={"outlet_id": CFS, "status": "draft", "lines": [line(item)]})
        d = r.json()["data"]; print("X3 PR draft", d["status"])
        r = await adm.post(f"/api/procurement/prs/{d['id']}/approve", json={})
        print("X3 approve draft ->", short(r, 120))
        r = await mgr.post(f"/api/procurement/prs/{d['id']}/submit", json={})
        print("X3 submit draft ->", short(r, 80))
        r = await mgr.put(f"/api/procurement/prs/{d['id']}", json={"status": "submitted"})
        print("X3 PUT PR ->", short(r, 80))

        # ---------- X4: PO partial lalu cancel (GR sudah posted) ----------
        r = await proc.post("/api/procurement/pos", json={"vendor_id": vendor["id"], "outlet_id": CFS,
                                                          "lines": [line(item, 10), line(item2, 10)]})
        po2 = r.json()["data"]
        rs = await adm.post(f"/api/procurement/pos/{po2['id']}/send")
        print("X4 send PO", short(rs, 140))
        if rs.status_code != 200:
            await adm.post(f"/api/procurement/pos/{po2['id']}/submit")
            for who in (fin, adm):
                ap = await who.post(f"/api/procurement/pos/{po2['id']}/approve", json={})
                print("X4 approve PO", short(ap, 100))
                if ap.status_code == 200:
                    break
            rs = await adm.post(f"/api/procurement/pos/{po2['id']}/send")
            print("X4 send PO(2)", short(rs, 140))
        gr = await adm.post("/api/procurement/grs", json={
            "po_id": po2["id"], "vendor_id": vendor["id"], "outlet_id": CFS, "invoice_no": "INV-X4-" + uuid.uuid4().hex[:5],
            "lines": [{"po_line_index": 0, "item_id": item["id"], "item_name": item["name"], "qty_received": 4, "unit": line(item)["unit"]}]})
        print("X4 GR parsial", short(gr, 140))
        rc = await adm.post(f"/api/procurement/pos/{po2['id']}/cancel", json={"reason": "supplier batal"})
        print("X4 cancel PO 'partial' ->", short(rc, 100))
        p2 = await db.purchase_orders.find_one({"id": po2["id"]})
        grd = await db.goods_receipts.find_one({"po_id": po2["id"]})
        ap = await db.ap_ledgers.find_one({"gr_id": grd["id"]}) if grd else None
        print("X4 PO.status", p2["status"], "| GR.status", grd and grd["status"], "| AP.status/balance", ap and (ap["status"], ap["balance"]))
        gr2 = await adm.post("/api/procurement/grs", json={
            "po_id": po2["id"], "vendor_id": vendor["id"], "outlet_id": CFS, "invoice_no": "INV-X4b-" + uuid.uuid4().hex[:5],
            "lines": [{"po_line_index": 0, "item_id": item["id"], "item_name": item["name"], "qty_received": 1, "unit": line(item)["unit"]}]})
        print("X4 GR setelah PO cancel ->", short(gr2, 120))
        for m, p in (("DELETE", f"/api/procurement/grs/{grd['id']}"), ("POST", f"/api/procurement/grs/{grd['id']}/void"),
                     ("POST", f"/api/procurement/grs/{grd['id']}/cancel")):
            rr = await adm.request(m, p)
            print("X4 GR", m, p.rsplit("/", 1)[-1][:6], "->", rr.status_code)

        # ---------- X5: adjustment 'approved' tetapi tidak terposting ----------
        r = await adm.post("/api/inventory/adjustments", json={
            "outlet_id": CFS, "reason": "buang", "lines": [
                {"item_id": item2["id"], "item_name": item2["name"], "qty_delta": -999999, "unit": "kg", "unit_cost": 1000}]})
        print("X5 create adjustment turun 999999 ->", short(r, 100))
        if r.status_code == 200:
            adj = r.json()["data"]
            ra = await fin.post(f"/api/inventory/adjustments/{adj['id']}/approve", json={})
            print("X5 approve ->", short(ra, 140))
            a = await db.adjustments.find_one({"id": adj["id"]})
            n_mv = await db.inventory_movements.count_documents({"ref_type": "adjustment", "ref_id": adj["id"]})
            print("X5 DB status:", a["status"], "| approval_chain:", len(a.get("approval_chain") or []), "| journal_entry_id:", a.get("journal_entry_id"), "| movements:", n_mv)
            ra2 = await fin.post(f"/api/inventory/adjustments/{adj['id']}/approve", json={})
            print("X5 approve ulang ->", short(ra2, 120))
            ra3 = await adm.post(f"/api/inventory/adjustments/{adj['id']}/reject", json={"reason": "x"})
            print("X5 reject setelah approved ->", short(ra3, 120))

        # ---------- X6: AR invoice: status 'credited', tak ada cancel/void ----------
        cust = await db.ar_customers.find_one({"deleted_at": None})
        r = await fin.post("/api/ar/invoices", json={"customer_id": cust["id"] if cust else None, "customer_name": "Uji R2",
                                                    "lines": [{"description": "x", "qty": 1, "unit_price": 100000}], "auto_post": True})
        print("X6 invoice", short(r, 90))
        inv = r.json()["data"]
        rc = await fin.post("/api/finance/credit-notes", json={"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 100000,
                                                              "reason": "retur", "settlement": "offset", "date": "2026-12-11"})
        print("X6 CN", short(rc, 140))
        if rc.status_code == 200:
            cn = rc.json()["data"]
            await fin.post(f"/api/finance/credit-notes/{cn['id']}/submit")
            rap = await adm.post(f"/api/finance/credit-notes/{cn['id']}/approve", json={})
            print("X6 approve CN", short(rap, 120))
            i2 = await db.ar_invoices.find_one({"id": inv["id"]})
            print("X6 invoice.status sesudah CN penuh:", i2["status"], "outstanding", i2["outstanding"])
            lst = await fin.get("/api/ar/invoices", params={"status": "credited"})
            print("X6 filter status=credited ->", short(lst, 60))
            rr = await fin.post(f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": 1000})
            print("X6 receipt ->", short(rr, 120))
            rv = await adm.post(f"/api/finance/credit-notes/{cn['id']}/void", json={"reason": "salah"})
            print("X6 void CN ->", short(rv, 80), "| invoice.status:", (await db.ar_invoices.find_one({"id": inv["id"]}))["status"],
                  "outstanding", (await db.ar_invoices.find_one({"id": inv["id"]}))["outstanding"])
        for m, p in (("DELETE", f"/api/ar/invoices/{inv['id']}"), ("POST", f"/api/ar/invoices/{inv['id']}/cancel"),
                     ("POST", f"/api/ar/invoices/{inv['id']}/void")):
            rr = await fin.request(m, p)
            print("X6 AR", m, p.rsplit("/", 1)[-1][:8], "->", rr.status_code)

        # ---------- X7: kunci/ketelitian: leave quota vs awaiting_approval ----------
        from services import leave_service  # noqa
        emp = await db.employees.find_one({"deleted_at": None})
        yr = "2026"
        await db.leave_requests.insert_one({"id": "lv-x7", "employee_id": emp["id"], "leave_type": "annual", "status": "awaiting_approval",
                                            "days_count": 12, "start_date": f"{yr}-03-01", "end_date": f"{yr}-03-12", "deleted_at": None})
        used = await leave_service._used_leave_days(db, emp["id"], "annual", yr)
        print("X7 hari terpakai (kuota) dengan 12 hari berstatus awaiting_approval:", used)
        await db.leave_requests.update_one({"id": "lv-x7"}, {"$set": {"status": "submitted"}})
        print("X7 bila 'submitted':", await leave_service._used_leave_days(db, emp["id"], "annual", yr))
        await db.leave_requests.delete_one({"id": "lv-x7"})

        # ---------- X8: number_series konkurensi ----------
        from utils.number_series import next_doc_no
        res = await asyncio.gather(*[next_doc_no("PR") for _ in range(60)])
        print("X8 60 nomor PR paralel: unik =", len(set(res)) == 60, "| contoh", res[:2])
        cfg = await db.number_series.find_one({"code": "PR"})
        print("X8 seri PR format:", cfg.get("format"), "reset:", cfg.get("reset"), "reset_key:", cfg.get("reset_key"))
        # format tanpa token {0000}
        await db.number_series.insert_one({"id": "ns-x", "code": "ZZ", "format": "ZZ-{YY}", "padding": 4, "current_value": 0, "reset": "never"})
        zz = await asyncio.gather(*[next_doc_no("ZZ") for _ in range(3)])
        print("X8b format tanpa {0000} -> nomor:", zz)
        await db.number_series.insert_one({"id": "ns-y", "code": "ZY", "format": "ZY-{00000}", "padding": 5, "current_value": 0, "reset": "never"})
        print("X8c token {00000} ->", await next_doc_no("ZY"))


if __name__ == "__main__":
    asyncio.run(main())
