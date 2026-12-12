"""R4 kelompok 3 — gagal di tengah alur. Injeksi kegagalan (RuntimeError) atau "proses mati" (CancelledError, tidak
ditangkap `except Exception`) setelah tulis pertama; periksa data setengah jadi, kompensasi, dan apakah retry aman.

Pemakaian: AUDIT_WORKDIR=$AUDIT_WORK_DIR/work_t python nh3_tengah.py   (hasil → out/nh3_tengah.json)
"""
import asyncio
import os
import shutil
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("AUDIT_WORKDIR", os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(__import__("tempfile").gettempdir(), "erp_audit"), "work_t"))
from nhlib import *  # noqa

R = Rec("nh3_tengah")
TODAY = "2026-12-11"


async def run_svc(coro):
    try:
        return ("ok", await coro)
    except asyncio.CancelledError as e:
        return ("CRASH(CancelledError)", str(e)[:80])
    except Exception as e:  # noqa: BLE001
        return (type(e).__name__, str(e)[:160])


async def mk_po(C, X, qty=10, cost=8000, item_idx=2):
    it = X["items"][item_idx]
    v = X["vendors"][0]
    s, j, ok = await call(C["procurement"], "POST", "/api/procurement/pos", json={
        "vendor_id": v["id"], "outlet_id": X["cfs"], "order_date": TODAY,
        "lines": [{"item_id": it["id"], "item_name": it["name"], "qty": qty, "unit": it.get("unit_default") or "pcs", "unit_cost": cost, "tax_rate": 0}]})
    po = data(j)
    await call(C["procurement"], "POST", f"/api/procurement/pos/{po['id']}/submit")
    await approve_all(C, "/api/procurement/pos", po["id"], ["admin", "finance", "exec"])
    return po, it, v


async def gr_state(db, po_id, inv_no):
    grs = [g async for g in db.goods_receipts.find({"po_id": po_id})]
    gids = [g["id"] for g in grs]
    jes = [j async for j in db.journal_entries.find({"source_type": {"$in": ["gr", "goods_receipt"]}, "source_id": {"$in": gids}})] if gids else []
    jes_all = [j async for j in db.journal_entries.find({"description": {"$regex": inv_no}})]
    return {"gr": len(grs), "gr_deleted": sum(1 for g in grs if g.get("deleted_at")),
            "movements": await db.inventory_movements.count_documents({"ref_id": {"$in": gids}}) if gids else 0,
            "ap": await db.ap_ledgers.count_documents({"gr_id": {"$in": gids}}) if gids else 0,
            "je_by_gr": [(j.get("status"), bool(j.get("deleted_at")), je_sum(j)) for j in jes],
            "po_status": (await db.purchase_orders.find_one({"id": po_id}))["status"]}


async def t01_gr(C, X):
    db = X["db"]
    from services import procurement_service
    u = await user_with_perms(db, "procurement")
    out = {"hipotesis": "post GR: JE dulu, lalu insert GR, mutasi, AP (procurement_service.py:375-592). Exception → "
                        "kompensasi hapus GR/mutasi/AP + void JE; proses mati (CancelledError) → tanpa kompensasi: "
                        "JE + GR + stok ada, AP tidak; retry dengan invoice sama ditolak."}
    for mode in ("raise", "cancel"):
        po, it, v = await mk_po(C, X)
        inv_no = f"INV-R4-T01-{mode}"
        body = {"po_id": po["id"], "vendor_id": v["id"], "outlet_id": X["cfs"], "receive_date": TODAY, "tax_rate": 0,
                "invoice_no": inv_no, "lines": [{"item_id": it["id"], "qty_ordered": 10, "qty_received": 10, "unit_cost": 8000}]}
        oh0 = await onhand(db, X["cfs"], it["id"])
        with fault("ap_ledgers", "insert_one", mode=mode) as fc:
            r = await run_svc(procurement_service.post_gr(dict(body), user=u))
        st = await gr_state(db, po["id"], inv_no)
        st["onhand_delta"] = round(await onhand(db, X["cfs"], it["id"]) - oh0, 3)
        retry = await call(C["procurement"], "POST", "/api/procurement/grs", json=body)
        st2 = await gr_state(db, po["id"], inv_no)
        st2["onhand_delta"] = round(await onhand(db, X["cfs"], it["id"]) - oh0, 3)
        out[mode] = {"hasil": r, "fault_hit": fc["hit"], "setelah_gagal": st, "retry_sama": brief([retry]), "setelah_retry": st2,
                     "stock_lock_tersisa": await db.stock_locks.count_documents({})}
    return out


async def t02_payment_run(C, X):
    db = X["db"]
    from services._finance import payment_runs
    ba = X["banks"][0]
    pays = []
    for i in range(3):
        s, j, ok = await call(C["finance"], "POST", "/api/finance/payments", json={
            "payee_type": "other", "payee_text": f"R4 T02 {i}", "amount": 200000 + i * 1000, "description": f"R4 T02 #{i}",
            "gl_debit_id": X["coa_exp"]["id"], "bank_account_id": ba["id"], "request_date": TODAY})
        p = data(j)
        await call(C["finance"], "POST", f"/api/finance/payments/{p['id']}/submit")
        await call(C["admin"], "POST", f"/api/finance/payments/{p['id']}/approve", json={})
        pays.append(p["id"])
    s, j, ok = await call(C["finance"], "POST", "/api/finance/payment-runs", json={"payment_date": TODAY, "bank_account_id": ba["id"], "pay_ids": pays})
    run = data(j)
    await call(C["finance"], "POST", f"/api/finance/payment-runs/{run['id']}/confirm", json={})
    u = await user_with_perms(db, "finance")
    pred = lambda a, k: isinstance(a[1], dict) and (a[1].get("$set") or {}).get("status") == "paid"
    with fault("payment_requests", "update_one", mode="raise", nth=2, pred=pred) as fc:
        r = await run_svc(payment_runs.post_payment_run(run["id"], {}, user=u))

    async def state():
        jes = [j async for j in db.journal_entries.find({"source_id": run["id"]})]
        return {"run": (await db.payment_runs.find_one({"id": run["id"]}))["status"],
                "pays": [(await db.payment_requests.find_one({"id": p}))["status"] for p in pays],
                "je_run": [(j.get("status"), bool(j.get("deleted_at")), je_sum(j)) for j in jes]}
    st = await state()
    retry = await call(C["finance"], "POST", f"/api/finance/payment-runs/{run['id']}/post", json={})
    st2 = await state()
    # jalan keluar yang wajar bagi pengguna: batalkan run lama, buat run baru untuk payment yang masih 'approved'
    cancel = await call(C["finance"], "POST", f"/api/finance/payment-runs/{run['id']}/cancel", json={"reason": "R4 gagal tengah"})
    left = [p for p in pays if (await db.payment_requests.find_one({"id": p}))["status"] == "approved"]
    s, j, ok = await call(C["finance"], "POST", "/api/finance/payment-runs", json={"payment_date": TODAY, "bank_account_id": ba["id"], "pay_ids": left})
    run2 = data(j) or {}
    if ok:
        await call(C["finance"], "POST", f"/api/finance/payment-runs/{run2['id']}/confirm", json={})
        p2 = await call(C["finance"], "POST", f"/api/finance/payment-runs/{run2['id']}/post", json={})
    else:
        p2 = (s, j, ok)
    bank_cr = 0.0
    async for je in db.journal_entries.find({"source_id": {"$in": [run["id"], run2.get("id")]}, "deleted_at": None}):
        bank_cr += sum(float(l.get("cr") or 0) for l in je.get("lines", []))
    total_pays = sum(200000 + i * 1000 for i in range(3))
    return {"hipotesis": "payment run: batch JE diposting, lalu tiap payment ditandai paid satu per satu; gagal di payment ke-2 → "
                         "_release_run_claims mengembalikan payment 'paying' ke approved & run ke confirmed, TETAPI batch JE "
                         "(berisi semua payment) tidak di-void → retry ditolak (payment 1 sudah paid) → run baru membayar ulang.",
            "hasil": r, "fault_hit": fc["hit"], "setelah_gagal": st, "retry_run_sama": brief([retry]), "setelah_retry": st2,
            "batal_run_lama": brief([cancel]), "run_baru_untuk_sisa": {"pay": len(left), "post": brief([p2])},
            "kredit_bank_total": bank_cr, "seharusnya": total_pays, "kelebihan": bank_cr - total_pays}


async def t03_payroll(C, X):
    db = X["db"]
    from services._hr_payroll import cycle
    period = "2026-12"
    await db.payroll_cycles.delete_many({"period": period})
    s, j, ok = await call(C["hrm"], "POST", "/api/hr/payroll", json={"period": period})
    pc = data(j) or {}
    if not ok:
        return {"setup_gagal": err(j)}
    d = await db.payroll_cycles.find_one({"id": pc["id"]})
    adv_lines = sum(len(e.get("advance_lines") or []) for e in d.get("employees", []))
    await call(C["admin"], "POST", f"/api/hr/payroll/{pc['id']}/approve", json={})
    u = await admin_user(db)
    pred = lambda a, k: isinstance(a[1], dict) and "schedule.$.paid" in (a[1].get("$set") or {})
    with fault("employee_advances", "update_one", mode="raise", nth=2, pred=pred) as fc:
        r = await run_svc(cycle.post_payroll(pc["id"], user=u))
    d = await db.payroll_cycles.find_one({"id": pc["id"]})
    je1 = [j async for j in db.journal_entries.find({"source_id": pc["id"]})]
    paid_by_this = await db.employee_advances.count_documents({"schedule": {"$elemMatch": {"payroll_id": pc["id"]}}})
    retry = await call(C["admin"], "POST", f"/api/hr/payroll/{pc['id']}/post", json={})
    # jalan keluar sesuai pesan galat: batalkan lalu generate ulang
    cancel = await call(C["admin"], "POST", f"/api/hr/payroll/{pc['id']}/cancel", json={"reason": "R4 gagal tengah posting"})
    s, j, ok = await call(C["hrm"], "POST", "/api/hr/payroll", json={"period": period})
    pc2 = data(j) or {}
    a2 = await call(C["admin"], "POST", f"/api/hr/payroll/{pc2.get('id')}/approve", json={}) if ok else (s, j, ok)
    p2 = await call(C["admin"], "POST", f"/api/hr/payroll/{pc2.get('id')}/post", json={}) if ok else (s, j, ok)
    d2 = await db.payroll_cycles.find_one({"id": pc2.get("id")}) or {}
    adv_lines2 = sum(len(e.get("advance_lines") or []) for e in d2.get("employees", []))
    jes = [j async for j in db.journal_entries.find({"source_id": {"$in": [pc["id"], pc2.get("id")]}, "deleted_at": None})]
    return {"hipotesis": "post_payroll: JE gaji diposting, lalu cicilan kasbon ditandai lunas satu per satu; gagal di tengah → status "
                         "kembali approved tetapi JE & cicilan yang sudah ditandai tetap → retry diblok preflight → batal+generate "
                         "ulang → JE gaji periode yang sama 2x dan cicilan yang ditandai tidak pernah dipotong.",
            "baris_kasbon": adv_lines, "hasil": r, "fault_hit": fc["hit"], "status_setelah_gagal": d.get("status"),
            "je_setelah_gagal": [(j.get("status"), bool(j.get("deleted_at")), je_sum(j)) for j in je1],
            "cicilan_ditandai_lunas_oleh_siklus_gagal": paid_by_this, "retry": brief([retry]), "batal": brief([cancel]),
            "siklus_baru": {"approve": brief([a2]), "post": brief([p2]), "baris_kasbon": adv_lines2},
            "je_gaji_periode": [(j.get("source_id") == pc["id"], je_sum(j)) for j in jes],
            "status_siklus": [(await db.payroll_cycles.find_one({"id": i}) or {}).get("status") for i in (pc["id"], pc2.get("id"))]}


async def t04_daily_sales(C, X):
    db = X["db"]
    from services import outlet_service
    pm = X["pms"][0]["id"]
    used = {d["sales_date"] async for d in db.daily_sales.find({"outlet_id": X["cfs"], "deleted_at": None}, {"sales_date": 1})}
    from datetime import date
    dd = date(2026, 12, 9)
    while dd.isoformat() in used:
        dd -= timedelta(days=1)
    s, j, ok = await call(C["cfs"], "POST", "/api/outlet/daily-sales/draft", json={
        "outlet_id": X["cfs"], "sales_date": dd.isoformat(), "revenue_buckets": [{"bucket": "food", "amount": 410000}],
        "payment_breakdown": [{"payment_method_id": pm, "amount": 410000}], "grand_total": 410000})
    ds = data(j)
    await call(C["cfs"], "POST", f"/api/outlet/daily-sales/{ds['id']}/submit", json={})
    u = await user_with_perms(db, "finance")
    pred = lambda a, k: isinstance(a[1], dict) and (a[1].get("$set") or {}).get("status") == "validated"
    with fault("daily_sales", "update_one", mode="cancel", pred=pred) as fc:
        r = await run_svc(outlet_service.validate_daily_sales(ds["id"], user=u))
    st = (await db.daily_sales.find_one({"id": ds["id"]}))["status"]
    retry = await call(C["finance"], "POST", f"/api/outlet/daily-sales/{ds['id']}/validate", json={})
    old = (datetime.now(timezone.utc) - timedelta(minutes=6)).isoformat()
    await db.daily_sales.update_one({"id": ds["id"]}, {"$set": {"validating_at": old}})   # meniru 6 menit berlalu
    retry2 = await call(C["finance"], "POST", f"/api/outlet/daily-sales/{ds['id']}/validate", json={})
    return {"hipotesis": "validate daily sales: klaim CAS + klaim stale 5 menit + JE idempoten → proses mati setelah JE tidak "
                         "menggandakan JE; retry segera ditolak, setelah 5 menit berhasil (kontrol).",
            "hasil": r, "fault_hit": fc["hit"], "status_setelah_mati": st, "retry_segera": brief([retry]),
            "retry_setelah_stale": brief([retry2]), "status_akhir": (await db.daily_sales.find_one({"id": ds["id"]}))["status"],
            "je": await db.journal_entries.count_documents({"source_type": "sales", "source_id": ds["id"], "deleted_at": None})}


async def t05_restore(C, X):
    db = X["db"]
    from services import backup_service as bs
    work = Path(os.environ["AUDIT_WORKDIR"]) / "backup"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    arc = work / "full.tar.gz"
    t0 = time.time()
    meta = await bs.create_backup(db, arc)
    t_backup = time.time() - t0
    names = await bs.backup_collection_names(db)
    base = {n: await db[n].count_documents({}) for n in ("journal_entries", "cash_vouchers", "goods_receipts", "ap_ledgers", "users")}
    # 1) kegagalan generik (bukan BulkWriteError) saat insert koleksi journal_entries
    with fault("journal_entries", "insert_many", mode="raise") as fc:
        try:
            await bs.restore_backup(db, arc, pre_backup_dir=work / "pre")
            r1 = "ok"
        except Exception as e:  # noqa: BLE001
            r1 = f"{type(e).__name__}: {str(e)[:160]}"
    mid = {n: await db[n].count_documents({}) for n in base}
    pre = sorted((work / "pre").iterdir())
    # pemulihan ulang dari arsip yang sama (retry)
    t0 = time.time()
    r2 = await bs.restore_backup(db, arc, pre_backup_dir=work / "pre")
    t_restore = time.time() - t0
    after = {n: await db[n].count_documents({}) for n in base}
    # 2) tulis bersamaan saat restore (tanpa mode pemeliharaan)
    ba = X["banks"][0]
    oks = []

    async def writer():
        for i in range(40):
            s, j, ok = await call(C["finance"], "POST", "/api/finance/cash-bank/vouchers", json={
                "direction": "out", "account_id": ba["id"], "date": TODAY, "description": f"R4 T05 saat-restore {i}",
                "lines": [{"coa_id": X["coa_exp"]["id"], "amount": 1000 + i}], "submit": False})
            if ok:
                oks.append((data(j) or {}).get("id"))
            await asyncio.sleep(0)
    rest = asyncio.create_task(bs.restore_backup(db, arc, pre_backup_dir=work / "pre"))
    await asyncio.gather(writer(), rest)
    survived = await db.cash_vouchers.count_documents({"id": {"$in": oks}})
    sizes = {"arsip_bytes": arc.stat().st_size, "koleksi": len(names), "dokumen": meta.get("total_documents") or meta.get("documents")}
    return {"hipotesis": "restore_backup: per koleksi delete_many lalu insert; galat generik di tengah → BackupError, koleksi "
                         "sebelumnya sudah diganti & koleksi berjalan kosong (data campuran) — pemulihan ulang dari arsip/pre-backup "
                         "mengembalikan. Tanpa mode pemeliharaan, tulis saat restore hilang diam-diam (pengguna sudah melihat 200).",
            "ukuran": sizes, "detik_backup": round(t_backup, 2), "detik_restore": round(t_restore, 2),
            "baseline": base, "gagal_tengah": {"hasil": r1, "fault_hit": fc["hit"], "hitungan": mid, "pre_backup_dibuat": len(pre)},
            "restore_ulang": {"errors": r2.get("errors"), "hitungan": after},
            "tulis_saat_restore": {"sukses_200": len(oks), "masih_ada_setelah_restore": survived}}


async def t06_retention(C, X):
    db = X["db"]
    from services import archival_service as av
    old = (datetime.now(timezone.utc) - timedelta(days=400))
    docs = [{"id": f"r4-aud-{i}", "timestamp": (old + timedelta(minutes=i)).isoformat() if i % 2 else old + timedelta(minutes=i),
             "action": "r4_old", "entity_type": "r4", "entity_id": str(i)} for i in range(250)]
    await db.audit_log.insert_many(docs)
    elig0 = await db.audit_log.count_documents({"action": "r4_old"})
    with fault("audit_log", "delete_many", mode="raise", pred=lambda a, k: "$and" in (a[0] if a else {})) as fc:
        r1 = await av.run_archival(collections=["audit_log"], batch_size=100)
    s1 = {"sumber": await db.audit_log.count_documents({"action": "r4_old"}),
          "arsip": await db.audit_log_archive.count_documents({"action": "r4_old"})}
    r2 = await av.run_archival(collections=["audit_log"], batch_size=100)
    s2 = {"sumber": await db.audit_log.count_documents({"action": "r4_old"}),
          "arsip": await db.audit_log_archive.count_documents({"action": "r4_old"})}
    # dua run bersamaan (job terjadwal + tombol manual)
    await db.audit_log.insert_many([{**d, "id": d["id"] + "-b", "action": "r4_old_b"} for d in docs])
    rr = await asyncio.gather(av.run_archival(collections=["audit_log"], batch_size=50),
                              av.run_archival(collections=["audit_log"], batch_size=50))
    s3 = {"sumber": await db.audit_log.count_documents({"action": "r4_old_b"}),
          "arsip": await db.audit_log_archive.count_documents({"action": "r4_old_b"}),
          "errors": [x.get("errors") for x in rr]}
    return {"hipotesis": "archival: salin ke arsip dulu, hapus hanya _id yang sudah di arsip (crash-safe); galat hapus di tengah → "
                         "rerun melanjutkan tanpa hilang/ganda; dua run bersamaan aman (kontrol).",
            "kandidat": elig0, "gagal_hapus": {"errors": r1.get("errors"), "fault_hit": fc["hit"], **s1},
            "rerun": {"errors": r2.get("errors"), **s2}, "dua_run_bersamaan": s3,
            "catatan_campuran_tipe_timestamp": "separuh kandidat bertipe string ISO, separuh datetime"}


async def t07_writeoff_je_fail(C, X):
    db = X["db"]
    from services import gl_mapping as _glm
    await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {"value.bad_debt_expense": X["coa_exp"]["id"]}})
    _glm._cache = None
    s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
        "customer_name": "PT R4 WO", "invoice_date": TODAY, "due_date": "2026-12-31",
        "lines": [{"description": "R4 T07", "qty": 1, "unit_price": 650000}]})
    inv = data(j)
    await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/send", json={})
    pred = lambda a, k: isinstance(a[0], dict) and a[0].get("source_type") == "ar_write_off"
    with fault("journal_entries", "insert_one", mode="raise", pred=pred) as fc:
        r = await call(C["finance"], "POST", f"/api/ar/invoices/{inv['id']}/write-off", json={"reason": "R4 macet"})
    d = await db.ar_invoices.find_one({"id": inv["id"]})
    # receipt: gagal setelah JE, sebelum dokumen receipt tersimpan
    s, j, ok = await call(C["finance"], "POST", "/api/ar/invoices", json={
        "customer_name": "PT R4 RC", "invoice_date": TODAY, "due_date": "2026-12-31",
        "lines": [{"description": "R4 T07b", "qty": 1, "unit_price": 500000}]})
    inv2 = data(j)
    await call(C["finance"], "POST", f"/api/ar/invoices/{inv2['id']}/send", json={})
    with fault("ar_receipts", "insert_one", mode="raise") as fc2:
        r2 = await call(C["finance"], "POST", f"/api/ar/invoices/{inv2['id']}/receipt",
                        json={"amount": 200000, "receipt_date": TODAY, "bank_account_id": X["banks"][0]["id"]})
    d2 = await db.ar_invoices.find_one({"id": inv2["id"]})
    je_rc = await db.journal_entries.count_documents({"source_type": "ar_receipt", "description": {"$regex": inv2.get("invoice_no") or "x"}, "deleted_at": None})
    return {"hipotesis": "write_off menelan kegagalan JE (except Exception → logger.error) lalu tetap menandai written_off; "
                         "receipt AR tanpa kompensasi bila gagal setelah JE.",
            "writeoff_je_gagal": {"kode": brief([r]), "fault_hit": fc["hit"], "status": d.get("status"), "outstanding": d.get("outstanding"),
                                  "write_off_je_id": d.get("write_off_je_id"),
                                  "je_writeoff": await db.journal_entries.count_documents({"source_type": "ar_write_off", "source_id": inv["id"]})},
            "receipt_gagal_setelah_je": {"kode": brief([r2]), "fault_hit": fc2["hit"], "status": d2.get("status"),
                                         "outstanding": d2.get("outstanding"), "paid_amount": d2.get("paid_amount"),
                                         "receipts": await db.ar_receipts.count_documents({"invoice_id": inv2["id"]}),
                                         "je_receipt": je_rc}}


async def main():
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot", env=ENV) as app:
        quiet()
        C = await clients(app)
        X = await ctx(app, C)
        only = os.environ.get("ONLY", "")
        for eid, fn in (("T01_gr_gagal_tengah", t01_gr), ("T02_payment_run_gagal_tengah", t02_payment_run),
                        ("T03_payroll_gagal_tengah", t03_payroll), ("T04_daily_sales_mati_setelah_je", t04_daily_sales),
                        ("T07_ar_je_gagal", t07_writeoff_je_fail), ("T06_retensi_gagal_tengah", t06_retention),
                        ("T05_restore_gagal_tengah", t05_restore)):
            if only and not any(eid.startswith(o) for o in only.split(",")):
                continue
            await R.run(eid, fn, C, X)
    R.dump()

asyncio.run(main())
