"""R4 kelompok 1 (lanjutan) — klik ganda oleh PENGGUNA YANG SAMA (dua sesi/tab), kontrol yang diharapkan bekerja,
serta balapan lintas-aksi (receipt ∥ write-off, SC ganda → posting ganda, reservasi kapasitas, impor file sama 2x).

Pemakaian: AUDIT_WORKDIR=$AUDIT_WORK_DIR/work_k2 python nh1b_konkurensi_lanjut.py  (hasil → out/nh1b_konkurensi_lanjut.json)
"""
import asyncio
import io
import os

os.environ.setdefault("AUDIT_WORKDIR", os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(__import__("tempfile").gettempdir(), "erp_audit"), "work_k2"))
from nhlib import *  # noqa

R = Rec("nh1b_konkurensi_lanjut")
TODAY = "2026-12-11"


async def chain(db, coll, doc_id):
    d = await db[coll].find_one({"id": doc_id}, {"_id": 0})
    return {"status": d.get("status"), "chain_len": len(d.get("approval_chain") or []),
            "audit_approve": await db.audit_log.count_documents({"entity_id": doc_id, "action": {"$in": ["approve_step", "approve"]}}),
            "je": await db.journal_entries.count_documents({"source_id": doc_id, "deleted_at": None})}


async def k20_same_user_double_click(C, X):
    """Satu pengguna, dua tab (sesi admin & admin2) → approve bersamaan. Jalur paling realistis (klik ganda)."""
    db = X["db"]
    it = X["items"][0]
    out = {"hipotesis": "Klik ganda oleh approver yang sama (2 sesi) → kedua permintaan lolos cek status di memori; "
                        "efek samping (mutasi stok/JE) bergantung idempotensi pemanggil."}
    v = X["vendors"][0]
    s, j, ok = await call(C["procurement"], "POST", "/api/procurement/pos", json={
        "vendor_id": v["id"], "outlet_id": X["cfs"], "order_date": TODAY,
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty": 2, "unit": it.get("unit_default") or "pcs", "unit_cost": 10000, "tax_rate": 0}]})
    po = data(j) or {}
    if ok:
        await call(C["procurement"], "POST", f"/api/procurement/pos/{po['id']}/submit")
        rr = await asyncio.gather(*[call(C[r], "POST", f"/api/procurement/pos/{po['id']}/approve", json={}) for r in ("admin", "admin2")])
        out["purchase_order"] = {"kode": brief(rr), **await chain(db, "purchase_orders", po["id"])}
    ba = X["banks"][0]
    s, j, ok = await call(C["finance"], "POST", "/api/finance/payments", json={
        "payee_type": "other", "payee_text": "R4 K20", "amount": 250000, "description": "R4 K20",
        "gl_debit_id": X["coa_exp"]["id"], "bank_account_id": ba["id"], "request_date": TODAY})
    pay = data(j) or {}
    if ok:
        await call(C["finance"], "POST", f"/api/finance/payments/{pay['id']}/submit")
        rr = await asyncio.gather(*[call(C[r], "POST", f"/api/finance/payments/{pay['id']}/approve", json={}) for r in ("admin", "admin2")])
        out["payment_request"] = {"kode": brief(rr), **await chain(db, "payment_requests", pay["id"])}
        # mark-paid x5 (FIN-08 klaim atomik → kontrol)
        rr = await gather_n(5, lambda i: call(C["finance" if i % 2 else "finance2"], "POST", f"/api/finance/payments/{pay['id']}/mark-paid",
                                              json={"payment_date": TODAY, "bank_account_id": ba["id"], "payment_ref": "R4-K20"}))
        out["payment_mark_paid_x5"] = {"kode": counts(rr), "je": await db.journal_entries.count_documents({"source_id": pay["id"], "deleted_at": None}),
                                       "status": (await db.payment_requests.find_one({"id": pay["id"]}))["status"]}
    else:
        out["payment_request"] = {"setup_gagal": err(j)}
    # adjustment (efek samping: mutasi stok + JE)
    item, _q = await stocked_item(db, X["cfs"])
    s, j, ok = await call(C["admin"], "POST", "/api/inventory/adjustments", json={
        "outlet_id": X["cfs"], "reason": "R4 K20 klik ganda", "adjustment_date": TODAY,
        "lines": [{"item_id": item["id"], "qty_delta": -1, "unit_cost": 1000}]})
    adj = data(j) or {}
    if ok:
        oh0 = await onhand(db, X["cfs"], item["id"])
        rr = await asyncio.gather(*[call(C[r], "POST", f"/api/inventory/adjustments/{adj['id']}/approve", json={}) for r in ("finance", "finance2")])
        out["stock_adjustment"] = {"kode": brief(rr), **await chain(db, "adjustments", adj["id"]),
                                   "mutasi": await db.inventory_movements.count_documents({"ref_id": adj["id"]}) +
                                   await db.inventory_movements.count_documents({"source_id": adj["id"]}),
                                   "onhand_delta": round(await onhand(db, X["cfs"], item["id"]) - oh0, 4)}
    else:
        out["stock_adjustment"] = {"setup_gagal": err(j)}
    # kasbon
    emp = await db.employees.find_one({"outlet_id": X["cfs"], "deleted_at": None}, {"_id": 0})
    s, j, ok = await call(C["hro"], "POST", "/api/hr/advances", json={
        "employee_id": emp["id"], "principal": 600000, "terms_months": 3, "reason": "R4 K20", "advance_date": TODAY})
    adv = data(j) or {}
    if ok:
        await call(C["hro"], "POST", f"/api/hr/advances/{adv['id']}/submit")
        rr = await asyncio.gather(*[call(C[r], "POST", f"/api/hr/advances/{adv['id']}/approve", json={}) for r in ("admin", "admin2")])
        d = await db.employee_advances.find_one({"id": adv["id"]})
        out["employee_advance"] = {"kode": brief(rr), **await chain(db, "employee_advances", adv["id"]),
                                   "status_detail": d.get("status")}
    else:
        out["employee_advance"] = {"setup_gagal": err(j)}
    return out


async def k21_payment_run_post_x3(C, X):
    db = X["db"]
    ba = X["banks"][0]
    pays = []
    for i in range(2):
        s, j, ok = await call(C["finance"], "POST", "/api/finance/payments", json={
            "payee_type": "other", "payee_text": f"R4 K21 {i}", "amount": 100000 + i, "description": "R4 K21",
            "gl_debit_id": X["coa_exp"]["id"], "bank_account_id": ba["id"], "request_date": TODAY})
        p = data(j) or {}
        if not ok:
            return {"setup_gagal": err(j)}
        await call(C["finance"], "POST", f"/api/finance/payments/{p['id']}/submit")
        await call(C["admin"], "POST", f"/api/finance/payments/{p['id']}/approve", json={})
        pays.append(p["id"])
    s, j, ok = await call(C["finance"], "POST", "/api/finance/payment-runs", json={"payment_date": TODAY, "bank_account_id": ba["id"], "pay_ids": pays})
    run = data(j) or {}
    if not ok:
        return {"setup_gagal": err(j), "status_pays": [(await db.payment_requests.find_one({"id": p}))["status"] for p in pays]}
    s, j, ok = await call(C["finance"], "POST", f"/api/finance/payment-runs/{run['id']}/confirm", json={})
    if not ok:
        return {"confirm_gagal": err(j)}
    rr = await gather_n(3, lambda i: call(C["finance" if i % 2 else "admin"], "POST", f"/api/finance/payment-runs/{run['id']}/post", json={}))
    return {"hipotesis": "posting payment run memakai klaim confirmed→posting + update_many approved→paying (kontrol).",
            "kode": counts(rr), "contoh_err": [err(j) for s, j, ok in rr if not ok][:1],
            "je_run": await db.journal_entries.count_documents({"source_id": run["id"], "deleted_at": None}),
            "status_run": (await db.payment_runs.find_one({"id": run["id"]}))["status"],
            "status_pays": [(await db.payment_requests.find_one({"id": p}))["status"] for p in pays]}


async def _inv(C, X, total, label):
    s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
        "customer_id": X.get("cust_id"), "customer_name": "PT R4 Uji", "invoice_date": TODAY, "due_date": "2026-12-31",
        "lines": [{"description": label, "qty": 1, "unit_price": total}]})
    inv = data(j) or {}
    if not ok:
        raise RuntimeError(f"invoice gagal: {err(j)}")
    await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/send", json={})
    return inv


async def ar_facts(db, inv_id):
    d = await db.ar_invoices.find_one({"id": inv_id})
    jes = [j async for j in db.journal_entries.find({"source_id": inv_id, "deleted_at": None})]
    rc_ids = [r["id"] async for r in db.ar_receipts.find({"invoice_id": inv_id})]
    jr = [j async for j in db.journal_entries.find({"source_id": {"$in": rc_ids}, "deleted_at": None})] if rc_ids else []
    return {"status": d.get("status"), "outstanding": d.get("outstanding"), "paid_amount": d.get("paid_amount"),
            "receipts": len(rc_ids), "je_by_type": sorted((j.get("source_type"), je_sum(j)) for j in jes + jr)}


async def k22_ar_receipt_vs_writeoff(C, X):
    db = X["db"]
    cust = await db.customers.find_one({}) or {}
    arc = await db.ar_customers.find_one({}) if "ar_customers" in await db.list_collection_names() else None
    X["cust_id"] = (arc or cust).get("id")
    ba = X["banks"][0]
    out = {"hipotesis": "write_off (_ar/write_off.py:36-100) membaca outstanding lalu update_one({'id'}) tanpa syarat status; "
                        "receipt mengklaim outstanding secara atomik → receipt ∥ write-off bersamaan = AR dikredit dua kali "
                        "(kas masuk + beban piutang tak tertagih untuk nominal yang sama)."}
    for order in ("receipt_dulu", "writeoff_dulu"):
        inv = await _inv(C, X, 1_000_000, f"R4 K22 {order}")
        rc = call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": 1_000_000, "receipt_date": TODAY, "bank_account_id": ba["id"]})
        wo = call(C["finance2"], "POST", f"/api/ar/invoices/{inv['id']}/write-off", json={"reason": "R4 macet"})
        rr = await asyncio.gather(*((rc, wo) if order == "receipt_dulu" else (wo, rc)))
        out[order] = {"kode": brief(rr), **await ar_facts(db, inv["id"])}
    # COA beban piutang tak tertagih tidak ada di seed (6500) & gl_mapping tanpa 'bad_debt_expense' → write-off TANPA JE.
    out["je_writeoff_sebelum_mapping"] = await db.journal_entries.count_documents({"source_type": "ar_write_off"})
    from services import gl_mapping as _glm
    await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {"value.bad_debt_expense": X["coa_exp"]["id"]}})
    _glm._cache = None
    for order in ("receipt_dulu_dgn_mapping", "writeoff_dulu_dgn_mapping"):
        inv = await _inv(C, X, 1_000_000, f"R4 K22 {order}")
        rc = call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": 1_000_000, "receipt_date": TODAY, "bank_account_id": ba["id"]})
        wo = call(C["finance2"], "POST", f"/api/ar/invoices/{inv['id']}/write-off", json={"reason": "R4 macet"})
        rr = await asyncio.gather(*((rc, wo) if order.startswith("receipt") else (wo, rc)))
        out[order] = {"kode": brief(rr), **await ar_facts(db, inv["id"])}
    # latensi asimetris: JE write-off lambat 80 ms (jaringan/DB) setelah write-off membaca outstanding
    from services import journal_service
    orig = journal_service._post_journal

    async def slow(*a, **kw):
        if kw.get("source_type") == "ar_write_off":
            await asyncio.sleep(0.08)
        return await orig(*a, **kw)
    journal_service._post_journal = slow
    try:
        inv = await _inv(C, X, 1_000_000, "R4 K22 asimetris")
        wo = call(C["finance2"], "POST", f"/api/ar/invoices/{inv['id']}/write-off", json={"reason": "R4 macet"})

        async def rc_late():
            await asyncio.sleep(0.02)
            return await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": 1_000_000, "receipt_date": TODAY, "bank_account_id": ba["id"]})
        rr = await asyncio.gather(wo, rc_late())
        out["asimetris_writeoff_lambat"] = {"kode": brief(rr), **await ar_facts(db, inv["id"]),
                                            "je_writeoff": await db.journal_entries.count_documents({"source_type": "ar_write_off", "source_id": inv["id"], "deleted_at": None})}
    finally:
        journal_service._post_journal = orig
    out["je_writeoff_semua"] = await db.journal_entries.count_documents({"source_type": "ar_write_off"})
    m = await db.gl_mappings.find_one({}) if "gl_mappings" in await db.list_collection_names() else None
    out["coa_1201_6500"] = [await db.chart_of_accounts.count_documents({"code": c, "deleted_at": None}) for c in ("1201", "6500")]
    inv = await _inv(C, X, 500_000, "R4 K22 wo x3")
    rr = await gather_n(3, lambda i: call(C["finance" if i % 2 else "finance2"], "POST", f"/api/ar/invoices/{inv['id']}/write-off", json={"reason": "R4 x3"}))
    out["writeoff_x3"] = {"kode": counts(rr), **await ar_facts(db, inv["id"])}
    # dua receipt penuh bersamaan (overpay) → klaim atomik harus menolak salah satu
    inv = await _inv(C, X, 400_000, "R4 K22 overpay")
    rr = await gather_n(2, lambda i: call(C["finance" if i % 2 else "finance2"], "POST", f"/api/ar/invoices/{inv['id']}/receipt",
                                          json={"amount": 400_000, "receipt_date": TODAY, "bank_account_id": ba["id"]}))
    out["receipt_penuh_x2"] = {"kode": brief(rr), **await ar_facts(db, inv["id"])}
    return out


async def k23_add_points(C, X):
    db = X["db"]
    phone = "081277700011"
    body = {"phone": phone, "amount_idr": 250000, "order_ref": "STRUK-R4-001", "outlet_id": X["cfs"]}
    rr = await gather_n(5, lambda i: call(C["cfs"], "POST", "/api/outlet/loyalty/cashier/add-points", json=body))
    cust = await db.customers.find_one({"phone": {"$regex": "77700011"}})
    return {"hipotesis": "tambah poin kasir: order_ref unik (loyalty_ref_unique) + auto-create customer → klik ganda 5x.",
            "kode": counts(rr), "contoh_err": [err(j) for s, j, ok in rr if not ok][:2],
            "customer_terbentuk": await db.customers.count_documents({"phone": {"$regex": "77700011"}}),
            "poin": (cust or {}).get("total_points"),
            "transaksi": await db.loyalty_transactions.count_documents({"reference_id": "STRUK-R4-001"}) if cust else 0}


async def k24_sc_duplicate_post(C, X):
    db = X["db"]
    period = "2026-12"
    # outlet yang punya daily_sales tervalidasi dgn service charge di 2026-12
    pick = None
    async for sc in db.service_charge_periods.find({"period": period, "deleted_at": None}):
        pick = sc["outlet_id"]
        break
    if not pick:
        return {"setup_gagal": "tak ada SC 2026-12 di seed"}
    await db.service_charge_periods.delete_many({"period": period, "outlet_id": pick})
    await db.payroll_cycles.delete_many({"period": period})
    rr = await gather_n(5, lambda i: call(C["hro" if i % 2 else "hrm"], "POST", "/api/hr/service-charges/calculate", json={"period": period, "outlet_id": pick}))
    docs = [d async for d in db.service_charge_periods.find({"period": period, "outlet_id": pick, "deleted_at": None})]
    posted = []
    for d in docs[:2]:
        a = await call(C["hrm"], "POST", f"/api/hr/service-charges/{d['id']}/approve", json={})
        p = await call(C["admin"], "POST", f"/api/hr/service-charges/{d['id']}/post", json={})
        posted.append((a[0], p[0], err(p[1]) if not p[2] else None))
    jes = [j async for j in db.journal_entries.find({"source_type": {"$regex": "service"}, "source_id": {"$in": [d["id"] for d in docs]}, "deleted_at": None})]
    return {"hipotesis": "E-13: hitung SC 5x bersamaan → 5 dokumen (doc_no sama, service_charge_periods tidak di _DOC_NO_UNIQUE); "
                        "dua di antaranya dapat di-approve & di-post → beban SC & dana L&B tercatat dua kali.",
            "kode_calc": counts(rr), "dokumen": len(docs), "doc_no": sorted({d.get("doc_no") for d in docs}),
            "distributable": [d.get("distributable") for d in docs][:2], "approve_post": posted,
            "je_sc": len(jes), "je_total": sum(je_sum(j) for j in jes),
            "lb_ledger": await db.lb_fund_ledger.count_documents({"source_id": {"$in": [d["id"] for d in docs]}})}


async def k25_reservation_capacity(C, X):
    db = X["db"]
    s, j, ok = await call(C["admin"], "PUT", f"/api/reservations/settings/{X['cfs']}", json={"max_pax": 20, "seating_minutes": 120})
    anon = C["anon"]
    rr = await gather_n(5, lambda i: call(anon, "POST", "/api/public/reservations", json={
        "outlet_id": X["cfs"], "reservation_date": "2026-12-29", "reservation_time": "19:00", "pax": 8,
        "customer_name": f"Tamu R4 kap {i}", "customer_phone": f"0812666000{i:02d}"}))
    pax = sum([int(r.get("pax") or 0) async for r in db.reservations.find({"outlet_id": X["cfs"], "reservation_date": "2026-12-29", "deleted_at": None})])
    # kontrol berurutan
    seq = []
    for i in range(4):
        seq.append((await call(anon, "POST", "/api/public/reservations", json={
            "outlet_id": X["cfs"], "reservation_date": "2026-12-30", "reservation_time": "19:00", "pax": 8,
            "customer_name": f"Tamu R4 seq {i}", "customer_phone": f"0812667000{i:02d}"}))[0])
    pax_seq = sum([int(r.get("pax") or 0) async for r in db.reservations.find({"outlet_id": X["cfs"], "reservation_date": "2026-12-30", "deleted_at": None})])
    return {"hipotesis": "cek kapasitas (_reservation/crud.py:58-88) = baca lalu insert → 5×8 pax bersamaan melewati max_pax 20.",
            "setting": s, "bersamaan_5x8": {"kode": counts(rr), "total_pax": pax, "max_pax": 20},
            "berurutan_4x8": {"kode": seq, "total_pax": pax_seq}}


async def k26_import_same_file_twice(C, X):
    db = X["db"]
    sys.path.insert(0, str(BACKEND))
    from tests import smart_import_samples as S
    name, content, exp = S.moka_transactions()
    bids = []
    for k in range(2):
        s, j, ok = await call(C["rst"], "POST", "/api/imports/upload", files={"file": (name, io.BytesIO(content), "text/csv")},
                              data={"outlet_id": X["rst"]})
        b = data(j) or {}
        bids.append(b.get("id") or (b.get("batch") or {}).get("id"))
    before = {c: await db[c].count_documents({}) for c in ("daily_sales", "sales_transactions", "journal_entries")}
    r1 = await call(C["rst"], "POST", f"/api/imports/{bids[0]}/commit", json={"save_recipe": False})
    mid = {c: await db[c].count_documents({}) for c in before}
    r2 = await call(C["rst"], "POST", f"/api/imports/{bids[1]}/commit", json={"save_recipe": False})
    after = {c: await db[c].count_documents({}) for c in before}
    # unggah ke-3 setelah commit → harus ditandai duplikat file
    s, j, ok = await call(C["rst"], "POST", "/api/imports/upload", files={"file": (name, io.BytesIO(content), "text/csv")}, data={"outlet_id": X["rst"]})
    b3 = data(j) or {}
    bid3 = b3.get("id") or (b3.get("batch") or {}).get("id")
    r3 = await call(C["rst"], "POST", f"/api/imports/{bid3}/commit", json={"save_recipe": False})
    return {"hipotesis": "cek file ganda (smart_import/service.py:153) hanya melihat batch 'committed' saat UNGGAH → dua unggahan "
                        "sebelum commit lolos; dedup baris (t['dup']) diharapkan menahan transaksi ganda.",
            "commit1": brief([r1]), "commit2": brief([r2]), "delta_commit1": {c: mid[c] - before[c] for c in before},
            "delta_commit2": {c: after[c] - mid[c] for c in before}, "unggah3_setelah_commit": brief([r3]),
            "result1": {k: v for k, v in ((data(r1[1]) or {}).get("result") or {}).items() if not isinstance(v, list)},
            "result2": {k: v for k, v in ((data(r2[1]) or {}).get("result") or {}).items() if not isinstance(v, list)},
            "sales_tx_batch": [await db.sales_transactions.count_documents({"batch_id": b}) for b in bids]}


async def k27_payroll_approve_post_x3(C, X):
    db = X["db"]
    period = "2026-12"
    await db.payroll_cycles.delete_many({"period": period})
    s, j, ok = await call(C["hrm"], "POST", "/api/hr/payroll", json={"period": period, "outlet_id": X["rst"]})
    pc = data(j) or {}
    if not ok:
        return {"setup_gagal": err(j)}
    ra = await gather_n(3, lambda i: call(C["hrm" if i % 2 else "hrm2"], "POST", f"/api/hr/payroll/{pc['id']}/approve", json={}))
    st_after_approve = (await db.payroll_cycles.find_one({"id": pc["id"]})).get("status")
    if st_after_approve != "approved":
        ra2 = await gather_n(3, lambda i: call(C["admin" if i % 2 else "admin2"], "POST", f"/api/hr/payroll/{pc['id']}/approve", json={}))
    else:
        ra2 = []
    rp = await gather_n(3, lambda i: call(C["admin" if i % 2 else "admin2"], "POST", f"/api/hr/payroll/{pc['id']}/post", json={}))
    d = await db.payroll_cycles.find_one({"id": pc["id"]})
    return {"hipotesis": "approve/post payroll memakai CAS status (kontrol).", "approve": counts(ra), "err_approve": [err(j) for s, j, ok in ra if not ok][:1],
            "approve_admin": counts(ra2) if ra2 else None, "post": counts(rp),
            "contoh_err_post": [err(j) for s, j, ok in rp if not ok][:2], "status": d.get("status"),
            "je": await db.journal_entries.count_documents({"source_id": pc["id"], "deleted_at": None})}


async def main():
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot", env={**ENV, "RATE_LIMIT_PUBLIC_FORM": "100000"}) as app:
        quiet()
        C = await clients(app, dup=("admin", "finance", "procurement", "hrm", "cfs", "hro"))
        C["anon"] = await app.client()
        X = await ctx(app, C)
        only = os.environ.get("ONLY", "")
        for eid, fn in (("K20_klik_ganda_user_sama", k20_same_user_double_click), ("K21_payment_run_post_x3", k21_payment_run_post_x3),
                        ("K22_ar_receipt_vs_writeoff", k22_ar_receipt_vs_writeoff), ("K23_tambah_poin_x5", k23_add_points),
                        ("K24_sc_ganda_posting", k24_sc_duplicate_post), ("K25_reservasi_kapasitas", k25_reservation_capacity),
                        ("K26_impor_file_sama_2x", k26_import_same_file_twice), ("K27_payroll_approve_post_x3", k27_payroll_approve_post_x3)):
            if only and not any(eid.startswith(o) for o in only.split(",")):
                continue
            await R.run(eid, fn, C, X)
    R.dump()

asyncio.run(main())
