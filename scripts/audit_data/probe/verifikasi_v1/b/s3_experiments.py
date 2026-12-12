"""Langkah 5+6 — eksperimen kecil (hipotesis → setup → aksi → hasil → vonis) + round-trip bawaan.

E1 race (yield_ops=True): GR ganda di PO yang sama, invoice vendor sama, mark-paid ganda, AR receipt ganda, validasi
   daily sales ganda.
E2 write-off AR: (a) COA 6500 ada → JE? (b) tanggal write-off di periode tertutup (c) receipt + write-off bersamaan.
E3 KDO baris nama-saja: regex tak di-escape (".*", "Ayam.*", "(").
E4 jenis mutasi GR asli ("receipt") vs konsumen AI waste ("purchase_receive").
E5 Ekspor → Impor (merge) Data Management tanpa edit.
E6 Backup → Pulihkan (backup_service) byte-identik + waktu/ukuran.
Pemakaian: AUDIT_WORKDIR=<dir> python s3_experiments.py
"""
import asyncio
import copy
import json
import os
import sys
import time
import traceback

from common import HERE, install_log_catcher

import boot  # noqa: E402

R: dict = {}


def data(j):
    return j.get("data") if isinstance(j, dict) and "data" in j else j


def items(j):
    d = data(j)
    if isinstance(d, dict) and "items" in d:
        return d["items"]
    return d if isinstance(d, list) else []


async def call(c, method, path, **kw):
    r = await c.request(method, path, **kw)
    try:
        j = r.json()
    except Exception:  # noqa: BLE001
        j = {"_raw": r.text[:300]}
    ok = r.status_code < 300 and not (isinstance(j, dict) and j.get("success") is False)
    return r.status_code, j, ok


def err(j):
    if isinstance(j, dict) and j.get("errors"):
        e = j["errors"][0]
        return f"{e.get('code')}: {str(e.get('message'))[:160]}"
    if isinstance(j, dict) and "detail" in j:
        return str(j["detail"])[:160]
    return str(j)[:160]


async def approve_all(C, path, doc_id, roles):
    for _ in range(6):
        s, j, ok = await call(C["admin"], "GET", f"{path}/{doc_id}/approval-state")
        st = data(j) or {} if ok else {}
        if not ok:
            s2, j2, _ = await call(C["admin"], "GET", f"{path}/{doc_id}")
            st = (data(j2) or {}).get("approval_state") or {}
        if not st.get("has_workflow") or st.get("is_complete"):
            return st
        for role in roles:
            s, j, ok = await call(C[role], "POST", f"{path}/{doc_id}/approve", json={})
            if ok:
                break
        else:
            return st
    return st


async def make_po(C, ctx, qty=10, unit_cost=10000):
    it = ctx["item"]
    s, j, ok = await call(C["procurement"], "POST", "/api/procurement/pos", json={
        "vendor_id": ctx["vendor"]["id"], "outlet_id": ctx["cfs"], "order_date": "2026-12-11",
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty": qty, "unit": it.get("unit_default") or "PCS",
                   "unit_cost": unit_cost, "tax_rate": 0}]})
    po = data(j) or {}
    assert po.get("id"), f"PO gagal {s} {err(j)}"
    await call(C["procurement"], "POST", f"/api/procurement/pos/{po['id']}/submit")
    await approve_all(C, "/api/procurement/pos", po["id"], ["exec", "finance", "admin"])
    po = await ctx["db"].purchase_orders.find_one({"id": po["id"]}, {"_id": 0})
    return po


def gr_payload(ctx, po, qty, inv):
    it = ctx["item"]
    return {"po_id": po["id"], "vendor_id": ctx["vendor"]["id"], "outlet_id": ctx["cfs"], "receive_date": "2026-12-11",
            "tax_rate": 0, "invoice_no": inv,
            "lines": [{"item_id": it["id"], "item_name": it["name"], "qty_ordered": po["lines"][0]["qty"],
                       "qty_received": qty, "unit_cost": po["lines"][0]["unit_cost"], "unit": po["lines"][0].get("unit")}]}


async def gr_facts(db, po_id):
    grs = [g async for g in db.goods_receipts.find({"po_id": po_id, "deleted_at": None}, {"_id": 0})]
    ids = [g["id"] for g in grs]
    jes = await db.journal_entries.count_documents({"source_type": "goods_receipt", "source_id": {"$in": ids}})
    aps = await db.ap_ledgers.count_documents({"gr_id": {"$in": ids}})
    mvs = await db.inventory_movements.count_documents({"ref_id": {"$in": ids}})
    po = await db.purchase_orders.find_one({"id": po_id}, {"_id": 0, "status": 1, "lines": 1})
    return {"gr_count": len(grs), "gr_status": [g.get("status") for g in grs],
            "qty_received_total": sum(float(l.get("qty_received") or 0) for g in grs for l in g.get("lines") or []),
            "qty_ordered": po["lines"][0]["qty"], "po_status": po.get("status"), "je_count": jes, "ap_ledger_count": aps,
            "movement_count": mvs, "invoice_nos": [g.get("invoice_no") for g in grs],
            "grand_totals": [g.get("grand_total") for g in grs]}


# ------------------------------------------------------------------------------------------------------------------
async def e1_race(C, ctx):
    db = ctx["db"]
    out = {"hipotesis": "Cek baca→tulis tanpa kunci/kondisi atomik (procurement_service.py:396-467) membiarkan dua GR "
                        "bersamaan melewati validasi sisa qty PO / invoice vendor ganda; jalur lain sudah atomik."}
    # (a) over-receipt
    po = await make_po(C, ctx, qty=10)
    res = await asyncio.gather(
        call(C["procurement"], "POST", "/api/procurement/grs", json=gr_payload(ctx, po, 10, "INV-RACE-A")),
        call(C["procurement2"], "POST", "/api/procurement/grs", json=gr_payload(ctx, po, 10, "INV-RACE-B")))
    out["a_gr_over_receipt"] = {"po_status_before": po.get("status"), "responses": [(s, ok, None if ok else err(j)) for s, j, ok in res],
                                **(await gr_facts(db, po["id"]))}
    # kontrol berurutan
    po2 = await make_po(C, ctx, qty=10)
    s1 = await call(C["procurement"], "POST", "/api/procurement/grs", json=gr_payload(ctx, po2, 10, "INV-SEQ-A"))
    s2 = await call(C["procurement"], "POST", "/api/procurement/grs", json=gr_payload(ctx, po2, 10, "INV-SEQ-B"))
    out["a_kontrol_berurutan"] = {"responses": [(s, ok, None if ok else err(j)) for s, j, ok in (s1, s2)],
                                  **(await gr_facts(db, po2["id"]))}
    # (b) invoice vendor sama, qty masih muat
    po3 = await make_po(C, ctx, qty=10)
    res = await asyncio.gather(
        call(C["procurement"], "POST", "/api/procurement/grs", json=gr_payload(ctx, po3, 5, "INV-RACE-SAME")),
        call(C["procurement2"], "POST", "/api/procurement/grs", json=gr_payload(ctx, po3, 5, "INV-RACE-SAME")))
    out["b_gr_invoice_sama"] = {"responses": [(s, ok, None if ok else err(j)) for s, j, ok in res], **(await gr_facts(db, po3["id"]))}
    # (c) mark-paid ganda pada payment yang sama
    gr = await db.goods_receipts.find_one({"po_id": po2["id"], "status": "posted"}, {"_id": 0})
    bank = ctx["bank"]
    s, j, ok = await call(C["finance"], "POST", "/api/finance/payments", json={
        "payee_type": "vendor", "payee_id": ctx["vendor"]["id"], "amount": float(gr.get("grand_total") or 0),
        "description": "AUDIT-B race bayar", "gl_debit_id": ctx["gl"].get("accounts_payable"),
        "bank_account_id": bank["id"], "gr_id": gr["id"], "request_date": "2026-12-11"})
    pay = data(j) or {}
    if pay.get("id"):
        await call(C["finance"], "POST", f"/api/finance/payments/{pay['id']}/submit")
        await approve_all(C, "/api/finance/payments", pay["id"], ["exec", "admin"])
        st = await db.payment_requests.find_one({"id": pay["id"]}, {"_id": 0, "status": 1})
        body = {"payment_date": "2026-12-12", "bank_account_id": bank["id"], "payment_ref": "AUDIT-RACE"}
        res = await asyncio.gather(call(C["finance"], "POST", f"/api/finance/payments/{pay['id']}/mark-paid", json=body),
                                   call(C["finance2"], "POST", f"/api/finance/payments/{pay['id']}/mark-paid", json=body))
        jes = await db.journal_entries.count_documents({"source_id": pay["id"]})
        ap = await db.ap_ledgers.find_one({"gr_id": gr["id"]}, {"_id": 0, "payments": 1, "balance": 1, "amount": 1})
        out["c_mark_paid_ganda"] = {"status_before": st, "responses": [(s, ok, None if ok else err(j)) for s, j, ok in res],
                                    "je_for_payment": jes, "ap_payments": len((ap or {}).get("payments") or []),
                                    "ap_balance": (ap or {}).get("balance"), "ap_amount": (ap or {}).get("amount")}
    else:
        out["c_mark_paid_ganda"] = {"setup_gagal": err(j)}
    # (d) AR receipt ganda
    s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
        "customer_id": ctx["cust"]["id"], "invoice_date": "2026-12-11", "outlet_id": ctx["cfs"],
        "lines": [{"description": "AUDIT-B race", "qty": 1, "unit_price": 100000}], "auto_post": True})
    inv = data(j) or {}
    body = {"receipt_date": "2026-12-12", "amount": float(inv.get("total") or inv.get("grand_total") or 100000),
            "payment_method": "bank_transfer", "bank_account_id": bank["id"], "reference": "AUDIT-RACE"}
    res = await asyncio.gather(call(C["finance"], "POST", f"/api/ar/invoices/{inv.get('id')}/receipt", json=body),
                               call(C["finance2"], "POST", f"/api/ar/invoices/{inv.get('id')}/receipt", json=body))
    invd = await db.ar_invoices.find_one({"id": inv.get("id")}, {"_id": 0, "paid_amount": 1, "outstanding": 1, "status": 1, "total": 1})
    out["d_ar_receipt_ganda"] = {"responses": [(s, ok, None if ok else err(j)) for s, j, ok in res], "invoice": invd,
                                 "receipts": await db.ar_receipts.count_documents({"invoice_id": inv.get("id")}),
                                 "je_receipt": await db.journal_entries.count_documents({"source_type": "ar_receipt",
                                                                                         "lines.0": {"$exists": True},
                                                                                         "description": {"$regex": inv.get("invoice_no") or "-"}})}
    # (e) validasi daily sales ganda
    used = {d["sales_date"] async for d in db.daily_sales.find({"outlet_id": ctx["cfs"], "deleted_at": None}, {"sales_date": 1})}
    from datetime import date, timedelta
    d0 = date(2026, 12, 11)
    while d0.isoformat() in used:
        d0 -= timedelta(days=1)
    pm = ctx["pm"]
    s, j, ok = await call(C["cfs"], "POST", "/api/outlet/daily-sales/draft", json={
        "outlet_id": ctx["cfs"], "sales_date": d0.isoformat(), "revenue_buckets": [{"bucket": "food", "amount": 300000}],
        "payment_breakdown": [{"payment_method_id": pm, "amount": 300000}], "grand_total": 300000})
    ds = data(j) or {}
    if ds.get("id"):
        await call(C["cfs"], "POST", f"/api/outlet/daily-sales/{ds['id']}/submit", json={})
        res = await asyncio.gather(call(C["finance"], "POST", f"/api/outlet/daily-sales/{ds['id']}/validate", json={}),
                                   call(C["finance2"], "POST", f"/api/outlet/daily-sales/{ds['id']}/validate", json={}))
        out["e_validasi_ganda"] = {"responses": [(s, ok, None if ok else err(j)) for s, j, ok in res],
                                   "je_sales": await db.journal_entries.count_documents({"source_id": ds["id"]})}
    else:
        out["e_validasi_ganda"] = {"setup_gagal": err(j)}
    return out


async def e2_writeoff(C, ctx):
    db = ctx["db"]
    out = {"hipotesis": "write_off.py:54-103 menelan semua kegagalan JE (COA tak ada, periode tertutup) lalu tetap "
                        "menandai invoice written_off; update tanpa kondisi status/outstanding → race dengan receipt."}
    # setup konfigurasi: COA 6500 Beban Piutang Tak Tertagih (meniru admin menambah akun) — via API bila bisa
    tmpl = await db.chart_of_accounts.find_one({"type": "expense", "is_postable": True}, {"_id": 0})  # seed tak punya kode 6xxx
    s, j, ok = await call(C["admin"], "POST", "/api/master/chart-of-accounts", json={
        "code": "6500", "name": "Beban Piutang Tak Tertagih", "type": tmpl.get("type"), "category": tmpl.get("category"),
        "normal_balance": tmpl.get("normal_balance", "debit"), "is_postable": True, "parent_id": tmpl.get("parent_id")})
    out["setup_coa_6500"] = {"status": s, "ok": ok, "err": None if ok else err(j)}
    if not ok:
        doc = {**tmpl, "id": "audit-coa-6500", "code": "6500", "name": "Beban Piutang Tak Tertagih"}
        await db.chart_of_accounts.insert_one(doc)
        out["setup_coa_6500"]["fallback"] = "disisipkan langsung ke DB (konfigurasi, bukan objek uji)"

    async def new_inv(amount, d="2026-12-11"):
        s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
            "customer_id": ctx["cust"]["id"], "invoice_date": d, "outlet_id": ctx["cfs"],
            "lines": [{"description": "AUDIT-B wo", "qty": 1, "unit_price": amount}], "auto_post": True})
        return data(j) or {}

    async def facts(inv_id):
        inv = await db.ar_invoices.find_one({"id": inv_id}, {"_id": 0, "status": 1, "outstanding": 1, "paid_amount": 1,
                                                             "write_off_je_id": 1, "total": 1})
        jes = [j async for j in db.journal_entries.find({"source_id": inv_id}, {"_id": 0, "source_type": 1, "period": 1})]
        rjes = await db.journal_entries.count_documents({"source_type": "ar_receipt", "description": {"$regex": "AUDIT-WO"}})
        return {"invoice": inv, "je_by_source": [x["source_type"] for x in jes]}

    # (a) kontrol: periode terbuka
    inv = await new_inv(100000)
    s, j, ok = await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/write-off",
                          json={"reason": "AUDIT-B kontrol", "write_off_date": "2026-12-12"})
    out["a_periode_terbuka"] = {"resp": (s, ok, (data(j) or {}).get("je_id") if ok else err(j)), **(await facts(inv["id"]))}
    # (b) tanggal write-off di periode tertutup
    s, j, ok = await call(C["finance"], "GET", "/api/finance/periods")
    periods = items(j)
    opened = sorted(p.get("period") for p in periods if p.get("status") == "open")
    target = opened[0] if opened else "2026-01"
    s, j, ok = await call(C["finance"], "POST", f"/api/finance/periods/{target}/close", json={"reason": "AUDIT-B E2"})
    if not ok:
        await db.accounting_periods.update_one({"period": target}, {"$set": {"status": "closed"}}, upsert=True)
    inv = await new_inv(200000)
    s, j, ok = await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/write-off",
                          json={"reason": "AUDIT-B closed", "write_off_date": f"{target}-15"})
    out["b_periode_tertutup"] = {"period_closed": target, "close_ok": ok, "resp": (s, ok, data(j) if ok else err(j)),
                                 **(await facts(inv["id"]))}
    # (c) receipt + write-off bersamaan
    inv = await new_inv(300000)
    res = await asyncio.gather(
        call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/receipt", json={
            "receipt_date": "2026-12-12", "amount": float(inv.get("total") or 300000), "payment_method": "bank_transfer",
            "bank_account_id": ctx["bank"]["id"], "reference": "AUDIT-WO"}),
        call(C["finance2"], "POST", f"/api/ar/invoices/{inv['id']}/write-off", json={"reason": "AUDIT-B race",
                                                                                     "write_off_date": "2026-12-12"}))
    f = await facts(inv["id"])
    rec = await db.ar_receipts.count_documents({"invoice_id": inv["id"]})
    out["c_receipt_dan_writeoff_bersamaan"] = {"responses": [(s, ok, None if ok else err(j)) for s, j, ok in res],
                                               "ar_receipts": rec, **f}
    # urutan sebaliknya berurutan (kontrol): write-off dulu lalu receipt
    inv = await new_inv(400000)
    a = await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/write-off", json={"reason": "AUDIT-B seq", "write_off_date": "2026-12-12"})
    b = await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/receipt", json={
        "receipt_date": "2026-12-12", "amount": float(inv.get("total") or 400000), "payment_method": "bank_transfer",
        "bank_account_id": ctx["bank"]["id"], "reference": "AUDIT-WO2"})
    out["d_kontrol_berurutan"] = {"responses": [(s, ok, None if ok else err(j)) for s, j, ok in (a, b)], **(await facts(inv["id"]))}
    return out


async def e3_kdo_regex(C, ctx):
    db = ctx["db"]
    out = {"hipotesis": "kdo_bdo_service.py:192-194 memakai nama baris sebagai regex tanpa re.escape → nama berisi "
                        "metakarakter memetakan ke item lain / membuat duplikat / error."}
    n_items0 = await db.items.count_documents({})
    for name in (".*", "Ayam.*", "Tepung Terigu (Segitiga Biru) 1kg", "Kopi [promo"):
        s, j, ok = await call(C["cfs"], "POST", "/api/outlet/kdo", json={
            "outlet_id": ctx["cfs"], "request_date": "2026-12-12", "notes": f"AUDIT-B E3 {name}",
            "lines": [{"name": name, "qty": 1, "unit": "kg", "unit_cost": 1000}]})
        d = data(j) or {}
        ln = (d.get("lines") or [{}])[0] if ok else {}
        mapped = await db.items.find_one({"id": ln.get("item_id")}, {"_id": 0, "name": 1, "code": 1, "created_from": 1}) if ln.get("item_id") else None
        out[name] = {"status": s, "ok": ok, "err": None if ok else err(j), "line_name_after": ln.get("name"),
                     "mapped_item": mapped}
    out["items_created"] = await db.items.count_documents({}) - n_items0
    return out


async def e4_movement_type(C, ctx):
    db = ctx["db"]
    out = {"hipotesis": "GR asli menulis movement_type 'receipt' (procurement_service.py:554) sedangkan konsumen AI "
                        "(ai_domain/inventory.py:103,139-141; ai_finance/reconcile.py:310) mencari 'purchase_receive' "
                        "(hanya ada di seed) → pembelian dari GR asli tak terhitung."}
    from services.ai_domain import inventory as inv_ai
    admin = await db.users.find_one({"email": "admin@fnbgroup.id"}, {"_id": 0, "password_hash": 0})
    from core.security import get_user_permissions
    admin["permissions"] = list(await get_user_permissions(admin))
    before = await inv_ai.waste(admin, days=60)
    po = await make_po(C, ctx, qty=4, unit_cost=250000)
    s, j, ok = await call(C["procurement"], "POST", "/api/procurement/grs", json=gr_payload(ctx, po, 4, "INV-E4"))
    gr = data(j) or {}
    mv = [m async for m in db.inventory_movements.find({"ref_id": gr.get("id")}, {"_id": 0, "movement_type": 1, "total_value": 1})]
    after = await inv_ai.waste(admin, days=60)
    out["gr"] = {"status": s, "ok": ok, "grand_total": gr.get("grand_total"), "movements": mv}
    out["waste_total_pembelian"] = {"sebelum": before["ringkasan"]["total_pembelian"], "sesudah": after["ringkasan"]["total_pembelian"]}
    out["movement_types_db"] = {t: await db.inventory_movements.count_documents({"movement_type": t})
                                for t in ("purchase_receive", "receipt", "transfer_in", "opname_diff", "adjustment")}
    return out


async def e5_export_import(C, ctx):
    db, sync = ctx["db"], ctx["sync"]
    out = {"hipotesis": "Ekspor JSON → Impor merge tanpa edit tidak identik: datetime jadi string, dokumen tanpa `id` "
                        "jadi duplikat (data_management.py:110-128, 385-392), batas 10.000/koleksi (:224)."}
    colls = ["customers", "loyalty_transactions", "journal_entries", "ar_invoices", "system_settings", "refresh_tokens",
             "users", "daily_sales"]
    no_id = {c: sync[c].count_documents({"id": {"$exists": False}}) for c in colls}
    before = {c: {d["_id"]: d for d in sync[c].find({})} for c in colls}
    t = time.time()
    s, j, ok = await call(C["admin"], "POST", "/api/admin/data/export", json={"collections": colls, "format": "json"})
    out["export"] = {"status": s, "ms": int((time.time() - t) * 1000)}
    if s != 200:
        out["export"]["err"] = err(j)
        return out
    blob = json.dumps(j).encode() if isinstance(j, dict) else b""
    exp = j
    sens = {}
    for c in ("users", "refresh_tokens", "system_settings"):
        keys = set()
        for d in exp.get(c, []):
            keys |= {k for k in d if any(w in k.lower() for w in ("pass", "hash", "secret", "token", "key", "pin"))}
        sens[c] = sorted(keys)
    out["export"]["field_sensitif_ikut_terekspor (nama field saja)"] = sens
    out["export"]["bytes"] = len(blob)
    out["import"] = {}
    for c in colls:
        files = {"file": (f"{c}.json", json.dumps({"_meta": {}, c: exp.get(c, [])}).encode(), "application/json")}
        s, j2, ok = await call(C["admin"], "POST", "/api/admin/data/import", files=files, data={"collection": c, "mode": "merge"})
        after = {d["_id"]: d for d in sync[c].find({})}
        changed, type_changes = 0, {}
        for _id, d0 in before[c].items():
            d1 = after.get(_id)
            if d1 is None:
                continue
            if d1 != d0:
                changed += 1
                for k in set(d0) | set(d1):
                    if type(d0.get(k)).__name__ != type(d1.get(k)).__name__:
                        key = f"{k}:{type(d0.get(k)).__name__}->{type(d1.get(k)).__name__}"
                        type_changes[key] = type_changes.get(key, 0) + 1
        out["import"][c] = {"status": s, "resp": data(j2) if ok else err(j2), "count_before": len(before[c]),
                            "count_after": len(after), "docs_tanpa_id_sebelum": no_id[c], "docs_berubah": changed,
                            "perubahan_tipe": type_changes}
    return out


async def e6_backup_restore(C, ctx, workdir):
    import bson
    from services import backup_service
    db, sync = ctx["db"], ctx["sync"]
    out = {"hipotesis": "Backup→Pulihkan backup_service byte-identik per dokumen (BSON), index & jumlah utuh."}

    def snap():
        res = {}
        for c in sorted(sync.list_collection_names()):
            res[c] = {repr(d["_id"]): bson.encode(d) for d in sync[c].find({})}
        return res

    def idx():
        return {c: sorted((k, json.dumps(v.get("key")), bool(v.get("unique"))) for k, v in sync[c].index_information().items())
                for c in sorted(sync.list_collection_names())}

    s0, i0 = snap(), idx()
    path = os.path.join(workdir, "e6_backup.tar.gz")
    t = time.time()
    man = await backup_service.create_backup(db, path)
    t_backup = time.time() - t
    size = os.path.getsize(path)
    # ubah data setelah backup (harus dibatalkan oleh pemulihan)
    await db.journal_entries.delete_one({"source_type": "manual"})
    await db.customers.update_one({}, {"$set": {"name": "AUDIT-B MUTASI"}})
    await db.items.insert_one({"id": "audit-e6-extra", "code": "AUDIT-E6", "name": "extra", "deleted_at": None})
    t = time.time()
    res = await backup_service.restore_backup(db, path, pre_backup_dir=os.path.join(workdir, "pre_restore"))
    t_restore = time.time() - t
    s1, i1 = snap(), idx()
    diff_colls, missing, extra, bytes_diff = [], 0, 0, 0
    for c in sorted(set(s0) | set(s1)):
        a, b = s0.get(c, {}), s1.get(c, {})
        m = len(set(a) - set(b))
        e = len(set(b) - set(a))
        bd = sum(1 for k in set(a) & set(b) if a[k] != b[k])
        if m or e or bd:
            diff_colls.append({"coll": c, "hilang": m, "tambahan": e, "byte_beda": bd})
        missing, extra, bytes_diff = missing + m, extra + e, bytes_diff + bd
    idx_diff = [c for c in set(i0) | set(i1) if i0.get(c) != i1.get(c)]
    out.update({"manifest": {k: man.get(k) for k in ("collection_count", "total_documents", "db_name")},
                "ukuran_arsip_bytes": size, "detik_backup": round(t_backup, 2), "detik_pulihkan": round(t_restore, 2),
                "restore_result": {k: (v if not isinstance(v, (list, dict)) or len(str(v)) < 400 else str(v)[:400])
                                   for k, v in res.items() if k != "restored"},
                "dokumen_hilang": missing, "dokumen_tambahan": extra, "dokumen_byte_beda": bytes_diff,
                "koleksi_beda": diff_colls[:20], "index_beda": idx_diff[:20],
                "total_dokumen": sum(len(v) for v in s0.values())})
    return out


async def main():
    logs = install_log_catcher()
    workdir = os.environ.get("AUDIT_WORKDIR") or os.path.join(HERE, "work_s3")
    os.makedirs(workdir, exist_ok=True)
    t0 = time.time()
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot",
                        env={"RATE_LIMIT_LOGIN": "1000", "RATE_LIMIT_PUBLIC_FORM": "1000"}) as app:
        roles = {"admin": "admin@fnbgroup.id", "finance": "finance@fnbgroup.id", "finance2": "finance@fnbgroup.id",
                 "procurement": "procurement@fnbgroup.id", "procurement2": "procurement@fnbgroup.id",
                 "exec": "executive@fnbgroup.id", "cfs": "cfs.manager@fnbgroup.id"}
        C = {k: await app.client(v) for k, v in roles.items()}
        db = app.db
        s, j, _ = await call(C["cfs"], "GET", "/api/auth/me")
        me = data(j) or {}
        cfs = me.get("default_outlet_id") or (me.get("outlet_ids") or [None])[0]
        stock = [i async for i in db.items.find({"deleted_at": None, "active": {"$ne": False}}, {"_id": 0})]
        ctx = {"db": db, "sync": app.sync, "cfs": cfs, "item": stock[0],
               "vendor": await db.vendors.find_one({"deleted_at": None}, {"_id": 0}),
               "bank": await db.bank_accounts.find_one({"deleted_at": None, "gl_account_id": {"$ne": None}}, {"_id": 0}),
               "gl": ((await db.system_settings.find_one({"key": "gl_mapping"})) or {}).get("value") or {},
               "cust": await db.ar_customers.find_one({"deleted_at": None}, {"_id": 0}),
               "pm": (await db.payment_methods.find_one({"deleted_at": None}, {"_id": 0}) or {}).get("id")}
        for name, fn in (("E1_race", e1_race), ("E2_writeoff", e2_writeoff), ("E3_kdo_regex", e3_kdo_regex),
                         ("E4_movement_type", e4_movement_type), ("E5_export_import", e5_export_import)):
            t = time.time()
            try:
                R[name] = await fn(C, ctx)
            except Exception as e:  # noqa: BLE001
                R[name] = {"EXCEPTION": f"{type(e).__name__}: {e}", "tb": traceback.format_exc()[-1500:]}
            R[name]["_detik"] = round(time.time() - t, 1)
            print(name, "selesai", R[name]["_detik"], flush=True)
        t = time.time()
        try:
            R["E6_backup_restore"] = await e6_backup_restore(C, ctx, workdir)
        except Exception as e:  # noqa: BLE001
            R["E6_backup_restore"] = {"EXCEPTION": f"{type(e).__name__}: {e}", "tb": traceback.format_exc()[-1500:]}
        R["E6_backup_restore"]["_detik"] = round(time.time() - t, 1)
        R["_meta"] = {"total_s": round(time.time() - t0, 1),
                      "server_log": [r for r in logs.records if r["level"] in ("WARNING", "ERROR", "CRITICAL")][-80:]}
    with open(f"{HERE}/s3_experiments.json", "w") as f:
        json.dump(R, f, indent=1, default=str, ensure_ascii=False)
    print(json.dumps(R, indent=1, default=str, ensure_ascii=False)[:30000])


if __name__ == "__main__":
    asyncio.run(main())
