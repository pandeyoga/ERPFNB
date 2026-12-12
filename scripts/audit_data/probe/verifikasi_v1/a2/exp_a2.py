"""Eksperimen A2 (in-process, mongomock, DB audit_a2). Jalankan: venv/bin/python exp_a2.py
Tidak mencetak rahasia. Setiap eksperimen mencetak baris 'E<n> ...' dengan hasil ringkas."""
import asyncio, io, sys, uuid
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "harness"))
from boot import App

TEST_PW = "Audit-A2-test-only-1"  # kata sandi uji buatan sendiri untuk user sintetis, bukan rahasia aplikasi

async def mk_user(app, email, role_code, outlet_ids):
    from auditpaths import BACKEND; sys.path.insert(0, str(BACKEND))
    from core.security import hash_password
    role = await app.db.roles.find_one({"code": role_code})
    tmpl = await app.db.users.find_one({"email": "cfs.manager@fnbgroup.id"})
    doc = {k: v for k, v in tmpl.items() if k != "_id"}
    doc.update({"id": str(uuid.uuid4()), "email": email, "full_name": email.split("@")[0],
                "role_ids": [role["id"]], "outlet_ids": outlet_ids, "password_hash": hash_password(TEST_PW)})
    for k in ("hashed_password", "password"):
        if k in tmpl:
            doc[k] = hash_password(TEST_PW)
    await app.db.users.insert_one(doc)
    return await app.client(email, TEST_PW)

async def main():
    async with App(db_name="audit_verifikasi_1", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        db = app.db
        outlets = {o["code"]: o["id"] async for o in db.outlets.find({})}
        CFS, RST = outlets["CFS"], outlets["RST"]
        petty = await db.payment_methods.find_one({"code": "PETTY"})
        exp = await db.chart_of_accounts.find_one({"type": "expense", "is_postable": True, "deleted_at": None}) \
            or await db.chart_of_accounts.find_one({"account_type": "expense"})
        item = await db.items.find_one({"code": "ITM-001"})
        item2 = await db.items.find_one({"code": "ITM-002"})
        mgr = await app.client("cfs.manager@fnbgroup.id")
        fin = await app.client("finance@fnbgroup.id")
        fin2 = await app.client("finance@fnbgroup.id")
        proc = await app.client("procurement@fnbgroup.id")
        proc2 = await app.client("procurement@fnbgroup.id")
        adm = await app.client("admin@fnbgroup.id")

        # ---------- E1: approve urgent purchase 2x bersamaan ----------
        bal0 = (await mgr.get(f"/api/outlet/petty-cash/balance", params={"outlet_id": CFS})).json()
        r = await mgr.post("/api/outlet/urgent-purchases", json={
            "outlet_id": CFS, "purchase_date": "2026-12-11", "payment_method_id": petty["id"],
            "vendor_text": "Warung", "items": [{"name": "Gas LPG", "qty": 1, "total": 50000,
                                                 "gl_account_id": exp["id"] if exp else None}]})
        print("E1 create", r.status_code, r.text[:160] if r.status_code != 200 else "")
        if r.status_code == 200:
            up = r.json()["data"]
            rs = await asyncio.gather(fin.post(f"/api/outlet/urgent-purchases/{up['id']}/approve"),
                                      fin2.post(f"/api/outlet/urgent-purchases/{up['id']}/approve"))
            n_pc = await db.petty_cash_transactions.count_documents({"ref_type": "urgent_purchase", "ref_id": up["id"]})
            n_je = await db.journal_entries.count_documents({"source_type": "urgent_purchase", "source_id": up["id"]})
            bal1 = (await mgr.get(f"/api/outlet/petty-cash/balance", params={"outlet_id": CFS})).json()
            print("E1 approve status", [x.status_code for x in rs], [x.text[:140] for x in rs if x.status_code!=200], "exp_coa", bool(exp), "petty_cash_rows", n_pc, "journal_entries", n_je,
                  "saldo_sebelum", bal0.get("data", {}).get("balance"), "saldo_sesudah", bal1.get("data", {}).get("balance"))
            # E1b: negative total accepted?
            r = await mgr.post("/api/outlet/urgent-purchases", json={
                "outlet_id": CFS, "purchase_date": "2026-12-11", "payment_method_id": petty["id"],
                "items": [{"name": "Refund?", "total": -75000, "gl_account_id": exp["id"] if exp else None}]})
            print("E1b total negatif ->", r.status_code, (r.json().get("data") or {}).get("total") if r.status_code == 200 else r.text[:120])
            r = await mgr.post("/api/outlet/urgent-purchases", json={"outlet_id": CFS, "items": [{"name": "x", "total": 1}]})
            print("E1c tanpa purchase_date ->", r.status_code)

        # ---------- E2: approve adjustment 2x bersamaan (double-click approver) ----------
        r = await adm.post("/api/inventory/adjustments", json={
            "outlet_id": CFS, "reason": "found", "lines": [
                {"item_id": item2["id"], "item_name": item2["name"], "qty_delta": 2, "unit": "kg", "unit_cost": 10000}]})
        print("E2 create", r.status_code, r.text[:160] if r.status_code != 200 else "")
        if r.status_code == 200:
            adj = r.json()["data"]
            rs = await asyncio.gather(fin.post(f"/api/inventory/adjustments/{adj['id']}/approve", json={}),
                                      fin2.post(f"/api/inventory/adjustments/{adj['id']}/approve", json={}))
            n_mv = await db.inventory_movements.count_documents({"ref_type": "adjustment", "ref_id": adj["id"]})
            n_je = await db.journal_entries.count_documents({"source_type": "adjustment", "source_id": adj["id"]})
            print("E2 approve status", [x.status_code for x in rs], "movements", n_mv, "(baris=1)", "journal_entries", n_je)

        # ---------- E3: unit tampil 'pcs' + nilai stok last-cost dimanipulasi adjustment ----------
        r = await mgr.get("/api/inventory/balance", params={"outlet_id": CFS, "item_id": item["id"]})
        rows = r.json().get("data") or []
        row = next((x for x in rows if x.get("item_id") == item["id"]), None)
        print("E3 unit_default master =", item.get("unit_default"), "| unit di /balance =", row and row.get("unit"),
              "| qty", row and row.get("qty"), "| nilai", row and row.get("value", row.get("total_value") if row else None))
        before = row and (row.get("value") or row.get("total_value") or row.get("stock_value"))
        r = await adm.post("/api/inventory/adjustments", json={
            "outlet_id": CFS, "reason": "koreksi kecil", "lines": [
                {"item_id": item["id"], "item_name": item["name"], "qty_delta": 0.01, "unit": "kg", "unit_cost": 1}]})
        if r.status_code == 200:
            adj = r.json()["data"]
            ra = await fin.post(f"/api/inventory/adjustments/{adj['id']}/approve", json={})
            r = await mgr.get("/api/inventory/balance", params={"outlet_id": CFS, "item_id": item["id"]})
            row2 = next((x for x in (r.json().get("data") or []) if x.get("item_id") == item["id"]), None)
            print("E3 adj approve", ra.status_code, "total_value adj", adj.get("total_value"),
                  "| nilai stok sebelum", before, "sesudah", row2 and (row2.get("value") or row2.get("total_value") or row2.get("stock_value")),
                  "| last_unit_cost", row2 and row2.get("last_unit_cost"), "| keys", sorted((row2 or {}).keys()))

        # ---------- E4: create PO 2x bersamaan dari PR yang sama ----------
        pr = await db.purchase_requests.find_one({"status": "approved", "deleted_at": None})
        vend = await db.vendors.find_one({"deleted_at": None})
        if pr and vend:
            body = {"vendor_id": vend["id"], "outlet_id": pr.get("outlet_id"), "pr_ids": [pr["id"]],
                    "lines": [{"item_id": item["id"], "item_name": item["name"], "qty": 1, "unit": "kg", "unit_cost": 1000}]}
            rs = await asyncio.gather(proc.post("/api/procurement/pos", json=body), proc2.post("/api/procurement/pos", json=body))
            n_po = await db.purchase_orders.count_documents({"pr_ids": pr["id"]})
            print("E4 create_po status", [x.status_code for x in rs], "PO yang memuat PR ini", n_po)
        else:
            print("E4 skip: tidak ada PR approved/vendor", bool(pr), bool(vend))

        # ---------- E5: ekspor PR/PO oleh outlet manager 1 outlet ----------
        import openpyxl
        for path in ("/api/procurement/prs/export/xlsx", "/api/procurement/pos/export/xlsx"):
            r = await mgr.get(path)
            info = r.status_code
            if r.status_code == 200 and r.content[:2] == b"PK":
                wb = openpyxl.load_workbook(io.BytesIO(r.content), read_only=True)
                ws = wb.worksheets[0]
                vals = [[str(c) if c is not None else "" for c in row] for row in ws.iter_rows(values_only=True)]
                hdr_i = next((i for i, rr in enumerate(vals) if any("outlet" in c.lower() for c in rr)), 0)
                hdr = vals[hdr_i]
                oc = next((i for i, c in enumerate(hdr) if "outlet" in c.lower()), None)
                outs = sorted({rr[oc] for rr in vals[hdr_i + 1:] if oc is not None and len(rr) > oc and rr[oc]})
                info = f"200 baris={len(vals) - hdr_i - 1} outlet_unik={outs[:10]}"
            print("E5", path, "->", info)
        n_all = await db.purchase_requests.count_documents({"deleted_at": None})
        n_cfs = await db.purchase_requests.count_documents({"deleted_at": None, "outlet_id": CFS})
        print("E5 PR total DB", n_all, "PR milik CFS", n_cfs)

        # ---------- E6: inventory staff 1-outlet menulis untuk outlet lain ----------
        st = await mk_user(app, "audit.invstaff@fnbgroup.id", "INVENTORY_STAFF", [CFS])
        r = await st.post("/api/inventory/transfers", json={"from_outlet_id": RST, "to_outlet_id": CFS,
                         "lines": [{"item_id": item["id"], "item_name": item["name"], "qty": 1, "unit": "kg"}]})
        print("E6 transfer RST->CFS oleh staff CFS ->", r.status_code, r.text[:120] if r.status_code != 200 else "")
        if r.status_code == 200:
            t = r.json()["data"]
            r2 = await st.post(f"/api/inventory/transfers/{t['id']}/send", json={})
            print("E6 send dari RST oleh staff CFS ->", r2.status_code, r2.text[:120] if r2.status_code != 200 else "")
        r = await st.post("/api/inventory/adjustments", json={"outlet_id": RST, "reason": "x", "lines": [
            {"item_id": item["id"], "qty_delta": -1, "unit_cost": 1}]})
        print("E6 adjustment outlet RST oleh staff CFS ->", r.status_code)
        r = await st.post("/api/inventory/opname/start", json={"outlet_id": RST})
        print("E6 opname start outlet RST oleh staff CFS ->", r.status_code)
        r = await st.get("/api/inventory/balance", params={"outlet_id": RST})
        print("E6 kontrol: GET balance RST oleh staff CFS ->", r.status_code)

        # ---------- E7: opname qty negatif ----------
        r = await adm.post("/api/inventory/opname/start", json={"outlet_id": CFS})
        if r.status_code == 200:
            o = r.json()["data"]
            ln = (o.get("lines") or [{}])[0]
            r2 = await adm.patch(f"/api/inventory/opname/{o["id"]}/lines", json={"lines": [{"item_id": ln.get("item_id"), "counted_qty": -5}]})
            if r2.status_code == 405:
                r2 = await adm.patch(f"/api/inventory/opname/{o['id']}/lines", json={"lines": [{"item_id": ln.get("item_id"), "counted_qty": -5}]})
            print("E7 counted_qty=-5 ->", r2.status_code, r2.text[:160] if r2.status_code != 200 else "diterima",
                  "| unit baris opname", ln.get("unit"), "unit_default", (await db.items.find_one({"id": ln.get("item_id")}) or {}).get("unit_default"))
        else:
            print("E7 start gagal", r.status_code, r.text[:160])

asyncio.run(main())
