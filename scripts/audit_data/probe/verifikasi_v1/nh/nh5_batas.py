"""R4 kelompok 5 — batas: waktu (23:30/00:30 WIB tgl 1, akhir bulan, 29 Feb, kunci periode), angka (0/negatif/
sangat besar/NaN/1e309/string), pembulatan pajak (PPN 12% & DPP 11/12, PPh 23/4(2), service charge),
bayar melebihi sisa, format telepon/unicode, satuan kg vs g.

Pemakaian: AUDIT_WORKDIR=$AUDIT_WORK_DIR/work_b python nh5_batas.py   (hasil → out/nh5_batas.json)
time_machine diambil dari pip (dipasang subagen R6).
"""
import asyncio
import json
import os
import sys
from datetime import datetime, timezone

os.environ.setdefault("AUDIT_WORKDIR", os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(__import__("tempfile").gettempdir(), "erp_audit"), "work_b"))
from nhlib import *  # noqa
import time_machine  # noqa: E402

R = Rec("nh5_batas")
TODAY = "2026-12-11"


async def raw(c, method, path, body_text):
    r = await c.request(method, path, content=body_text.encode(), headers={"Content-Type": "application/json"})
    try:
        j = r.json()
    except Exception:  # noqa: BLE001
        j = {"_raw": r.text[:200]}
    ok = r.status_code < 300 and not (isinstance(j, dict) and j.get("success") is False)
    return r.status_code, j, ok


async def b01_time(app, C, X):
    db = X["db"]
    out = {"hipotesis": "Tanggal bisnis & nomor dokumen memakai jam WIB (core/clock.py, utils/number_series.py) → 23:30 dan 00:30 WIB "
                        "tgl 1 jatuh ke bulan yang benar; nomor dokumen mengikuti bulan PEMBUATAN, bukan tanggal dokumen; "
                        "periode yang belum ada dibuat otomatis 'open' (E-18)."}
    ba = X["banks"][0]
    # kunci periode 2026-11 lalu posting bertanggal 30 Nov pada 00:30 WIB tgl 1 (kontrol)
    per = await db.accounting_periods.find_one({"period": "2026-11"})
    await db.accounting_periods.update_one({"period": "2026-11"}, {"$set": {"status": "closed", "locked": True}})
    with time_machine.travel(datetime(2026, 11, 30, 17, 30, tzinfo=timezone.utc), tick=True):
        c = await app.client(ROLES["finance"])
        s, j, ok = await call(c, "POST", "/api/finance/cash-bank/vouchers", json={
            "direction": "out", "account_id": ba["id"], "date": "2026-11-30", "description": "R4 B01 periode tutup",
            "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 13000}], "post_now": True})
        out["periode_2026_11_ditutup_post_tgl_30"] = [s, None if ok else err(j)]
    await db.accounting_periods.update_one({"period": "2026-11"}, {"$set": {"status": (per or {}).get("status", "open"), "locked": False}})
    # periode yang tidak ada (2026-07) dibuat otomatis
    n0 = await db.accounting_periods.count_documents({"period": "2026-07"})
    s, j, ok = await call(C["finance"], "POST", "/api/finance/cash-bank/vouchers", json={
        "direction": "out", "account_id": ba["id"], "date": "2026-07-15", "description": "R4 B01 periode hilang",
        "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 14000}], "post_now": True})
    p = await db.accounting_periods.find_one({"period": "2026-07"}) or {}
    out["periode_tidak_ada_2026_07"] = {"kode": s, "err": None if ok else err(j), "sebelum": n0, "sesudah_status": p.get("status")}
    # tanggal tidak valid
    rr = []
    for d in ("2026-02-29", "2028-02-29", "2026-13-01", "30/11/2026", ""):
        s, j, ok = await call(C["finance"], "POST", "/api/finance/cash-bank/vouchers", json={
            "direction": "out", "account_id": ba["id"], "date": d, "description": f"R4 B01 tgl {d}",
            "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 1000}], "submit": False})
        rr.append((d, s, None if ok else err(j)[:90], (data(j) or {}).get("date")))
    out["tanggal_tidak_valid"] = rr
    for label, ts in (("2026-12-01T00:30+07", "2026-11-30T17:30:00Z"), ("2026-11-30T23:30+07", "2026-11-30T16:30:00Z")):
        with time_machine.travel(datetime.fromisoformat(ts.replace("Z", "+00:00")), tick=True):
            c = await app.client(ROLES["finance"])
            crst = await app.client(ROLES["rst"])
            res = {}
            s, j, ok = await call(c, "POST", "/api/finance/cash-bank/vouchers", json={
                "direction": "out", "account_id": ba["id"], "description": f"R4 B01 tanpa tanggal {label}",
                "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 11000}], "post_now": True})
            v = data(j) or {}
            je = await db.journal_entries.find_one({"source_id": v.get("id"), "deleted_at": None}) if ok else None
            res["voucher_tanpa_tanggal"] = {"kode": s, "err": None if ok else err(j), "date": v.get("date"), "doc_no": v.get("doc_no"),
                                            "je_date": (je or {}).get("entry_date"), "je_period": (je or {}).get("period"), "je_no": (je or {}).get("doc_no")}
            s, j, ok = await call(c, "POST", "/api/finance/cash-bank/vouchers", json={
                "direction": "out", "account_id": ba["id"], "date": "2026-11-30", "description": f"R4 B01 tgl 30 Nov {label}",
                "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 12000}], "post_now": True})
            v = data(j) or {}
            je = await db.journal_entries.find_one({"source_id": v.get("id"), "deleted_at": None}) if ok else None
            res["voucher_tgl_30nov"] = {"kode": s, "err": None if ok else err(j), "date": v.get("date"), "doc_no": v.get("doc_no"),
                                        "je_period": (je or {}).get("period"), "je_no": (je or {}).get("doc_no")}
            s, j, ok = await call(crst, "POST", "/api/outlet/petty-cash", json={
                "outlet_id": X["rst"], "type": "purchase", "amount": 9000, "description": f"R4 B01 kas kecil {label}",
                "gl_account_id": X["coa_exp"]["id"]})
            pc = data(j) or {}
            res["kas_kecil_tanpa_tanggal"] = {"kode": s, "err": None if ok else err(j), "txn_date": pc.get("txn_date") or pc.get("date")}
            out[label] = res
            out[label]["seri_JAE"] = await db.number_series.find_one({"code": "JAE"}, {"_id": 0, "reset_key": 1, "current_value": 1})
    # B06: akibat jam mundur melewati batas bulan → seri nomor kembali ke 1 untuk bulan berjalan → tabrakan doc_no
    js = await db.number_series.find_one({"code": "JAE"}, {"_id": 0, "reset_key": 1, "current_value": 1})
    res = []
    for i in range(15):
        s, j, ok = await call(C["finance"], "POST", "/api/finance/cash-bank/vouchers", json={
            "direction": "out", "account_id": ba["id"], "date": TODAY, "description": f"R4 B06 setelah jam mundur {i}",
            "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 1000 + i}], "post_now": True})
        res.append(s)
    used_max = 0
    async for je in db.journal_entries.find({"doc_no": {"$regex": "^JAE-2612-"}}, {"doc_no": 1}):
        try:
            used_max = max(used_max, int(je["doc_no"].rsplit("-", 1)[1]))
        except ValueError:
            pass
    out["B06_dampak_jam_mundur"] = {"seri_JAE_setelah": js, "15_posting_berikutnya": counts([(x, None, None) for x in res]),
                                    "nomor_JAE_2612_terpakai_maks": used_max,
                                    "perkiraan_posting_gagal_sampai_pulih": max(0, used_max - int((js or {}).get("current_value") or 0))}
    return out


async def b02_calendar(C, X):
    from services.recurring_journal_service import next_after
    cases = [("2028-01-31", "monthly", 31), ("2028-01-30", "monthly", 30), ("2028-02-29", "monthly", 29),
             ("2028-02-29", "yearly", 29), ("2026-11-30", "quarterly", 30), ("2026-12-31", "monthly", 31)]
    out = {}
    for run, f, d in cases:
        try:
            out[f"{run}|{f}|{d}"] = next_after(run, f, d)
        except Exception as e:  # noqa: BLE001
            out[f"{run}|{f}|{d}"] = f"{type(e).__name__}: {e}"
    from services._period import derive_period_from_date
    out["derive_period"] = {d: derive_period_from_date(d) for d in ("2028-02-29", "2026-11-30T23:30:00+07:00", "2026-11-30T17:30:00Z")}
    return {"hipotesis": "aritmetika kalender jurnal berulang & periode benar pada akhir bulan/29 Feb; timestamp UTC sore = hari berikutnya WIB.", **out}


async def b03_numbers(C, X):
    db = X["db"]
    ba = X["banks"][0]
    vals = ['0', '-150000', '1e15', '1e309', 'NaN', 'Infinity', '"150000"', '"1.500.000"', '"abc"', '0.004', 'null', 'true']
    out = {"hipotesis": "Validasi angka: 0/negatif ditolak, NaN/Infinity/1e309 tidak boleh lolos (json Python menerimanya), "
                        "string angka dikonversi atau ditolak dengan 400, bukan 500."}
    tbl = []
    for v in vals:
        body = ('{"direction":"out","account_id":"%s","date":"%s","description":"R4 B03 %s","submit":false,'
                '"lines":[{"coa_id":"%s","amount":%s}]}') % (ba["id"], TODAY, v.replace('"', ''), X["coa_exp"]["id"], v)
        s, j, ok = await raw(C["finance"], "POST", "/api/finance/cash-bank/vouchers", body)
        d = data(j) or {}
        tbl.append(("cash_voucher.amount", v, s, None if ok else err(j)[:70], (d.get("lines") or [{}])[0].get("amount") if ok else None, d.get("total") if ok else None))
    for v in ('-1', '0', '1e309', 'NaN', '"2"', '1e12'):
        body = ('{"customer_name":"PT R4 Angka","invoice_date":"%s","due_date":"2026-12-31",'
                '"lines":[{"description":"R4 B03","qty":%s,"unit_price":100000}]}') % (TODAY, v)
        s, j, ok = await raw(C["finance"], "POST", "/api/ar/invoices", body)
        d = data(j) or {}
        tbl.append(("ar_invoice.qty", v, s, None if ok else err(j)[:70], d.get("subtotal") if ok else None, d.get("total") if ok else None))
    for v in ('-50000', '0', 'NaN', '1e309', '"25000"'):
        body = ('{"outlet_id":"%s","type":"purchase","txn_date":"%s","description":"R4 B03 kas %s","gl_account_id":"%s","amount":%s}') % (
            X["rst"], TODAY, v.replace('"', ''), X["coa_exp"]["id"], v)
        s, j, ok = await raw(C["rst"], "POST", "/api/outlet/petty-cash", body)
        d = data(j) or {}
        tbl.append(("petty_cash.amount", v, s, None if ok else err(j)[:70], d.get("amount") if ok else None, None))
    for v in ('-250000', '0', 'NaN', '1e309'):
        body = ('{"payee_type":"other","payee_text":"R4 B03","description":"R4 B03 pay %s","gl_debit_id":"%s","bank_account_id":"%s",'
                '"request_date":"%s","amount":%s}') % (v, X["coa_exp"]["id"], ba["id"], TODAY, v)
        s, j, ok = await raw(C["finance"], "POST", "/api/finance/payments", body)
        d = data(j) or {}
        tbl.append(("payment.amount", v, s, None if ok else err(j)[:70], d.get("amount") if ok else None, None))
    out["tabel"] = tbl
    out["ringkas"] = {"500": sum(1 for t in tbl if t[2] >= 500), "lolos_nonfinite_atau_negatif": [t[:3] + (t[4],) for t in tbl if t[2] < 300 and t[1] in ("NaN", "Infinity", "1e309", "-150000", "-1", "-50000", "-250000", "0")]}
    # nilai NaN tersimpan?
    out["dok_nan_tersimpan"] = await db.cash_vouchers.count_documents({"description": {"$regex": "R4 B03 (NaN|Infinity|1e309)"}})
    return out


async def b04_tax(C, X):
    db = X["db"]
    out = {"hipotesis": "PPN AR = round(DPP × tarif, 2) per baris dengan DPP = harga (bukan 11/12) dan tarif setting default 0,12; "
                        "nilai pecahan sen tersimpan; wh_rate '1' dibaca 100% (bukan 1%)."}
    s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
        "customer_name": "PT R4 Pajak", "invoice_date": TODAY, "due_date": "2026-12-31",
        "lines": [{"description": "Katering", "qty": 1, "unit_price": 1000000, "include_ppn": True}]})
    d = data(j) or {}
    out["ar_ppn_1jt"] = {"kode": s, "err": None if ok else err(j), "subtotal": d.get("subtotal"), "ppn": d.get("ppn_total") or d.get("tax_total"),
                         "total": d.get("total"), "baris": [(l.get("dpp"), l.get("ppn_rate"), l.get("ppn")) for l in d.get("lines", [])],
                         "ppn_jika_dpp_11_12": round(1000000 * 11 / 12 * 0.12, 2)}
    s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
        "customer_name": "PT R4 Pajak2", "invoice_date": TODAY, "due_date": "2026-12-31",
        "lines": [{"description": f"Item {i}", "qty": 1, "unit_price": 33333, "include_ppn": True} for i in range(3)]})
    d = data(j) or {}
    out["ar_ppn_3x33333"] = {"kode": s, "ppn": d.get("ppn_total") or d.get("tax_total"), "total": d.get("total"),
                             "ppn_per_baris": [l.get("ppn") for l in d.get("lines", [])],
                             "ppn_dok_dibulatkan_rupiah": int(99999 * 0.12)}
    # PPh 23 2% dan salah tafsir tarif "1" / "0.5"
    ba = X["banks"][0]
    rows = []
    for wt, rate, amt in (("pph23", 2, 1234567), ("pph23", 0.02, 1234567), ("pph42", 1, 1000000), ("pph42", 0.5, 1000000), ("pph42", 10, 5000000)):
        s, j, ok = await call(C["finance"], "POST", "/api/finance/payments", json={
            "payee_type": "other", "payee_text": "R4 PPh", "amount": amt, "description": f"R4 B04 {wt} {rate}",
            "gl_debit_id": X["coa_exp"]["id"], "bank_account_id": ba["id"], "request_date": TODAY,
            "wh_type": wt, "wh_rate": rate, "wh_coa_id": X["coa_exp"]["id"]})
        d = data(j) or {}
        rows.append({"wh_type": wt, "wh_rate_input": rate, "amount": amt, "kode": s, "err": None if ok else err(j)[:80],
                     "wh_rate_tersimpan": d.get("wh_rate"), "wh_amount": d.get("wh_amount")})
    out["pph"] = rows
    # GR PPN 11% pecahan sen
    sc = await db.service_charge_periods.find_one({"allocations.0": {"$exists": True}})
    if sc:
        alloc = sum(float(a.get("amount") or a.get("share") or 0) for a in sc.get("allocations", []))
        out["service_charge_alokasi"] = {"distributable": sc.get("distributable"), "jumlah_alokasi": round(alloc, 2),
                                         "selisih": round(float(sc.get("distributable") or 0) - alloc, 2),
                                         "contoh_field": sorted((sc.get("allocations") or [{}])[0].keys())[:8]}
    return out


async def b05_overpay_identity(C, X):
    db = X["db"]
    ba = X["banks"][0]
    out = {}
    s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
        "customer_name": "PT R4 Lebih", "invoice_date": TODAY, "due_date": "2026-12-31",
        "lines": [{"description": "R4 B05", "qty": 1, "unit_price": 300000}]})
    inv = data(j)
    await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/send", json={})
    r1 = await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": 300001, "receipt_date": TODAY, "bank_account_id": ba["id"]})
    s, j, ok = await call(C["finance"], "POST", "/api/finance/credit-notes", json={
        "kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 999999, "reason": "R4 CN lebih", "date": TODAY, "settlement": "offset"})
    out["ar_overpay"] = {"receipt_300001_atas_300000": brief([r1]), "cn_999999_atas_300000": [s, None if ok else err(j)]}
    # nomor HP beda format → pelanggan ganda?
    fmts = ["081234567001", "+62 812-3456-7001", "62812 3456 7001", "0812.3456.7001"]
    res = []
    for i, ph in enumerate(fmts):
        res.append((ph, (await call(C["cfs"], "POST", "/api/outlet/loyalty/cashier/add-points",
                                    json={"phone": ph, "amount_idr": 100000, "order_ref": f"R4-B05-{i}", "outlet_id": X["cfs"]}))[0]))
    out["telepon_4_format"] = {"kode": res, "pelanggan": await db.customers.count_documents({"phone": {"$regex": "34567001"}}),
                               "phone_tersimpan": sorted({c.get("phone") async for c in db.customers.find({"phone": {"$regex": "34567001"}})})}
    # invoice vendor varian huruf/spasi/zero-width → cek duplikat GR (exact match) lolos?
    it = X["items"][3]
    v = X["vendors"][0]
    s, j, ok = await call(C["procurement"], "POST", "/api/procurement/pos", json={
        "vendor_id": v["id"], "outlet_id": X["cfs"], "order_date": TODAY,
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty": 30, "unit": it.get("unit_default") or "pcs", "unit_cost": 7000, "tax_rate": 0}]})
    po = data(j)
    await call(C["procurement"], "POST", f"/api/procurement/pos/{po['id']}/submit")
    await approve_all(C, "/api/procurement/pos", po["id"], ["admin", "finance", "exec"])
    gr = []
    for inv_no in ("INV-R4-777", "inv-r4-777", " INV-R4-777 ", "INV-R4-777​", "INV/R4/777"):
        s, j, ok = await call(C["procurement"], "POST", "/api/procurement/grs", json={
            "po_id": po["id"], "vendor_id": v["id"], "outlet_id": X["cfs"], "receive_date": TODAY, "tax_rate": 0, "invoice_no": inv_no,
            "lines": [{"item_id": it["id"], "qty_ordered": 30, "qty_received": 5, "unit_cost": 7000}]})
        gr.append((repr(inv_no), s, None if ok else err(j)[:70]))
    out["invoice_vendor_varian"] = {"hasil": gr, "gr_posted": await db.goods_receipts.count_documents({"po_id": po["id"], "deleted_at": None})}
    # satuan: PO dalam gram untuk item ber-satuan kg
    kg = next((x for x in X["items"] if (x.get("unit_default") or "").lower() == "kg"), None)
    if kg:
        s, j, ok = await call(C["procurement"], "POST", "/api/procurement/pos", json={
            "vendor_id": v["id"], "outlet_id": X["cfs"], "order_date": TODAY,
            "lines": [{"item_id": kg["id"], "item_name": kg["name"], "qty": 2000, "unit": "g", "unit_cost": 50, "tax_rate": 0}]})
        po2 = data(j) or {}
        if ok:
            await call(C["procurement"], "POST", f"/api/procurement/pos/{po2['id']}/submit")
            await approve_all(C, "/api/procurement/pos", po2["id"], ["admin", "finance", "exec"])
            oh0 = await onhand(db, X["cfs"], kg["id"])
            s2, j2, ok2 = await call(C["procurement"], "POST", "/api/procurement/grs", json={
                "po_id": po2["id"], "vendor_id": v["id"], "outlet_id": X["cfs"], "receive_date": TODAY, "tax_rate": 0, "invoice_no": "INV-R4-GRAM",
                "lines": [{"item_id": kg["id"], "qty_ordered": 2000, "qty_received": 2000, "unit_cost": 50}]})
            mv = await db.inventory_movements.find_one({"ref_id": (data(j2) or {}).get("id")}) or {}
            out["satuan_g_vs_kg"] = {"item_unit": kg.get("unit_default"), "po_unit": "g", "gr": [s2, None if ok2 else err(j2)],
                                     "stok_bertambah": round(await onhand(db, X["cfs"], kg["id"]) - oh0, 3),
                                     "unit_cost_mutasi": mv.get("unit_cost"), "unit_mutasi": mv.get("unit")}
        else:
            out["satuan_g_vs_kg"] = {"po_ditolak": [s, err(j)]}
    return out


async def main():
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot", env=ENV) as app:
        quiet()
        C = await clients(app)
        X = await ctx(app, C)
        only = os.environ.get("ONLY", "")
        for eid, fn, args in (("B02_kalender", b02_calendar, (C, X)),
                              ("B03_angka", b03_numbers, (C, X)), ("B04_pajak", b04_tax, (C, X)),
                              ("B05_lebih_bayar_identitas_satuan", b05_overpay_identity, (C, X)),
                              ("B01_waktu_wib", b01_time, (app, C, X))):   # terakhir: perjalanan waktu merusak seri nomor
            if only and not any(eid.startswith(o) for o in only.split(",")):
                continue
            await R.run(eid, fn, *args)
    R.dump()

asyncio.run(main())
