"""status_literals.json — nilai literal field status/state/stage/phase/*_status yang DITULIS (insert/$set) per koleksi,
dibandingkan dengan enum/konstanta deklarasi; deteksi ejaan mirip; pembaca (filter) yang memakai nilai yang tak pernah ditulis."""
import ast, json, os, re, sys, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from astcommon import *

OUT = INV_OUT
P = Project()
T = Tracer(P)
WS = json.load(open(f"{OUT}/_work/write_sites_enriched.json"))

# ---------------------------------------------------------------- enumerasi deklarasi
ENUMS = []   # {nama, file, line, nilai, jenis}
seq_re = re.compile(r"(STATUS|STATES|STAGE|PHASE|WORKFLOW|STATE)", re.I)
for rel, m in P.mods.items():
    if m.scope == "test":
        continue
    for n in m.tree.body:
        tgt = val = None
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            tgt, val = n.targets[0].id, n.value
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
            tgt, val = n.target.id, n.value
        if tgt is None:
            continue
        if isinstance(val, (ast.List, ast.Tuple, ast.Set)) and val.elts and all(const_str(e) is not None for e in val.elts) and (seq_re.search(tgt) or "constants" in rel):
            ENUMS.append({"nama": tgt, "file": rel, "line": n.lineno, "nilai": [const_str(e) for e in val.elts], "jenis": "konstanta-modul"})
        elif isinstance(val, ast.Dict) and val.keys and all(const_str(k) is not None for k in val.keys) and seq_re.search(tgt):
            ENUMS.append({"nama": tgt, "file": rel, "line": n.lineno, "nilai": [const_str(k) for k in val.keys], "jenis": "konstanta-dict-kunci"})
        elif isinstance(val, ast.Call) and call_name(val) in ("frozenset", "set", "tuple", "list") and val.args and isinstance(val.args[0], (ast.List, ast.Tuple, ast.Set)):
            els = val.args[0].elts
            if els and all(const_str(e) is not None for e in els) and seq_re.search(tgt):
                ENUMS.append({"nama": tgt, "file": rel, "line": n.lineno, "nilai": [const_str(e) for e in els], "jenis": "konstanta-modul"})
    # Literal[...] / Enum pada kelas Pydantic atau Enum
    for q, c in m.classes.items():
        bases = [ast.unparse(b) for b in c.bases]
        if any(b.endswith("Enum") for b in bases):
            vals = []
            for b in c.body:
                if isinstance(b, ast.Assign) and isinstance(b.value, ast.Constant) and isinstance(b.value.value, str):
                    vals.append(b.value.value)
            if vals:
                ENUMS.append({"nama": c.name, "file": rel, "line": c.lineno, "nilai": vals, "jenis": "Enum"})
        for b in c.body:
            if isinstance(b, ast.AnnAssign) and isinstance(b.target, ast.Name) and STATUS_FIELD_RE.search(b.target.id):
                an = ast.unparse(b.annotation)
                mm = re.findall(r"Literal\[(.*)\]", an)
                if mm:
                    vals = re.findall(r"['\"]([^'\"]+)['\"]", mm[0])
                    ENUMS.append({"nama": f"{c.name}.{b.target.id}", "file": rel, "line": b.lineno, "nilai": vals, "jenis": "Literal-model"})
# field status pada model dengan default (bukan Literal)
MODEL_STATUS = []
for name, infos in P.models.items():
    for info in infos:
        for f, d in info["fields"].items():
            if STATUS_FIELD_RE.search(f):
                MODEL_STATUS.append({"model": name, "file": info["file"], "line": d["line"], "field": f, "anotasi": d["ann"], "default": d["default"]})

# ---------------------------------------------------------------- nilai tertulis
def norm(v):
    s = str(v).lower().strip()
    s = re.sub(r"[^a-z0-9]", "", s)
    s = s.replace("canceled", "cancelled").replace("cancel", "cancelled") if s in ("canceled", "cancel") else s
    return s

writes = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(list)))   # coll -> field -> nilai -> [site]
dyn = collections.defaultdict(lambda: collections.defaultdict(list))
for s in WS:
    for sw in s.get("status_writes", []):
        for c in (s["colls"] or ["<dinamis>"]):
            for v in sw["nilai"]:
                key = repr(v) if not isinstance(v, str) else v
                writes[c][sw["field"]][key].append({"situs": f"{s['file']}:{s['line']}", "fungsi": s["func"], "scope": s["scope"], "op": s["op"], "via": sw["via"], "model_default": sw.get("model_default", False), "koleksi_pasti": s["colls_pasti"]})
            for d in sw["dinamis"]:
                dyn[c][sw["field"]].append({"situs": f"{s['file']}:{s['line']}", "fungsi": s["func"], "scope": s["scope"], "ekspresi": d, "koleksi_pasti": s["colls_pasti"]})

# ---------------------------------------------------------------- pembaca (filter)
reads = collections.defaultdict(lambda: collections.defaultdict(lambda: collections.defaultdict(set)))   # coll -> field -> nilai -> {situs}
def vals_of(e, fn, m):
    out = []
    if isinstance(e, ast.Constant) and isinstance(e.value, str):
        return [e.value]
    if isinstance(e, ast.Dict):
        for k, v in zip(e.keys, e.values):
            ks = const_str(k)
            if ks in ("$in", "$nin", "$ne", "$eq") and isinstance(v, (ast.List, ast.Tuple, ast.Set)):
                out += [const_str(x) for x in v.elts if const_str(x) is not None]
            elif ks in ("$ne", "$eq") and const_str(v) is not None:
                out.append(const_str(v))
        return out
    s, ok = T.str_candidates(e, fn, m)
    return sorted(s) if ok else []
for rel, m in P.mods.items():
    if m.scope in ("test",):
        continue
    for call in [n for n in ast.walk(m.tree) if isinstance(n, ast.Call)]:
        f = call.func
        if not (isinstance(f, ast.Attribute) and f.attr in (READ_OPS | WRITE_OPS) and f.attr not in ("insert_one", "insert_many")):
            continue
        fn = m.enclosing_func(call)
        T._cur_mod = m
        colls, ok, note = T.coll_of(f.value, fn, m)
        if not colls:
            continue
        flt = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg in ("filter",)), None)
        if flt is None or f.attr in ("aggregate",):
            continue
        t = T.trace_dict(flt, fn, m, call.lineno)
        stack = [(t, 0)]
        for k in t["keys"]:
            if STATUS_FIELD_RE.search(k):
                for ex in t["kv"].get(k, []):
                    for v in vals_of(ex, fn, m):
                        for c in colls:
                            reads[c][k][v].add(f"{rel}:{call.lineno}")
        for k in ("$or", "$and"):
            for ex in t["kv"].get(k, []):
                for sub in ast.walk(ex):
                    if isinstance(sub, ast.Dict):
                        for kk, vv in zip(sub.keys, sub.values):
                            ks = const_str(kk)
                            if ks and STATUS_FIELD_RE.search(ks):
                                for v in vals_of(vv, fn, m):
                                    for c in colls:
                                        reads[c][ks][v].add(f"{rel}:{call.lineno}")

# ---------------------------------------------------------------- agregasi
def lev1(a, b):
    if a == b: return False
    if abs(len(a) - len(b)) > 1: return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    s, l = (a, b) if len(a) < len(b) else (b, a)
    for i in range(len(l)):
        if l[:i] + l[i + 1:] == s:
            return True
    return False

out_colls = {}
multi_writers = []
mirip_all = []
for c in sorted(set(writes) | set(dyn)):
    flds = {}
    for f in sorted(set(writes.get(c, {})) | set(dyn.get(c, {}))):
        vals = writes.get(c, {}).get(f, {})
        entries = []
        for v, sites in sorted(vals.items()):
            entries.append({"nilai": v, "penulis": sites, "jumlah_penulis_app": len({x["situs"] for x in sites if x["scope"] == "app"}),
                            "hanya_seed_script": all(x["scope"] != "app" for x in sites)})
        allsites = [x for v in vals.values() for x in v]
        app_files = sorted({x["situs"].rsplit(":", 1)[0] for x in allsites if x["scope"] == "app"})
        app_funcs = sorted({(x["situs"].rsplit(":", 1)[0] + "::" + x["fungsi"]) for x in allsites if x["scope"] == "app"})
        # ejaan mirip dalam koleksi+field
        raw = [e["nilai"] for e in entries]
        groups = collections.defaultdict(set)
        for v in raw:
            groups[norm(v)].add(v)
        mirip = [sorted(g) for g in groups.values() if len(g) > 1]
        near = []
        for i, a in enumerate(raw):
            for b in raw[i + 1:]:
                if isinstance(a, str) and isinstance(b, str) and lev1(a.lower(), b.lower()) and norm(a) != norm(b):
                    near.append([a, b])
        # banding enum: enum dengan overlap terbesar
        vs = {v for v in raw if isinstance(v, str)}
        best = None
        ctoks = {t[:-1] if t.endswith("s") and len(t) > 4 else t for t in c.split("_") if len(t) >= 4}
        for e in ENUMS:
            ev = set(e["nilai"])
            ov = len(vs & ev)
            if re.search(r"mapping|account_types|workflows|ptkp", e["nama"], re.I) or (e["jenis"] == "konstanta-dict-kunci" and not re.search(r"status", e["nama"], re.I)):
                continue
            ename = (e["nama"] + (" " + os.path.basename(e["file"])[:-3] if e["file"].startswith("models/") else "")).lower()
            name_match = any(t in ename for t in ctoks)
            score = ov / max(1, len(vs | ev))
            if name_match or (ov >= 3 and score >= 0.6):
                sc = score + (1 if name_match else 0)
                if best is None or sc > best[0]:
                    best = (sc, e, "nama-cocok" if name_match else "tebakan-overlap", score)
        cmp = None
        if best:
            e = best[1]
            cmp = {"enum": f"{e['nama']} ({e['file']}:{e['line']})", "jenis": e["jenis"], "dasar_pencocokan": best[2], "jaccard": round(best[3], 2), "nilai_tertulis_di_luar_enum": sorted(vs - set(e["nilai"])), "nilai_enum_tak_pernah_ditulis": sorted(set(e["nilai"]) - vs)}
        rd = reads.get(c, {}).get(f, {})
        read_never = sorted(v for v in rd if v not in vs and isinstance(v, str))
        flds[f] = {"nilai": entries, "nilai_dinamis_tak_terselesaikan": dyn.get(c, {}).get(f, []), "jumlah_nilai": len(raw),
                   "penulis_app_berkas": app_files, "jumlah_berkas_penulis_app": len(app_files), "jumlah_fungsi_penulis_app": len(app_funcs),
                   "ejaan_mirip_normalisasi": mirip, "ejaan_mirip_selisih_1_karakter": near, "banding_enum_terdekat": cmp,
                   "nilai_dibaca_filter_tak_pernah_ditulis": [{"nilai": v, "pembaca": sorted(rd[v])[:6]} for v in read_never]}
        if len(app_files) > 1:
            multi_writers.append({"koleksi": c, "field": f, "berkas": app_files, "fungsi": app_funcs, "nilai": sorted(map(str, raw))})
        for g in mirip:
            mirip_all.append({"koleksi": c, "field": f, "varian": g})
    out_colls[c] = flds

# lookalike global antar-koleksi (satu normalisasi, varian berbeda)
glob = collections.defaultdict(lambda: collections.defaultdict(set))
for c, flds in out_colls.items():
    for f, d in flds.items():
        for e in d["nilai"]:
            if isinstance(e["nilai"], str):
                glob[norm(e["nilai"])][e["nilai"]].add(f"{c}.{f}")
mirip_global = [{"normal": k, "varian": {v: sorted(s) for v, s in vv.items()}} for k, vv in glob.items() if len(vv) > 1]
mult_sorted = sorted(multi_writers, key=lambda x: -len(x["berkas"]))

res = {"_meta": {"HEAD": "e89753d", "metode": "AST: nilai literal pada kunci status-like di dokumen insert/replace dan operator update ($set dst) per situs tulis; nilai dinamis dicatat terpisah. Tidak melacak nilai yang dihitung runtime.",
                 "regex_field": STATUS_FIELD_RE.pattern, "catatan": "scope=app|seed|script; 'hanya_seed_script' = nilai tak pernah ditulis kode aplikasi.",
                 "jumlah_koleksi_dengan_status": len(out_colls), "jumlah_pasangan_koleksi_field": sum(len(v) for v in out_colls.values()),
                 "jumlah_enum_deklarasi": len(ENUMS), "enum_tunggal_pusat": "Tidak ada: core/constants.py & services/hr_constants.py tidak memuat enum status; konstanta tersebar per modul."},
       "per_koleksi": out_colls, "multi_penulis": mult_sorted, "ejaan_mirip_dalam_field": mirip_all, "ejaan_mirip_global": mirip_global,
       "enum_deklarasi": ENUMS, "model_field_status": MODEL_STATUS}
json.dump(res, open(f"{OUT}/status_literals.json", "w"), ensure_ascii=False, indent=1, default=repr)
print("koleksi", len(out_colls), "pasangan", res["_meta"]["jumlah_pasangan_koleksi_field"], "multi", len(multi_writers), "mirip", len(mirip_all), "mirip-global", len(mirip_global), "enum", len(ENUMS))
