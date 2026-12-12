"""Lanjutan s3: E1f (GR beda PO / tanpa PO, invoice vendor sama, bersamaan) + E2 (write-off) dengan template COA
beban yang benar. Pemakaian: AUDIT_WORKDIR=<dir> python s3b_experiments.py
"""
import asyncio
import json
import os
import time
import traceback

from common import HERE, install_log_catcher
import boot  # noqa: E402
import s3_experiments as S

R: dict = {}


async def e1f(C, ctx):
    db = ctx["db"]
    out = {"hipotesis": "stock_lock di post_gr (procurement_service.py:365-372) hanya per PO; cek invoice vendor ganda "
                        "(:396-399) baca→tulis → dua GR beda PO / tanpa PO dengan invoice vendor sama lolos bersamaan."}
    po1 = await S.make_po(C, ctx, qty=10)
    po2 = await S.make_po(C, ctx, qty=10)
    res = await asyncio.gather(
        S.call(C["procurement"], "POST", "/api/procurement/grs", json=S.gr_payload(ctx, po1, 10, "INV-DUP-XPO")),
        S.call(C["procurement2"], "POST", "/api/procurement/grs", json=S.gr_payload(ctx, po2, 10, "INV-DUP-XPO")))
    grs = [g async for g in db.goods_receipts.find({"invoice_no": "INV-DUP-XPO"}, {"_id": 0, "id": 1, "grand_total": 1})]
    ids = [g["id"] for g in grs]
    out["beda_PO_bersamaan"] = {"responses": [(s, ok, None if ok else S.err(j)) for s, j, ok in res], "gr_posted": len(grs),
                                "ap_ledgers": await db.ap_ledgers.count_documents({"gr_id": {"$in": ids}}),
                                "je": await db.journal_entries.count_documents({"source_type": "goods_receipt", "source_id": {"$in": ids}}),
                                "total_ap": sum(float(g.get("grand_total") or 0) for g in grs)}
    # kontrol berurutan
    po3 = await S.make_po(C, ctx, qty=10)
    po4 = await S.make_po(C, ctx, qty=10)
    a = await S.call(C["procurement"], "POST", "/api/procurement/grs", json=S.gr_payload(ctx, po3, 10, "INV-DUP-SEQ"))
    b = await S.call(C["procurement"], "POST", "/api/procurement/grs", json=S.gr_payload(ctx, po4, 10, "INV-DUP-SEQ"))
    out["beda_PO_berurutan"] = {"responses": [(s, ok, None if ok else S.err(j)) for s, j, ok in (a, b)],
                                "gr_posted": await db.goods_receipts.count_documents({"invoice_no": "INV-DUP-SEQ"})}
    # variasi format nomor invoice berurutan (spasi/huruf kecil)
    po5 = await S.make_po(C, ctx, qty=10)
    c = await S.call(C["procurement"], "POST", "/api/procurement/grs", json=S.gr_payload(ctx, po5, 10, " inv-dup-seq "))
    out["format_nomor_beda"] = {"response": (c[0], c[2], None if c[2] else S.err(c[1])),
                                "tersimpan_sebagai": [g.get("invoice_no") async for g in db.goods_receipts.find(
                                    {"invoice_no": {"$regex": "dup-seq", "$options": "i"}}, {"_id": 0, "invoice_no": 1})]}
    return out


async def main():
    logs = install_log_catcher()
    t0 = time.time()
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot",
                        env={"RATE_LIMIT_LOGIN": "1000", "RATE_LIMIT_PUBLIC_FORM": "1000"}) as app:
        roles = {"admin": "admin@fnbgroup.id", "finance": "finance@fnbgroup.id", "finance2": "finance@fnbgroup.id",
                 "procurement": "procurement@fnbgroup.id", "procurement2": "procurement@fnbgroup.id",
                 "exec": "executive@fnbgroup.id", "cfs": "cfs.manager@fnbgroup.id"}
        C = {k: await app.client(v) for k, v in roles.items()}
        db = app.db
        s, j, _ = await S.call(C["cfs"], "GET", "/api/auth/me")
        me = S.data(j) or {}
        cfs = me.get("default_outlet_id") or (me.get("outlet_ids") or [None])[0]
        stock = [i async for i in db.items.find({"deleted_at": None, "active": {"$ne": False}}, {"_id": 0})]
        ctx = {"db": db, "sync": app.sync, "cfs": cfs, "item": stock[0],
               "vendor": await db.vendors.find_one({"deleted_at": None}, {"_id": 0}),
               "bank": await db.bank_accounts.find_one({"deleted_at": None, "gl_account_id": {"$ne": None}}, {"_id": 0}),
               "gl": ((await db.system_settings.find_one({"key": "gl_mapping"})) or {}).get("value") or {},
               "cust": await db.ar_customers.find_one({"deleted_at": None}, {"_id": 0}),
               "pm": (await db.payment_methods.find_one({"deleted_at": None}, {"_id": 0}) or {}).get("id")}
        # template COA beban: seed tak punya kode 6xxx — pakai akun bertipe expense yang postable
        orig = db.chart_of_accounts.find_one

        for name, fn in ((("E1f_invoice_lintas_PO", e1f),) if os.environ.get("ONLY") != "E2" else ()) + (("E2_writeoff", S.e2_writeoff),):
            t = time.time()
            try:
                if name == "E2_writeoff":
                    tmpl = await db.chart_of_accounts.find_one({"type": "expense", "is_postable": True}, {"_id": 0})
                    R["_coa_template_type"] = (tmpl or {}).get("type")

                    async def patched(q, *a, **k):
                        if isinstance(q, dict) and q.get("code") == {"$regex": "^6"}:
                            return tmpl
                        return await orig(q, *a, **k)
                    db.chart_of_accounts.find_one = patched
                R[name] = await fn(C, ctx)
            except Exception as e:  # noqa: BLE001
                R[name] = {"EXCEPTION": f"{type(e).__name__}: {e}", "tb": traceback.format_exc()[-1500:]}
            finally:
                if name == "E2_writeoff":
                    db.chart_of_accounts.find_one = orig
            R[name]["_detik"] = round(time.time() - t, 1)
        mp = ((await db.system_settings.find_one({"key": "gl_mapping"})) or {}).get("value") or {}
        R["_gl_mapping_has_bad_debt_expense"] = "bad_debt_expense" in mp
        R["_coa_6500"] = await db.chart_of_accounts.find_one({"code": "6500"}, {"_id": 0, "code": 1, "name": 1, "type": 1})
        R["_meta"] = {"total_s": round(time.time() - t0, 1),
                      "server_log": [r for r in logs.records if r["level"] in ("WARNING", "ERROR", "CRITICAL")][-60:]}
    with open(f"{HERE}/s3b_experiments.json", "w") as f:
        json.dump(R, f, indent=1, default=str, ensure_ascii=False)
    print(json.dumps(R, indent=1, default=str, ensure_ascii=False)[:20000])


if __name__ == "__main__":
    asyncio.run(main())
