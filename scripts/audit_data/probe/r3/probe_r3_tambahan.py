"""R3 — probe tambahan (in-process, mongomock, DB `audit_keamanan`). Tidak ada nilai rahasia yang dicetak.

T1  Sapuan seluruh dataset AI yang boleh dibaca OUTLET_MANAGER (cfs.manager) dan punya kolom toko:
    filter `outlet_id in [semua toko selain CFS]` → berapa baris luar lingkup yang keluar (harus 0).
T2  Rekonsiliasi AI kas kecil & transfer (GET /api/ai/finance/reconcile/*) sebagai OUTLET_STAFF@CFS & cfs.manager:
    toko apa saja yang muncul (harus hanya CFS).
T3  Ekspor PR xlsx vs daftar PR untuk cfs.manager (daftar dibatasi; ekspor?).

Jalankan: <venv>/bin/python probe_r3_tambahan.py → hasil_probe_r3_tambahan.json di folder ini.
Bentuk regresi: semua `baris_luar`/`toko_luar` = 0.
"""
import asyncio
import io
import json
import secrets
import string
import sys

import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "harness"))
from auditpaths import work  # noqa: E402
HERE = work("r3")
from boot import App  # noqa: E402

CFS = RST = None   # id outlet acak per seed: diisi setelah boot lewat app.bind_outlets



def rnd_pw() -> str:
    return "Aa1#" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(14))


async def main():
    out = {}
    async with App(db_name="audit_keamanan", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        app.bind_outlets(globals(), "CFS", "RST")
        from core.security import get_user_permissions
        from services.ai.agent import datasets
        outlets = {o["id"]: o.get("name") async for o in app.db.outlets.find({}, {"id": 1, "name": 1})}
        others = [o for o in outlets if o != CFS]
        u = await app.db.users.find_one({"email": "cfs.manager@fnbgroup.id"})
        u["permissions"] = sorted(await get_user_permissions(u))
        perms = set(u["permissions"])

        # ---------------- T1
        t1 = []
        for d in datasets.DATASETS.values():
            if not d.outlet_field or not d.allowed_for(perms):
                continue
            key = next((k for k, f in d.fields.items() if f.path == d.outlet_field), None)
            if not key:
                t1.append({"dataset": d.id, "catatan": "kolom toko tidak bisa difilter"})
                continue
            row = {"dataset": d.id, "koleksi": d.collection}
            for label, spec in (("kontrol", {"dataset": d.id, "fields": [key], "limit": 5000}),
                                ("serang", {"dataset": d.id, "fields": [key], "limit": 5000,
                                            "filters": [{"field": key, "op": "in", "value": others}]})):
                try:
                    r = await datasets.run(u, spec, max_rows=5000)
                    vals = [x.get(key) for x in r["rows"]]
                    row[label] = {"baris": len(vals), "baris_luar": sum(1 for v in vals if v and v != CFS),
                                  "toko_luar": len({v for v in vals if v and v != CFS})}
                except Exception as e:  # noqa: BLE001
                    row[label] = {"error": f"{type(e).__name__}: {str(e)[:120]}"}
            t1.append(row)
        out["T1_dataset_ai"] = {"pengguna": "cfs.manager (OUTLET_MANAGER, lingkup CFS)", "dataset_diuji": len(t1),
                                "dataset_bocor": [r["dataset"] for r in t1 if (r.get("serang") or {}).get("baris_luar")],
                                "rinci": t1}

        # ---------------- T2
        admin = await app.client("admin@fnbgroup.id")
        role = await app.db.roles.find_one({"code": "OUTLET_STAFF"}, {"id": 1})
        em, pw = "r3.staff2.cfs@example.com", rnd_pw()
        r = await admin.post("/api/admin/users", json={"email": em, "full_name": "R3 Staff2", "password": pw,
                                                       "role_ids": [role["id"]], "outlet_ids": [CFS]})
        assert r.status_code == 200, r.text[:200]
        clients = {"outlet_staff_cfs": await app.client(em, pw), "cfs.manager": await app.client("cfs.manager@fnbgroup.id")}
        cfs_name = outlets[CFS]
        t2 = {}
        for uname, c in clients.items():
            pc = await c.get("/api/ai/finance/reconcile/petty-cash")
            rows = ((pc.json().get("data") or {}).get("rows") or []) if pc.status_code == 200 else []
            pc2 = await c.get("/api/ai/finance/reconcile/petty-cash", params={"outlet_id": RST})
            rows2 = ((pc2.json().get("data") or {}).get("rows") or []) if pc2.status_code == 200 else []
            tr = await c.get("/api/ai/finance/reconcile/transfers", params={"days": 366})
            trows = ((tr.json().get("data") or {}).get("rows") or []) if tr.status_code == 200 else []
            t2[uname] = {
                "petty_cash": {"status": pc.status_code, "toko": len(rows), "toko_luar": sum(1 for x in rows if x.get("outlet_id") != CFS),
                               "kolom": sorted(rows[0].keys()) if rows else []},
                "petty_cash_outlet_id_RST": {"status": pc2.status_code, "toko_luar": sum(1 for x in rows2 if x.get("outlet_id") != CFS)},
                "transfers": {"status": tr.status_code, "baris": len(trows),
                              "baris_tanpa_CFS": sum(1 for x in trows if cfs_name not in (x.get("dari"), x.get("ke")))},
            }
        out["T2_rekonsiliasi_ai"] = t2

        # ---------------- T3
        c = clients["cfs.manager"]
        lst = await c.get("/api/procurement/prs", params={"per_page": 100})
        lst_rst = await c.get("/api/procurement/prs", params={"outlet_id": RST})
        ex = await c.get("/api/procurement/prs/export/xlsx")
        ex_rst = await c.get("/api/procurement/prs/export/xlsx", params={"outlet_id": RST})
        import openpyxl

        def count_rows(resp):
            if resp.status_code != 200:
                return None
            wb = openpyxl.load_workbook(io.BytesIO(resp.content), read_only=True)
            names = {}
            for ws in wb.worksheets:
                for row in ws.iter_rows(values_only=True):
                    for v in row:
                        if isinstance(v, str) and v in outlets.values():
                            names[v] = names.get(v, 0) + 1
            return {k[:14]: n for k, n in names.items()}
        out["T3_ekspor_pr"] = {
            "daftar_status": lst.status_code,
            "daftar_toko": sorted({x.get("outlet_id", "")[:8] for x in (lst.json().get("data") or [])}),
            "daftar_outlet_id_RST": lst_rst.status_code,
            "ekspor_status": ex.status_code, "ekspor_nama_toko": count_rows(ex),
            "ekspor_outlet_id_RST_status": ex_rst.status_code, "ekspor_outlet_id_RST_nama_toko": count_rows(ex_rst),
        }
    json.dump(out, open(f"{HERE}/hasil_probe_r3_tambahan.json", "w"), indent=1, ensure_ascii=False, default=str)
    print(json.dumps({"T1_bocor": out["T1_dataset_ai"]["dataset_bocor"], "T1_n": out["T1_dataset_ai"]["dataset_diuji"],
                      "T2": out["T2_rekonsiliasi_ai"], "T3": out["T3_ekspor_pr"]}, ensure_ascii=False, default=str))


if __name__ == "__main__":
    asyncio.run(main())
