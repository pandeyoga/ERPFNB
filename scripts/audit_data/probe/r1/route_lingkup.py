"""R1 — route tulis berizin (require_perm/any) tanpa helper lingkup/pemilik di handler/service 1 tingkat (heuristik inventaris)."""
import json, os, collections
import sys; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "harness"))
from auditpaths import AUDIT_DIR, REPO, BACKEND, WORK, work  # noqa: E402
K = str(WORK); work("r1")       # masukan inventaris/*.json dan keluaran r1/*.json ada di AUDIT_WORK_DIR
rs = json.load(open(f"{K}/inventaris/routes.json"))["routes"]
W = {"POST", "PUT", "PATCH", "DELETE"}
tot = collections.Counter(); tanpa = collections.Counter(); contoh = collections.defaultdict(list)
for x in rs:
    if not set(x["metode"]) & W:
        continue
    a = x["auth"]
    tot[a] += 1
    if not x.get("memakai_lingkup_atau_pemilik"):
        tanpa[a] += 1
        contoh[a].append(x["path"])
out = {a: {"route_tulis": tot[a], "tanpa_lingkup_atau_pemilik_terdeteksi": tanpa[a]} for a in tot}
print(json.dumps(out, indent=1))
json.dump({"ringkas": out, "contoh_izin": contoh["izin"][:40]}, open(f"{K}/r1/route_lingkup.json", "w"), indent=1)
