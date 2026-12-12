"""R1 — index unik parsial "dekoratif": filter partial pada nilai status yang tidak pernah (atau hanya sebagian) ditulis
kode aplikasi, sehingga constraint tidak pernah/kadang tidak berlaku (pola akar E-13).

Sumber: inventaris/collections.json (index aktual setelah boot) × inventaris/status_literals.json (literal yang ditulis app).
Jalankan: python3 r1/index_dekoratif.py
"""
import json
import os

import sys; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "harness"))
from auditpaths import AUDIT_DIR, REPO, BACKEND, WORK, work  # noqa: E402
K = str(WORK); work("r1")       # masukan inventaris/*.json dan keluaran r1/*.json ada di AUDIT_WORK_DIR
cols = json.load(open(f"{K}/inventaris/collections.json"))["koleksi"]
stat = json.load(open(f"{K}/inventaris/status_literals.json"))["per_koleksi"]

hasil = []
for c, e in cols.items():
    for ix in e.get("index_aktual_setelah_boot") or []:
        if not ix.get("unique") or not ix.get("partial"):
            continue
        for fld, cond in ix["partial"].items():
            if fld in ("deleted_at", "id") or not isinstance(cond, dict):
                continue
            vals = cond.get("$in") or ([cond["$eq"]] if "$eq" in cond else None)
            if vals is None:
                continue
            ditulis = {v["nilai"] for v in (stat.get(c, {}).get(fld, {}).get("nilai") or []) if v.get("jumlah_penulis_app", 0) > 0}
            dinamis = bool(stat.get(c, {}).get(fld, {}).get("dinamis"))
            hilang = [v for v in vals if v not in ditulis]
            tak_tercakup = sorted(ditulis - set(vals))
            hasil.append({
                "koleksi": c, "index": ix["name"], "field": fld, "filter_nilai": vals,
                "nilai_ditulis_app": sorted(ditulis), "filter_tak_pernah_ditulis": hilang,
                "nilai_ditulis_di_luar_filter": tak_tercakup, "ada_penulis_dinamis": dinamis,
                "vonis": ("DEKORATIF (tak satu pun nilai filter ditulis)" if ditulis and len(hilang) == len(vals)
                          else "SEBAGIAN" if hilang else "OK"),
            })

for h in hasil:
    print(f"{h['vonis']:45} {h['koleksi']}.{h['field']} idx={h['index']} filter={h['filter_nilai']} ditulis={h['nilai_ditulis_app']}")
json.dump(hasil, open(f"{K}/r1/index_dekoratif.json", "w"), indent=1, ensure_ascii=False)
