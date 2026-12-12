"""R1 — hitung `except` yang menelan kegagalan posting GL / efek samping uang (AM-2) + literal kode akun hard-code.

Jalankan: python3 r1/telan_posting.py   (baca-saja atas <repo>/backend)
Keluaran: $AUDIT_WORK_DIR/r1/telan_posting.json
"""
import ast
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "harness"))
from auditpaths import BACKEND as _BACKEND, work  # noqa: E402
BACKEND = str(_BACKEND)
OUT = os.path.join(work("r1"), "telan_posting.json")

POST_RE = re.compile(r"(_post_journal|post_journal|post_.*journal|journal_for|_journal$|post_.*_je|_post_je|create_je|"
                     r"record_withholding|post_receipt|post_sale|post_gr|post_payment|post_payroll|_post_run_jes|"
                     r"resolve_account|resolve_receipt_target|gl_mapping|get_mapping|resolve_mapping|_coa_by_code|coa_id_for)")
SKIP_DIRS = {"tests", "seed", "scripts", "__pycache__"}


def call_names(node):
    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name):
                yield f.id
            elif isinstance(f, ast.Attribute):
                yield f.attr


def handler_reraises(h):
    for n in ast.walk(h):
        if isinstance(n, ast.Raise):
            return True
    return False


def handler_kind(h):
    t = h.type
    if t is None:
        return "bare"
    if isinstance(t, ast.Name):
        return t.id
    if isinstance(t, ast.Tuple):
        return ",".join(getattr(e, "id", getattr(e, "attr", "?")) for e in t.elts)
    if isinstance(t, ast.Attribute):
        return t.attr
    return "?"


res = {"telan_posting": [], "except_exception_total": 0, "except_exception_tanpa_raise": 0,
       "kode_akun_literal": []}
ACC_RE = re.compile(r"^[1-9]\d{3}(\.\d+)?$")
ACC_CTX = re.compile(r"coa|account|akun|code|acct|gl_", re.I)

for root, dirs, files in os.walk(BACKEND):
    dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
    for fn in files:
        if not fn.endswith(".py"):
            continue
        p = os.path.join(root, fn)
        rel = os.path.relpath(p, BACKEND)
        try:
            tree = ast.parse(open(p, encoding="utf-8").read())
        except Exception:
            continue
        # fungsi induk untuk tiap node
        parents = {}
        for fnode in ast.walk(tree):
            if isinstance(fnode, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for n in ast.walk(fnode):
                    parents.setdefault(id(n), fnode.name)
        for n in ast.walk(tree):
            if isinstance(n, ast.Try):
                body_calls = set()
                for b in n.body:
                    body_calls |= set(call_names(b))
                posting = sorted(c for c in body_calls if POST_RE.search(c))
                for h in n.handlers:
                    kind = handler_kind(h)
                    if kind in ("Exception", "bare", "BaseException"):
                        res["except_exception_total"] += 1
                        if not handler_reraises(h):
                            res["except_exception_tanpa_raise"] += 1
                    if posting and not handler_reraises(h) and kind in ("Exception", "bare", "BaseException", "ValueError",
                                                                        "ValidationError", "AppError", "LookupError"):
                        res["telan_posting"].append({
                            "lokasi": f"{rel}:{h.lineno}", "fungsi": parents.get(id(n), "<modul>"),
                            "menangkap": kind, "panggilan_posting_di_try": posting,
                        })
            # literal kode akun 4 digit di konteks akun (dict key / keyword / perbandingan)
            if isinstance(n, ast.Dict):
                for k, v in zip(n.keys, n.values):
                    if isinstance(k, ast.Constant) and isinstance(k.value, str) and isinstance(v, ast.Constant) \
                            and isinstance(v.value, str) and ACC_RE.match(v.value) and ACC_CTX.search(k.value):
                        res["kode_akun_literal"].append({"lokasi": f"{rel}:{v.lineno}", "kunci": k.value, "kode": v.value})
            if isinstance(n, ast.keyword) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str) \
                    and ACC_RE.match(n.value.value) and n.arg and ACC_CTX.search(n.arg):
                res["kode_akun_literal"].append({"lokasi": f"{rel}:{n.value.lineno}", "kunci": n.arg, "kode": n.value.value})
            if isinstance(n, ast.Call):
                fname = n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
                if re.search(r"coa|account|_acc", fname or "", re.I):
                    for a in n.args:
                        if isinstance(a, ast.Constant) and isinstance(a.value, str) and ACC_RE.match(a.value):
                            res["kode_akun_literal"].append({"lokasi": f"{rel}:{a.lineno}", "kunci": f"{fname}()", "kode": a.value})

# ringkas
by_file = {}
for r in res["telan_posting"]:
    by_file.setdefault(r["lokasi"].split(":")[0], 0)
    by_file[r["lokasi"].split(":")[0]] += 1
acc_files = {}
for r in res["kode_akun_literal"]:
    acc_files.setdefault(r["lokasi"].split(":")[0], set()).add(r["kode"])
res["ringkas"] = {
    "except_Exception/bare_total": res["except_exception_total"],
    "except_Exception/bare_tanpa_raise": res["except_exception_tanpa_raise"],
    "handler_yang_menelan_galat_dari_blok_berisi_panggilan_posting/gl_mapping": len(res["telan_posting"]),
    "berkas": len(by_file),
    "per_berkas": sorted(by_file.items(), key=lambda t: -t[1]),
    "literal_kode_akun_situs": len(res["kode_akun_literal"]),
    "literal_kode_akun_berkas": {k: sorted(v) for k, v in sorted(acc_files.items())},
}
res["kode_akun_literal"] = res["kode_akun_literal"]
json.dump(res, open(OUT, "w"), indent=1, ensure_ascii=False)
print(json.dumps(res["ringkas"], indent=1, ensure_ascii=False))
