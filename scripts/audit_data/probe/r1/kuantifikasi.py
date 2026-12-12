"""R1 — kuantifikasi akar masalah dari inventaris (HEAD e89753d) + git blame (baca-saja).

Jalankan:  python3 r1/kuantifikasi.py  
Keluaran:  r1/kuantifikasi.json + ringkasan di stdout.

Tidak menyentuh DB. Hanya membaca inventaris/*.json dan `git blame` (read-only) di repo.
"""
import collections
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "harness"))
from auditpaths import AUDIT_DIR, REPO as _REPO, BACKEND as _BACKEND, WORK, work  # noqa: E402
REPO, BACKEND = str(_REPO), str(_BACKEND)
_W = str(WORK); work("r1")      # masukan inventaris/*.json dan keluaran r1/*.json ada di AUDIT_WORK_DIR
sys.path.insert(0, str(AUDIT_DIR / "inventaris"))

ws = json.load(open(os.path.join(_W, "inventaris", "write_sites.json")))
cols = json.load(open(os.path.join(_W, "inventaris", "collections.json")))["koleksi"]
stat = json.load(open(os.path.join(_W, "inventaris", "status_literals.json")))
routes = json.load(open(os.path.join(_W, "inventaris", "routes.json")))

# daftar uang/legal = sama dengan inventaris (tools/build_collections.py)
src = open(str(AUDIT_DIR / "inventaris" / "build_collections.py")).read()
m = re.search(r'UANG_LEGAL = set\("""(.*?)"""', src, re.S)
UANG_LEGAL = set(m.group(1).split())

S = ws["situs"]
N = len(S)
out = {"HEAD": "e89753d", "N_situs_app": N}

def is_money(site):
    return any(c in UANG_LEGAL for c in site["colls"])

# 1. dict tangan
dari_model = sum(1 for x in S if x.get("dari_model", False))
money_sites = [x for x in S if is_money(x)]
out["dict_tangan"] = {
    "semua": f"{N - dari_model}/{N} = {100 * (N - dari_model) / N:.1f}%",
    "koleksi_uang_legal": f"{sum(1 for x in money_sites if not x.get("dari_model", False))}/{len(money_sites)}",
    "tulis_lengkap_false_body_klien": sum(1 for x in S if not x.get("tulis_lengkap", True)),
}

# 2. transisi status: situs update/fam yang menulis field status-like (bukan insert)
UPD = {"update_one", "update_many", "find_one_and_update", "replace_one", "bulk_write"}
trans = [x for x in S if x["op"] in UPD and x["status_writes"]]
trans_cas = [x for x in trans if x["cas"]]
trans_guard = [x for x in trans if (not x["cas"]) and x.get("guard_operator_di_filter")]
trans_money = [x for x in trans if is_money(x)]
trans_money_cas = [x for x in trans_money if x["cas"]]
out["transisi_status"] = {
    "situs_update_yang_menulis_status": len(trans),
    "dengan_CAS_status_atau_versi_di_filter": len(trans_cas),
    "persen_CAS": round(100 * len(trans_cas) / max(1, len(trans)), 1),
    "tanpa_CAS_tapi_guard_operator": len(trans_guard),
    "koleksi_uang_legal": len(trans_money),
    "koleksi_uang_legal_CAS": len(trans_money_cas),
    "persen_CAS_uang_legal": round(100 * len(trans_money_cas) / max(1, len(trans_money)), 1),
    "versi_optimistik(version/rev/updated_at)": sum(1 for x in S if x.get("cas_versi_di_filter")),
}

# 3. baca-ubah-tulis tanpa CAS, dipecah uang/legal
rmw = [x for x in S if x["op"] in UPD | {"delete_one", "delete_many"} and x["baca_dulu_tulis_koleksi_sama"] and not x["cas"]]
rmw_money = [x for x in rmw if is_money(x)]
out["baca_ubah_tulis_tanpa_CAS"] = {
    "semua": len(rmw),
    "koleksi_uang_legal": len(rmw_money),
    "per_koleksi_uang_legal_top": collections.Counter(c for x in rmw_money for c in x["colls"] if c in UANG_LEGAL).most_common(20),
}

# 4. literal status per field
pk = stat["per_koleksi"]
n_lit = []
for coll, fields in pk.items():
    if coll.startswith("<"):
        continue
    for f, info in fields.items():
        vals = [v for v in info["nilai"] if v.get("jumlah_penulis_app", 0) > 0]
        n_lit.append((coll, f, len(vals)))
n_lit.sort(key=lambda t: -t[2])
out["literal_status"] = {
    "pasangan_koleksi_field": len(n_lit),
    "total_literal_app": sum(t[2] for t in n_lit),
    "top10": n_lit[:10],
    "enum_deklarasi": stat["_meta"]["jumlah_enum_deklarasi"],
    "multi_penulis_field_status (>1 berkas)": len(stat["multi_penulis"]),
    "ejaan_mirip_global": stat.get("ejaan_mirip_global", [])[:10] if isinstance(stat.get("ejaan_mirip_global"), list) else stat.get("ejaan_mirip_global"),
}

# 5. penulis per field kritis
def writers(coll, field_pred):
    res = []
    for x in S:
        if coll not in x["colls"]:
            continue
        keys = set()
        for op, ks in (x.get("tulis_keys") or {}).items():
            keys |= set(ks)
        if any(field_pred(k) for k in keys) or (x["op"] in ("insert_one", "insert_many") and field_pred("__insert__")):
            res.append(x)
    return res

crit = {
    "journal_entries.status": ("journal_entries", lambda k: k == "status"),
    "ar_invoices.outstanding/paid_amount/status": ("ar_invoices", lambda k: k in ("outstanding", "paid_amount", "status", "credited_amount")),
    "ap_ledgers.balance/paid_amount/status": ("ap_ledgers", lambda k: k in ("balance", "paid_amount", "status", "credited_amount")),
    "goods_receipts.payment_status/paid_amount/credited": ("goods_receipts", lambda k: k in ("payment_status", "paid_amount", "credited_amount", "credited_offset")),
    "inventory_movements (insert = saldo stok)": ("inventory_movements", lambda k: k == "__insert__"),
    "accounting_periods.status": ("accounting_periods", lambda k: k == "status"),
}
wr = {}
for name, (c, pred) in crit.items():
    w = writers(c, pred)
    wr[name] = {
        "situs": len(w),
        "berkas": sorted({x["file"] for x in w}),
        "fungsi": sorted({x["file"] + "::" + x["func"] for x in w}),
    }
# status persetujuan: semua koleksi yang ditulis _approval/runtime + penulis lain field status-nya
appr_colls = sorted({c for x in S if x["file"].startswith("services/_approval/") for c in x["colls"] if not c.startswith("<")})
appr = {}
for c in appr_colls:
    w = [x for x in S if c in x["colls"] and x["status_writes"]]
    appr[c] = sorted({x["file"] for x in w})
wr["status persetujuan (koleksi yang ditulis _approval/)"] = {k: v for k, v in appr.items()}
out["penulis_field_kritis"] = wr

# 6. index unik bisnis pada koleksi uang/legal
money_in_db = [c for c in cols if c in UANG_LEGAL]
no_biz = []
for c in money_in_db:
    e = cols[c]
    idx = e.get("index_aktual") or e.get("indexes") or e.get("index") or []
    no_biz.append(c) if c in set(open(os.path.join(_W, "inventaris", "ringkasan.md")).read().split("Koleksi uang/legal tanpa unik selain `id` & `doc_no`:")[1].split("\n")[0].replace("`", "").replace(",", " ").split()) else None
out["unik_bisnis_uang_legal"] = {
    "koleksi_uang_legal_terdaftar": len(money_in_db),
    "tanpa_unik_selain_id_doc_no": len(no_biz),
    "persen_dengan_unik_bisnis": round(100 * (len(money_in_db) - len(no_biz)) / len(money_in_db), 1),
}

# 7. lingkup: situs tulis lewat route berizin tanpa lingkup, pada koleksi yang dokumennya membawa outlet_id
bertenant = {c for c, e in cols.items() if e.get("dokumen_punya_lingkup") or e.get("bertenant")}
# fallback: koleksi yang insert-nya membawa outlet_id/brand_id
for x in S:
    if x["op"].startswith("insert") and x.get("dokumen_punya_lingkup"):
        bertenant |= set(c for c in x["colls"] if not c.startswith("<"))
perm_noscope = [x for x in S if "izin" in (x.get("reachable_by_route_auth") or []) and not x["lingkup_ada"] and not x.get("pemilik_ada")
                and any(c in bertenant for c in x["colls"]) and x["op"] != "insert_one"]
out["lingkup"] = {
    "koleksi_bertenant(insert membawa outlet/brand)": len(bertenant),
    "situs_update_delete_lewat_route_izin_tanpa_lingkup_tanpa_pemilik_pada_koleksi_bertenant": len(perm_noscope),
    "dari_total_update_delete_pada_koleksi_bertenant": len([x for x in S if any(c in bertenant for c in x["colls"]) and x["op"] != "insert_one" and not x["op"].startswith("insert")]),
    "catatan": "heuristik inventaris; lingkup yang dicek di handler/fungsi lain tak terlihat (false negative)",
}

# 8. git blame per situs: era Emergent vs Claude
def blame_author(path, line):
    try:
        r = subprocess.run(["git", "-C", REPO, "blame", "-L", f"{line},{line}", "--porcelain", "e89753d", "--", "backend/" + path],
                           capture_output=True, text=True, timeout=20)
        a = re.search(r"^author (.+)$", r.stdout, re.M)
        t = re.search(r"^author-time (\d+)$", r.stdout, re.M)
        h = r.stdout.split(" ", 1)[0][:7] if r.stdout else ""
        return (a.group(1) if a else "?"), int(t.group(1)) if t else 0, h
    except Exception:
        return "?", 0, ""

era = collections.Counter()
era_rmw_money = collections.Counter()
era_trans_noncas = collections.Counter()
commit_rmw = collections.Counter()
blame_cache = {}
for x in S:
    key = (x["file"], x["line"])
    blame_cache[key] = blame_author(x["file"], x["line"])
for x in S:
    a, t, h = blame_cache[(x["file"], x["line"])]
    e = "emergent" if "emergent" in a else ("claude" if a == "Claude" else a)
    era[e] += 1
for x in rmw_money:
    a, t, h = blame_cache[(x["file"], x["line"])]
    e = "emergent" if "emergent" in a else ("claude" if a == "Claude" else a)
    era_rmw_money[e] += 1
    if e == "claude":
        commit_rmw[h] += 1
for x in trans:
    if x["cas"]:
        continue
    a, t, h = blame_cache[(x["file"], x["line"])]
    e = "emergent" if "emergent" in a else ("claude" if a == "Claude" else a)
    era_trans_noncas[e] += 1
cas_era = collections.Counter()
for x in S:
    if x["cas"]:
        a, t, h = blame_cache[(x["file"], x["line"])]
        cas_era["emergent" if "emergent" in a else ("claude" if a == "Claude" else a)] += 1

def subj(h):
    r = subprocess.run(["git", "-C", REPO, "log", "-1", "--format=%ad %s", "--date=short", h], capture_output=True, text=True)
    return r.stdout.strip()[:90]

out["arkeologi_git_situs_tulis"] = {
    "semua_situs_baris_terakhir_oleh": dict(era),
    "situs_CAS_baris_terakhir_oleh": dict(cas_era),
    "RMW_tanpa_CAS_uang_legal_oleh": dict(era_rmw_money),
    "transisi_status_tanpa_CAS_oleh": dict(era_trans_noncas),
    "RMW_uang_legal_baru_era_claude_per_commit": [(h, n, subj(h)) for h, n in commit_rmw.most_common(15)],
}

json.dump(out, open(os.path.join(_W, "r1", "kuantifikasi.json"), "w"), indent=1, ensure_ascii=False, default=list)
print(json.dumps(out, indent=1, ensure_ascii=False, default=list)[:12000])

# --- tambahan: transisi status per era + commit (Claude) dan kapan aturan CAS ditulis
rule_commit = subprocess.run(["git", "-C", REPO, "log", "--reverse", "--format=%h %ad %s", "--date=short", "-S",
                              "Transisi status: klaim atomik", "--", "memory/ENGINEERING_GUARDRAILS.md"],
                             capture_output=True, text=True).stdout.strip().splitlines()
tr_era = collections.Counter()
tr_claude_commits = collections.Counter()
tr_claude_list = []
for x in trans:
    a, t, h = blame_cache[(x["file"], x["line"])]
    e = "emergent" if "emergent" in a else ("claude" if a == "Claude" else a)
    tr_era[(e, "CAS" if x["cas"] else "tanpa")] += 1
    if e == "claude" and not x["cas"]:
        tr_claude_commits[h] += 1
        tr_claude_list.append((x["lokasi"], ",".join(x["colls"]), h))
extra = {
    "aturan_CAS_pertama_ditulis_di": rule_commit[:1],
    "transisi_status_per_era": {f"{k[0]}/{k[1]}": v for k, v in tr_era.items()},
    "transisi_tanpa_CAS_era_claude_per_commit": [(h, n, subj(h)) for h, n in tr_claude_commits.most_common()],
    "transisi_tanpa_CAS_era_claude_daftar": tr_claude_list,
}
out["arkeologi_transisi"] = extra
json.dump(out, open(os.path.join(_W, "r1", "kuantifikasi.json"), "w"), indent=1, ensure_ascii=False, default=list)
print(json.dumps(extra, indent=1, ensure_ascii=False))
