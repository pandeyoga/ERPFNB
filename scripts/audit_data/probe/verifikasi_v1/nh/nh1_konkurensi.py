"""R4 kelompok 1 — konkurensi / klik ganda (yield_ops=True: tiap operasi DB menyerahkan kendali = round-trip MongoDB).

Pemakaian: AUDIT_WORKDIR=$AUDIT_WORK_DIR/work_k python nh1_konkurensi.py   (hasil → out/nh1_konkurensi.json)
Setiap eksperimen: hipotesis → setup → aksi (asyncio.gather N permintaan) → hasil (angka) → vonis (ditulis di laporan).
"""
import asyncio
import os
import uuid

os.environ.setdefault("AUDIT_WORKDIR", os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(__import__("tempfile").gettempdir(), "erp_audit"), "work_k"))
from nhlib import *  # noqa

R = Rec("nh1_konkurensi")
TODAY = "2026-12-11"


async def perms_of(db, role):
    return set((await user_with_perms(db, role))["permissions"])


async def eligible(db, roles, required, exclude=()):
    out = []
    for r in roles:
        if r in exclude:
            continue
        p = await perms_of(db, r)
        if "*" in p or any(x in p for x in required):
            out.append(r)
    return out


async def chain_facts(db, coll, doc_id, et, src_types=()):
    d = await db[coll].find_one({"id": doc_id}, {"_id": 0})
    st_field = "approval_status" if et == "budget" else "status"
    return {"status": d.get(st_field), "chain_len": len(d.get("approval_chain") or []),
            "chain": [(c.get("action"), c.get("step_idx"), (c.get("approver_name") or "")[:18]) for c in d.get("approval_chain") or []],
            "audit_approve_step": await db.audit_log.count_documents({"entity_id": doc_id, "action": {"$in": ["approve_step", "approve"]}}),
            "audit_reject": await db.audit_log.count_documents({"entity_id": doc_id, "action": {"$in": ["reject_step", "reject", "rejected"]}}),
            "je": await db.journal_entries.count_documents({"source_id": doc_id, "deleted_at": None})}


# ----------------------------------------------------------------------------------------------------------------
async def k01_number_series(C, X):
    from utils.number_series import next_doc_no
    db = X["db"]
    out = {"hipotesis": "next_doc_no memakai find_one_and_update $inc (atomik) → 100 panggilan paralel tetap unik, "
                        "termasuk saat pergantian bulan (reset_key lama)."}
    nos = await asyncio.gather(*[next_doc_no("JAE") for _ in range(100)])
    out["a_JAE_100_paralel"] = {"unik": len(set(nos)), "contoh": sorted(nos)[:2] + sorted(nos)[-1:]}
    # pergantian periode: paksa reset_key bulan lalu + nilai 57 → 100 paralel harus 1..100
    await db.number_series.update_one({"code": "ADJ"}, {"$set": {"reset_key": "202611", "current_value": 57}})
    nos2 = await asyncio.gather(*[next_doc_no("ADJ") for _ in range(100)])
    nums = sorted(int(n.rsplit("-", 1)[1]) for n in nos2)
    out["b_ADJ_rollover_100"] = {"unik": len(set(nos2)), "min": nums[0], "max": nums[-1],
                                 "celah_atau_ganda": [n for n in range(1, 101) if n not in nums][:5]}
    # lewat API: 20 voucher kas dibuat paralel oleh dua sesi finance
    ba = X["banks"][0]
    res = await gather_n(20, lambda i: call(C["finance" if i % 2 else "finance2"], "POST", "/api/finance/cash-bank/vouchers", json={
        "direction": "out", "account_id": ba["id"], "date": TODAY, "description": f"R4 K01 #{i}",
        "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 1000 + i}], "submit": False}))
    dn = [(data(j) or {}).get("doc_no") for s, j, ok in res if ok]
    out["c_API_voucher_20"] = {"kode": counts(res), "doc_no_unik": len(set(dn)), "n_ok": len(dn)}
    return out


async def k02_double_approve(C, X):
    """Dua approver BERBEDA menekan Setujui bersamaan pada dokumen yang sama, per entitas."""
    db = X["db"]
    from services import approval_service
    from core.db import serialize
    res = {"hipotesis": "Mesin approval (_approval/runtime.py:44-160) membaca approval_chain lalu menulis ulang seluruh "
                        "chain tanpa syarat status → dua approver bersamaan sama-sama 200, satu entri chain hilang, "
                        "audit 2×; efek samping bergantung pemanggil."}
    cands = ["admin", "finance", "exec", "procurement", "hrm"]
    it = X["items"][0]
    cfs = X["cfs"]

    async def race(et, coll, doc_id, approve_path, creator_role):
        d = await db[coll].find_one({"id": doc_id}, {"_id": 0})
        st = await approval_service.evaluate(et, serialize(d))
        if not st.get("steps") or st.get("current_step_idx") is None:
            return {"skip": f"tanpa step (has_workflow={st.get('has_workflow')}, status={d.get('status')})"}
        step = st["steps"][st["current_step_idx"]]
        el = await eligible(db, cands, step.get("any_of_perms") or [], exclude=(creator_role,))
        if len(el) < 2:
            return {"skip": f"approver eligible < 2: {el} untuk {step.get('any_of_perms')}"}
        a, b = el[0], el[1]
        rr = await asyncio.gather(call(C[a], "POST", approve_path, json={}), call(C[b], "POST", approve_path, json={}))
        return {"approver": [a, b], "steps_total": len(st["steps"]), "kode": brief(rr),
                **await chain_facts(db, coll, doc_id, et)}

    # PR (Tier 1: 1 step)
    s, j, ok = await call(C["cfs"], "POST", "/api/procurement/prs", json={
        "outlet_id": cfs, "status": "submitted", "request_date": TODAY, "notes": "R4 K02",
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty": 1, "unit": it.get("unit_default") or "pcs", "est_cost": 10000}]})
    pr = data(j) or {}
    res["purchase_request"] = await race("purchase_request", "purchase_requests", pr.get("id"),
                                         f"/api/procurement/prs/{pr.get('id')}/approve", "cfs") if ok else {"setup_gagal": err(j)}
    # PO
    v = X["vendors"][0]
    s, j, ok = await call(C["procurement"], "POST", "/api/procurement/pos", json={
        "vendor_id": v["id"], "outlet_id": cfs, "order_date": TODAY,
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty": 2, "unit": it.get("unit_default") or "pcs", "unit_cost": 10000, "tax_rate": 0}]})
    po = data(j) or {}
    if ok:
        await call(C["procurement"], "POST", f"/api/procurement/pos/{po['id']}/submit")
        res["purchase_order"] = await race("purchase_order", "purchase_orders", po["id"], f"/api/procurement/pos/{po['id']}/approve", "procurement")
    else:
        res["purchase_order"] = {"setup_gagal": err(j)}
    # Payment (payment_request, 1 step Finance Manager) dibuat oleh procurement agar finance boleh approve
    ba = X["banks"][0]
    for creator in ("procurement", "finance"):
        s, j, ok = await call(C[creator], "POST", "/api/finance/payments", json={
            "payee_type": "other", "payee_text": "R4 K02", "amount": 250000, "description": "R4 K02",
            "gl_debit_id": X["coa_exp"]["id"], "bank_account_id": ba["id"], "request_date": TODAY})
        if ok:
            break
    pay = data(j) or {}
    if ok:
        await call(C[creator], "POST", f"/api/finance/payments/{pay['id']}/submit")
        res["payment_request"] = await race("payment_request", "payment_requests", pay["id"], f"/api/finance/payments/{pay['id']}/approve", creator)
    else:
        res["payment_request"] = {"setup_gagal": err(j)}
    # Kasbon (employee_advance)
    emp = await db.employees.find_one({"outlet_id": cfs, "deleted_at": None}, {"_id": 0})
    s, j, ok = await call(C["hro"], "POST", "/api/hr/advances", json={
        "employee_id": emp["id"], "principal": 600000, "terms_months": 3, "reason": "R4 K02", "advance_date": TODAY})
    adv = data(j) or {}
    if ok:
        await call(C["hro"], "POST", f"/api/hr/advances/{adv['id']}/submit")
        r = await race("employee_advance", "employee_advances", adv["id"], f"/api/hr/advances/{adv['id']}/approve", "hro")
        r["je_kasbon"] = await db.journal_entries.count_documents({"source_id": adv["id"], "deleted_at": None})
        res["employee_advance"] = r
    else:
        res["employee_advance"] = {"setup_gagal": err(j)}
    # Cuti
    s, j, ok = await call(C["hro"], "POST", "/api/hr/leaves", json={
        "employee_id": emp["id"], "leave_type": "annual", "start_date": "2026-12-28", "end_date": "2026-12-29", "notes": "R4 K02"})
    lv = data(j) or {}
    if ok:
        await call(C["hro"], "POST", f"/api/hr/leaves/{lv['id']}/submit")
        res["leave_request"] = await race("leave_request", "leave_requests", lv["id"], f"/api/hr/leaves/{lv['id']}/approve", "hro")
    else:
        res["leave_request"] = {"setup_gagal": err(j)}
    # Adjustment (stok) — efek samping mutasi
    s, j, ok = await call(C["admin"], "POST", "/api/inventory/adjustments", json={
        "outlet_id": cfs, "reason": "R4 K02", "adjustment_date": TODAY,
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty_delta": 3, "unit_cost": 1000, "unit": it.get("unit_default")}]})
    adj = data(j) or {}
    if ok:
        r = await race("stock_adjustment", "adjustments", adj["id"], f"/api/inventory/adjustments/{adj['id']}/approve", "admin")
        r["mutasi_stok"] = await db.inventory_movements.count_documents({"ref_id": adj["id"]})
        r["baris_adjustment"] = 1
        res["stock_adjustment"] = r
    else:
        res["stock_adjustment"] = {"setup_gagal": err(j)}
    # Voucher kas & transfer dana (cash_bank_service: status dicek di memori)
    s, j, ok = await call(C["finance"], "POST", "/api/finance/cash-bank/vouchers", json={
        "direction": "out", "account_id": ba["id"], "date": TODAY, "description": "R4 K02 voucher",
        "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 175000}]})
    vc = data(j) or {}
    if ok:
        rr = await asyncio.gather(call(C["admin"], "POST", f"/api/finance/cash-bank/vouchers/{vc['id']}/approve", json={}),
                                  call(C["exec"], "POST", f"/api/finance/cash-bank/vouchers/{vc['id']}/approve", json={}))
        res["cash_voucher"] = {"kode": brief(rr), "je": await db.journal_entries.count_documents({"source_id": vc["id"], "deleted_at": None}),
                               "audit_post": await db.audit_log.count_documents({"entity_id": vc["id"], "action": "post"}),
                               "status": (await db.cash_vouchers.find_one({"id": vc["id"]}))["status"]}
    if len(X["banks"]) > 1:
        s, j, ok = await call(C["finance"], "POST", "/api/finance/cash-bank/transfers", json={
            "from_account_id": X["banks"][0]["id"], "to_account_id": X["banks"][1]["id"], "amount": 300000, "fee": 0,
            "date": TODAY, "description": "R4 K02 transfer dana"})
        t = data(j) or {}
        if ok:
            rr = await asyncio.gather(call(C["admin"], "POST", f"/api/finance/cash-bank/transfers/{t['id']}/approve", json={}),
                                      call(C["exec"], "POST", f"/api/finance/cash-bank/transfers/{t['id']}/approve", json={}))
            res["fund_transfer"] = {"kode": brief(rr), "je": await db.journal_entries.count_documents({"source_id": t["id"], "deleted_at": None}),
                                    "status": (await db.fund_transfers.find_one({"id": t["id"]}))["status"]}
        else:
            res["fund_transfer"] = {"setup_gagal": err(j)}
    return res


async def link_employee(db, role, outlet_id):
    """Setup: tautkan akun demo ke satu karyawan (employees.user_id) agar /api/me/* bisa dipakai."""
    u = await db.users.find_one({"email": ROLES[role]})
    emp = await db.employees.find_one({"user_id": u["id"]}) or await db.employees.find_one(
        {"outlet_id": outlet_id, "deleted_at": None, "user_id": {"$in": [None, ""]}})
    if not emp:
        emp = await db.employees.find_one({"outlet_id": outlet_id, "deleted_at": None})
    await db.employees.update_one({"id": emp["id"]}, {"$set": {"user_id": u["id"]}})
    return emp


async def k03_approve_vs_reject(C, X):
    db = X["db"]
    it = X["items"][1]
    out = {"hipotesis": "approve dan reject pada dokumen yang sama oleh dua orang bersamaan: status akhir = penulis terakhir; "
                        "efek samping approve (mutasi stok) tetap terjadi walau status akhir 'rejected', atau dokumen "
                        "'approved' walau penolakan tercatat."}
    for order in ("approve_dulu", "reject_dulu"):
        s, j, ok = await call(C["admin"], "POST", "/api/inventory/adjustments", json={
            "outlet_id": X["cfs"], "reason": f"R4 K03 {order}", "adjustment_date": TODAY,
            "lines": [{"item_id": it["id"], "item_name": it["name"], "qty_delta": 2, "unit_cost": 1000, "unit": it.get("unit_default")}]})
        adj = data(j) or {}
        if not ok:
            out[order] = {"setup_gagal": err(j)}
            continue
        ap = call(C["finance"], "POST", f"/api/inventory/adjustments/{adj['id']}/approve", json={})
        rj = call(C["exec"] if False else C["finance2"], "POST", f"/api/inventory/adjustments/{adj['id']}/reject", json={"reason": "R4 tolak"})
        rr = await asyncio.gather(ap, rj) if order == "approve_dulu" else await asyncio.gather(rj, ap)
        d = await db.adjustments.find_one({"id": adj["id"]})
        out[order] = {"kode": brief(rr), "status_akhir": d.get("status"),
                      "chain": [c.get("action") for c in d.get("approval_chain") or []],
                      "mutasi_stok": await db.inventory_movements.count_documents({"ref_id": adj["id"]}),
                      "je": await db.journal_entries.count_documents({"source_id": adj["id"], "deleted_at": None}),
                      "audit": sorted([a.get("action") async for a in db.audit_log.find({"entity_id": adj["id"]})])}
    # reimburse: karyawan membatalkan sementara HR menyetujui
    emp = await link_employee(db, "cfs", X["cfs"])
    s, j, ok = await call(C["cfs"], "POST", "/api/me/reimbursements", json={
        "date": TODAY, "category": "transport", "amount": 85000, "description": "R4 K03 batal vs setuju"})
    rb = data(j) or {}
    if ok:
        rr = await asyncio.gather(call(C["cfs"], "POST", f"/api/me/reimbursements/{rb['id']}/cancel", json={}),
                                  call(C["hrm"], "POST", f"/api/hr/reimbursements/{rb['id']}/approve", json={}))
        d = await db.reimbursements.find_one({"id": rb["id"]})
        out["reimburse_batal_vs_setuju"] = {"kode": brief(rr), "status_akhir": d.get("status"),
                                            "audit": sorted([a.get("action") async for a in db.audit_log.find({"entity_id": rb["id"]})])}
    else:
        out["reimburse_batal_vs_setuju"] = {"setup_gagal": err(j), "emp": emp.get("code")}
    return out


async def k04_voucher_approve_vs_void(C, X):
    db = X["db"]
    ba = X["banks"][0]
    out = {"hipotesis": "cash_bank_service.void_voucher & approve_voucher membaca status di memori lalu update_one({'id'}) "
                        "tanpa syarat → void (oleh pembuat, status 'submitted' → tanpa jurnal balik) berlomba dengan approve "
                        "(posting JE) → voucher 'void' tetapi JE kas keluar tetap posted tanpa pembalik."}
    for order in ("void_dulu", "approve_dulu"):
        s, j, ok = await call(C["finance"], "POST", "/api/finance/cash-bank/vouchers", json={
            "direction": "out", "account_id": ba["id"], "date": TODAY, "description": f"R4 K04 {order}",
            "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 425000}]})
        v = data(j) or {}
        vd = call(C["finance2"], "POST", f"/api/finance/cash-bank/vouchers/{v['id']}/void", json={"reason": "R4 batal"})
        ap = call(C["admin"], "POST", f"/api/finance/cash-bank/vouchers/{v['id']}/approve", json={})
        rr = await asyncio.gather(vd, ap) if order == "void_dulu" else await asyncio.gather(ap, vd)
        d = await db.cash_vouchers.find_one({"id": v["id"]})
        jes = [x async for x in db.journal_entries.find({"source_id": v["id"], "deleted_at": None})]
        rev = await db.journal_entries.count_documents({"reversal_of": {"$in": [x["id"] for x in jes]}})
        out[order] = {"kode": brief(rr), "status_voucher": d.get("status"), "reversal_je_id": d.get("reversal_je_id"),
                      "je_posted": len(jes), "je_nominal": [je_sum(x) for x in jes], "je_pembalik": rev}
    return out


async def k05_reimburse_double_pay(C, X):
    db = X["db"]
    ba = X["banks"][0]
    out = {"hipotesis": "create_voucher untuk reimburse memeriksa 'sudah punya voucher' dengan find_one lalu insert "
                        "(cash_bank_service.py:204-208) → dua klik 'Bayar' bersamaan membuat 2 voucher → 2 JE kas keluar."}
    await link_employee(db, "cfs", X["cfs"])
    s, j, ok = await call(C["cfs"], "POST", "/api/me/reimbursements", json={
        "date": TODAY, "category": "transport", "amount": 120000, "description": "R4 K05 bayar ganda"})
    rb = data(j) or {}
    if not ok:
        return {"setup_gagal": err(j)}
    s, j, ok = await call(C["hrm"], "POST", f"/api/hr/reimbursements/{rb['id']}/approve", json={})
    out["approve_reimb"] = (s, None if ok else err(j))
    body = {"direction": "out", "account_id": ba["id"], "date": TODAY, "source": {"type": "reimbursement", "id": rb["id"]},
            "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 120000}], "description": "R4 K05"}
    rr = await asyncio.gather(call(C["finance"], "POST", "/api/finance/cash-bank/vouchers", json=body),
                              call(C["finance2"], "POST", "/api/finance/cash-bank/vouchers", json=body))
    out["buat_voucher_bersamaan"] = brief(rr)
    vids = [(data(j) or {}).get("id") for s, j, ok in rr if ok]
    appr = []
    for vid in vids:
        s, j, ok = await call(C["admin"], "POST", f"/api/finance/cash-bank/vouchers/{vid}/approve", json={})
        appr.append((s, None if ok else err(j)))
    out["approve_tiap_voucher"] = appr
    out["voucher_untuk_reimb"] = await db.cash_vouchers.count_documents({"source.id": rb["id"], "status": {"$nin": ["void", "rejected"]}})
    jes = [x async for x in db.journal_entries.find({"source_type": "cash_voucher", "source_id": {"$in": vids}, "deleted_at": None})]
    out["je_kas_keluar"] = len(jes)
    out["total_kas_keluar"] = sum(je_sum(x) for x in jes)
    out["nominal_reimb"] = 120000
    out["status_reimb"] = (await db.reimbursements.find_one({"id": rb["id"]}))["status"]
    # kontrol berurutan
    s, j, ok = await call(C["finance"], "POST", "/api/finance/cash-bank/vouchers", json=body)
    out["kontrol_berurutan_ke3"] = (s, None if ok else err(j))
    return out


async def k06_ar_partial_latency(C, X):
    db = X["db"]
    out = {"hipotesis": "E-29: receipt AR mengklaim outstanding dengan $inc atomik, tetapi menulis ulang paid_amount/outstanding "
                        "dari snapshot klaimnya ($set, receipt.py:111-117). Bila receipt yang klaim duluan selesai belakangan "
                        "(latensi asimetris), outstanding kembali ke nilai lama (lost update)."}
    ba = X["banks"][0]
    cust = await db.ar_customers.find_one({"deleted_at": None})

    async def new_inv(label):
        s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
            "customer_id": cust["id"], "customer_name": cust.get("name"), "invoice_date": "2026-12-01", "due_date": "2026-12-30",
            "lines": [{"description": f"R4 K06 {label}", "qty": 1, "unit_price": 1000000}]})
        inv = data(j) or {}
        s2, j2, ok2 = await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/send", json={})
        return await db.ar_invoices.find_one({"id": inv["id"]}, {"_id": 0})

    for label, use_delay in (("simetris", False), ("latensi_asimetris", True)):
        inv = await new_inv(label)
        T = float(inv["outstanding"])
        a, b = round(T * 0.3, 2), round(T - round(T * 0.3, 2), 2)
        ra = call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": a, "receipt_date": TODAY, "bank_account_id": ba["id"]})
        rb = call(C["finance2"], "POST", f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": b, "receipt_date": TODAY, "bank_account_id": ba["id"]})
        if use_delay:
            # receipt pertama yang sampai di cek idempotensi JE ditunda 50 ms (mis. jeda jaringan/GC) — penulis lain jalan duluan
            with fault("journal_entries", "find_one", mode="delay", delay=0.05,
                       pred=lambda a_, k_: bool(a_) and isinstance(a_[0], dict) and a_[0].get("source_type") == "ar_receipt"):
                rr = await asyncio.gather(ra, rb)
        else:
            rr = await asyncio.gather(ra, rb)
        d = await db.ar_invoices.find_one({"id": inv["id"]})
        recs = [x async for x in db.ar_receipts.find({"invoice_id": inv["id"]})]
        o = {"total": T, "a": a, "b": b, "kode": brief(rr), "outstanding_akhir": d.get("outstanding"), "paid_amount": d.get("paid_amount"),
             "status": d.get("status"), "jumlah_receipt": len(recs), "sum_receipt": sum(float(x["amount"]) for x in recs),
             "je_receipt": await db.journal_entries.count_documents({"source_type": "ar_receipt", "source_id": {"$in": [x["id"] for x in recs]}})}
        if float(d.get("outstanding") or 0) > 0.01:
            s, j, ok = await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/receipt",
                                  json={"amount": float(d["outstanding"]), "receipt_date": TODAY, "bank_account_id": ba["id"]})
            recs = [x async for x in db.ar_receipts.find({"invoice_id": inv["id"]})]
            o["tagih_ulang_sisa_palsu"] = (s, None if ok else err(j))
            o["total_diterima_vs_invoice"] = (sum(float(x["amount"]) for x in recs), T)
        out[label] = o
    return out


async def k07_credit_note_n5(C, X):
    db = X["db"]
    cust = await db.ar_customers.find_one({"deleted_at": None})
    s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
        "customer_id": cust["id"], "customer_name": cust.get("name"), "invoice_date": "2026-12-01", "due_date": "2026-12-30",
        "lines": [{"description": "R4 K07 CN", "qty": 1, "unit_price": 1000000}]})
    inv = data(j) or {}
    await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/send", json={})
    inv = await db.ar_invoices.find_one({"id": inv["id"]})
    s, j, ok = await call(C["finance"], "POST", "/api/finance/credit-notes", json={
        "kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 100000, "reason": "R4 K07", "date": TODAY, "settlement": "offset"})
    cn = data(j) or {}
    if not ok:
        return {"setup_gagal": err(j)}
    rr = await gather_n(5, lambda i: call(C["admin" if i % 2 == 0 else "exec"], "POST", f"/api/finance/credit-notes/{cn['id']}/approve", json={}))
    d = await db.ar_invoices.find_one({"id": inv["id"]})
    return {"hipotesis": "E-10 diperluas N=5: tiap approve yang lolos cek status di memori melakukan $inc outstanding.",
            "kode": counts(rr), "outstanding_awal": inv.get("outstanding"), "cn": 100000,
            "outstanding_akhir": d.get("outstanding"), "credited_amount": d.get("credited_amount"),
            "kelipatan_pengurangan": round((float(inv.get("outstanding")) - float(d.get("outstanding") or 0)) / 100000, 2),
            "je_cn": await db.journal_entries.count_documents({"source_id": cn["id"], "deleted_at": None})}


async def k08_urgent_purchase_n5(C, X):
    db = X["db"]
    s, j, ok = await call(C["cfs"], "POST", "/api/outlet/urgent-purchases", json={
        "outlet_id": X["cfs"], "purchase_date": TODAY, "payment_method_id": X["petty"]["id"], "vendor_text": "Warung R4",
        "items": [{"name": "Gas LPG", "qty": 1, "total": 50000, "gl_account_id": X["coa_exp"]["id"]}]})
    up = data(j) or {}
    if not ok:
        return {"setup_gagal": err(j)}
    from services.outlet_service import petty_cash_balance
    b0 = await petty_cash_balance(X["cfs"])
    rr = await gather_n(5, lambda i: call(C["finance" if i % 2 else "finance2"], "POST", f"/api/outlet/urgent-purchases/{up['id']}/approve", json={}))
    b1 = await petty_cash_balance(X["cfs"])
    return {"hipotesis": "E-11 diperluas N=5 (dua sesi finance).", "kode": counts(rr),
            "baris_kas_kecil": await db.petty_cash_transactions.count_documents({"ref_id": up["id"]}),
            "je": await db.journal_entries.count_documents({"source_id": up["id"], "deleted_at": None}),
            "saldo_sebelum": b0, "saldo_sesudah": b1, "pengurangan": round(b0 - b1, 2), "nominal_belanja": 50000}


async def k09_petty_overdraw(C, X):
    db = X["db"]
    from services.outlet_service import petty_cash_balance
    b0 = await petty_cash_balance(X["rst"])
    amt = round(max(b0, 100000) * 0.4, 0)
    rr = await gather_n(5, lambda i: call(C["rst"], "POST", "/api/outlet/petty-cash", json={
        "outlet_id": X["rst"], "type": "purchase", "amount": amt, "txn_date": TODAY, "description": f"R4 K09 #{i}",
        "gl_account_id": X["coa_exp"]["id"]}))
    b1 = await petty_cash_balance(X["rst"])
    return {"hipotesis": "E-45: add_petty_cash cek saldo (agregasi) lalu insert, tanpa kunci → 5 pembelian 40% saldo "
                         "bersamaan → saldo negatif.", "saldo_awal": b0, "nominal_tiap": amt, "kode": counts(rr),
            "saldo_akhir": b1, "je_baru": sum(1 for s, j, ok in rr if ok)}


async def k10_voucher_redeem_n10(C, X):
    db = X["db"]
    s, j, ok = await call(C["admin"], "POST", "/api/hr/vouchers/issue", json={
        "qty": 1, "value": 50000, "purpose": "marketing", "outlet_id": X["cfs"], "notes": "R4 K10"})
    v = ((data(j) or {}).get("vouchers") or [{}])[0]
    if not v.get("code"):
        return {"setup_gagal": err(j)}
    rr = await gather_n(10, lambda i: call(C["admin" if i % 2 else "admin2"], "POST", f"/api/hr/vouchers/{v['code']}/redeem",
                                           json={"outlet_id": X["cfs"], "ref": f"KASIR-{i}"}))
    return {"hipotesis": "E-14 diperluas N=10.", "kode": counts(rr),
            "audit_redeem": await db.audit_log.count_documents({"entity_id": v["id"], "action": "redeem"}),
            "je_redeem": await db.journal_entries.count_documents({"source_type": "voucher_redeem", "source_id": v["id"]}),
            "status": (await db.vouchers.find_one({"id": v["id"]}))["status"]}


async def k11_loyalty(C, X):
    db = X["db"]
    from services import reward_service
    out = {"hipotesis": "Penukaran poin & tambah poin kasir memakai klaim atomik + unik (reference_type, reference_id) → "
                        "tahan klik ganda (kontrol yang diharapkan bekerja)."}
    rw = await db.rewards.find_one({"is_active": True, "points_required": {"$gt": 0}, "stock": {"$gt": 5}})
    cust = await db.customers.find_one({"total_points": {"$gte": rw["points_required"], "$lt": rw["points_required"] * 2}})
    if cust:
        p0 = cust["total_points"]
        rr = await gather_n(5, lambda i: reward_service.redeem_reward(db, cust["id"], rw["id"]))
        ok_n = sum(1 for x in rr if not isinstance(x, tuple))
        c1 = await db.customers.find_one({"id": cust["id"]})
        out["tukar_poin_5x"] = {"poin_awal": p0, "poin_reward": rw["points_required"], "sukses": ok_n,
                                "gagal": [x[1].get("exception", "")[:80] for x in rr if isinstance(x, tuple)][:2],
                                "poin_akhir": c1.get("total_points"), "redemptions": await db.redemptions.count_documents({"customer_id": cust["id"]})}
    cust2 = await db.customers.find_one({"phone": {"$exists": True, "$ne": None}})
    body = {"customer_id": cust2["id"], "phone": cust2.get("phone"), "outlet_id": X["cfs"], "receipt_no": "R4-K11-STRUK-1",
            "bill_amount": 150000, "amount": 150000, "receipt_date": TODAY}
    p0 = cust2.get("total_points")
    rr = await gather_n(5, lambda i: call(C["cfs"], "POST", "/api/outlet/loyalty/cashier/add-points", json=body))
    out["tambah_poin_struk_sama_5x"] = {"kode": counts(rr), "contoh_err": [err(j) for s, j, ok in rr if not ok][:2],
                                        "poin_awal": p0, "poin_akhir": (await db.customers.find_one({"id": cust2["id"]})).get("total_points"),
                                        "transaksi": await db.loyalty_transactions.count_documents({"customer_id": cust2["id"], "reference_id": {"$regex": "R4-K11"}})}
    return out


async def k12_service_charge_n5(C, X):
    db = X["db"]
    period, outlet = "2026-07", X["rst"]
    await db.service_charge_periods.delete_many({"period": period, "outlet_id": outlet})
    rr = await gather_n(5, lambda i: call(C["hro"], "POST", "/api/hr/service-charges/calculate", json={"period": period, "outlet_id": outlet}))
    docs = [d async for d in db.service_charge_periods.find({"period": period, "outlet_id": outlet})]
    return {"hipotesis": "E-13 diperluas N=5: find-then-insert; index unik parsial hanya status in_progress/draft (kode menulis 'calculated').",
            "kode": counts(rr), "contoh_err": [err(j) for s, j, ok in rr if not ok][:2], "dokumen": len(docs),
            "status": [d.get("status") for d in docs], "doc_no_unik": len({d.get("doc_no") for d in docs})}


async def k13_payroll(C, X):
    db = X["db"]
    out = {"hipotesis": "E-25: (a) payroll 'semua outlet' dan per-outlet dibuat bersamaan → dup-check find_one lolos dua-duanya; "
                        "index unik (period, outlet_id) tidak menganggap None vs CFS bentrok → karyawan CFS digaji dua kali; "
                        "(b) karyawan pindah outlet setelah payroll outlet lama → ikut payroll outlet baru."}
    period = "2026-12"
    await db.payroll_cycles.delete_many({"period": period})
    rr = await asyncio.gather(call(C["hrm"], "POST", "/api/hr/payroll", json={"period": period}),
                              call(C["hrm2"], "POST", "/api/hr/payroll", json={"period": period, "outlet_id": X["cfs"]}))
    cyc = [c async for c in db.payroll_cycles.find({"period": period, "deleted_at": None})]
    emp_sets = [set(e["employee_id"] for e in c.get("employees", [])) for c in cyc]
    overlap = set.intersection(*emp_sets) if len(emp_sets) > 1 else set()
    out["a_all_vs_cfs_bersamaan"] = {"kode": brief(rr), "siklus": [(c.get("outlet_id") and "CFS" or "ALL", c["status"], len(c["employees"]), c.get("total_take_home")) for c in cyc],
                                     "karyawan_ganda": len(overlap),
                                     "take_home_ganda": round(sum(e["take_home"] for e in (cyc[0]["employees"] if cyc else []) if e["employee_id"] in overlap), 2)}
    # (b) pindah outlet
    period2 = "2026-08"
    await db.payroll_cycles.delete_many({"period": period2})
    s, j, ok = await call(C["hrm"], "POST", "/api/hr/payroll", json={"period": period2, "outlet_id": X["cfs"]})
    c1 = data(j) or {}
    emp = (c1.get("employees") or [{}])[0]
    s2, j2, ok2 = await call(C["hrm"], "PATCH", f"/api/master/employees/{emp.get('employee_id')}", json={"outlet_id": X["rst"]})
    s3, j3, ok3 = await call(C["hrm"], "POST", "/api/hr/payroll", json={"period": period2, "outlet_id": X["rst"]})
    c2 = data(j3) or {}
    out["b_pindah_outlet"] = {"payroll_cfs": (s, None if ok else err(j)), "pindah": (s2, None if ok2 else err(j2)),
                              "payroll_rst": (s3, None if ok3 else err(j3)),
                              "karyawan_di_dua_siklus": emp.get("employee_id") in {e["employee_id"] for e in c2.get("employees", [])},
                              "take_home": emp.get("take_home")}
    return out


async def k14_gr_partial_two_users(C, X):
    db = X["db"]
    it = X["items"][2]
    v = X["vendors"][0]
    s, j, ok = await call(C["procurement"], "POST", "/api/procurement/pos", json={
        "vendor_id": v["id"], "outlet_id": X["cfs"], "order_date": TODAY,
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty": 10, "unit": it.get("unit_default") or "pcs", "unit_cost": 10000, "tax_rate": 0}]})
    po = data(j) or {}
    await call(C["procurement"], "POST", f"/api/procurement/pos/{po['id']}/submit")
    st, log = await approve_all(C, "/api/procurement/pos", po["id"], ["admin", "finance", "exec"])

    def gr(qty, inv):
        return {"po_id": po["id"], "vendor_id": v["id"], "outlet_id": X["cfs"], "receive_date": TODAY, "tax_rate": 0, "invoice_no": inv,
                "lines": [{"item_id": it["id"], "item_name": it["name"], "qty_ordered": 10, "qty_received": qty, "unit_cost": 10000}]}
    rr = await asyncio.gather(call(C["procurement"], "POST", "/api/procurement/grs", json=gr(6, "R4-K14-A")),
                              call(C["procurement2"], "POST", "/api/procurement/grs", json=gr(6, "R4-K14-B")))
    grs = [g async for g in db.goods_receipts.find({"po_id": po["id"], "status": "posted"})]
    return {"hipotesis": "stock_lock per PO menyerialkan GR → 6+6 atas PO 10 hanya satu yang lolos (kontrol).",
            "kode": brief(rr), "gr_posted": len(grs), "qty_diterima": sum(l["qty_received"] for g in grs for l in g["lines"]),
            "ap": await db.ap_ledgers.count_documents({"gr_id": {"$in": [g["id"] for g in grs]}})}


async def k15_opname_submit(C, X):
    db = X["db"]
    s, j, ok = await call(C["admin"], "POST", "/api/inventory/opname/start", json={"outlet_id": X["rst"]})
    op = data(j) or {}
    if not ok:
        return {"setup_gagal": err(j)}
    lines = op.get("lines") or []
    upd = [{"item_id": ln["item_id"], "counted_qty": float(ln.get("system_qty") or 0) + 1} for ln in lines[:3]]
    await call(C["admin"], "PATCH", f"/api/inventory/opname/{op['id']}/lines", json={"lines": upd})
    rr = await gather_n(3, lambda i: call(C["admin" if i % 2 == 0 else "admin2"], "POST", f"/api/inventory/opname/{op['id']}/submit", json={}))
    return {"hipotesis": "submit opname dua kali bersamaan → mutasi selisih ganda?", "kode": counts(rr),
            "baris_diubah": len(upd), "mutasi": await db.inventory_movements.count_documents({"ref_id": op["id"]}),
            "je": await db.journal_entries.count_documents({"source_id": op["id"], "deleted_at": None}),
            "status": (await db.opname_sessions.find_one({"id": op["id"]})).get("status")}


async def k16_transfer_receive(C, X):
    db = X["db"]
    it, q = await stocked_item(db, X["cfs"], 5)
    s, j, ok = await call(C["admin"], "POST", "/api/inventory/transfers", json={
        "from_outlet_id": X["cfs"], "to_outlet_id": X["rst"], "transfer_date": TODAY,
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty": 1, "unit": it.get("unit_default")}]})
    t = data(j) or {}
    rs = await gather_n(3, lambda i: call(C["admin" if i % 2 == 0 else "admin2"], "POST", f"/api/inventory/transfers/{t['id']}/send", json={}))
    rr = await gather_n(3, lambda i: call(C["admin" if i % 2 == 0 else "admin2"], "POST", f"/api/inventory/transfers/{t['id']}/receive", json={}))
    return {"hipotesis": "transfer send/receive memakai klaim status (inventory_service.py:325,366) → tahan klik ganda (kontrol).",
            "send": counts(rs), "receive": counts(rr), "mutasi": await db.inventory_movements.count_documents({"ref_id": t["id"]}),
            "je": await db.journal_entries.count_documents({"source_id": t["id"], "deleted_at": None})}


async def k17_reservation(C, X):
    db = X["db"]
    anon = C["anon"]
    rr = await gather_n(10, lambda i: call(anon, "POST", "/api/public/reservations", json={
        "outlet_id": X["cfs"], "reservation_date": "2026-12-27", "reservation_time": "19:00", "pax": 8,
        "customer_name": f"Tamu R4 {i}", "customer_phone": f"0812555000{i:02d}"}))
    n = await db.reservations.count_documents({"outlet_id": X["cfs"], "reservation_date": "2026-12-27", "reservation_time": "19:00", "deleted_at": None})
    pax = 0
    async for r in db.reservations.find({"outlet_id": X["cfs"], "reservation_date": "2026-12-27", "reservation_time": "19:00"}):
        try:
            pax += int(r.get("pax") or 0)
        except (TypeError, ValueError):
            pass
    # nomor telepon sama, 5x bersamaan (klik ganda di HP)
    r2 = await gather_n(5, lambda i: call(anon, "POST", "/api/public/reservations", json={
        "outlet_id": X["cfs"], "reservation_date": "2026-12-28", "reservation_time": "12:00", "pax": 2,
        "customer_name": "Tamu Klik Ganda", "customer_phone": "081299887766"}))
    n2 = await db.reservations.count_documents({"reservation_date": "2026-12-28", "customer_phone": {"$regex": "99887766"}})
    from services._reservation import status as rs_status  # noqa: F401
    return {"hipotesis": "reservasi publik tanpa kapasitas/klaim slot → overbooking; klik ganda tamu → reservasi kembar.",
            "slot_10x8pax": {"kode": counts(rr), "reservasi_slot": n, "total_pax": pax,
                             "contoh_err": [err(j) for s, j, ok in rr if not ok][:2]},
            "klik_ganda_5x": {"kode": counts(r2), "reservasi_tersimpan": n2}}


async def k18_import_commit(C, X):
    db = X["db"]
    import io
    sys.path.insert(0, str(BACKEND))
    from tests import smart_import_samples as S
    name, content, exp = S.moka_transactions()
    s, j, ok = await call(C["rst"], "POST", "/api/imports/upload", files={"file": (name, io.BytesIO(content), "text/csv")},
                          data={"outlet_id": X["rst"]})
    b = data(j) or {}
    bid = b.get("id") or (b.get("batch") or {}).get("id")
    if not bid:
        return {"setup_gagal": (s, err(j))}
    before = {c: await db[c].count_documents({}) for c in ("daily_sales", "sales_transactions", "journal_entries")}
    rr = await gather_n(3, lambda i: call(C["rst"], "POST", f"/api/imports/{bid}/commit", json={"save_recipe": False}))
    after = {c: await db[c].count_documents({}) for c in before}
    bt = await db.import_batches.find_one({"id": bid})
    return {"hipotesis": "commit batch Impor Cerdas yang sama 3x bersamaan → baris tertulis ganda?", "kode": counts(rr),
            "contoh_err": [err(j) for s, j, ok in rr if not ok][:2], "delta": {c: after[c] - before[c] for c in before},
            "status_batch": (bt or {}).get("status"), "rows_batch": (bt or {}).get("row_count") or (bt or {}).get("rows_total")}


async def k19_daily_sales_validate_n5(C, X):
    db = X["db"]
    pm = X["pms"][0]["id"]
    used = {d["sales_date"] async for d in db.daily_sales.find({"outlet_id": X["cfs"], "deleted_at": None}, {"sales_date": 1})}
    from datetime import date, timedelta
    d = date(2026, 12, 10)
    while d.isoformat() in used:
        d -= timedelta(days=1)
    s, j, ok = await call(C["cfs"], "POST", "/api/outlet/daily-sales/draft", json={
        "outlet_id": X["cfs"], "sales_date": d.isoformat(), "revenue_buckets": [{"bucket": "food", "amount": 300000}],
        "payment_breakdown": [{"payment_method_id": pm, "amount": 300000}], "grand_total": 300000})
    ds = data(j) or {}
    if not ok:
        return {"setup_gagal": err(j)}
    await call(C["cfs"], "POST", f"/api/outlet/daily-sales/{ds['id']}/submit", json={})
    rr = await gather_n(5, lambda i: call(C["finance" if i % 2 else "finance2"], "POST", f"/api/outlet/daily-sales/{ds['id']}/validate", json={}))
    return {"hipotesis": "validasi daily sales memakai klaim atomik (outlet_service.py:285-292) → N=5 hanya 1 (kontrol).",
            "kode": counts(rr), "je": await db.journal_entries.count_documents({"source_type": "sales", "source_id": ds["id"], "deleted_at": None})}


async def main():
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot", env={**ENV, "RATE_LIMIT_PUBLIC_FORM": "100000"}) as app:
        quiet()
        C = await clients(app)
        C["anon"] = await app.client()
        X = await ctx(app, C)
        only = os.environ.get("ONLY", "")
        for eid, fn in (("K01_nomor_seri", k01_number_series), ("K02_approve_ganda_entitas", k02_double_approve),
                        ("K03_approve_vs_reject", k03_approve_vs_reject), ("K04_voucher_approve_vs_void", k04_voucher_approve_vs_void),
                        ("K05_reimburse_bayar_ganda", k05_reimburse_double_pay), ("K06_ar_receipt_parsial", k06_ar_partial_latency),
                        ("K07_credit_note_n5", k07_credit_note_n5), ("K08_urgent_purchase_n5", k08_urgent_purchase_n5),
                        ("K09_kas_kecil_overdraw", k09_petty_overdraw), ("K10_voucher_redeem_n10", k10_voucher_redeem_n10),
                        ("K11_loyalty", k11_loyalty), ("K12_service_charge_n5", k12_service_charge_n5),
                        ("K13_payroll", k13_payroll), ("K14_gr_parsial_dua_user", k14_gr_partial_two_users),
                        ("K15_opname_submit", k15_opname_submit), ("K16_transfer", k16_transfer_receive),
                        ("K17_reservasi", k17_reservation), ("K18_import_commit", k18_import_commit),
                        ("K19_daily_sales_validate_n5", k19_daily_sales_validate_n5)):
            if only and not any(eid.startswith(o) for o in only.split(",")):
                continue
            await R.run(eid, fn, C, X)
    R.dump()

asyncio.run(main())
