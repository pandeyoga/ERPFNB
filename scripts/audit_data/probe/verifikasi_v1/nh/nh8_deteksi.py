"""R4 kelompok 8 — deteksi: buat ulang kerusakan yang terbukti (R4) dalam satu DB, lalu jalankan pemeriksa bawaan
(AI Auditor non-LLM, _anomaly scan_all, inventory_vs_gl, rekonsiliasi AR, checklist tutup buku, petty_cash/transfers/
three_way, schema_diagnose) SEBELUM dan SESUDAH kerusakan → kerusakan mana yang tertangkap, mana yang tidak.

Pemakaian: AUDIT_WORKDIR=$AUDIT_WORK_DIR/work_d python nh8_deteksi.py   (hasil → out/nh8_deteksi.json)
"""
import asyncio
import importlib.util
import json
import os
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone

os.environ.setdefault("AUDIT_WORKDIR", os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(__import__("tempfile").gettempdir(), "erp_audit"), "work_d"))
from nhlib import *  # noqa

R = Rec("nh8_deteksi")
TODAY = "2026-12-11"
DMG: dict[str, dict] = {}     # nama kerusakan → {ids, fakta}


def mark(name, ids, **facts):
    DMG[name] = {"ids": [i for i in ids if i], **facts}


async def ground_truth(db):
    from services import gl_mapping
    m = await gl_mapping.get_mapping()
    ar_coa, ap_coa = m.get("ar_receivable"), m.get("accounts_payable")
    gl = Counter()
    async for je in db.journal_entries.find({"deleted_at": None, "status": {"$nin": ["void", "draft"]}}, {"lines": 1}):
        for l in je.get("lines", []):
            gl[l.get("coa_id")] += float(l.get("dr") or 0) - float(l.get("cr") or 0)
    ar_sub = sum([float(d.get("outstanding") or 0) async for d in db.ar_invoices.find({"deleted_at": None, "status": {"$nin": ["draft", "cancelled", "void"]}})])
    ap_sub = sum([float(d.get("balance") or 0) async for d in db.ap_ledgers.find({"deleted_at": None, "status": {"$nin": ["void", "cancelled"]}})])
    return {"ar_buku_pembantu": round(ar_sub, 2), "ar_gl": round(gl[ar_coa], 2), "ar_selisih": round(ar_sub - gl[ar_coa], 2),
            "ap_buku_pembantu": round(ap_sub, 2), "ap_gl": round(-gl[ap_coa], 2), "ap_selisih": round(ap_sub + gl[ap_coa], 2)}


async def run_checkers(app, label):
    db = app.db
    out = {}
    admin = await admin_user(db)
    ev0 = {e["_id"] async for e in db.anomaly_events.find({}, {"_id": 1})}
    from services._anomaly.batch import scan_all
    from services.ai_audit import auditor
    from services.ai_finance import reconcile, close
    from services import _ar as ar_service

    async def safe(name, coro):
        try:
            out[name] = await coro
        except Exception as e:  # noqa: BLE001
            out[name] = {"EXCEPTION": f"{type(e).__name__}: {str(e)[:200]}"}
    await safe("anomaly_scan_all", scan_all(as_of_date=TODAY, days=30))
    await safe("ai_auditor", auditor.run(days=400))
    await safe("inventory_vs_gl", reconcile.inventory_vs_gl(admin, as_of="2026-12-31"))
    await safe("petty_cash", reconcile.petty_cash(admin))
    await safe("transfers", reconcile.transfers(admin))
    await safe("three_way", reconcile.three_way(admin, days=60))
    await safe("ar_recon_2026_12", ar_service.reconciliation_report("2026-12"))
    for per in ("2026-09", "2026-12"):
        await safe(f"close_checklist_{per}", close.checklist(per, admin, use_ai=False))
    new_events = [e async for e in db.anomaly_events.find({"_id": {"$nin": list(ev0)}}, {"_id": 0})]
    out["anomaly_events_baru"] = new_events
    spec = importlib.util.spec_from_file_location("schema_diagnose", str(BACKEND / "scripts" / "schema_diagnose.py"))
    sd = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sd)
    try:
        rep = await asyncio.to_thread(sd.collect, app.sync)
        out["schema_diagnose"] = rep
        with open(f"{OUT}/nh8_schema_diagnose_{label}.md", "w") as f:
            f.write(sd.render_markdown(rep))
    except Exception as e:  # noqa: BLE001
        out["schema_diagnose"] = {"EXCEPTION": f"{type(e).__name__}: {str(e)[:200]}"}
    out["ground_truth"] = await ground_truth(db)
    return out


# ---------------------------------------------------------------- kerusakan
async def inv(C, amount, label):
    s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
        "customer_name": f"PT R4 {label}", "invoice_date": TODAY, "due_date": "2026-12-31",
        "lines": [{"description": f"R4 {label}", "qty": 1, "unit_price": amount}]})
    d = data(j)
    await call(C["finance"], "POST", f"/api/ar/invoices/{d['id']}/send", json={})
    return await C["_db"].ar_invoices.find_one({"id": d["id"]}, {"_id": 0})


async def mk_po(C, X, qty=10, cost=8000, item=None, unit=None):
    it = item or X["items"][2]
    v = X["vendors"][0]
    s, j, ok = await call(C["procurement"], "POST", "/api/procurement/pos", json={
        "vendor_id": v["id"], "outlet_id": X["cfs"], "order_date": TODAY,
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty": qty, "unit": unit or it.get("unit_default") or "pcs",
                   "unit_cost": cost, "tax_rate": 0}]})
    po = data(j)
    await call(C["procurement"], "POST", f"/api/procurement/pos/{po['id']}/submit")
    await approve_all(C, "/api/procurement/pos", po["id"], ["admin", "finance", "exec"])
    return po, it, v


async def step(name, fn):
    try:
        await fn()
    except BaseException as e:  # noqa: BLE001
        import traceback
        DMG.setdefault(name, {"ids": []})["SETUP_ERROR"] = f"{type(e).__name__}: {str(e)[:200]}"
        DMG[name]["tb"] = traceback.format_exc()[-600:]
    print(f"[nh8] {name}: " + json.dumps({k: v for k, v in DMG.get(name, {}).items() if k != "tb"}, default=str)[:600], flush=True)


async def damage(app, C, X):
    db = X["db"]
    ba = X["banks"][0]
    C["_db"] = db

    async def d01():   # reimburse dibayar 2x (K05)
        u = await db.users.find_one({"email": ROLES["cfs"]})
        emp = await db.employees.find_one({"user_id": u["id"]}) or await db.employees.find_one({"outlet_id": X["cfs"], "deleted_at": None})
        await db.employees.update_one({"id": emp["id"]}, {"$set": {"user_id": u["id"]}})
        s, j, ok = await call(C["cfs"], "POST", "/api/me/reimbursements", json={"date": TODAY, "category": "transport", "amount": 120000, "description": "R4 D01"})
        rb = data(j)
        await call(C["hrm"], "POST", f"/api/hr/reimbursements/{rb['id']}/approve", json={})
        body = {"direction": "out", "account_id": ba["id"], "date": TODAY, "source": {"type": "reimbursement", "id": rb["id"]},
                "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 120000}], "description": "R4 D01"}
        rr = await asyncio.gather(call(C["finance"], "POST", "/api/finance/cash-bank/vouchers", json=body),
                                  call(C["finance2"], "POST", "/api/finance/cash-bank/vouchers", json=body))
        vids = [(data(j) or {}).get("id") for s, j, ok in rr if ok]
        for v in vids:
            await call(C["admin"], "POST", f"/api/finance/cash-bank/vouchers/{v}/approve", json={})
        jes = [x["id"] async for x in db.journal_entries.find({"source_id": {"$in": vids}, "deleted_at": None})]
        mark("D01_reimburse_bayar_2x", vids + jes + [rb["id"]], voucher=len(vids), je=len(jes), kas_keluar=120000 * len(jes), seharusnya=120000)

    async def d02():   # AR lost update (K06 latensi asimetris)
        a = await inv(C, 1_000_000, "D02")
        with fault("journal_entries", "find_one", mode="delay", delay=0.05,
                   pred=lambda a_, k_: bool(a_) and isinstance(a_[0], dict) and a_[0].get("source_type") == "ar_receipt"):
            await asyncio.gather(call(C["finance"], "POST", f"/api/ar/invoices/{a['id']}/receipt", json={"amount": 300000, "receipt_date": TODAY, "bank_account_id": ba["id"]}),
                                 call(C["finance2"], "POST", f"/api/ar/invoices/{a['id']}/receipt", json={"amount": 700000, "receipt_date": TODAY, "bank_account_id": ba["id"]}))
        d = await db.ar_invoices.find_one({"id": a["id"]})
        mark("D02_ar_lost_update", [a["id"]], invoice_no=a.get("invoice_no"), outstanding_tercatat=d.get("outstanding"), seharusnya=0, status=d.get("status"))

    async def d03():   # CN approve ganda (K07)
        b = await inv(C, 1_000_000, "D03")
        s, j, ok = await call(C["finance"], "POST", "/api/finance/credit-notes", json={
            "kind": "ar_credit_note", "invoice_id": b["id"], "amount": 100000, "reason": "R4 D03", "date": TODAY, "settlement": "offset"})
        cn = data(j)
        await gather_n(5, lambda i: call(C["admin" if i % 2 == 0 else "admin2"], "POST", f"/api/finance/credit-notes/{cn['id']}/approve", json={}))
        d = await db.ar_invoices.find_one({"id": b["id"]})
        mark("D03_cn_approve_ganda", [b["id"], cn["id"]], outstanding_tercatat=d.get("outstanding"), seharusnya=900000,
             je_cn=await db.journal_entries.count_documents({"source_id": cn["id"], "deleted_at": None}))

    async def d04():   # urgent purchase approve 5x (K08)
        s, j, ok = await call(C["cfs"], "POST", "/api/outlet/urgent-purchases", json={
            "outlet_id": X["cfs"], "purchase_date": TODAY, "payment_method_id": X["petty"]["id"], "vendor_text": "Warung R4",
            "items": [{"name": "Gas LPG", "qty": 1, "total": 50000, "gl_account_id": X["coa_exp"]["id"]}]})
        up = data(j)
        await gather_n(5, lambda i: call(C["finance" if i % 2 else "finance2"], "POST", f"/api/outlet/urgent-purchases/{up['id']}/approve", json={}))
        rows = [r async for r in db.petty_cash_transactions.find({"ref_id": up["id"]})]
        mark("D04_urgent_purchase_5x", [up["id"]] + [r["id"] for r in rows], baris_kas_kecil=len(rows),
             je=await db.journal_entries.count_documents({"source_id": up["id"], "deleted_at": None}), lebih_potong=50000 * (len(rows) - 1))

    async def d05():   # kas kecil minus (K09)
        from services.outlet_service import petty_cash_balance
        b0 = await petty_cash_balance(X["rst"])
        amt = round(max(b0, 100000) * 0.4, 0)
        await gather_n(5, lambda i: call(C["rst"], "POST", "/api/outlet/petty-cash", json={
            "outlet_id": X["rst"], "type": "purchase", "amount": amt, "txn_date": TODAY, "description": f"R4 D05 #{i}", "gl_account_id": X["coa_exp"]["id"]}))
        mark("D05_kas_kecil_minus", [], saldo_awal=b0, saldo_akhir=await petty_cash_balance(X["rst"]))

    async def d06():   # payroll ALL ∥ CFS 2026-09 → keduanya posted (K13a)
        await db.payroll_cycles.delete_many({"period": "2026-09"})
        rr = await asyncio.gather(call(C["hrm"], "POST", "/api/hr/payroll", json={"period": "2026-09"}),
                                  call(C["hrm2"], "POST", "/api/hr/payroll", json={"period": "2026-09", "outlet_id": X["cfs"]}))
        pids = [(data(j) or {}).get("id") for s, j, ok in rr if ok]
        res = []
        for p in pids:
            a = await call(C["admin"], "POST", f"/api/hr/payroll/{p}/approve", json={})
            q = await call(C["admin"], "POST", f"/api/hr/payroll/{p}/post", json={})
            res.append(brief([a, q]))
        jes = [x async for x in db.journal_entries.find({"source_id": {"$in": pids}, "deleted_at": None})]
        mark("D06_payroll_ganda_2026_09", pids + [x["id"] for x in jes], approve_post=res, je=[je_sum(x) for x in jes])

    async def d07():   # SC ganda diposting (K24)
        pick = None
        async for sc in db.service_charge_periods.find({"period": "2026-12", "deleted_at": None}):
            pick = sc["outlet_id"]
            break
        await db.service_charge_periods.delete_many({"period": "2026-12", "outlet_id": pick})
        await db.payroll_cycles.delete_many({"period": "2026-12"})
        await gather_n(3, lambda i: call(C["hro" if i % 2 else "hrm"], "POST", "/api/hr/service-charges/calculate", json={"period": "2026-12", "outlet_id": pick}))
        docs = [d async for d in db.service_charge_periods.find({"period": "2026-12", "outlet_id": pick, "deleted_at": None})]
        res = []
        for d in docs[:2]:
            a = await call(C["hrm"], "POST", f"/api/hr/service-charges/{d['id']}/approve", json={})
            p = await call(C["admin"], "POST", f"/api/hr/service-charges/{d['id']}/post", json={})
            res.append(brief([a, p]))
        jes = [x async for x in db.journal_entries.find({"source_id": {"$in": [d["id"] for d in docs]}, "deleted_at": None})]
        mark("D07_sc_ganda", [d["id"] for d in docs] + [x["id"] for x in jes], dokumen=len(docs), doc_no=sorted({d.get("doc_no") for d in docs}),
             approve_post=res, je=[je_sum(x) for x in jes])

    async def d08():   # GR crash → JE+GR+stok tanpa AP (T01 cancel)
        from services import procurement_service
        po, it, v = await mk_po(C, X)
        u = await user_with_perms(db, "procurement")
        with fault("ap_ledgers", "insert_one", mode="cancel"):
            try:
                await procurement_service.post_gr({"po_id": po["id"], "vendor_id": v["id"], "outlet_id": X["cfs"], "receive_date": TODAY, "tax_rate": 0,
                                                   "invoice_no": "INV-R4-D08", "lines": [{"item_id": it["id"], "qty_ordered": 10, "qty_received": 10, "unit_cost": 8000}]}, user=u)
            except BaseException:  # noqa: BLE001
                pass
        g = await db.goods_receipts.find_one({"po_id": po["id"]}) or {}
        mark("D08_gr_tanpa_ap", [g.get("id"), po["id"]], gr=bool(g), ap=await db.ap_ledgers.count_documents({"gr_id": g.get("id")}), nominal=80000)

    async def d09():   # payment run gagal tengah → run baru (T02)
        from services._finance import payment_runs
        pays = []
        for i in range(3):
            s, j, ok = await call(C["finance"], "POST", "/api/finance/payments", json={
                "payee_type": "other", "payee_text": f"R4 D09 {i}", "amount": 200000 + i * 1000, "description": f"R4 D09 #{i}",
                "gl_debit_id": X["coa_exp"]["id"], "bank_account_id": ba["id"], "request_date": TODAY})
            p = data(j)
            await call(C["finance"], "POST", f"/api/finance/payments/{p['id']}/submit")
            await call(C["admin"], "POST", f"/api/finance/payments/{p['id']}/approve", json={})
            pays.append(p["id"])
        s, j, ok = await call(C["finance"], "POST", "/api/finance/payment-runs", json={"payment_date": TODAY, "bank_account_id": ba["id"], "pay_ids": pays})
        run = data(j)
        await call(C["finance"], "POST", f"/api/finance/payment-runs/{run['id']}/confirm", json={})
        uf = await user_with_perms(db, "finance")
        with fault("payment_requests", "update_one", mode="raise", nth=2,
                   pred=lambda a, k: isinstance(a[1], dict) and (a[1].get("$set") or {}).get("status") == "paid"):
            try:
                await payment_runs.post_payment_run(run["id"], {}, user=uf)
            except Exception:  # noqa: BLE001
                pass
        await call(C["finance"], "POST", f"/api/finance/payment-runs/{run['id']}/cancel", json={"reason": "R4 D09"})
        left = [p for p in pays if (await db.payment_requests.find_one({"id": p}))["status"] == "approved"]
        s, j, ok = await call(C["finance"], "POST", "/api/finance/payment-runs", json={"payment_date": TODAY, "bank_account_id": ba["id"], "pay_ids": left})
        run2 = data(j) or {}
        await call(C["finance"], "POST", f"/api/finance/payment-runs/{run2.get('id')}/confirm", json={})
        await call(C["finance"], "POST", f"/api/finance/payment-runs/{run2.get('id')}/post", json={})
        cr = 0.0
        jes = [x async for x in db.journal_entries.find({"source_id": {"$in": [run["id"], run2.get("id")]}, "deleted_at": None})]
        for x in jes:
            cr += sum(float(l.get("cr") or 0) for l in x.get("lines", []))
        mark("D09_payment_run_ganda", [run["id"], run2.get("id")] + pays + [x["id"] for x in jes], kredit_bank=cr, seharusnya=603000)

    async def d10():   # payroll 2026-12 gagal tengah → batal → generate ulang (T03)
        from services._hr_payroll import cycle
        await db.payroll_cycles.delete_many({"period": "2026-12"})
        s, j, ok = await call(C["hrm"], "POST", "/api/hr/payroll", json={"period": "2026-12"})
        pc = data(j)
        await call(C["admin"], "POST", f"/api/hr/payroll/{pc['id']}/approve", json={})
        ua = await admin_user(db)
        with fault("employee_advances", "update_one", mode="raise", nth=2,
                   pred=lambda a, k: isinstance(a[1], dict) and "schedule.$.paid" in (a[1].get("$set") or {})):
            try:
                await cycle.post_payroll(pc["id"], user=ua)
            except Exception:  # noqa: BLE001
                pass
        await call(C["admin"], "POST", f"/api/hr/payroll/{pc['id']}/cancel", json={"reason": "R4 D10 gagal tengah"})
        s, j, ok = await call(C["hrm"], "POST", "/api/hr/payroll", json={"period": "2026-12"})
        pc2 = data(j) or {}
        await call(C["admin"], "POST", f"/api/hr/payroll/{pc2.get('id')}/approve", json={})
        await call(C["admin"], "POST", f"/api/hr/payroll/{pc2.get('id')}/post", json={})
        jes = [x async for x in db.journal_entries.find({"source_id": {"$in": [pc["id"], pc2.get("id")]}, "deleted_at": None})]
        mark("D10_payroll_je_ganda_2026_12", [pc["id"], pc2.get("id")] + [x["id"] for x in jes], je=[je_sum(x) for x in jes],
             status=[(await db.payroll_cycles.find_one({"id": i}) or {}).get("status") for i in (pc["id"], pc2.get("id"))])

    async def d11():   # write-off tanpa JE (mapping bad_debt_expense tidak ada di seed) (K22)
        w = await inv(C, 650000, "D11")
        r = await call(C["finance"], "POST", f"/api/ar/invoices/{w['id']}/write-off", json={"reason": "R4 D11"})
        d = await db.ar_invoices.find_one({"id": w["id"]})
        mark("D11_writeoff_tanpa_je", [w["id"]], kode=brief([r]), status=d.get("status"), outstanding=d.get("outstanding"),
             je=await db.journal_entries.count_documents({"source_type": "ar_write_off", "source_id": w["id"]}), nominal=650000)

    async def d12():   # receipt: JE ada, dokumen receipt tidak (T07)
        r = await inv(C, 500000, "D12")
        with fault("ar_receipts", "insert_one", mode="raise"):
            res = await call(C["finance"], "POST", f"/api/ar/invoices/{r['id']}/receipt", json={"amount": 200000, "receipt_date": TODAY, "bank_account_id": ba["id"]})
        d = await db.ar_invoices.find_one({"id": r["id"]})
        mark("D12_receipt_je_tanpa_dokumen", [r["id"]], kode=brief([res]), outstanding=d.get("outstanding"),
             receipts=await db.ar_receipts.count_documents({"invoice_id": r["id"]}),
             je=await db.journal_entries.count_documents({"source_type": "ar_receipt", "description": {"$regex": r.get("invoice_no") or "x"}, "deleted_at": None}))

    async def d13():   # penyusutan periode tertutup: entri & akumulasi tanpa JE (S03)
        acc = await db.chart_of_accounts.find_one({"name": {"$regex": "kumulasi|ccum", "$options": "i"}, "deleted_at": None}) or X["coa_exp"]
        s, j, ok = await call(C["finance"], "POST", "/api/assets", json={
            "name": "R4 D13 Oven", "category": "EQUIPMENT", "purchase_date": "2026-01-15", "purchase_cost": 24000000, "useful_life_years": 4,
            "coa_dep_exp_id": X["coa_exp"]["id"], "coa_accum_dep_id": acc["id"], "coa_asset_id": acc["id"]})
        a = data(j)
        per = await db.accounting_periods.find_one({"period": "2026-11"})
        await db.accounting_periods.update_one({"period": "2026-11"}, {"$set": {"status": "closed", "locked": True}})
        r = await call(C["finance"], "POST", f"/api/assets/{a['id']}/depreciation/post", json={"period": "2026-11"})
        await db.accounting_periods.update_one({"period": "2026-11"}, {"$set": {"status": (per or {}).get("status", "open"), "locked": (per or {}).get("locked", False)}})
        # juga periode berjalan yang sah (2026-12) → harus ada JE; checklist tutup buku 2026-12 seharusnya "beres"
        r2 = await call(C["finance"], "POST", f"/api/assets/{a['id']}/depreciation/post", json={"period": "2026-12"})
        e = await db.depreciation_entries.find_one({"asset_id": a["id"], "period": "2026-11"}) or {}
        mark("D13_penyusutan_tanpa_je", [a["id"]], kode=brief([r, r2]), entri_2026_11=bool(e), je_id_2026_11=e.get("je_id"),
             je_2026_12=await db.journal_entries.count_documents({"source_type": "fixed_asset_dep", "source_id": f"{a['id']}:2026-12", "deleted_at": None}),
             akumulasi=(await db.fixed_assets.find_one({"id": a["id"]})).get("accumulated_dep"))

    async def d14():   # receipt ∥ write-off (dengan mapping) → AR dikredit 2x (K22)
        from services import gl_mapping as _glm
        await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {"value.bad_debt_expense": X["coa_exp"]["id"]}})
        _glm._cache = None
        q = await inv(C, 1_000_000, "D14")
        rr = await asyncio.gather(call(C["finance"], "POST", f"/api/ar/invoices/{q['id']}/receipt", json={"amount": 1_000_000, "receipt_date": TODAY, "bank_account_id": ba["id"]}),
                                  call(C["finance2"], "POST", f"/api/ar/invoices/{q['id']}/write-off", json={"reason": "R4 D14"}))
        d = await db.ar_invoices.find_one({"id": q["id"]})
        jes = [x async for x in db.journal_entries.find({"source_type": {"$in": ["ar_receipt", "ar_write_off"]}, "description": {"$regex": q.get("invoice_no") or "x"}, "deleted_at": None})]
        mark("D14_receipt_dan_writeoff", [q["id"]] + [x["id"] for x in jes], kode=brief(rr), status=d.get("status"),
             je=[(x.get("source_type"), je_sum(x)) for x in jes])

    async def d15():   # GR dalam gram untuk item kg (B05)
        kg = next((x for x in X["items"] if (x.get("unit_default") or "").lower() == "kg"), None)
        po2, it, v = await mk_po(C, X, qty=2000, cost=50, item=kg, unit="g")
        oh0 = await onhand(db, X["cfs"], kg["id"])
        s, j, ok = await call(C["procurement"], "POST", "/api/procurement/grs", json={
            "po_id": po2["id"], "vendor_id": v["id"], "outlet_id": X["cfs"], "receive_date": TODAY, "tax_rate": 0, "invoice_no": "INV-R4-D15",
            "lines": [{"item_id": kg["id"], "qty_ordered": 2000, "qty_received": 2000, "unit_cost": 50}]})
        mark("D15_gr_gram_untuk_kg", [(data(j) or {}).get("id"), po2["id"]], kode=brief([(s, j, ok)]),
             stok_kg_bertambah=round(await onhand(db, X["cfs"], kg["id"]) - oh0, 3), item=kg.get("name"))

    async def d16():   # POST uang diulang (Idempotency-Key diabaikan) (W04)
        hdr = {"Idempotency-Key": str(uuid.uuid4())}
        body = {"direction": "out", "account_id": ba["id"], "date": TODAY, "description": "R4 D16 retry",
                "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 155000}], "post_now": True}
        rr = [await call(C["admin"], "POST", "/api/finance/cash-bank/vouchers", json=body, headers=hdr) for _ in range(2)]
        ids = [(data(j) or {}).get("id") for s, j, ok in rr]
        jes = [(data(j) or {}).get("journal_entry_id") for s, j, ok in rr]
        mark("D16_voucher_retry_2x", ids + jes, kode=brief(rr))

    async def d17():   # voucher diskon diredeem 10x (K10)
        s, j, ok = await call(C["admin"], "POST", "/api/hr/vouchers/issue", json={"qty": 1, "value": 50000, "purpose": "marketing", "outlet_id": X["cfs"], "notes": "R4 D17"})
        vv = (data(j).get("vouchers") or [{}])[0]
        rr = await gather_n(10, lambda i: call(C["admin" if i % 2 else "admin2"], "POST", f"/api/hr/vouchers/{vv['code']}/redeem", json={"outlet_id": X["cfs"], "ref": f"KASIR-{i}"}))
        mark("D17_voucher_redeem_10x", [vv["id"]], kode=counts(rr))

    async def d18():   # void voucher yang sudah direkonsiliasi (V02)
        s, j, ok = await call(C["admin"], "POST", "/api/finance/cash-bank/vouchers", json={
            "direction": "out", "account_id": ba["id"], "date": TODAY, "description": "R4 D18", "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 275000}], "post_now": True})
        vr = data(j)
        await db.journal_entries.update_one({"id": vr["journal_entry_id"]}, {"$set": {"reconciled_at": datetime.now(timezone.utc).isoformat(), "reconciled_session_id": "r4"}})
        r = await call(C["admin"], "POST", f"/api/finance/cash-bank/vouchers/{vr['id']}/void", json={"reason": "R4 D18"})
        v1 = await db.cash_vouchers.find_one({"id": vr["id"]})
        mark("D18_void_voucher_terekonsiliasi", [vr["id"], vr["journal_entry_id"], v1.get("reversal_je_id")], kode=brief([r]))

    async def d19():   # invoice vendor sama, beda huruf besar/kecil → 2 GR + 2 AP (B05)
        out = []
        for no in ("INV-R4-D19", "inv-r4-d19"):
            po, it, v = await mk_po(C, X, qty=5, cost=7000)
            s, j, ok = await call(C["procurement"], "POST", "/api/procurement/grs", json={
                "po_id": po["id"], "vendor_id": v["id"], "outlet_id": X["cfs"], "receive_date": TODAY, "tax_rate": 0, "invoice_no": no,
                "lines": [{"item_id": it["id"], "qty_ordered": 5, "qty_received": 5, "unit_cost": 7000}]})
            out.append(((data(j) or {}).get("id"), s))
        aps = [a["id"] async for a in db.ap_ledgers.find({"gr_id": {"$in": [g for g, _ in out]}})]
        mark("D19_invoice_vendor_kembar_beda_huruf", [g for g, _ in out] + aps, gr=out, ap=len(aps))

    async def d20():   # hapus vendor yang masih punya AP belum lunas (V03)
        vendor = X["vendors"][1] if len(X["vendors"]) > 1 else X["vendors"][0]
        open_ap = await db.ap_ledgers.count_documents({"vendor_id": vendor["id"], "status": {"$nin": ["paid", "void"]}, "deleted_at": None})
        r = await call(C["admin"], "DELETE", f"/api/master/vendors/{vendor['id']}")
        mark("D20_vendor_dihapus_ada_ap", [vendor["id"]], kode=brief([r]), ap_belum_lunas=open_ap)

    for name, fn in (("D01", d01), ("D02", d02), ("D03", d03), ("D04", d04), ("D05", d05), ("D06", d06), ("D07", d07),
                     ("D08", d08), ("D09", d09), ("D10", d10), ("D11", d11), ("D12", d12), ("D13", d13), ("D14", d14),
                     ("D15", d15), ("D16", d16), ("D17", d17), ("D18", d18), ("D19", d19), ("D20", d20)):
        if os.environ.get("ONLY") and name not in os.environ["ONLY"].split(","):
            continue
        await step(name, fn)


def _rows(r, keys, flt=None):
    if not isinstance(r, dict):
        return r
    return [{k: x.get(k) for k in keys} for x in (r.get("rows") or []) if (flt is None or flt(x))]


def _close(c):
    if not isinstance(c, dict):
        return c
    return {i["key"]: [i.get("jumlah"), i.get("nominal"), i.get("status"), (i.get("rincian") or "")[:60]] for i in c.get("checklist") or []} | \
        {"_siap_tutup": c.get("siap_tutup"), "_fluktuasi": [(f["akun"], f["selisih"]) for f in c.get("fluktuasi") or []][:6]}


def _schema(r):
    if not isinstance(r, dict) or "EXCEPTION" in r:
        return r
    orph = {f"{x['collection']}.{x['field']}": [x.get("orphans"), x.get("soft_deleted_target")] for x in r.get("orphans") or []
            if x.get("orphans") or x.get("soft_deleted_target")}
    return {"duplicate_keys": r.get("duplicate_keys"), "orphans": orph, "mixed_types": len((r.get("flags") or {}).get("mixed_types") or [])}


async def main():
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot", env=ENV) as app:
        quiet()
        C = await clients(app, dup=("admin", "finance", "procurement", "hrm", "cfs", "hro"))
        X = await ctx(app, C)
        base = await run_checkers(app, "sebelum")
        print("[nh8] checker sebelum selesai", flush=True)
        await damage(app, C, X)
        after = await run_checkers(app, "sesudah")
        print("[nh8] checker sesudah selesai", flush=True)
        new_ev = after["anomaly_events_baru"]
        tw_ids = {x.get("gr_id") for x in (after.get("three_way") or {}).get("rows") or [] if x.get("status") != "cocok"}
        hits = {}
        for name, d in DMG.items():
            ids = [i for i in d.get("ids") or [] if i]
            ev = [(e.get("type"), (e.get("title") or "")[:90]) for e in new_ev if ids and any(i in json.dumps(e, default=str) for i in ids)]
            tw = [i for i in ids if i in tw_ids]
            hits[name] = {"anomaly_events": ev, "three_way": [(x.get("gr"), x.get("keterangan")) for x in (after.get("three_way") or {}).get("rows") or [] if x.get("gr_id") in tw]}
        outlets = {X["cfs"]: "CFS", X["rst"]: "RST"}
        def pick(r, keys):
            return _rows(r, keys, lambda x: x.get("outlet_id") in outlets)
        snap = lambda o: {  # noqa: E731
            "ground_truth": o["ground_truth"],
            "anomaly_scan_all": o.get("anomaly_scan_all"),
            "ai_auditor": o.get("ai_auditor"),
            "inventory_vs_gl_cfs_rst": pick(o.get("inventory_vs_gl"), ("toko", "nilai_kartu_stok", "saldo_gl", "selisih", "status")),
            "inventory_vs_gl_ringkasan": (o.get("inventory_vs_gl") or {}).get("ringkasan") if isinstance(o.get("inventory_vs_gl"), dict) else o.get("inventory_vs_gl"),
            "petty_cash_cfs_rst": pick(o.get("petty_cash"), ("toko", "saldo_buku", "saldo_gl", "selisih", "status", "keterangan")),
            "three_way_ringkasan": (o.get("three_way") or {}).get("ringkasan") if isinstance(o.get("three_way"), dict) else o.get("three_way"),
            "transfers_ringkasan": (o.get("transfers") or {}).get("ringkasan") if isinstance(o.get("transfers"), dict) else o.get("transfers"),
            "ar_recon_2026_12": o.get("ar_recon_2026_12"),
            "close_2026_09": _close(o.get("close_checklist_2026-09")),
            "close_2026_12": _close(o.get("close_checklist_2026-12")),
            "schema": _schema(o.get("schema_diagnose")),
        }
        R.add("kerusakan", **{k: {kk: vv for kk, vv in v.items() if kk != "tb"} for k, v in DMG.items()})
        R.add("errors_setup", **{k: v.get("tb") for k, v in DMG.items() if v.get("tb")})
        R.add("sebelum", **snap(base))
        R.add("sesudah", **snap(after))
        R.add("event_baru", per_jenis=dict(Counter(e.get("type") for e in new_ev)),
              contoh=[(e.get("type"), (e.get("title") or "")[:100]) for e in new_ev][:60])
        R.add("tertangkap_per_kerusakan", **hits)
        for k in ("kerusakan", "sebelum", "sesudah", "event_baru", "tertangkap_per_kerusakan"):
            print(f"[nh8] {k}: " + json.dumps(R.res[k], default=str, ensure_ascii=False)[:4000], flush=True)
    R.dump()

asyncio.run(main())
