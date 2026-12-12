"""R1 — penulis koleksi uang/legal di luar `owners` registri (core/collections.py) — ukur efektivitas 'satu pemilik'."""
import json, re, os
import sys; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "harness"))
from auditpaths import AUDIT_DIR, REPO, BACKEND, WORK, work  # noqa: E402
K = str(WORK); work("r1")       # masukan inventaris/*.json dan keluaran r1/*.json ada di AUDIT_WORK_DIR
cols = json.load(open(f"{K}/inventaris/collections.json"))["koleksi"]
src = open(f"{AUDIT_DIR}/inventaris/build_collections.py").read()
U = set(re.search(r'UANG_LEGAL = set\("""(.*?)"""', src, re.S).group(1).split())
viol = []; tot = 0
for c, e in cols.items():
    if c not in U or not isinstance(e.get("registri"), dict):
        continue
    tot += 1
    own = e["registri"].get("owners") or []
    w = e.get("penulis_app_berkas") or []
    out = [f for f in w if not any(f.startswith(o.rstrip("/")) for o in own)]
    if out:
        viol.append((c, own, out))
print(f"koleksi uang/legal terdaftar: {tot}; dengan penulis di luar owners: {len(viol)}")
for c, own, out in viol:
    print(f"- {c}: owners={own} | penulis lain={out}")
json.dump({"total": tot, "pelanggaran": viol}, open(f"{K}/r1/penulis_vs_owner.json", "w"), indent=1)
