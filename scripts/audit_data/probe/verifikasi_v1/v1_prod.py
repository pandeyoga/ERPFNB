"""V1 — verifikasi adversarial pada konfigurasi MIRIP PRODUKSI (bukan data demo).

DB `audit_verifikasi_1` (mongomock in-process, di-drop di akhir). Boot seed="none" → `seed.seed_production.init_production`
(COA_TREE + gl_mapping bawaan + Super Admin; persis yang dijalankan deploy/install.sh) → reboot (ensure_default_accounts).
Kata sandi admin dibuat acak di memori, tidak dicetak.

Menguji:
  P1  E-06/A1-05/B-01/R4-16  write-off di COA produksi → JE?
  P2  E-02/A1-04/R4-17       aset dibuat seperti UI (tanpa field COA) → akun? penyusutan → JE?
  P3  E-08/A1-07             payment PPh 23 seperti PaymentForm.jsx (wh_coa_id dicari dari kode 2113) → JE?
  P4  R4-26/E-41             AR invoice include_ppn bawaan UI → tarif?
  P5  E-18/A1-01/R4-23       celah periode SETELAH UI memanggil GET /finance/periods?year= (auto-isi 12 bulan)
                             + sisa celah: posting ke tahun sebelum go-live
"""
import asyncio
import json
import os
import secrets
import sys

import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "harness"))
from auditpaths import work  # noqa: E402
os.environ.setdefault("AUDIT_WORKDIR", work("verifikasi_v1", "work_prod"))
from boot import App  # noqa: E402


def d(r):
    try:
        j = r.json()
    except Exception:  # noqa: BLE001
        return {"_raw": r.text[:300]}
    return j.get("data") if isinstance(j, dict) and "data" in j else j


def e(r):
    try:
        j = r.json()
        return (j.get("errors") or [{}])[0].get("message", "")[:160]
    except Exception:  # noqa: BLE001
        return r.text[:160]


async def main():
    out = {}
    async with App(db_name="audit_verifikasi_1", seed="none", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        from seed.seed_production import init_production
        pw = secrets.token_urlsafe(18)
        email = "verif.admin@fnbgroup.id"
        res = await init_production(email=email, password=pw, company="Verifikasi Group")
        out["init_production"] = {k: v for k, v in res.items() if k != "email"}
        await app.reboot()                          # ensure_default_accounts (ar_receivable, ar_revenue, ...)
        db = app.db
        c = await app.client(email, pw)
        coa = {x["code"]: x async for x in db.chart_of_accounts.find({"deleted_at": None}, {"_id": 0})}
        gm = ((await db.system_settings.find_one({"key": "gl_mapping"})) or {}).get("value") or {}
        out["coa_count"] = len(coa)
        out["coa_exists"] = {k: (k in coa) for k in ["1201", "6500", "1501", "1511", "1513", "1519", "1601", "6101",
                                                     "1001", "8001", "7001", "3200", "3300", "2112", "2113", "2114"]}
        out["gl_mapping_has"] = {k: bool(gm.get(k)) for k in ["ar_receivable", "ar_revenue", "bad_debt_expense",
                                                              "withholding_pph23", "withholding_pph42", "bank_default"]}

        # ---------- P1 write-off ----------
        p1 = {}
        r = await c.post("/api/ar/customers", json={"name": "PT Pelanggan Uji", "code": "CUST-V1"})
        p1["customer"] = r.status_code
        cust = d(r) if r.status_code < 400 else None
        r = await c.post("/api/ar/invoices", json={"customer_id": (cust or {}).get("id"), "customer_name": "PT Pelanggan Uji",
                                                   "invoice_date": "2026-12-01", "credit_terms_days": 1, "auto_post": True,
                                                   "lines": [{"description": "Katering", "qty": 1, "unit_price": 1_000_000,
                                                              "include_ppn": False}]})
        p1["create_invoice"] = r.status_code if r.status_code < 400 else (r.status_code, e(r))
        inv = d(r) if r.status_code < 400 else {}
        if inv:
            inv_db = await db.ar_invoices.find_one({"id": inv["id"]})
            p1["status_after_create"] = inv_db.get("status")
            if inv_db.get("status") == "draft":
                r = await c.post(f"/api/ar/invoices/{inv['id']}/send", json={})
                p1["send"] = r.status_code if r.status_code < 400 else (r.status_code, e(r))
            je_before = await db.journal_entries.count_documents({"source_type": "ar_write_off"})
            r = await c.post(f"/api/ar/invoices/{inv['id']}/write-off", json={"reason": "uji verifikasi"})
            p1["write_off"] = r.status_code if r.status_code < 400 else (r.status_code, e(r))
            p1["write_off_resp_je_id"] = (d(r) or {}).get("je_id") if r.status_code < 400 else None
            inv_db = await db.ar_invoices.find_one({"id": inv["id"]})
            p1["invoice_after"] = {"status": inv_db.get("status"), "outstanding": inv_db.get("outstanding"),
                                   "write_off_je_id": inv_db.get("write_off_je_id")}
            p1["je_ar_write_off_added"] = await db.journal_entries.count_documents({"source_type": "ar_write_off"}) - je_before
            # saldo GL 1201 vs subledger
            dr = cr = 0.0
            async for j in db.journal_entries.find({"status": "posted", "deleted_at": None}):
                for ln in j.get("lines") or []:
                    if ln.get("coa_id") == coa["1201"]["id"]:
                        dr += float(ln.get("dr") or 0); cr += float(ln.get("cr") or 0)
            p1["gl_1201_balance"] = round(dr - cr, 2)
            p1["subledger_outstanding_total"] = sum([float(x.get("outstanding") or 0) async for x in
                                                     db.ar_invoices.find({"deleted_at": None})])
        out["P1_write_off_prod_coa"] = p1

        # ---------- P2 fixed asset seperti UI (tanpa field COA) ----------
        p2 = {}
        r = await c.post("/api/assets", json={"name": "Oven Kombi", "category": "MACH", "purchase_date": "2026-01-10",
                                              "purchase_cost": 120_000_000, "salvage_value": 0, "useful_life_years": 10})
        p2["create"] = r.status_code if r.status_code < 400 else (r.status_code, e(r))
        a = d(r) if r.status_code < 400 else {}
        if a:
            adb = await db.fixed_assets.find_one({"id": a["id"]})
            p2["coa_fields"] = {k: adb.get(k) for k in ("coa_asset_id", "coa_accum_dep_id", "coa_dep_exp_id")}
            je0 = await db.journal_entries.count_documents({"source_type": "fixed_asset_dep"})
            r = await c.post(f"/api/assets/{a['id']}/depreciation/post", json={"period": "2026-11"})
            p2["depreciation_post"] = r.status_code if r.status_code < 400 else (r.status_code, e(r))
            ent = await db.depreciation_entries.find_one({"asset_id": a["id"], "period": "2026-11"})
            p2["dep_entry"] = {"exists": bool(ent), "je_id": (ent or {}).get("je_id"), "dep_amount": (ent or {}).get("dep_amount")}
            p2["je_fixed_asset_dep_added"] = await db.journal_entries.count_documents({"source_type": "fixed_asset_dep"}) - je0
            adb = await db.fixed_assets.find_one({"id": a["id"]})
            p2["asset_accumulated_dep"] = adb.get("accumulated_dep")
            from services.ai_finance import close as close_mod  # checklist tutup buku
            try:
                admin_u = await db.users.find_one({"email": email}, {"_id": 0, "password_hash": 0})
                ck = await close_mod.checklist("2026-11", admin_u)
                if isinstance(ck, dict):
                    items = ck.get("items") or ck.get("checks") or []
                    p2["checklist_depreciation"] = [x for x in items if "depreciation" in json.dumps(x, default=str)][:1] or str(ck)[:600]
            except Exception as ex:  # noqa: BLE001
                p2["checklist_err"] = str(ex)[:120]
        out["P2_fixed_asset_prod_coa"] = p2

        # ---------- P3 payment PPh 23 seperti PaymentForm.jsx ----------
        p3 = {}
        r = await c.post("/api/master/bank-accounts", json={"code": "BCA-V1", "name": "BCA Operasional", "bank_name": "BCA",
                                                            "account_no": "000", "gl_account_id": coa["1110"]["id"], "active": True})
        p3["bank"] = r.status_code if r.status_code < 400 else (r.status_code, e(r))
        ba = d(r) if r.status_code < 400 else None
        wh_coa_ui = (coa.get("2113") or {}).get("id") or ""        # PaymentForm.jsx: find("2113")?.id || ""
        p3["ui_wh_coa_id"] = wh_coa_ui or "(kosong — kode 2113 tidak ada di COA produksi)"
        exp_coa = next((v for k, v in coa.items() if v.get("type") == "expense" and v.get("is_postable")), None)
        gross, rate = 10_000_000, 0.02
        r = await c.post("/api/finance/payments", json={
            "payee_type": "vendor", "payee_text": "CV Jasa Kebersihan", "description": "Jasa kebersihan Nov",
            "amount": gross, "gl_debit_id": exp_coa["id"], "bank_account_id": (ba or {}).get("id"),
            "wh_type": "pph23", "wh_subtype": "jasa", "wh_rate": rate, "wh_amount": round(gross * rate), "wh_coa_id": wh_coa_ui})
        p3["create_payment"] = r.status_code if r.status_code < 400 else (r.status_code, e(r))
        pay = d(r) if r.status_code < 400 else None
        if pay:
            await db.payment_requests.update_one({"id": pay["id"]}, {"$set": {"status": "approved"}})  # rantai approval bukan objek uji
            r = await c.post(f"/api/finance/payments/{pay['id']}/mark-paid", json={"payment_date": "2026-12-10", "payment_ref": "TRF-1"})
            p3["mark_paid"] = r.status_code if r.status_code < 400 else (r.status_code, e(r))
            pdb = await db.payment_requests.find_one({"id": pay["id"]})
            je = await db.journal_entries.find_one({"id": pdb.get("journal_entry_id")}) if pdb.get("journal_entry_id") else None
            code_of = {v["id"]: k for k, v in coa.items()}
            p3["je_lines"] = [(code_of.get(ln.get("coa_id")), ln.get("dr"), ln.get("cr")) for ln in (je or {}).get("lines") or []]
            p3["withholding_tx"] = await db.withholding_transactions.count_documents({"source_id": pay["id"]})
            p3["payment_wh_amount"] = pdb.get("wh_amount")
        out["P3_payment_pph23_prod_coa"] = p3

        # ---------- P4 PPN AR bawaan ----------
        r = await c.post("/api/ar/invoices", json={"customer_id": (cust or {}).get("id"), "customer_name": "PT Pelanggan Uji",
                                                   "invoice_date": "2026-12-02",
                                                   "lines": [{"description": "Katering", "qty": 1, "unit_price": 1_000_000,
                                                              "include_ppn": True}]})
        inv2 = d(r) if r.status_code < 400 else {}
        out["P4_ar_ppn_default"] = {"create": r.status_code, "subtotal": inv2.get("subtotal"),
                                    "tax_amount": inv2.get("tax_amount"), "total": inv2.get("total")}

        # ---------- P5 celah periode setelah UI auto-isi ----------
        p5 = {}
        r = await c.get("/api/finance/periods", params={"year": 2026})
        p5["list_2026"] = r.status_code
        p5["periods_2026"] = sorted([(p["period"], p["status"]) async for p in db.accounting_periods.find({"fiscal_year": 2026})])[:3]
        p5["n_periods_2026"] = await db.accounting_periods.count_documents({"fiscal_year": 2026})
        r = await c.post("/api/finance/periods/2026-09/close", json={"reason": "uji"})
        p5["close_09_langsung"] = r.status_code if r.status_code < 400 else (r.status_code, e(r))
        closed = []
        for m in range(1, 10):
            per = f"2026-{m:02d}"
            r = await c.post(f"/api/finance/periods/{per}/close", json={"reason": "uji"})
            closed.append((per, r.status_code if r.status_code < 400 else (r.status_code, e(r)[:80])))
        p5["close_01_09_berurutan"] = closed
        cash = coa["1101"]
        lines = [{"coa_id": exp_coa["id"], "dr": 1000, "cr": 0}, {"coa_id": cash["id"], "dr": 0, "cr": 1000}]
        r = await c.post("/api/finance/journals/manual", json={"entry_date": "2026-07-15", "description": "uji celah 07", "lines": lines})
        p5["manual_je_2026_07"] = r.status_code if r.status_code < 400 else (r.status_code, e(r))
        r = await c.post("/api/finance/journals/manual", json={"entry_date": "2025-12-15", "description": "uji tahun lalu", "lines": lines})
        p5["manual_je_2025_12_setelah_2026_01_09_closed"] = r.status_code if r.status_code < 400 else (r.status_code, e(r))
        p5["period_2025_12"] = await db.accounting_periods.find_one({"period": "2025-12"}, {"_id": 0, "status": 1, "auto_created": 1})
        out["P5_period_gap_after_ui_list"] = p5
    print(json.dumps(out, indent=1, default=str, ensure_ascii=False))


asyncio.run(main())
