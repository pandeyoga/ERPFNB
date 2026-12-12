"""A1 eksperimen DE: E11 penyusutan tanpa JE (COA aset kosong), E12 penyusutan paralel, E13 periode di closed period, E14 periode format aneh."""
import asyncio, sys, json
import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "harness"))
from boot import App

def body(r):
    try: return r.json()
    except Exception: return r.text[:300]

async def main():
    out = {}
    async with App(db_name="audit_verifikasi_1", seed="snapshot") as app:
        db = app.db
        fin = await app.client("finance@fnbgroup.id")
        a = await db.fixed_assets.find_one({"deleted_at": None, "status": "active", "category": {"$ne": "LAND"}})
        out["asset"] = {k: a.get(k) for k in ("asset_code", "category", "coa_asset_id", "coa_accum_dep_id", "coa_dep_exp_id", "accumulated_dep", "book_value")}
        je0 = await db.journal_entries.count_documents({})
        rs = await asyncio.gather(fin.post(f"/api/assets/{a['id']}/depreciation/post", json={"period": "2026-11"}),
                                  fin.post(f"/api/assets/{a['id']}/depreciation/post", json={"period": "2026-11"}))
        out["E11_E12"] = {"codes": [x.status_code for x in rs],
                          "dep_entries_2026_11": await db.depreciation_entries.count_documents({"asset_id": a["id"], "period": "2026-11"}),
                          "je_added": await db.journal_entries.count_documents({}) - je0,
                          "asset_after": {k: (await db.fixed_assets.find_one({"id": a["id"]})).get(k) for k in ("accumulated_dep", "book_value", "last_dep_period")}}
        # E13: periode 2026-06 ditutup, lalu penyusutan 2026-06
        r = await fin.post("/api/finance/periods/2026-06/close", json={"reason": "uji"})
        r2 = await fin.post(f"/api/assets/{a['id']}/depreciation/post", json={"period": "2026-06"})
        out["E13_dep_closed_period"] = {"close": r.status_code, "dep": r2.status_code,
                                        "dep_entry_created": await db.depreciation_entries.count_documents({"asset_id": a["id"], "period": "2026-06"})}
        # E14: format periode bebas
        r3 = await fin.post(f"/api/assets/{a['id']}/depreciation/post", json={"period": "abc"})
        out["E14_period_garbage"] = {"code": r3.status_code, "dep_entry_created": await db.depreciation_entries.count_documents({"asset_id": a["id"], "period": "abc"})}
        # E15: hapus aset yang sudah disusutkan
        r4 = await fin.delete(f"/api/assets/{a['id']}")
        out["E15_delete_after_dep"] = {"code": r4.status_code, "deleted": bool((await db.fixed_assets.find_one({"id": a["id"]})).get("deleted_at"))}
    print(json.dumps(out, indent=1, default=str))

asyncio.run(main())
