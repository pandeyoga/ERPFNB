"""R1 — tipe body route tulis (model Pydantic vs dict mentah) dari inventaris/routes.json."""
import json, collections, os
import sys; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "harness"))
from auditpaths import AUDIT_DIR, REPO, BACKEND, WORK, work  # noqa: E402
K = str(WORK); work("r1")       # masukan inventaris/*.json dan keluaran r1/*.json ada di AUDIT_WORK_DIR
rs = json.load(open(f"{K}/inventaris/routes.json"))["routes"]
c = collections.Counter(); n = 0; ex = collections.defaultdict(list)
for x in rs:
    if not set(x["metode"]) & {"POST", "PUT", "PATCH"}:
        continue
    n += 1
    b = x.get("body") or []
    if not b:
        c["tanpa body"] += 1; continue
    ts = " ".join(json.dumps(e) for e in b)
    k = "dict/Any mentah" if any(t in ts for t in ('"dict', "Dict", '"Any', "dict[")) else "model"
    c[k] += 1; ex[k].append(x["path"])
print(n, dict(c))
print("contoh model:", ex["model"][:3]); print("contoh dict:", ex["dict/Any mentah"][:3])
print([x["body"] for x in rs if x["body"]][:4])
json.dump({"route_tulis": n, "per_jenis": c}, open(f"{K}/r1/route_body.json", "w"), indent=1)
