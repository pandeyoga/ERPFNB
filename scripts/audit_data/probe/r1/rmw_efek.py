"""R1 — dari situs baca-ubah-tulis (RMW) tanpa CAS pada koleksi uang/legal, berapa yang fungsinya punya efek samping
yang TIDAK tertutup idempotensi jurnal (FIN-28: unik (source_type, source_id))?

Heuristik per fungsi (file::func) yang memuat ≥1 situs RMW-tanpa-CAS uang/legal:
  - efek_tak_idempoten = di fungsi yang sama ada insert ke koleksi selain journal_entries/audit_log/notifications,
    ATAU update dengan $inc/$push, ATAU insert_many/bulk;
  - jurnal_saja = fungsi hanya memanggil posting jurnal (dilihat dari nama panggilan di sumber) + $set status.
Keterbatasan: efek di fungsi yang DIPANGGIL tidak terlihat (dianggap 'tidak diketahui' bila fungsi memanggil service lain
yang menulis). Hasil = batas bawah.
"""
import ast
import collections
import json
import os
import re

import sys; sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "harness"))
from auditpaths import AUDIT_DIR, REPO, BACKEND, WORK, work  # noqa: E402
K = str(WORK); work("r1")       # masukan inventaris/*.json dan keluaran r1/*.json ada di AUDIT_WORK_DIR
S = json.load(open(f"{K}/inventaris/write_sites.json"))["situs"]
src = open(f"{AUDIT_DIR}/inventaris/build_collections.py").read()
U = set(re.search(r'UANG_LEGAL = set\("""(.*?)"""', src, re.S).group(1).split())
UPD = {"update_one", "update_many", "find_one_and_update", "replace_one", "bulk_write", "delete_one", "delete_many"}
NEUTRAL = {"journal_entries", "audit_log", "notifications", "notification_queue", "log_entries", "anomaly_events"}

by_func = collections.defaultdict(list)
for x in S:
    by_func[(x["file"], x["func"])].append(x)

rmw_money = [x for x in S if x["op"] in UPD and x["baca_dulu_tulis_koleksi_sama"] and not x["cas"]
             and any(c in U for c in x["colls"])]
funcs = sorted({(x["file"], x["func"]) for x in rmw_money})

# panggilan posting jurnal di sumber fungsi
def func_calls(path, name):
    try:
        tree = ast.parse(open(os.path.join(BACKEND, path), encoding="utf-8").read())
    except Exception:
        return set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name.split(".")[-1]:
            out = set()
            for m in ast.walk(n):
                if isinstance(m, ast.Call):
                    f = m.func
                    out.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", ""))
            return out
    return set()

JE_RE = re.compile(r"_post_journal|post_.*journal|post_for_|journal_for|post_.*_je|_post_run_jes|reverse_journal")
klas = collections.Counter()
rinci = []
for f in funcs:
    sites = by_func[f]
    eff = []
    calls = func_calls(f[0], f[1])
    for s in sites:
        colls = [c for c in s["colls"] if not c.startswith("<")]
        ops = set((s.get("tulis_keys") or {}).keys())
        if s["op"].startswith("insert") and not set(colls) <= NEUTRAL:
            eff.append(f"insert:{','.join(colls)}")
        if ops & {"$inc", "$push", "$addToSet"} and not set(colls) <= NEUTRAL:
            eff.append(f"{'/'.join(sorted(ops & {'$inc', '$push', '$addToSet'}))}:{','.join(colls)}")
        if s["op"] in ("delete_one", "delete_many", "bulk_write", "insert_many"):
            eff.append(f"{s['op']}:{','.join(colls)}")
    calls = func_calls(f[0], f[1])
    je = sorted(c for c in calls if JE_RE.search(c or ""))
    svc_calls = sorted(c for c in calls if c and re.match(r"(create|post|apply|record|issue|consume|redeem|send|receive|"
                                                            r"settle|award|_stock|_post|_claim|_apply|_record)", c))
    has_claim = any(t["cas"] or t.get("guard_operator_di_filter") for t in sites) or any(
        re.search(r"lock|claim", c or "", re.I) for c in calls)
    if eff and has_claim:
        k = "efek_samping_ada_klaim/lock_lain_di_fungsi (kemungkinan tertutup)"
    elif eff:
        k = "efek_samping_tak_tertutup_JE"
    elif je:
        k = "hanya_status+JE (JE idempoten; status bisa last-writer-wins)"
    elif svc_calls:
        k = "memanggil_service_lain (perlu baca manual)"
    else:
        k = "hanya_$set (lost update / last-writer-wins)"
    klas[k] += 1
    rinci.append({"fungsi": f"{f[0]}::{f[1]}", "kelas": k, "efek": sorted(set(eff)), "je": je, "panggilan_lain": svc_calls[:8]})

print("situs RMW-tanpa-CAS uang/legal:", len(rmw_money), "| fungsi:", len(funcs))
for k, v in klas.most_common():
    print(f"  {v:3}  {k}")
print("\nContoh efek samping tak tertutup JE:")
for r in rinci:
    if r["kelas"].startswith("efek"):
        print(" -", r["fungsi"], r["efek"][:4])
json.dump({"situs": len(rmw_money), "fungsi": len(funcs), "kelas": klas, "rinci": rinci},
          open(f"{K}/r1/rmw_efek.json", "w"), indent=1, ensure_ascii=False)
