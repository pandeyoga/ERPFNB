"""R4 kelompok 7 — impor/ekspor & backup: Impor Cerdas ganda / tipe salah / gagal sebagian / rollback; ekspor→impor DM
tanpa edit; latihan backup & pemulihan (§7.8) ke DB terpisah + rekonsiliasi; backup "kabur" saat ada tulis bersamaan.

Pemakaian: AUDIT_WORKDIR=$AUDIT_WORK_DIR/work_i python nh7_impor_backup.py   (hasil → out/nh7_impor_backup.json)
DB pemulihan in-process: audit_verifikasi_1_restore & audit_verifikasi_1_fuzzy (mongomock, di-drop di akhir skrip).
"""
import asyncio
import io
import json
import os
import shutil
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("AUDIT_WORKDIR", os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(__import__("tempfile").gettempdir(), "erp_audit"), "work_i"))
from nhlib import *  # noqa

R = Rec("nh7_impor_backup")
TODAY = "2026-12-11"


async def upload(C, name, text, target, **form):
    s, j, ok = await call(C["admin"], "POST", "/api/imports/upload", files={"file": (name, io.BytesIO(text.encode()), "text/csv")},
                          data={"target": target, **form})
    b = data(j) or {}
    return s, b, (err(j) if not ok else None)


def statuses(b):
    return dict(Counter(r.get("status") for r in (b.get("records_preview") or [])))


async def i01_opening_ar(C, X):
    db = X["db"]
    cust = await db.ar_customers.find_one({"deleted_at": None})
    if not cust:
        return {"setup_gagal": "tak ada ar_customers"}
    cn = cust["name"]
    out = {"hipotesis": "Impor saldo awal piutang: cek duplikat hanya bila ada kolom No Invoice; tanpa itu impor ulang = piutang "
                        "& JE ganda. Gagal di tengah commit tidak menggulung baris yang sudah tertulis; retry menulis ulang."}
    # a) dengan No Invoice, unggah 2x (file beda byte) → baris ke-2 'duplikat'
    t1 = f"Pelanggan;No Invoice;Tanggal;Sisa Piutang\n{cn};R4-OB-1;2026-10-01;1.000.000\n{cn};R4-OB-2;2026-10-02;2.000.000\n"
    s, b1, e = await upload(C, "piutang_a.csv", t1, "opening_ar")
    c1 = await call(C["admin"], "POST", f"/api/imports/{b1.get('id')}/commit", json={"save_recipe": False})
    s, b2, e = await upload(C, "piutang_a2.csv", t1 + "\n", "opening_ar")
    out["a_dgn_no_invoice"] = {"commit1": brief([c1]), "preview_ulang": statuses(b2)}
    # b) tanpa No Invoice → impor ulang
    t2 = f"Pelanggan;Tanggal;Sisa Piutang\n{cn};2026-10-05;750.000\n"
    rs = []
    for k in range(2):
        s, b, e = await upload(C, f"piutang_b{k}.csv", t2 + ("\n" * k), "opening_ar")
        rs.append((statuses(b), brief([await call(C["admin"], "POST", f"/api/imports/{b.get('id')}/commit", json={"save_recipe": False})])))
    out["b_tanpa_no_invoice_2x"] = {"hasil": rs, "invoice_750rb": await db.ar_invoices.count_documents({"customer_id": cust["id"], "outstanding": 750000, "opening": True, "deleted_at": None}),
                                    "je_saldo_awal_piutang": await db.journal_entries.count_documents({"description": {"$regex": "Saldo awal piutang"}, "deleted_at": None})}
    # c) gagal di baris ke-3 dari 5, lalu retry commit batch yang sama
    rows = "".join(f"{cn};R4-PF-{i};2026-10-0{i+1};{(i+1)*100}.000\n" for i in range(5))
    s, b3, e = await upload(C, "piutang_c.csv", "Pelanggan;No Invoice;Tanggal;Sisa Piutang\n" + rows, "opening_ar")
    with fault("ar_invoices", "insert_one", mode="raise", nth=3) as fc:
        c3 = await call(C["admin"], "POST", f"/api/imports/{b3.get('id')}/commit", json={"save_recipe": False})
    after_fail = await db.ar_invoices.count_documents({"invoice_no": {"$regex": "^R4-PF-"}, "deleted_at": None})
    bt = await db.import_batches.find_one({"id": b3.get("id")})
    c4 = await call(C["admin"], "POST", f"/api/imports/{b3.get('id')}/commit", json={"save_recipe": False})
    out["c_gagal_tengah_lalu_retry"] = {"commit_gagal": brief([c3]), "fault_hit": fc["hit"], "invoice_tertulis_saat_gagal": after_fail,
                                        "status_batch_setelah_gagal": (bt or {}).get("status"), "retry": brief([c4]),
                                        "invoice_setelah_retry": await db.ar_invoices.count_documents({"invoice_no": {"$regex": "^R4-PF-"}, "deleted_at": None}),
                                        "hasil_retry": {k: v for k, v in (((data(c4[1]) or {}).get("result")) or {}).items() if not isinstance(v, (list, dict))}}
    # d) rollback setelah salah satu invoice impor dibayar sebagian
    t5 = f"Pelanggan;No Invoice;Tanggal;Sisa Piutang\n{cn};R4-RB-1;2026-10-01;200.000\n{cn};R4-RB-2;2026-10-01;300.000\n"
    s, b5, e = await upload(C, "piutang_d.csv", t5, "opening_ar")
    await call(C["admin"], "POST", f"/api/imports/{b5.get('id')}/commit", json={"save_recipe": False})
    inv = await db.ar_invoices.find_one({"invoice_no": "R4-RB-2"})
    r_rc = await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/receipt", json={"amount": 100000, "receipt_date": TODAY, "bank_account_id": X["banks"][0]["id"]})
    rb = await call(C["admin"], "POST", f"/api/imports/{b5.get('id')}/rollback", json={})
    left = [d async for d in db.ar_invoices.find({"invoice_no": {"$in": ["R4-RB-1", "R4-RB-2"]}, "deleted_at": None})]
    out["d_rollback_setelah_dibayar"] = {"receipt": brief([r_rc]), "rollback": brief([rb]), "hasil_rollback": (data(rb[1]) or {}).get("rollback"),
                                         "invoice_tersisa": [(d["invoice_no"], d.get("outstanding")) for d in left],
                                         "catatan": "JE saldo awal 500rb dibalik penuh, sementara invoice R4-RB-2 (sisa 200rb) tetap ada → buku pembantu ≠ GL"}
    # e) tipe salah
    t6 = (f"Pelanggan;No Invoice;Tanggal;Sisa Piutang\n{cn};R4-TY-1;31/10/2026;Rp 1.250.000,50\n{cn};R4-TY-2;2026-10-31;abc\n"
          f"{cn};R4-TY-3;2026-10-31;-500.000\nPelanggan Fiktif;R4-TY-4;2026-10-31;100.000\n{cn};R4-TY-5;;1e309\n")
    s, b6, e = await upload(C, "piutang_e.csv", t6, "opening_ar")
    out["e_tipe_salah"] = {"preview": [(r.get("invoice_no"), r.get("amount"), r.get("status"), (r.get("keterangan") or "")[:50]) for r in (b6.get("records_preview") or [])],
                           "err": e}
    return out


def tname(v):
    return type(v).__name__


async def i02_dm_roundtrip(C, X):
    db = X["db"]
    colls = ["journal_entries", "inventory_movements", "ap_ledgers", "employees", "audit_log"]
    s, j, ok = await call(C["admin"], "POST", "/api/admin/data/export", json={"collections": colls, "format": "json"})
    if s != 200:
        return {"setup_gagal": (s, str(j)[:200])}
    # httpx call() mem-parse JSON respons ekspor
    exp = j
    before = {c: {d.get("id") or str(d["_id"]): d async for d in db[c].find({})} for c in colls}
    res = {}
    for c in colls:
        payload = json.dumps({"_meta": exp.get("_meta"), c: exp.get(c, [])}).encode()
        s, jj, ok = await call(C["admin"], "POST", "/api/admin/data/import", files={"file": (f"{c}.json", io.BytesIO(payload), "application/json")},
                               data={"collection": c, "mode": "merge"})
        changed = Counter()
        n_docs = 0
        async for d in db[c].find({}):
            k = d.get("id") or str(d["_id"])
            o = before[c].get(k)
            if not o:
                continue
            n_docs += 1
            for f, v in o.items():
                if f == "_id":
                    continue
                if f in d and tname(d[f]) != tname(v):
                    changed[f"{f}:{tname(v)}→{tname(d[f])}"] += 1
        res[c] = {"impor": [s, None if ok else err(jj)], "dok_sebelum": len(before[c]), "dok_sesudah": await db[c].count_documents({}),
                  "field_berubah_tipe": dict(changed.most_common(6)), "dok_dibanding": n_docs}
    # batas 10.000 dok di ekspor + impor 'replace'
    await db.notifications.insert_many([{"id": f"r4-n-{i}", "user_id": "x", "title": "R4", "created_at": datetime.now(timezone.utc).isoformat()} for i in range(10050)])
    n0 = await db.notifications.count_documents({})
    s, j, ok = await call(C["admin"], "POST", "/api/admin/data/export", json={"collections": ["notifications"], "format": "json"})
    exported = len((j or {}).get("notifications", []))
    payload = json.dumps(j).encode()
    s2, j2, ok2 = await call(C["admin"], "POST", "/api/admin/data/import", files={"file": ("n.json", io.BytesIO(payload), "application/json")},
                             data={"collection": "notifications", "mode": "replace"})
    res["batas_10k"] = {"dok_awal": n0, "terekspor": exported, "impor_replace": [s2, None if ok2 else err(j2)],
                        "dok_akhir": await db.notifications.count_documents({}), "hilang": n0 - await db.notifications.count_documents({})}
    return {"hipotesis": "Ekspor JSON DM (routers/data_management.py:209-223, serialize_doc) → impor 'merge' tanpa edit mengubah tipe "
                         "(datetime→str) dan ekspor dipotong 10.000 dok tanpa peringatan; impor 'replace' atas ekspor terpotong menghapus sisanya.",
            **res}


async def recon(db, ap_coa):
    """Rekonsiliasi minimal pada DB tertentu: JE tak seimbang, AP buku pembantu vs GL, ringkas stok."""
    unbal, n_je = 0, 0
    gl_ap = 0.0
    async for je in db.journal_entries.find({"deleted_at": None, "status": {"$nin": ["void", "draft"]}}):
        n_je += 1
        dr = sum(float(l.get("dr") or 0) for l in je.get("lines", []))
        cr = sum(float(l.get("cr") or 0) for l in je.get("lines", []))
        if abs(dr - cr) > 0.01:
            unbal += 1
        for l in je.get("lines", []):
            if l.get("coa_id") == ap_coa:
                gl_ap += float(l.get("cr") or 0) - float(l.get("dr") or 0)
    sub_ap = 0.0
    async for a in db.ap_ledgers.find({"deleted_at": None, "status": {"$nin": ["void", "cancelled"]}}):
        sub_ap += float(a.get("balance") or 0)
    stock_val = 0.0
    async for m in db.inventory_movements.find({"deleted_at": None}):
        stock_val += float(m.get("total_value") or (float(m.get("qty") or 0) * float(m.get("unit_cost") or 0)) or 0)
    return {"je": n_je, "je_tak_seimbang": unbal, "ap_gl": round(gl_ap, 2), "ap_buku_pembantu": round(sub_ap, 2),
            "nilai_mutasi_stok": round(stock_val, 2)}


async def d01_backup_drill(C, X, app):
    db = X["db"]
    from services import backup_service as bs
    from services import gl_mapping
    import core.db as core_db
    ap_coa = await gl_mapping.resolve("accounts_payable")
    work = Path(os.environ["AUDIT_WORKDIR"]) / "drill"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    arc = work / "drill.tar.gz"
    names = await bs.backup_collection_names(db)
    src_counts = {n: await db[n].count_documents({}) for n in names}
    t0 = time.time()
    meta = await bs.create_backup(db, arc)
    tb = time.time() - t0
    rdb = boot._PATCHED["aclient"]["audit_verifikasi_1_restore"]
    t0 = time.time()
    res = await bs.restore_backup(rdb, arc, pre_backup_dir=work / "pre")
    tr = time.time() - t0
    dst_counts = {n: await rdb[n].count_documents({}) for n in names}
    diff = {n: (src_counts[n], dst_counts.get(n)) for n in names if src_counts[n] != dst_counts.get(n)}
    r_src = await recon(db, ap_coa)
    r_dst = await recon(rdb, ap_coa)
    # pemeriksa bawaan pada DB hasil pulih (tukar core.db._db sementara)
    saved = core_db._db
    checks = {}
    try:
        core_db._db = rdb
        from services.ai_finance import reconcile
        admin = await admin_user(db)
        try:
            ivg = await reconcile.inventory_vs_gl(admin, as_of="2026-12-31")
            checks["inventory_vs_gl"] = {k: ivg.get(k) for k in ("total_selisih", "selisih", "status", "summary") if k in ivg} or str(ivg)[:300]
        except Exception as e:  # noqa: BLE001
            checks["inventory_vs_gl"] = f"{type(e).__name__}: {str(e)[:150]}"
        from services import _ar as ar_service
        try:
            rr = await ar_service.reconciliation_report("2026-12")
            checks["ar_recon_2026_12"] = {k: rr.get(k) for k in list(rr)[:8]}
        except Exception as e:  # noqa: BLE001
            checks["ar_recon_2026_12"] = f"{type(e).__name__}: {str(e)[:150]}"
    finally:
        core_db._db = saved
    return {"hipotesis": "Backup BSON (services/backup_service.py) → pulihkan ke DB terpisah = identik (lossless) dan lolos rekonsiliasi "
                         "yang sama seperti sumber. Waktu mongomock ≠ RTO produksi.",
            "ukuran_arsip_byte": arc.stat().st_size, "koleksi": len(names), "dokumen": sum(src_counts.values()),
            "detik_backup": round(tb, 2), "detik_restore": round(tr, 2), "restore_errors": res.get("errors"),
            "beda_jumlah_dok": diff, "rekon_sumber": r_src, "rekon_pulih": r_dst, "pemeriksa_bawaan_di_db_pulih": checks}


async def d02_fuzzy_backup(C, X):
    db = X["db"]
    from services import backup_service as bs
    work = Path(os.environ["AUDIT_WORKDIR"]) / "fuzzy"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    arc = work / "fuzzy.tar.gz"
    v = X["vendors"][0]
    it = X["items"][5]
    s, j, ok = await call(C["procurement"], "POST", "/api/procurement/pos", json={
        "vendor_id": v["id"], "outlet_id": X["cfs"], "order_date": TODAY,
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty": 100, "unit": it.get("unit_default") or "pcs", "unit_cost": 1000, "tax_rate": 0}]})
    po = data(j)
    await call(C["procurement"], "POST", f"/api/procurement/pos/{po['id']}/submit")
    await approve_all(C, "/api/procurement/pos", po["id"], ["admin", "finance", "exec"])
    gr_ids = []

    async def writer():
        for i in range(12):
            s, j, ok = await call(C["procurement"], "POST", "/api/procurement/grs", json={
                "po_id": po["id"], "vendor_id": v["id"], "outlet_id": X["cfs"], "receive_date": TODAY, "tax_rate": 0,
                "invoice_no": f"INV-R4-FZ-{i}", "lines": [{"item_id": it["id"], "qty_ordered": 100, "qty_received": 5, "unit_cost": 1000}]})
            if ok:
                gr_ids.append(data(j)["id"])
            await asyncio.sleep(0.3)          # transaksi datang berkala selama backup berjalan
    # backup produksi berlangsung menit-an; di mongomock disimulasikan dengan jeda 30 ms per koleksi
    orig_dump = bs._dump_collection

    async def slow_dump(*a, **k):
        await asyncio.sleep(0.03)
        return await orig_dump(*a, **k)
    bs._dump_collection = slow_dump
    try:
        await asyncio.gather(writer(), bs.create_backup(db, arc))
    finally:
        bs._dump_collection = orig_dump
    fdb = boot._PATCHED["aclient"]["audit_verifikasi_1_fuzzy"]
    await bs.restore_backup(fdb, arc, pre_backup_dir=work / "pre")
    rows = []
    for gid in gr_ids:
        rows.append((await fdb.goods_receipts.count_documents({"id": gid}) > 0,
                     await fdb.ap_ledgers.count_documents({"gr_id": gid}) > 0,
                     await fdb.journal_entries.count_documents({"source_id": gid}) > 0,
                     await fdb.inventory_movements.count_documents({"ref_id": gid}) > 0))
    pattern = Counter("GR{}·AP{}·JE{}·MV{}".format(*["✓" if x else "✗" for x in r]) for r in rows)
    return {"hipotesis": "create_backup menyalin koleksi satu per satu tanpa snapshot (standalone, tanpa transaksi; produksi: mongodump "
                         "tanpa --oplog) → GR yang ditulis selama backup tertangkap sebagian (mis. JE ada, AP tidak).",
            "gr_ditulis_selama_backup": len(gr_ids), "pola_di_backup": dict(pattern),
            "tidak_konsisten": sum(1 for r in rows if len(set(r)) > 1)}


async def main():
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot", env=ENV) as app:
        quiet()
        C = await clients(app)
        X = await ctx(app, C)
        only = os.environ.get("ONLY", "")
        try:
            for eid, fn, args in (("I01_impor_saldo_awal_piutang", i01_opening_ar, (C, X)), ("I02_dm_ekspor_impor", i02_dm_roundtrip, (C, X)),
                                  ("D01_latihan_backup_pulih", d01_backup_drill, (C, X, app)), ("D02_backup_kabur", d02_fuzzy_backup, (C, X))):
                if only and not any(eid.startswith(o) for o in only.split(",")):
                    continue
                await R.run(eid, fn, *args)
        finally:
            for n in ("audit_verifikasi_1_restore", "audit_verifikasi_1_fuzzy"):
                boot._PATCHED["sync"].drop_database(n)
    R.dump()

asyncio.run(main())
