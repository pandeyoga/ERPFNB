"""R4 kelompok 6 — rantai pembalikan & penghapusan: write-off lalu CN, void voucher yang sudah direkonsiliasi bank,
void di periode tertutup, batal payment setelah paid, hapus master yang masih punya anak, karyawan nonaktif di tengah
payroll, hapus user yang punya otomasi AI aktif.

Pemakaian: AUDIT_WORKDIR=$AUDIT_WORK_DIR/work_v python nh6_balik.py   (hasil → out/nh6_balik.json)
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta, timezone

os.environ.setdefault("AUDIT_WORKDIR", os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(__import__("tempfile").gettempdir(), "erp_audit"), "work_v"))
from nhlib import *  # noqa

R = Rec("nh6_balik")
TODAY = "2026-12-11"


async def new_invoice(C, amount, label):
    s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
        "customer_name": f"PT R4 {label}", "invoice_date": TODAY, "due_date": "2026-12-31",
        "lines": [{"description": label, "qty": 1, "unit_price": amount}]})
    inv = data(j)
    await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/send", json={})
    return inv


async def v01_writeoff_then_cn(C, X):
    db = X["db"]
    from services import gl_mapping as _glm
    await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {"value.bad_debt_expense": X["coa_exp"]["id"]}})
    _glm._cache = None
    ba = X["banks"][0]
    inv = await new_invoice(C, 1_000_000, "V01")
    r1 = await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": 400_000, "receipt_date": TODAY, "bank_account_id": ba["id"]})
    r2 = await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/write-off", json={"reason": "R4 macet sisa"})
    s, j, ok = await call(C["finance"], "POST", "/api/finance/credit-notes", json={
        "kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 200_000, "reason": "R4 CN setelah WO", "date": TODAY, "settlement": "offset"})
    cn = data(j) or {}
    r4 = await call(C["admin"], "POST", f"/api/finance/credit-notes/{cn.get('id')}/approve", json={}) if ok else None
    d = await db.ar_invoices.find_one({"id": inv["id"]})
    jes = [(j_.get("source_type"), je_sum(j_)) async for j_ in db.journal_entries.find({"$or": [{"source_id": inv["id"]}, {"source_id": cn.get("id")}], "deleted_at": None})]
    return {"hipotesis": "Setelah write-off sisa piutang, CN atas invoice yang sama seharusnya ditolak (piutang sudah 0); "
                         "bila lolos, beban (bad debt) + retur penjualan tercatat dua kali untuk nominal yang sama.",
            "receipt_400rb": brief([r1]), "writeoff": brief([r2]), "cn_create": [s, None if ok else err(j)],
            "cn_approve": brief([r4]) if r4 else None, "status": d.get("status"), "outstanding": d.get("outstanding"),
            "credited_amount": d.get("credited_amount"), "je": jes}


async def v02_void_reconciled_and_closed(C, X):
    db = X["db"]
    ba = X["banks"][0]
    out = {}
    s, j, ok = await call(C["admin"], "POST", "/api/finance/cash-bank/vouchers", json={
        "direction": "out", "account_id": ba["id"], "date": TODAY, "description": "R4 V02 rekonsiliasi",
        "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 275000}], "post_now": True})
    v = data(j)
    # setup: tandai JE sudah direkonsiliasi persis seperti commit sesi rekonsiliasi (_bank_recon/session.py:203)
    sid = str(uuid.uuid4())
    await db.journal_entries.update_one({"id": v["journal_entry_id"]}, {"$set": {"reconciled_at": datetime.now(timezone.utc).isoformat(), "reconciled_session_id": sid}})
    r = await call(C["admin"], "POST", f"/api/finance/cash-bank/vouchers/{v['id']}/void", json={"reason": "R4 salah input"})
    v1 = await db.cash_vouchers.find_one({"id": v["id"]})
    je = await db.journal_entries.find_one({"id": v["journal_entry_id"]})
    out["void_voucher_terekonsiliasi"] = {"kode": brief([r]), "status": v1.get("status"), "reversal_je": bool(v1.get("reversal_je_id")),
                                          "je_asli_masih_reconciled": bool(je.get("reconciled_at"))}
    # void voucher bertanggal di periode yang kemudian ditutup → pembalik bertanggal hari ini (praktik benar)
    s, j, ok = await call(C["admin"], "POST", "/api/finance/cash-bank/vouchers", json={
        "direction": "out", "account_id": ba["id"], "date": "2026-11-20", "description": "R4 V02 periode tutup",
        "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 125000}], "post_now": True})
    v2 = data(j) or {}
    per = await db.accounting_periods.find_one({"period": "2026-11"})
    await db.accounting_periods.update_one({"period": "2026-11"}, {"$set": {"status": "closed", "locked": True}})
    r = await call(C["admin"], "POST", f"/api/finance/cash-bank/vouchers/{v2.get('id')}/void", json={"reason": "R4 batal periode tutup"})
    v3 = await db.cash_vouchers.find_one({"id": v2.get("id")}) or {}
    rev = await db.journal_entries.find_one({"id": v3.get("reversal_je_id")}) or {}
    await db.accounting_periods.update_one({"period": "2026-11"}, {"$set": {"status": (per or {}).get("status", "open"), "locked": False}})
    out["void_di_periode_tutup"] = {"kode": brief([r]), "status": v3.get("status"), "tgl_pembalik": rev.get("entry_date"), "periode_pembalik": rev.get("period")}
    # batal payment yang sudah paid
    s, j, ok = await call(C["finance"], "POST", "/api/finance/payments", json={
        "payee_type": "other", "payee_text": "R4 V02", "amount": 90000, "description": "R4 V02 pay",
        "gl_debit_id": X["coa_exp"]["id"], "bank_account_id": ba["id"], "request_date": TODAY})
    p = data(j)
    await call(C["finance"], "POST", f"/api/finance/payments/{p['id']}/submit")
    await call(C["admin"], "POST", f"/api/finance/payments/{p['id']}/approve", json={})
    await call(C["finance"], "POST", f"/api/finance/payments/{p['id']}/mark-paid", json={"payment_date": TODAY, "bank_account_id": ba["id"], "payment_ref": "R4"})
    r = await call(C["finance"], "POST", f"/api/finance/payments/{p['id']}/cancel", json={"reason": "R4 batal setelah bayar"})
    p1 = await db.payment_requests.find_one({"id": p["id"]})
    out["batal_payment_paid"] = {"kode": brief([r]), "status": p1.get("status"),
                                 "je_aktif": await db.journal_entries.count_documents({"source_id": p["id"], "deleted_at": None})}
    return {"hipotesis": "void voucher yang JE-nya sudah direkonsiliasi bank tidak dicek (reverse_journal tidak membaca reconciled_at); "
                         "pembalik di periode tertutup diberi tanggal hari ini (kontrol); payment paid tidak bisa dibatalkan (kontrol).", **out}


async def v03_master_delete(C, X):
    db = X["db"]
    out = {"hipotesis": "DELETE /api/master/{entity}/{id} (routers/master.py:261-278) hanya menjaga COA yang punya jurnal; "
                        "vendor/item/bank/karyawan/outlet dengan transaksi terbuka tetap bisa dihapus (soft) → anak yatim."}
    ba = X["banks"][1] if len(X["banks"]) > 1 else X["banks"][0]
    # voucher menunggu persetujuan di rekening yang akan dihapus
    s, j, ok = await call(C["finance"], "POST", "/api/finance/cash-bank/vouchers", json={
        "direction": "out", "account_id": ba["id"], "date": TODAY, "description": "R4 V03 pending",
        "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 50000}], "submit": True})
    vp = data(j) or {}
    rows = {}
    vendor = X["vendors"][1] if len(X["vendors"]) > 1 else X["vendors"][0]
    open_po = await db.purchase_orders.count_documents({"vendor_id": vendor["id"], "status": {"$in": ["approved", "sent", "partial"]}, "deleted_at": None})
    open_ap = await db.ap_ledgers.count_documents({"vendor_id": vendor["id"], "status": {"$nin": ["paid", "void"]}})
    item, qty = await stocked_item(db, X["cfs"])
    emp = await db.employees.find_one({"outlet_id": X["rst"], "deleted_at": None})
    for ent, oid, anak in (("bank-accounts", ba["id"], {"voucher_pending": 1}),
                           ("vendors", vendor["id"], {"po_terbuka": open_po, "ap_belum_lunas": open_ap}),
                           ("items", item["id"], {"stok_cfs": qty}),
                           ("employees", emp["id"], {"karyawan_aktif": True})):
        r = await call(C["admin"], "DELETE", f"/api/master/{ent}/{oid}")
        rows[ent] = {"anak": anak, "hapus": brief([r])}
    # akibat: setujui voucher di rekening terhapus
    r = await call(C["admin"], "POST", f"/api/finance/cash-bank/vouchers/{vp.get('id')}/approve", json={})
    rows["bank-accounts"]["approve_voucher_setelah_hapus"] = brief([r])
    s, j, ok = await call(C["finance"], "GET", "/api/finance/cash-bank/accounts")
    rows["bank-accounts"]["masih_di_daftar_rekening"] = any(a.get("id") == ba["id"] for a in (items(j) if ok else []))
    # akibat: valuasi stok tanpa item terhapus
    s, j, ok = await call(C["admin"], "GET", "/api/inventory/balance", params={"outlet_id": X["cfs"]})
    rows["items"]["masih_di_saldo_stok"] = any((r_.get("item_id") == item["id"]) for r_ in (items(j) if ok else []))
    # akibat: payroll bulan berikut untuk outlet karyawan terhapus
    await db.payroll_cycles.delete_many({"period": "2026-12"})
    s, j, ok = await call(C["hrm"], "POST", "/api/hr/payroll", json={"period": "2026-12", "outlet_id": X["rst"]})
    pc = data(j) or {}
    rows["employees"]["ikut_payroll_baru"] = any(e.get("employee_id") == emp["id"] for e in pc.get("employees", [])) if ok else err(j)
    out["hasil"] = rows
    return out


async def v04_employee_mid_payroll(C, X):
    db = X["db"]
    await db.payroll_cycles.delete_many({"period": "2026-12"})
    s, j, ok = await call(C["hrm"], "POST", "/api/hr/payroll", json={"period": "2026-12", "outlet_id": X["cfs"]})
    pc = data(j) or {}
    if not ok:
        return {"setup_gagal": err(j)}
    target = pc["employees"][0]
    eid = target["employee_id"]
    r1 = await call(C["hrm"], "PATCH", f"/api/master/employees/{eid}", json={"active": False, "status": "resigned", "resign_date": "2026-12-05"})
    r2 = await call(C["hrm"], "DELETE", f"/api/master/employees/{eid}")
    ra = await call(C["admin"], "POST", f"/api/hr/payroll/{pc['id']}/approve", json={})
    rp = await call(C["admin"], "POST", f"/api/hr/payroll/{pc['id']}/post", json={})
    d = await db.payroll_cycles.find_one({"id": pc["id"]})
    still = next((e for e in d.get("employees", []) if e.get("employee_id") == eid), None)
    return {"hipotesis": "Karyawan dinonaktifkan/dihapus setelah payroll draft dibuat tetap dibayar penuh saat approve/post "
                         "(snapshot tidak divalidasi ulang).",
            "nonaktif": brief([r1]), "hapus": brief([r2]), "approve": brief([ra]), "post": brief([rp]),
            "status_payroll": d.get("status"), "masih_di_payroll": bool(still),
            "take_home": (still or {}).get("take_home_pay") or (still or {}).get("net_pay")}


async def v05_user_delete_automation(C, X):
    db = X["db"]
    from services.ai import automations as au
    u = await db.users.find_one({"email": ROLES["area"]})
    aid = str(uuid.uuid4())
    await db.ai_automations.insert_one({"id": aid, "owner_id": u["id"], "user_id": u["id"], "name": "R4 kondisi", "kind": "kondisi",
                                        "schedule": {"type": "daily", "time": "08:00"}, "enabled": True, "deleted_at": None,
                                        "next_run_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
                                        "condition": {"metric": "cash_balance", "op": "lt", "value": 0}, "channels": ["inapp"]})
    r = await call(C["admin"], "DELETE", f"/api/admin/users/{u['id']}")
    res = await au.run_one(await db.ai_automations.find_one({"id": aid}, {"_id": 0}))
    a = await db.ai_automations.find_one({"id": aid})
    return {"hipotesis": "Otomasi milik user terhapus tidak boleh jalan dengan izinnya (automations.py:290-296 memeriksa pemilik).",
            "hapus_user": brief([r]), "run": {k: (res or {}).get(k) for k in ("status", "error", "text")},
            "otomasi_masih_enabled": a.get("enabled"), "next_run_at_maju": a.get("next_run_at")}


async def main():
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot", env=ENV) as app:
        quiet()
        C = await clients(app)
        X = await ctx(app, C)
        only = os.environ.get("ONLY", "")
        for eid, fn in (("V01_writeoff_lalu_cn", v01_writeoff_then_cn), ("V02_void_rekon_periode_tutup", v02_void_reconciled_and_closed),
                        ("V03_hapus_master_beranak", v03_master_delete), ("V04_karyawan_nonaktif_tengah_payroll", v04_employee_mid_payroll),
                        ("V05_hapus_user_otomasi", v05_user_delete_automation)):
            if only and not any(eid.startswith(o) for o in only.split(",")):
                continue
            await R.run(eid, fn, C, X)
    R.dump()

asyncio.run(main())
