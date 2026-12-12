"""Pindai SEMUA operasi koleksi (baca/tulis/DDL) di backend/ + skrip akar → _work/sites_all.json dan write_sites.json,
status_literals.json (bahan). Heuristik: lihat docstring astcommon.py dan ringkasan.md.
"""
import ast, json, os, re, sys, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from astcommon import *

OUT = INV_OUT
os.makedirs(f"{OUT}/_work", exist_ok=True)

P = Project()
T = Tracer(P)

# Repo("x") instansiasi
REPO_COLLS = set()
for mm, call in P.calls_by_name.get("Repo", []):
    if call.args and const_str(call.args[0]):
        REPO_COLLS.add(const_str(call.args[0]))


def fn_calls(fn):
    return [n for n in own_nodes(fn) if isinstance(n, ast.Call)]


def op_args(call: ast.Call, op: str):
    """→ (filter_expr, update_expr, doc_expr, upsert)."""
    args = list(call.args)
    kw = {k.arg: k.value for k in call.keywords if k.arg}
    flt = upd = doc = None
    if op in ("insert_one",):
        doc = args[0] if args else kw.get("document")
    elif op == "insert_many":
        doc = args[0] if args else kw.get("documents")
    elif op in ("update_one", "update_many", "find_one_and_update"):
        flt = args[0] if args else kw.get("filter")
        upd = args[1] if len(args) > 1 else kw.get("update")
    elif op in ("replace_one", "find_one_and_replace"):
        flt = args[0] if args else kw.get("filter")
        doc = args[1] if len(args) > 1 else kw.get("replacement")
    elif op in ("delete_one", "delete_many", "find_one_and_delete", "find_one", "find", "count_documents", "distinct"):
        flt = args[0] if args else kw.get("filter")
        if op == "distinct":
            flt = args[1] if len(args) > 1 else kw.get("filter")
    up = kw.get("upsert")
    upsert = isinstance(up, ast.Constant) and up.value is True
    upsert_dyn = up is not None and not isinstance(up, ast.Constant)
    return flt, upd, doc, upsert, upsert_dyn


def mentions_keys(expr, keys):
    hit = set()
    if expr is None:
        return hit
    for n in ast.walk(expr):
        s = const_str(n)
        if s in keys:
            hit.add(s)
    return hit


def lit_values(expr, fn, m, depth=0):
    """Nilai literal yang mungkin dari ekspresi nilai status → (list[str|None|bool|int], dinamis_ekspr|None)."""
    out, dyn = [], []
    def rec(e, d):
        if e is None or d > 4:
            dyn.append("?")
            return
        if isinstance(e, ast.Constant):
            out.append(e.value)
            return
        if isinstance(e, ast.IfExp):
            rec(e.body, d + 1); rec(e.orelse, d + 1)
            return
        if isinstance(e, ast.BoolOp):
            for v in e.values:
                rec(v, d + 1)
            return
        s, ok = T.str_candidates(e, fn, m)
        if s and ok:
            out.extend(sorted(s))
            return
        if isinstance(e, ast.Name) and fn is not None:
            av = T.assigns(e.id, fn, getattr(e, "lineno", 10 ** 9))
            if av:
                for v in av:
                    rec(v, d + 1)
                return
        if isinstance(e, ast.Subscript) and const_str(e.slice) and isinstance(e.value, ast.Name):
            pass
        if isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name):
            # Konstanta.NAMA / Enum.NAMA
            tm, nm = P.resolve_import(m, e.value.id)
            if tm is not None and nm is None and e.attr in tm.mconst:
                rec(tm.mconst[e.attr], d + 1)
                return
            # Enum class member
            for cm in P.mods.values():
                c = cm.classes.get(e.value.id)
                if c is not None:
                    for b in c.body:
                        if isinstance(b, ast.Assign) and any(isinstance(t, ast.Name) and t.id == e.attr for t in b.targets):
                            rec(b.value, d + 1)
                            return
        dyn.append(m.src_of(e, 60))
    rec(expr, 0)
    return out, dyn


def analyze_update(upd, fn, m, before):
    """Spesifikasi update → {operator: {keys:[], kv:{}}} + catatan."""
    t = T.trace_dict(upd, fn, m, before)
    ops = {}
    notes = list(t["notes"])
    complete = t["complete"]
    if isinstance(upd, ast.List):
        return {"_pipeline": {"keys": [], "kv": {}}}, ["pipeline-update"], False, t
    for k in t["keys"]:
        if k.startswith("$"):
            subs = t["kv"].get(k, [])
            agg_keys, agg_kv = [], collections.defaultdict(list)
            sub_complete = True
            for sv in subs:
                st = T.trace_dict(sv, fn, m, before)
                agg_keys += st["keys"]
                for kk, vv in st["kv"].items():
                    agg_kv[kk] += vv
                sub_complete = sub_complete and st["complete"]
                notes += [f"{k}:{x}" for x in st["notes"]]
                if st["from_model"]:
                    t["from_model"] = True
                    t["model"] |= st["model"]
            ops[k] = {"keys": list(dict.fromkeys(agg_keys)), "kv": agg_kv, "complete": sub_complete}
            complete = complete and sub_complete
        else:
            ops.setdefault("_nonoperator", {"keys": [], "kv": {}})["keys"].append(k)
    return ops, notes, complete, t


def trace_transaction_words(src):
    return bool(re.search(r"start_session|with_transaction|start_transaction", src))


MANUAL_COLL = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'manual_coll.json')))
MANUAL_COLL = {(k.split('#')[0], int(k.split('#')[1])): v for k, v in MANUAL_COLL.items()}
recs_all = []       # semua operasi (untuk koleksi: pembaca/penulis)
write_sites = []
unresolved = []

for rel, m in sorted(P.mods.items()):
    for call in [n for n in ast.walk(m.tree) if isinstance(n, ast.Call)]:
        f = call.func
        if not (isinstance(f, ast.Attribute) and f.attr in ALL_OPS):
            continue
        op = f.attr
        fn = m.enclosing_func(call)
        T._cur_mod = m
        colls, ok, note = T.coll_of(f.value, fn, m)
        if rel == "repositories/base.py" and not colls and ("repo" in note or "atribut" in note):
            colls, ok, note = set(REPO_COLLS), False, "Repo-generik"
        is_write = op in WRITE_OPS
        dynamic_unresolved = False
        if not colls:
            man = MANUAL_COLL.get((rel, call.lineno))
            if man:
                colls, ok, note = set(man["colls"]), False, "manual-terverifikasi:" + man["alasan"]
            elif is_write:
                dynamic_unresolved = True
                colls, ok = set(), False
            else:
                continue
        qn = m.qualname(fn) if fn else "<module>"
        rec = {"file": rel, "line": call.lineno, "func": qn, "op": op, "colls": sorted(colls), "colls_pasti": ok, "colls_note": note,
               "scope": m.scope, "koleksi_dinamis": bool(dynamic_unresolved or (not ok))}
        recs_all.append(rec)
        if not is_write:
            continue
        # ======== situs tulis
        flt, upd, doc, upsert, upsert_dyn = op_args(call, op)
        before = call.lineno
        S = dict(rec)
        S["upsert"] = upsert or upsert_dyn
        S["upsert_dinamis"] = upsert_dyn
        S["recv"] = m.src_of(f.value, 80)
        S["async_func"] = isinstance(fn, ast.AsyncFunctionDef) if fn else None
        S["kelas"] = m.func_class.get(fn) if fn else None
        manual = []
        if dynamic_unresolved:
            manual.append(f"koleksi-tak-terselesaikan:{m.src_of(f.value, 60)}")
        elif not ok:
            manual.append(f"koleksi-tak-pasti:{note}")
        # filter
        ft = None
        if flt is not None:
            ft = T.trace_dict(flt, fn, m, before)
            S["filter_keys"] = ft["keys"]
            S["filter_lengkap"] = ft["complete"]
            S["filter_catatan"] = ft["notes"][:6]
            if not ft["complete"]:
                manual.append("filter-tak-lengkap")
            fk = set(ft["keys"])
            nested = set()
            for k in ("$or", "$and", "$nor"):
                for v in ft["kv"].get(k, []):
                    nested |= mentions_keys(v, SCOPE_KEYS | OWNER_KEYS)
            for k, vs in ft["kv"].items():
                for v in vs:
                    if isinstance(v, (ast.Dict,)) and k not in SCOPE_KEYS | OWNER_KEYS:
                        pass
            spread_names = " ".join(n for n in ft["notes"] if n.startswith(("spread", "dict-dari-fungsi", "panggilan", "param")))
            S["lingkup_di_filter"] = sorted((fk & SCOPE_KEYS) | (nested & SCOPE_KEYS))
            S["lingkup_via_spread_atau_fungsi"] = bool(re.search(r"scope|outlet|brand|tenant", spread_names, re.I))
            own_keys = (fk & OWNER_KEYS) | (nested & OWNER_KEYS)
            S["pemilik_di_filter"] = sorted(own_keys)
            S["pemilik_rhs"] = {k: [m.src_of(v, 50) for v in ft["kv"].get(k, [])][:2] for k in sorted(fk & OWNER_KEYS)}
            statuskeys = sorted(k for k in fk if STATUS_FIELD_RE.search(k))
            S["cas_status_di_filter"] = statuskeys
            S["cas_versi_di_filter"] = sorted(fk & CAS_KEYS)
            S["cas"] = bool(statuskeys or (fk & CAS_KEYS))
            S["filter_by_id"] = bool({"id", "_id"} & fk)
            guards = []
            for k2, vs2 in ft["kv"].items():
                for v2 in vs2:
                    if isinstance(v2, ast.Dict) and any(const_str(kk) in ("$gte", "$gt", "$lte", "$lt", "$ne", "$in", "$nin") for kk in v2.keys):
                        guards.append(k2)
            S["guard_operator_di_filter"] = sorted(set(guards))
            S["filter_kunci_lain"] = [k for k in ft["keys"] if k not in SCOPE_KEYS and k not in OWNER_KEYS]
        else:
            S["filter_keys"] = None
            S["lingkup_di_filter"] = []; S["pemilik_di_filter"] = []; S["cas"] = False; S["cas_status_di_filter"] = []; S["cas_versi_di_filter"] = []
            S["lingkup_via_spread_atau_fungsi"] = False; S["filter_by_id"] = False
        # dokumen/update
        S["builder"] = None
        write_keys = {}
        status_writes = []
        if op in ("insert_one",) or op in ("replace_one", "find_one_and_replace"):
            dt = T.trace_dict(doc, fn, m, before)
            write_keys["_dokumen"] = dt["keys"]
            S["tulis_keys"] = write_keys
            S["tulis_lengkap"] = dt["complete"]
            S["tulis_catatan"] = dt["notes"][:6]
            S["dari_model"] = dt["from_model"]
            S["model"] = sorted(dt["model"])
            if not dt["complete"] and not dt["from_model"]:
                manual.append("kunci-dokumen-tak-lengkap")
            S["dokumen_punya_lingkup"] = sorted(set(dt["keys"]) & SCOPE_KEYS)
            S["dokumen_punya_pemilik"] = sorted(set(dt["keys"]) & OWNER_KEYS)
            for k in dt["keys"]:
                if STATUS_FIELD_RE.search(k):
                    for ex in dt["kv"].get(k, []):
                        vals, dyn = lit_values(ex, fn, m)
                        status_writes.append({"field": k, "via": "dokumen", "nilai": vals, "dinamis": dyn, "model_default": ex.value == "<model-default>" if isinstance(ex, ast.Constant) else False})
        elif op == "insert_many":
            lst = T.trace_list_docs(doc, fn, m, before)
            keys = []
            comp = True
            fm = False
            models = set()
            for dt in lst:
                keys += dt["keys"]
                comp = comp and dt["complete"]
                fm = fm or dt["from_model"]
                models |= dt["model"]
                for k in dt["keys"]:
                    if STATUS_FIELD_RE.search(k):
                        for ex in dt["kv"].get(k, []):
                            vals, dyn = lit_values(ex, fn, m)
                            status_writes.append({"field": k, "via": "dokumen", "nilai": vals, "dinamis": dyn, "model_default": isinstance(ex, ast.Constant) and ex.value == "<model-default>"})
            S["tulis_keys"] = {"_dokumen": list(dict.fromkeys(keys))}
            S["tulis_lengkap"] = comp
            S["tulis_catatan"] = [n for dt in lst for n in dt["notes"]][:6]
            S["dari_model"] = fm
            S["model"] = sorted(models)
            S["dokumen_punya_lingkup"] = sorted(set(keys) & SCOPE_KEYS)
            S["dokumen_punya_pemilik"] = sorted(set(keys) & OWNER_KEYS)
            if not comp and not fm:
                manual.append("kunci-dokumen-tak-lengkap")
        elif op in ("update_one", "update_many", "find_one_and_update"):
            if upd is None:
                S["tulis_keys"] = {}
                manual.append("spesifikasi-update-tak-ditemukan")
            else:
                ops, notes, comp, ut = analyze_update(upd, fn, m, before)
                S["tulis_keys"] = {k: v["keys"] for k, v in ops.items()}
                S["tulis_lengkap"] = comp
                S["tulis_catatan"] = notes[:6]
                S["dari_model"] = ut["from_model"]
                S["model"] = sorted(ut["model"])
                S["operator_update"] = sorted(ops)
                if not comp:
                    manual.append("kunci-update-tak-lengkap")
                for o, v in ops.items():
                    for k in v["keys"]:
                        if STATUS_FIELD_RE.search(k):
                            for ex in v["kv"].get(k, []):
                                vals, dyn = lit_values(ex, fn, m)
                                status_writes.append({"field": k, "via": o, "nilai": vals, "dinamis": dyn, "model_default": False})
                S["inc_counter"] = {k: v["keys"] for k, v in ops.items() if k == "$inc"} or None
        elif op == "bulk_write":
            subs = []
            for n in ast.walk(fn) if fn is not None else []:
                if isinstance(n, ast.Call) and call_name(n) in BULK_CLASSES:
                    subs.append(n)
            S["bulk_sub_ops"] = []
            for sc in subs:
                nm = call_name(sc)
                o = {"UpdateOne": "update_one", "UpdateMany": "update_many", "InsertOne": "insert_one", "ReplaceOne": "replace_one",
                     "DeleteOne": "delete_one", "DeleteMany": "delete_many"}[nm]
                f2, u2, d2, up2, _ = op_args(sc, o)
                ent = {"op": o, "line": sc.lineno, "upsert": up2}
                if f2 is not None:
                    t2 = T.trace_dict(f2, fn, m, sc.lineno)
                    ent["filter_keys"] = t2["keys"]
                if u2 is not None:
                    ops2, n2, c2, ut2 = analyze_update(u2, fn, m, sc.lineno)
                    ent["tulis_keys"] = {k: v["keys"] for k, v in ops2.items()}
                    for oo, vv in ops2.items():
                        for k in vv["keys"]:
                            if STATUS_FIELD_RE.search(k):
                                for ex in vv["kv"].get(k, []):
                                    vals, dyn = lit_values(ex, fn, m)
                                    status_writes.append({"field": k, "via": oo, "nilai": vals, "dinamis": dyn, "model_default": False})
                if d2 is not None:
                    t3 = T.trace_dict(d2, fn, m, sc.lineno)
                    ent["tulis_keys"] = {"_dokumen": t3["keys"]}
                S["bulk_sub_ops"].append(ent)
            manual.append("bulk_write:baca-manual")
            S["tulis_keys"] = {"_bulk": sorted({k for e in S["bulk_sub_ops"] for kk in (e.get("tulis_keys") or {}).values() for k in kk})}
            S["cas"] = any(set(e.get("filter_keys") or []) & ({"status", "state"} | CAS_KEYS) for e in S["bulk_sub_ops"])
            S["lingkup_di_filter"] = sorted({k for e in S["bulk_sub_ops"] for k in (e.get("filter_keys") or []) if k in SCOPE_KEYS})
        elif op in ("delete_one", "delete_many", "find_one_and_delete"):
            S["tulis_keys"] = {"_hapus": []}
            S["hapus_keras"] = True
        S["status_writes"] = status_writes
        # ===== fungsi-level: helper lingkup/pemilik/transaksi
        helpers, owner_helpers = [], []
        prior_reads = False
        if fn is not None:
            for c in fn_calls(fn):
                nm = call_name(c)
                if nm and SCOPE_HELPER_RE.search(nm):
                    helpers.append(nm)
                if nm and OWNER_HELPER_RE.search(nm):
                    owner_helpers.append(nm)
            body_src = "\n".join(m.lines[fn.lineno - 1: getattr(fn, "end_lineno", fn.lineno)])
            S["pemilik_di_fungsi"] = bool(re.search(r"(user_id|employee_id|owner_id|created_by|requested_by)[\"'\]\)]*\s*(!=|==)\s*\(?\s*(user|current|me|uid)", body_src)) or bool(owner_helpers)
            S["transaksi_di_fungsi"] = trace_transaction_words(body_src)
            # baca-sebelum-tulis pada koleksi yang sama
            for r2 in recs_all:
                pass
            for c in fn_calls(fn):
                if isinstance(c.func, ast.Attribute) and c.func.attr in ("find_one", "find", "count_documents", "aggregate") and c.lineno < call.lineno:
                    cc, _, _ = T.coll_of(c.func.value, fn, m)
                    if cc & colls:
                        prior_reads = True
                        break
            S["baca_dulu_tulis_koleksi_sama"] = prior_reads
            # parameter user di fungsi
            S["punya_param_user"] = any(a.arg in ("user", "current_user", "actor", "me", "u") for a in fn.args.args + fn.args.kwonlyargs)
        else:
            S["pemilik_di_fungsi"] = False; S["transaksi_di_fungsi"] = False; S["baca_dulu_tulis_koleksi_sama"] = False; S["punya_param_user"] = False
        S["lingkup_helper_di_fungsi"] = sorted(set(helpers))
        S["lingkup_ada"] = bool(S["lingkup_di_filter"] or S.get("lingkup_via_spread_atau_fungsi") or helpers)
        S["pemilik_ada"] = bool(S["pemilik_di_filter"] or S["pemilik_di_fungsi"])
        S["perlu_baca_manual"] = bool(manual)
        S["alasan_baca_manual"] = manual
        S["tag_alasan_ringkas"] = ""
        write_sites.append(S)

# ===== simpan
# koleksi → pembaca/penulis
jdump(recs_all, f"{OUT}/_work/sites_all.json")
jdump(unresolved, f"{OUT}/_work/sites_unresolved.json")
jdump(write_sites, f"{OUT}/_work/write_sites_raw.json")
print("ops resolved:", len(recs_all), "write sites:", len(write_sites), "unresolved:", len(unresolved))
c = collections.Counter(s["scope"] for s in write_sites)
print(c)
