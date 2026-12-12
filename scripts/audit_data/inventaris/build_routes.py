"""routes.json — gabungkan route AKTUAL (live.json dari app yang di-boot) dengan analisis AST handler/service.
Juga membangun call graph (_work/callgraph.json) dan memperkaya write_sites dengan route yang menjangkaunya.
"""
import ast, json, os, re, sys, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from astcommon import *

OUT = INV_OUT
P = Project()
T = Tracer(P)
LIVE = json.load(open(f"{OUT}/live.json"))
WS = json.load(open(f"{OUT}/_work/write_sites_raw.json"))

# ---------------------------------------------------------------- call graph
def key(m, q): return f"{m.rel}::{q}"
EDGES = collections.defaultdict(dict)   # caller -> {callee: cara}
for rel, m in P.mods.items():
    if m.scope == "test":
        continue
    for q, fn in m.funcs.items():
        src = key(m, q)
        for n in ast.walk(fn):
            if isinstance(n, ast.Call):
                for tm, tq, how in P.resolve_callee(m, n, fn):
                    k2 = key(tm, tq)
                    if k2 != src:
                        prev = EDGES[src].get(k2)
                        if prev is None or (prev == "nama-unik" and how != "nama-unik"):
                            EDGES[src][k2] = how
# nested fungsi: tautkan induk -> anak lewat ast.walk di atas (sudah termasuk), tidak perlu lagi.

def reach(start, maxd=7, precise_only=False):
    seen = {start: (0, False)}
    frontier = [start]
    d = 0
    while frontier and d < maxd:
        d += 1
        nxt = []
        for u in frontier:
            for v, how in EDGES.get(u, {}).items():
                approx = seen[u][1] or how == "nama-unik"
                if precise_only and approx:
                    continue
                if v not in seen:
                    seen[v] = (d, approx)
                    nxt.append(v)
        frontier = nxt
    return seen

# situs tulis per fungsi
WS_BY_FUNC = collections.defaultdict(list)
for i, s in enumerate(WS):
    if s["scope"] == "app":
        WS_BY_FUNC[f"{s['file']}::{s['func']}"].append(i)

# koleksi bertenant (dokumen yang ditulis membawa outlet_id/brand_id atau pemilik)
COLL_SCOPE_KEYS = collections.defaultdict(set)
COLL_OWNER_KEYS = collections.defaultdict(set)
for s in WS:
    if s["scope"] == "test":
        continue
    for c in s["colls"]:
        for k in (s.get("dokumen_punya_lingkup") or []):
            COLL_SCOPE_KEYS[c].add(k)
        for k in (s.get("dokumen_punya_pemilik") or []):
            COLL_OWNER_KEYS[c].add(k)
        for k in (s.get("filter_kunci_lain") or []) + (s.get("lingkup_di_filter") or []):
            if k in SCOPE_KEYS:
                COLL_SCOPE_KEYS[c].add(k)
# tambah dari seed/test insert doc: sudah termasuk (scope != test) → seed ikut. Pembaca juga:
READ_SCOPE = collections.defaultdict(set)

# ---------------------------------------------------------------- helper
BYID_KEYS = {"id", "_id", "doc_no", "code", "token", "slug", "key", "request_id", "session_id"}
OPS_BYID = {"find_one", "find_one_and_update", "find_one_and_delete", "find_one_and_replace", "update_one", "delete_one", "replace_one"}
AUTH_MANUAL_RE = re.compile(r"\b(current_user|get_current_user|decode_token|get_current_customer)\s*\(")
VERIFY_RE = re.compile(r"(x-telegram-bot-api-secret-token|hmac|compare_digest|signature|webhook_secret|verify_token|hub\.verify_token|\bsecret\b|api[_-]?key|x-api-key|apikey|authorization)", re.I)


def helpers_in(fn, m):
    hs = set()
    if fn is None:
        return hs
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            nm = call_name(n)
            if nm and (SCOPE_HELPER_RE.search(nm) or OWNER_HELPER_RE.search(nm)):
                hs.add(nm)
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in ("outlet_ids",):
            hs.add("user.outlet_ids")
    return hs


INLINE_KEYS = ("user_id", "employee_id", "owner_id", "created_by", "outlet_id", "brand_id", "requested_by")
INLINE_WHO = re.compile(r"\b(user|me|current|emp|employee|scope|allowed|outlet_ids|uid|actor)\b")


def inline_checks(fn):
    """Compare/If di fungsi yang membandingkan field pemilik/lingkup dokumen dengan identitas/lingkup pengguna."""
    out = []
    if fn is None:
        return out
    for n in ast.walk(fn):
        if isinstance(n, ast.Compare):
            try:
                t = ast.unparse(n)
            except Exception:
                continue
            if any(k in t for k in INLINE_KEYS) and INLINE_WHO.search(t):
                out.append(t[:80])
    return out


def passes_identity(fn):
    """Fungsi meneruskan objek user / user[...] / employee_id ke panggilan lain (informasi saja)."""
    if fn is None:
        return False
    for n in ast.walk(fn):
        if isinstance(n, ast.Call):
            for a in list(n.args) + [k.value for k in n.keywords]:
                if isinstance(a, ast.Name) and a.id in ("user", "current_user"):
                    return True
    return False


def find_fn(file, endpoint, line):
    m = P.mods.get(file)
    if not m:
        return None, None
    if endpoint in m.funcs:
        return m, m.funcs[endpoint]
    for q, f in m.funcs.items():
        if f.name == endpoint.split(".")[-1]:
            return m, f
    return m, None


def byid_ops(m, fn, tainted: set[str], depth, chain, out, seen):
    """Cari operasi koleksi ber-filter kunci-id yang nilainya berasal dari parameter route (taint lewat panggilan)."""
    if fn is None or depth > 3:
        return
    sig = (m.rel, id(fn), frozenset(tainted))
    if sig in seen:
        return
    seen.add(sig)
    # alias lokal: x = <tainted>
    t = set(tainted)
    for n in own_nodes(fn):
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name):
            nm = {x.id for x in ast.walk(n.value) if isinstance(x, ast.Name)}
            if nm & t and isinstance(n.value, (ast.Name, ast.Call, ast.Attribute, ast.Subscript, ast.BinOp)):
                t.add(n.targets[0].id)
    fhelpers = helpers_in(fn, m)
    finline = inline_checks(fn)
    for n in own_nodes(fn):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if isinstance(f, ast.Attribute) and f.attr in OPS_BYID:
            colls, ok, note = T.coll_of(f.value, fn, m)
            if not colls:
                continue
            flt = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg == "filter"), None)
            if flt is None:
                continue
            ft = T.trace_dict(flt, fn, m, n.lineno)
            hit = []
            for k in ft["keys"]:
                if k in BYID_KEYS:
                    for v in ft["kv"].get(k, []):
                        nm = {x.id for x in ast.walk(v) if isinstance(x, ast.Name)}
                        if nm & t:
                            hit.append(k)
            if not hit and not ft["complete"]:
                # filter tak terbaca: cukup tanda bila ekspresi filter menyebut parameter
                nm = {x.id for x in ast.walk(flt) if isinstance(x, ast.Name)}
                if nm & t:
                    hit.append("?")
            if hit:
                fk = set(ft["keys"])
                nested = set()
                for kk in ("$or", "$and"):
                    for v in ft["kv"].get(kk, []):
                        nested |= {const_str(x) for x in ast.walk(v) if const_str(x)}
                out.append({"file": m.rel, "line": n.lineno, "func": m.qualname(fn), "op": f.attr, "koleksi": sorted(colls),
                            "kunci_id": hit, "filter_keys": ft["keys"], "filter_lengkap": ft["complete"],
                            "lingkup_di_filter": sorted((fk | nested) & SCOPE_KEYS), "pemilik_di_filter": sorted((fk | nested) & OWNER_KEYS),
                            "helper_di_fungsi": sorted(fhelpers), "cek_inline_di_fungsi": finline[:3], "identitas_diteruskan": passes_identity(fn),
                            "kedalaman": depth, "rantai": list(chain)})
        # propagasi taint ke callee
        for tm, tq, how in P.resolve_callee(m, n, fn):
            if how == "nama-unik" and depth >= 1:
                continue
            tf = tm.funcs[tq]
            names = [a.arg for a in tf.args.posonlyargs + tf.args.args]
            if names and names[0] in ("self", "cls") and isinstance(n.func, ast.Attribute):
                names = names[1:]
            new_t = set()
            for i, a in enumerate(n.args):
                nm = {x.id for x in ast.walk(a) if isinstance(x, ast.Name)}
                if nm & t and i < len(names) and isinstance(a, (ast.Name, ast.Subscript, ast.Attribute, ast.Call)):
                    new_t.add(names[i])
            for kw in n.keywords:
                nm = {x.id for x in ast.walk(kw.value) if isinstance(x, ast.Name)}
                if nm & t and kw.arg:
                    new_t.add(kw.arg)
            if new_t:
                byid_ops(tm, tf, new_t, depth + 1, chain + [f"{tm.rel}::{tq}"], out, seen)


# ---------------------------------------------------------------- klasifikasi auth
def classify_auth(r):
    kinds = {d["kind"] for d in r["deps"]}
    names = {d["name"] for d in r["deps"]}
    perms, mode = [], None
    for d in r["deps"]:
        if d["kind"] in ("require_perm", "require_any_perm"):
            perms += d["perms"]
            mode = "semua" if d["kind"] == "require_perm" else "salah-satu"
    if "require_perm" in kinds and "require_any_perm" in kinds:
        mode = "campur"
    if perms:
        a = "izin"
    elif "require_role" in kinds:
        a = "peran"
    elif "get_current_customer" in names:
        a = "pelanggan-loyalty"
    elif "current_user" in names:
        a = "login-saja"
    else:
        a = "publik"
    return a, sorted(set(perms)), mode


IGNORE_SVC = {"ok_envelope", "require_perm", "require_any_perm", "require_role", "Depends", "HTTPException", "serialize", "audit_log", "paginated"}
WEBHOOK_PATH = re.compile(r"(webhook|/telegram|/wa/|/whatsapp|/inbound|/callback|/hook)", re.I)
routes = []
live_keys = collections.Counter()
for r in LIVE["routes"]:
    for meth in r["methods"]:
        if meth == "HEAD":
            continue
        live_keys[(meth, r["path"])] += 1

PERM_CATALOG = None
for r in LIVE["routes"]:
    methods = [x for x in r["methods"] if x != "HEAD"]
    auth, perms, mode = classify_auth(r)
    m, fn = find_fn(r["file"], r["endpoint"], r["line"]) if r["file"] else (None, None)
    rec = {"metode": methods, "path": r["path"], "nama": r["name"], "handler": f"{r['file']}:{r['line']}", "handler_func": r["endpoint"],
           "auth": auth, "izin": perms, "izin_mode": mode,
           "deps": [d["name"] for d in r["deps"] if d["name"] not in ("brand_scope",)],
           "path_params": r["path_params"], "query_params": r["query_params"], "body": r["body_params"],
           "response_model": r["response_model"], "tags": r["tags"]}
    rec["duplikat_metode_path"] = any(live_keys[(x, r["path"])] > 1 for x in methods)
    if fn is None:
        rec["ast"] = "handler-tidak-ditemukan"
        routes.append(rec)
        continue
    node_key = key(m, m.qualname(fn))
    rec["handler_key"] = node_key
    src = "\n".join(m.lines[fn.lineno - 1: getattr(fn, "end_lineno", fn.lineno)])
    # ---- service dipanggil (1 tingkat)
    svc = []
    body_nodes = [x for st in fn.body for x in ast.walk(st)]
    for n in body_nodes:
        if isinstance(n, ast.Call) and call_name(n) not in IGNORE_SVC:
            for tm, tq, how in P.resolve_callee(m, n, fn):
                if tm.scope == "app":
                    svc.append((f"{tm.rel}::{tq}", how))
    seen_s = {}
    for k, how in svc:
        seen_s.setdefault(k, how)
    rec["service_dipanggil"] = [{"fungsi": k, "cara": h} for k, h in seen_s.items() if not k.startswith(m.rel + "::_") or True][:25]
    # ---- helper lingkup/pemilik di handler + service 1 tingkat
    h_handler = sorted(helpers_in(fn, m))
    h_svc = set()
    for k in list(seen_s):
        rel2, q2 = k.split("::", 1)
        m2 = P.mods[rel2]
        h_svc |= helpers_in(m2.funcs[q2], m2)
    rec["lingkup_helper_handler"] = h_handler
    rec["lingkup_helper_service_1tingkat"] = sorted(h_svc)
    rec["memakai_lingkup_atau_pemilik"] = bool(h_handler or h_svc)
    params = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
    rec["handler_menerima_user"] = bool(params & {"user", "current_user", "me", "actor"})
    rec["auth_manual_di_handler"] = bool(AUTH_MANUAL_RE.search(src))
    rec["verifikasi_manual_kata"] = sorted(set(x.lower() for x in VERIFY_RE.findall(src)))[:6]
    rec["tag_webhook"] = bool(WEBHOOK_PATH.search(r["path"]))
    # ---- by-id
    pp = set(r["path_params"])
    ops = []
    if pp:
        byid_ops(m, fn, pp, 0, [], ops, set())
    rec["byid_ops"] = ops
    if pp:
        colls_b = sorted({c for o in ops for c in o["koleksi"] if c})
        formal = any(o["lingkup_di_filter"] or o["pemilik_di_filter"] or o["helper_di_fungsi"] for o in ops) or bool(h_handler or h_svc)
        inline = any(o["cek_inline_di_fungsi"] for o in ops) or bool(inline_checks(fn))
        any_scope = formal or inline
        rec["byid_lingkup_formal"] = formal
        rec["byid_lingkup_inline"] = inline
        rec["byid_identitas_diteruskan"] = any(o["identitas_diteruskan"] for o in ops) or passes_identity(fn)
        rec["byid_lingkup_terdeteksi"] = any_scope
        rec["byid_koleksi"] = colls_b
        scoped_coll = sorted(c for c in colls_b if COLL_SCOPE_KEYS.get(c) or COLL_OWNER_KEYS.get(c))
        rec["byid_koleksi_berlingkup_atau_pemilik"] = scoped_coll
        rec["heuristik_byid_tanpa_lingkup"] = bool(ops) and not any_scope
        rec["heuristik_byid_tanpa_lingkup_formal"] = bool(ops) and not formal
        rec["heuristik_byid_tanpa_lingkup_koleksi_bertenant"] = bool(ops) and not any_scope and bool(scoped_coll)
    # ---- jangkauan tulis (call graph)
    rs = reach(node_key)
    wcol, wprec, nsites = set(), set(), 0
    sitelist = []
    for k, (d, approx) in rs.items():
        for si in WS_BY_FUNC.get(k, []):
            s = WS[si]
            nsites += 1
            for c in s["colls"]:
                wcol.add(c)
                if not approx:
                    wprec.add(c)
            sitelist.append((si, d, approx))
    rec["menulis_koleksi_terjangkau"] = sorted(wcol)
    rec["menulis_koleksi_presisi"] = sorted(wprec)
    rec["jumlah_situs_tulis_terjangkau"] = nsites
    rec["_sites"] = sitelist
    routes.append(rec)

# ---------------------------------------------------------------- tautkan balik: situs tulis → route
site_routes = collections.defaultdict(list)
for ri, rec in enumerate(routes):
    for si, d, approx in rec.get("_sites", []):
        site_routes[si].append((ri, d, approx))
for i, s in enumerate(WS):
    lst = site_routes.get(i, [])
    s["route_menjangkau"] = len(lst)
    s["route_menjangkau_presisi"] = sum(1 for _, _, a in lst if not a)
    pub = [routes[ri] for ri, d, a in lst if routes[ri]["auth"] == "publik"]
    s["route_publik_menjangkau"] = sorted({f"{'/'.join(r['metode'])} {r['path']}" for r in pub})[:10]
    s["route_contoh"] = sorted({f"{'/'.join(routes[ri]['metode'])} {routes[ri]['path']}" for ri, d, a in lst})[:5]
    s["reachable_by_route_auth"] = sorted({routes[ri]["auth"] for ri, d, a in lst})
for rec in routes:
    rec.pop("_sites", None)

json.dump(EDGES, open(f"{OUT}/_work/callgraph.json", "w"))
json.dump(WS, open(f"{OUT}/_work/write_sites_enriched.json", "w"), ensure_ascii=False, default=repr)

# ---------------------------------------------------------------- validasi silang AST vs live
DECO = {"get", "post", "put", "patch", "delete", "options", "head", "api_route"}
ast_by_file = collections.Counter()
ast_total = 0
for rel, m in P.mods.items():
    if not (rel.startswith("routers/") or rel == "server.py"):
        continue
    for n in ast.walk(m.tree):
        if isinstance(n, FUNC):
            for d in n.decorator_list:
                if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in DECO and isinstance(d.func.value, ast.Name) and d.func.value.id in ("router", "app", "inbox_router", "api"):
                    mcount = 1
                    if d.func.attr == "api_route":
                        for kw in d.keywords:
                            if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple)):
                                mcount = len(kw.value.elts)
                    ast_by_file[rel] += mcount
                    ast_total += mcount
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("add_api_route",):
            ast_by_file[rel] += 1
            ast_total += 1
live_by_file = collections.Counter()
live_total = 0
for r in LIVE["routes"]:
    k = len([x for x in r["methods"] if x != "HEAD"])
    live_by_file[r["file"]] += k
    live_total += k
diff = {f: {"ast_dekorator": ast_by_file.get(f, 0), "live": live_by_file.get(f, 0)} for f in sorted(set(ast_by_file) | set(live_by_file)) if ast_by_file.get(f, 0) != live_by_file.get(f, 0)}
dups = [f"{k[0]} {k[1]}" for k, v in live_keys.items() if v > 1]
VALID = {"ast_dekorator_total_metode": ast_total, "live_total_metode_tanpa_HEAD": live_total, "live_objek_route": len(LIVE["routes"]),
         "live_route_non_api": LIVE["other_routes"], "selisih_per_berkas": diff, "duplikat_metode_path_live": dups}
out = {"_meta": {"sumber": "app.routes dari boot harness (live.json) + AST handler/service (tools/build_routes.py)", "HEAD": "e89753d",
                 "validasi_silang": VALID, "dependensi_app_level": LIVE["app_level_dependencies"], "middleware": LIVE["middleware"]},
       "routes": routes}
json.dump(out, open(f"{OUT}/routes.json", "w"), ensure_ascii=False, indent=1, default=repr)
c = collections.Counter(r["auth"] for r in routes)
print("routes", len(routes), c)
print("ast", ast_total, "live", live_total, "diff files", len(diff), "dups", len(dups))
print("byid heur:", sum(1 for r in routes if r.get("heuristik_byid_tanpa_lingkup")), "tenant:", sum(1 for r in routes if r.get("heuristik_byid_tanpa_lingkup_koleksi_bertenant")), "pp routes:", sum(1 for r in routes if r["path_params"]))
