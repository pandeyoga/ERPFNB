"""R1: cek STATIS (tanpa menjalankan) apakah suite regresi audit Sep-2026 (tests/audit_regression)
masih merujuk modul/nama yang ada di backend @HEAD, dan apakah ia dipanggil CI. Baca-saja."""
import ast, json, os, re, subprocess, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "harness"))
from auditpaths import REPO as _REPO, work  # noqa: E402
REPO = str(_REPO); BE = os.path.join(REPO, "backend"); SUITE = os.path.join(REPO, "tests/audit_regression")
OUT = os.path.join(work("r1"), "regresi_basi.json")

def mod_path(mod):
    p = os.path.join(BE, *mod.split("."))
    for c in (p + ".py", os.path.join(p, "__init__.py")):
        if os.path.exists(c): return c
    return None

def defined_names(path):
    try: t = ast.parse(open(path, encoding="utf-8").read())
    except Exception: return None
    names = set()
    for n in ast.walk(t):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)): names.add(n.name)
        elif isinstance(n, ast.Assign):
            for tg in n.targets:
                if isinstance(tg, ast.Name): names.add(tg.id)
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name): names.add(n.target.id)
        elif isinstance(n, (ast.ImportFrom, ast.Import)):
            for a in n.names: names.add((a.asname or a.name).split(".")[0])
    return names

res = {"HEAD": subprocess.run(["git", "-C", REPO, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip(),
       "berkas": {}, "ringkas": {}}
tot_ref = tot_missing = 0
for fn in sorted(os.listdir(SUITE)):
    if not fn.endswith(".py"): continue
    src = open(os.path.join(SUITE, fn), encoding="utf-8").read()
    t = ast.parse(src); refs = []; missing = []
    for n in ast.walk(t):
        if isinstance(n, ast.ImportFrom) and n.module and n.module.split(".")[0] in ("services", "routers", "core", "models", "repositories", "server"):
            mp = mod_path(n.module)
            for a in n.names:
                refs.append(f"{n.module}.{a.name}")
                if mp is None: missing.append(f"{n.module} (modul hilang)")
                else:
                    dn = defined_names(mp)
                    sub = mod_path(f"{n.module}.{a.name}")
                    if dn is not None and a.name not in dn and sub is None: missing.append(f"{n.module}.{a.name}")
    # pemanggilan atribut modul: importlib/ getattr tidak dilacak
    res["berkas"][fn] = {"rujukan": len(refs), "hilang": missing}
    tot_ref += len(refs); tot_missing += len(missing)
ci = open(os.path.join(REPO, ".github/workflows/ci.yml"), encoding="utf-8").read()
res["ringkas"] = {"berkas_suite": len(res["berkas"]), "rujukan_import_backend": tot_ref, "rujukan_hilang": tot_missing,
                  "dipanggil_CI": "audit_regression" in ci,
                  "pakai_mongomock(offline)": "mongomock" in open(os.path.join(SUITE, "common.py")).read(),
                  "commit_terakhir": subprocess.run(["git", "-C", REPO, "log", "-1", "--format=%h %ad %an", "--date=short", "--", "tests/audit_regression"], capture_output=True, text=True).stdout.strip()}
json.dump(res, open(OUT, "w"), indent=1, ensure_ascii=False)
print(json.dumps(res["ringkas"], ensure_ascii=False)); 
for k, v in res["berkas"].items():
    if v["hilang"]: print(k, v["hilang"])
