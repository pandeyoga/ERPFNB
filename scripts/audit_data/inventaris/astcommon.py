"""Pustaka AST bersama untuk inventaris FnB ERP (HEAD e89753d). Baca-saja terhadap repo.

Isi: pemuatan modul, pelacakan koleksi (db.x / db["x"] / getattr / alias / parameter lewat call-site), pelacakan dict
(kunci filter / dokumen / operator update), indeks fungsi + call graph, indeks model Pydantic.
Semua heuristik bersifat statis; keterbatasan dijelaskan di ringkasan.md.
"""
from __future__ import annotations

import ast
import os
import re
from collections import defaultdict
from functools import lru_cache

import tempfile

REPO = os.environ.get("ERP_REPO") or os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
BACKEND = f"{REPO}/backend"
# Keluaran inventaris: $AUDIT_WORK_DIR/inventaris (DI LUAR repo; default <tmp>/erp_audit/inventaris)
INV_OUT = os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(tempfile.gettempdir(), "erp_audit"), "inventaris")
os.makedirs(os.path.join(INV_OUT, "_work"), exist_ok=True)

WRITE_OPS = {"insert_one", "insert_many", "update_one", "update_many", "replace_one", "delete_one", "delete_many",
             "find_one_and_update", "find_one_and_replace", "find_one_and_delete", "bulk_write"}
READ_OPS = {"find", "find_one", "count_documents", "estimated_document_count", "aggregate", "distinct"}
DDL_OPS = {"create_index", "drop_index", "drop", "create_indexes", "rename", "index_information", "drop_indexes"}
ALL_OPS = WRITE_OPS | READ_OPS | DDL_OPS
DB_NAMES = {"db", "_db", "database", "mdb", "db_ref", "_database", "dbx"}
NOT_COLL = {"command", "client", "name", "list_collection_names", "get_collection", "create_collection",
            "drop_collection", "watch", "with_options", "codec_options", "list_collections", "aggregate",
            "validate_collection", "dereference"}
BULK_CLASSES = {"InsertOne", "UpdateOne", "UpdateMany", "ReplaceOne", "DeleteOne", "DeleteMany"}
FUNC = (ast.FunctionDef, ast.AsyncFunctionDef)
# nama metode umum (pymongo/dict/list/str/Repo) yang TIDAK boleh diselesaikan lewat 'nama unik' (false positive: db.x.find_one → Repo.find_one)
NAME_UNIK_BLACKLIST = (ALL_OPS | {"get", "list", "update", "insert", "count", "delete", "create", "save", "load", "dump", "dumps", "loads", "run", "send", "start", "stop", "close",
                       "open", "read", "write", "add", "remove", "pop", "append", "extend", "items", "keys", "values", "join", "format", "split", "strip", "sort", "copy",
                       "soft_delete", "get_or_404", "setdefault", "search", "lower", "upper", "replace", "match", "exists", "clear", "flush", "submit", "approve", "reject"})

STATUS_FIELD_RE = re.compile(r"^(status|state|stage|phase)$|_status$|_state$|_stage$|_phase$|^status_|^state_")
SCOPE_KEYS = {"outlet_id", "brand_id", "outlet_ids", "brand_ids", "group_id"}
OWNER_KEYS = {"user_id", "employee_id", "owner_id", "created_by", "requester_id", "requested_by", "uploaded_by",
              "customer_id", "member_id", "submitted_by", "actor_id"}
CAS_KEYS = {"version", "updated_at", "rev", "revision", "_v", "etag", "lock_version"}
SCOPE_HELPER_RE = re.compile(
    r"(scoped_outlet_ids|resolve_outlet_filter|enforce_outlet_scope|brand_outlet_ids|request_brand_outlets|narrow_to_brand|"
    r"outlet_condition|ledger_scope|coerce_scope|_load_scoped|_scoped\b|_scope_outlets|_scope_brands|_require_group_scope|"
    r"_outlet_filter|_scope_or|_assert_can_access|_check_owner|scoped_reservation|require_outlet|outlet_scope|"
    r"visible_outlet|_own_|ensure_owner|assert_owner|_scope_q)")
OWNER_HELPER_RE = re.compile(r"(_check_owner|assert_owner|ensure_owner|_assert_can_access|_own_only|_mine\b|_is_owner)")


def scope_of(rel: str) -> str:
    """Pengelompokan asal berkas (rel terhadap backend/ atau 'REPO:...' untuk skrip akar)."""
    if rel.startswith("tests/"):
        return "test"
    if rel.startswith("seed/"):
        return "seed"
    if rel.startswith("scripts/") or rel.startswith("REPO:scripts/"):
        return "script"
    return "app"


class Mod:
    def __init__(self, abspath: str, rel: str):
        self.abs, self.rel = abspath, rel
        self.src = open(abspath, encoding="utf-8", errors="ignore").read()
        self.lines = self.src.splitlines()
        self.tree = ast.parse(self.src, filename=abspath)
        self.parent: dict[ast.AST, ast.AST] = {}
        for p in ast.walk(self.tree):
            for c in ast.iter_child_nodes(p):
                self.parent[c] = p
        self.scope = scope_of(rel)
        self.funcs: dict[str, ast.AST] = {}        # qualname -> node
        self.func_class: dict[ast.AST, str | None] = {}
        self.classes: dict[str, ast.ClassDef] = {}
        self._index()
        self.mconst: dict[str, ast.AST] = {}       # nama modul-level -> node nilai (Assign terakhir)
        for n in self.tree.body:
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if isinstance(t, ast.Name):
                        self.mconst[t.id] = n.value
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
                self.mconst[n.target.id] = n.value
        self.imports: dict[str, tuple[str, str | None]] = {}   # alias -> (module, name|None)
        for n in ast.walk(self.tree):
            if isinstance(n, ast.ImportFrom):
                for a in n.names:
                    self.imports[a.asname or a.name] = (("." * (n.level or 0)) + (n.module or ""), a.name)
            elif isinstance(n, ast.Import):
                for a in n.names:
                    self.imports[(a.asname or a.name).split(".")[0]] = (a.name, None)

    def _index(self):
        def walk(node, prefix, cls):
            for ch in ast.iter_child_nodes(node):
                if isinstance(ch, ast.ClassDef):
                    q = f"{prefix}{ch.name}"
                    self.classes[q] = ch
                    walk(ch, q + ".", ch.name)
                elif isinstance(ch, FUNC):
                    q = f"{prefix}{ch.name}"
                    self.funcs[q] = ch
                    self.func_class[ch] = cls
                    walk(ch, q + ".<locals>.", cls)
                else:
                    walk(ch, prefix, cls)
        walk(self.tree, "", None)

    def enclosing_func(self, node):
        n = self.parent.get(node)
        while n is not None and not isinstance(n, FUNC):
            n = self.parent.get(n)
        return n

    def qualname(self, fn):
        for q, f in self.funcs.items():
            if f is fn:
                return q
        return None

    def src_of(self, node, limit=160):
        try:
            s = ast.unparse(node)
        except Exception:
            s = "?"
        s = " ".join(s.split())
        return s if len(s) <= limit else s[:limit - 1] + "…"


class Project:
    def __init__(self, include_tests=True, include_root_scripts=True):
        self.mods: dict[str, Mod] = {}
        for dp, dn, fn in os.walk(BACKEND):
            dn[:] = [d for d in dn if d not in ("__pycache__", "venv", ".venv", "node_modules", "uploads")]
            for f in fn:
                if f.endswith(".py"):
                    p = os.path.join(dp, f)
                    rel = os.path.relpath(p, BACKEND).replace(os.sep, "/")
                    if rel.startswith("tests/") and not include_tests:
                        continue
                    try:
                        self.mods[rel] = Mod(p, rel)
                    except SyntaxError:
                        pass
        if include_root_scripts:
            sd = f"{REPO}/scripts"
            for f in sorted(os.listdir(sd)):
                if f.endswith(".py"):
                    rel = f"REPO:scripts/{f}"
                    try:
                        self.mods[rel] = Mod(os.path.join(sd, f), rel)
                    except SyntaxError:
                        pass
        # ---- indeks lintas modul
        self.by_modname: dict[str, Mod] = {}
        for rel, m in self.mods.items():
            if rel.startswith("REPO:"):
                continue
            dotted = rel[:-3].replace("/", ".")
            if dotted.endswith(".__init__"):
                dotted = dotted[:-9]
            self.by_modname[dotted] = m
        self.func_by_name: dict[str, list[tuple[Mod, str]]] = defaultdict(list)
        for rel, m in self.mods.items():
            if m.scope == "test":
                continue
            for q, f in m.funcs.items():
                self.func_by_name[f.name].append((m, q))
        self.calls_by_name: dict[str, list[tuple[Mod, ast.Call]]] = defaultdict(list)
        for rel, m in self.mods.items():
            for n in ast.walk(m.tree):
                if isinstance(n, ast.Call):
                    nm = call_name(n)
                    if nm:
                        self.calls_by_name[nm].append((m, n))
        # model Pydantic
        self.models: dict[str, list[dict]] = defaultdict(list)
        self._index_models()

    # ------------------------------------------------------------------ modul/fungsi
    def resolve_import(self, m: Mod, alias: str, _depth: int = 0) -> tuple[Mod | None, str | None]:
        """alias di m → (modul tujuan, nama di modul tujuan atau None bila alias = modul)."""
        imp = m.imports.get(alias)
        if not imp:
            return None, None
        mod, name = imp
        if mod.startswith("."):
            base = m.rel[:-3].replace("/", ".").split(".")
            if m.rel.endswith("__init__.py"):
                pkg = base[:-1]
            else:
                pkg = base[:-1]
            lvl = len(mod) - len(mod.lstrip("."))
            pkg = pkg[:len(pkg) - (lvl - 1)] if lvl > 1 else pkg
            mod = ".".join(pkg + ([mod.lstrip(".")] if mod.lstrip(".") else []))
        tgt = self.by_modname.get(mod)
        if tgt is not None and name:
            if name in tgt.funcs or name in tgt.mconst or name in tgt.classes:
                return tgt, name
            if name in tgt.imports and _depth < 4:   # re-ekspor (mis. services/hr_service ← services/_hr/*)
                r2 = self.resolve_import(tgt, name, _depth + 1)
                if r2[0] is not None and r2[1] and (r2[1] in r2[0].funcs or r2[1] in r2[0].mconst or r2[1] in r2[0].classes):
                    return r2
            sub = self.by_modname.get(f"{mod}.{name}")
            if sub:
                return sub, None
            return tgt, name
        if name:
            sub = self.by_modname.get(f"{mod}.{name}")
            if sub:
                return sub, None
        return tgt, name

    def resolve_callee(self, m: Mod, call: ast.Call, cur_fn=None) -> list[tuple[Mod, str, str]]:
        """Panggilan → [(modul, qualname, cara)]; cara: pasti|metode|nama-unik."""
        f = call.func
        out = []
        if isinstance(f, ast.Name):
            if f.id in m.funcs:
                out.append((m, f.id, "pasti"))
            else:
                tm, nm = self.resolve_import(m, f.id)
                if tm is not None and nm and nm in tm.funcs:
                    out.append((tm, nm, "pasti"))
        elif isinstance(f, ast.Attribute):
            base = f.value
            if isinstance(base, ast.Name):
                if base.id in ("self", "cls") and cur_fn is not None:
                    cls = m.func_class.get(cur_fn)
                    if cls and f"{cls}.{f.attr}" in m.funcs:
                        out.append((m, f"{cls}.{f.attr}", "metode"))
                else:
                    tm, nm = self.resolve_import(m, base.id)
                    if tm is not None and nm is None and f.attr in tm.funcs:
                        out.append((tm, f.attr, "pasti"))
                    elif tm is not None and nm is None and f.attr in tm.imports:   # re-ekspor fasad (mis. services/payment_runs_service)
                        t2, n2 = self.resolve_import(tm, f.attr)
                        if t2 is not None and n2 and n2 in t2.funcs:
                            out.append((t2, n2, "pasti"))
                    elif tm is not None and nm in getattr(tm, "classes", {}) and f"{nm}.{f.attr}" in tm.funcs:
                        out.append((tm, f"{nm}.{f.attr}", "pasti"))
        if not out:
            nm = call_name(call)
            if nm and not nm.startswith("__") and nm not in NAME_UNIK_BLACKLIST:
                cands = [(mm, q) for mm, q in self.func_by_name.get(nm, []) if mm.scope == "app"]
                if len(cands) == 1 and len(nm) >= 5:
                    out.append((cands[0][0], cands[0][1], "nama-unik"))
        return out

    # ------------------------------------------------------------------ model Pydantic
    def _index_models(self):
        raw = {}
        for rel, m in self.mods.items():
            for q, c in m.classes.items():
                bases = [ast.unparse(b) for b in c.bases]
                raw[(rel, q)] = (c, bases)
        modelish = {"BaseModel"}
        changed = True
        known = set()
        while changed:
            changed = False
            for (rel, q), (c, bases) in raw.items():
                if (rel, q) in known:
                    continue
                if any(b.split(".")[-1] in modelish for b in bases):
                    known.add((rel, q))
                    modelish.add(c.name)
                    changed = True
        for (rel, q) in known:
            c, bases = raw[(rel, q)]
            fields = {}
            for n in c.body:
                if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                    fields[n.target.id] = {"ann": ast.unparse(n.annotation), "default": ast.unparse(n.value) if n.value is not None else None,
                                           "line": n.lineno}
            self.models[c.name].append({"file": rel, "line": c.lineno, "bases": bases, "fields": fields, "qual": q})

    def model_fields(self, name: str, depth=0) -> dict | None:
        """Medan model termasuk turunan (pewarisan sederhana)."""
        infos = self.models.get(name)
        if not infos:
            return None
        info = infos[0]
        fields = {}
        for b in info["bases"]:
            bn = b.split(".")[-1]
            if bn != "BaseModel" and depth < 5:
                pf = self.model_fields(bn, depth + 1)
                if pf:
                    fields.update(pf)
        fields.update(info["fields"])
        return fields


def call_name(call: ast.Call) -> str | None:
    f = call.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return None


def const_str(n) -> str | None:
    return n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else None


def own_nodes(fn):
    """Node di dalam fungsi, tanpa masuk ke fungsi bersarang lain."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, FUNC) or isinstance(n, ast.Lambda):
            continue
        stack.extend(ast.iter_child_nodes(n))


def all_nodes_in(fn):
    return ast.walk(fn)


class Tracer:
    """Pelacak koleksi & dict di atas Project."""

    def __init__(self, proj: Project):
        self.p = proj

    # ---------------- db-like
    def is_db(self, e, fn, m: Mod, depth=0) -> bool:
        if depth > 4:
            return False
        if isinstance(e, ast.Name):
            if e.id in DB_NAMES:
                return True
            if fn is not None:
                for a in self.assigns(e.id, fn, 10 ** 9):
                    if self.is_db(a, fn, m, depth + 1):
                        return True
            return False
        if isinstance(e, ast.Attribute):
            if e.attr in ("db", "_db", "_database") and isinstance(e.value, (ast.Name, ast.Attribute)):
                return True
            return False
        if isinstance(e, ast.Call):
            nm = call_name(e)
            if nm in ("get_db", "get_database", "_get_db", "_db"):
                return True
        if isinstance(e, ast.Await):
            return self.is_db(e.value, fn, m, depth + 1)
        return False

    def assigns(self, name: str, fn, before_line: int):
        """Nilai semua assignment sederhana `name = expr` di fungsi (dan fungsi pembungkus) sebelum baris tertentu."""
        out = []
        scopes = [fn]
        m_fn = fn
        # fungsi pembungkus (closure)
        mod = getattr(self, "_cur_mod", None)
        for n in own_nodes(fn) if fn is not None else []:
            if isinstance(n, ast.Assign) and n.lineno <= before_line:
                for t in n.targets:
                    if isinstance(t, ast.Name) and t.id == name:
                        out.append(n.value)
                    elif isinstance(t, ast.Tuple):
                        for i, el in enumerate(t.elts):
                            if isinstance(el, ast.Name) and el.id == name and isinstance(n.value, ast.Tuple) and i < len(n.value.elts):
                                out.append(n.value.elts[i])
            elif isinstance(n, ast.AnnAssign) and n.value is not None and isinstance(n.target, ast.Name) and n.target.id == name and n.lineno <= before_line:
                out.append(n.value)
            elif isinstance(n, ast.NamedExpr) and isinstance(n.target, ast.Name) and n.target.id == name:
                out.append(n.value)
            elif isinstance(n, (ast.With, ast.AsyncWith)):
                for it in n.items:
                    if isinstance(it.optional_vars, ast.Name) and it.optional_vars.id == name:
                        out.append(it.context_expr)
        return out

    def loop_iters(self, name: str, fn):
        """for name in <iter> → daftar iter-expr."""
        out = []
        for n in own_nodes(fn) if fn is not None else []:
            if isinstance(n, (ast.For, ast.AsyncFor)):
                t = n.target
                if isinstance(t, ast.Name) and t.id == name:
                    out.append((n.iter, None))
                elif isinstance(t, ast.Tuple):
                    for i, el in enumerate(t.elts):
                        if isinstance(el, ast.Name) and el.id == name:
                            out.append((n.iter, i))
            elif isinstance(n, ast.comprehension):
                pass
        return out

    # ---------------- nilai string kandidat
    def str_candidates(self, e, fn, m: Mod, depth=0, seen=None) -> tuple[set[str], bool]:
        """Evaluasi ekspresi → (himpunan string, pasti?). pasti=False bila perkiraan/sebagian."""
        seen = seen or set()
        if depth > 5 or e is None:
            return set(), False
        s = const_str(e)
        if s is not None:
            return {s}, True
        if isinstance(e, ast.IfExp):
            a, ca = self.str_candidates(e.body, fn, m, depth + 1, seen)
            b, cb = self.str_candidates(e.orelse, fn, m, depth + 1, seen)
            return a | b, ca and cb
        if isinstance(e, ast.BoolOp):
            res, ok = set(), True
            for v in e.values:
                a, c = self.str_candidates(v, fn, m, depth + 1, seen)
                res |= a
                ok = ok and c
            return res, ok
        if isinstance(e, ast.JoinedStr):
            return {self._fstr_pattern(e)}, False
        if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Add):
            a, ca = self.str_candidates(e.left, fn, m, depth + 1, seen)
            b, cb = self.str_candidates(e.right, fn, m, depth + 1, seen)
            if a and b:
                return {x + y for x in a for y in b}, ca and cb
            return ({x + "<dinamis>" for x in a} | {"<dinamis>" + y for y in b}), False
        if isinstance(e, ast.Name):
            key = (m.rel, id(fn), e.id)
            if key in seen:
                return set(), False
            seen = seen | {key}
            res, ok, found = set(), True, False
            if fn is not None:
                self._cur_mod = m
                for v in self.assigns(e.id, fn, getattr(e, "lineno", 10 ** 9)):
                    found = True
                    a, c = self.str_candidates(v, fn, m, depth + 1, seen)
                    res |= a
                    ok = ok and c
                for it, idx in self.loop_iters(e.id, fn):
                    found = True
                    a, c = self.iter_strs(it, idx, fn, m, depth + 1, seen)
                    res |= a
                    ok = ok and c
                # parameter?
                params = [a.arg for a in fn.args.args + fn.args.kwonlyargs]
                if e.id in params and not found:
                    a, c = self.param_callsites(fn, m, e.id, depth + 1, seen)
                    res |= a
                    return res, False if not c else c
                # fungsi pembungkus
                if not found:
                    outer = m.enclosing_func(fn) if fn is not None else None
                    if outer is not None:
                        return self.str_candidates(e, outer, m, depth + 1, seen)
            if not found and e.id in m.mconst:
                return self.str_candidates(m.mconst[e.id], None, m, depth + 1, seen)
            if not found:
                tm, nm = self.p.resolve_import(m, e.id)
                if tm is not None and nm and nm in tm.mconst:
                    return self.str_candidates(tm.mconst[nm], None, tm, depth + 1, seen)
            return res, ok and found
        if isinstance(e, ast.Subscript):
            # MAP[x]  /  cfg["col"]
            key = const_str(e.slice)
            base = e.value
            if isinstance(base, ast.Dict):
                return self._collect_dict_strs(base, key if key and not isinstance(e.slice, ast.Name) else None), False
            vals = self.dict_values_for(base, key, fn, m, depth + 1)
            if vals is not None:
                return vals, False
            return set(), False
        if isinstance(e, ast.Call):
            nm = call_name(e)
            if nm in ("get",) and isinstance(e.func, ast.Attribute):
                vals = self.dict_values_for(e.func.value, const_str(e.args[0]) if e.args else None, fn, m, depth + 1)
                if vals:
                    return vals, False
            if nm in ("getattr",) and len(e.args) >= 2:
                return self.str_candidates(e.args[1], fn, m, depth + 1, seen)
            if nm in ("str", "lower", "strip") and e.args:
                return self.str_candidates(e.args[0], fn, m, depth + 1, seen)
            # fungsi pembantu yang mengembalikan string/dict-lookup
            for tm, q, how in self.p.resolve_callee(m, e, fn):
                if how == "nama-unik":
                    continue
                tf = tm.funcs[q]
                rs = [n.value for n in own_nodes(tf) if isinstance(n, ast.Return) and n.value is not None]
                res = set()
                for rv in rs:
                    a, c = self.str_candidates(rv, tf, tm, depth + 1, seen)
                    res |= a
                if res:
                    return res, False
        if isinstance(e, ast.Attribute):
            # Modul.KONSTANTA / self.attr
            if isinstance(e.value, ast.Name):
                tm, nm = self.p.resolve_import(m, e.value.id)
                if tm is not None and nm is None and e.attr in tm.mconst:
                    return self.str_candidates(tm.mconst[e.attr], None, tm, depth + 1, seen)
                if e.value.id == "self":
                    cls = m.func_class.get(fn) if fn is not None else None
                    vals = set()
                    if cls:
                        for n in ast.walk(m.classes.get(cls, ast.Module(body=[], type_ignores=[]))):
                            if isinstance(n, ast.Assign):
                                for t in n.targets:
                                    if isinstance(t, ast.Attribute) and t.attr == e.attr and isinstance(t.value, ast.Name) and t.value.id == "self":
                                        a, c = self.str_candidates(n.value, None, m, depth + 1, seen)
                                        vals |= a
                    return vals, False
        return set(), False

    def _fstr_pattern(self, e: ast.JoinedStr) -> str:
        out = []
        for v in e.values:
            if isinstance(v, ast.Constant):
                out.append(str(v.value))
            else:
                out.append("<dinamis>")
        return "".join(out)

    def iter_strs(self, it, idx, fn, m, depth, seen):
        """Nilai string dari iterable literal / konstanta modul (elemen ke-idx bila tuple)."""
        if isinstance(it, ast.Name):
            tgt = None
            if it.id in m.mconst:
                tgt = m.mconst[it.id]
            elif fn is not None:
                av = self.assigns(it.id, fn, 10 ** 9)
                tgt = av[0] if av else None
            if tgt is None:
                tm, nm = self.p.resolve_import(m, it.id)
                if tm is not None and nm in tm.mconst:
                    tgt, m = tm.mconst[nm], tm
            it = tgt
        if it is None:
            return set(), False
        if isinstance(it, ast.Call) and call_name(it) in ("sorted", "list", "tuple", "set", "reversed") and it.args:
            return self.iter_strs(it.args[0], idx, fn, m, depth, seen)
        if isinstance(it, ast.Call) and isinstance(it.func, ast.Attribute) and it.func.attr in ("items", "keys", "values"):
            d = it.func.value
            if isinstance(d, ast.Name) and d.id in m.mconst:
                d = m.mconst[d.id]
            if isinstance(d, ast.Dict):
                res = set()
                if it.func.attr == "keys" or (it.func.attr == "items" and idx == 0):
                    for k in d.keys:
                        if const_str(k):
                            res.add(const_str(k))
                else:
                    for v in d.values:
                        if const_str(v):
                            res.add(const_str(v))
                return res, False
            return set(), False
        if isinstance(it, ast.Dict):
            return {const_str(k) for k in it.keys if const_str(k)}, True
        if isinstance(it, (ast.Tuple, ast.List, ast.Set)):
            res, ok = set(), True
            for el in it.elts:
                tgt = el
                if idx is not None and isinstance(el, (ast.Tuple, ast.List)) and idx < len(el.elts):
                    tgt = el.elts[idx]
                s = const_str(tgt)
                if s is not None:
                    res.add(s)
                else:
                    ok = False
            return res, ok
        return set(), False

    def dict_values_for(self, base, key, fn, m: Mod, depth):
        """base[key] atau base.get(key) → kumpulan nilai string perkiraan dari dict literal modul-level."""
        d = None
        if isinstance(base, ast.Name):
            if base.id in m.mconst:
                d = m.mconst[base.id]
            else:
                tm, nm = self.p.resolve_import(m, base.id)
                if tm is not None and nm in tm.mconst:
                    d, m = tm.mconst[nm], tm
            if d is None and fn is not None:
                av = self.assigns(base.id, fn, 10 ** 9)
                for v in av:
                    # cfg = TABLE[entity]  → semua nilai tabel
                    if isinstance(v, ast.Subscript) or (isinstance(v, ast.Call) and call_name(v) == "get"):
                        tb = v.value if isinstance(v, ast.Subscript) else v.func.value
                        if isinstance(tb, ast.Name) and tb.id in m.mconst:
                            dd = m.mconst[tb.id]
                            return self._collect_dict_strs(dd, key)
                for it, idx in self.loop_iters(base.id, fn):
                    if isinstance(it, ast.Name) and it.id in m.mconst:
                        return self._collect_dict_strs(m.mconst[it.id], key)
                    return self._collect_dict_strs(it, key)
        elif isinstance(base, ast.Subscript):
            return self.dict_values_for(base.value, key, fn, m, depth)
        if d is None:
            return None
        return self._collect_dict_strs(d, key)

    def _collect_dict_strs(self, d, key):
        res = set()

        def rec(x):
            if isinstance(x, ast.Dict):
                for k, v in zip(x.keys, x.values):
                    if key is not None and const_str(k) == key and const_str(v):
                        res.add(const_str(v))
                    elif key is None and const_str(v):
                        res.add(const_str(v))
                    if isinstance(v, (ast.Dict, ast.Tuple, ast.List)):
                        rec(v)
            elif isinstance(x, (ast.Tuple, ast.List)):
                for el in x.elts:
                    if key is None and const_str(el):
                        res.add(const_str(el))
                    else:
                        rec(el)
        rec(d)
        return res

    def _targets(self, cm, call, fm, fn) -> bool:
        """Apakah call-site ini sungguh memanggil fn (bukan fungsi lain/stdlib dengan nama sama, mis. re.search)?"""
        enc = cm.enclosing_func(call)
        try:
            for tm, q, how in self.p.resolve_callee(cm, call, enc):
                if tm is fm and tm.funcs[q] is fn:
                    return True
        except Exception:
            return False
        return False

    def param_callsites(self, fn, m: Mod, pname: str, depth, seen):
        """Parameter fungsi → nilai dari semua call-site (konstanta saja)."""
        if depth > 4:
            return set(), False
        names = [a.arg for a in fn.args.posonlyargs + fn.args.args]
        if pname not in names:
            names_kw = [a.arg for a in fn.args.kwonlyargs]
            pos = None
        else:
            pos = names.index(pname)
        is_method = names and names[0] in ("self", "cls")
        res, allc = set(), True
        sites = self.p.calls_by_name.get(fn.name, [])
        for cm, call in sites:
            if not self._targets(cm, call, m, fn):
                continue
            val = None
            for kw in call.keywords:
                if kw.arg == pname:
                    val = kw.value
            if val is None and pos is not None:
                ip = pos - 1 if (is_method and isinstance(call.func, ast.Attribute)) else pos
                if 0 <= ip < len(call.args):
                    val = call.args[ip]
            if val is None:
                continue
            cfn = cm.enclosing_func(call)
            a, c = self.str_candidates(val, cfn, cm, depth + 1, seen)
            res |= a
            allc = allc and c
        return res, allc and bool(res)

    # ---------------- koleksi
    def coll_of(self, expr, fn, m: Mod, depth=0) -> tuple[set[str], bool, str]:
        """expr yang diharapkan koleksi → (nama koleksi, pasti?, catatan)."""
        if depth > 5 or expr is None:
            return set(), False, "tak-terselesaikan"
        e = expr
        if isinstance(e, ast.Await):
            e = e.value
        if isinstance(e, ast.Attribute):
            if self.is_db(e.value, fn, m) and e.attr not in NOT_COLL:
                return {e.attr}, True, "atribut"
            # self.col / repo.col
            if e.attr == "col" and isinstance(e.value, ast.Name):
                return set(), False, f"repo:{e.value.id}"
            if e.attr in ("collection",) and isinstance(e.value, ast.Name):
                return set(), False, f"koleksi-objek:{e.value.id}"
            return set(), False, f"atribut:{m.src_of(e, 60)}"
        if isinstance(e, ast.Subscript):
            if self.is_db(e.value, fn, m):
                cands, ok = self.str_candidates(e.slice, fn, m)
                if cands:
                    return cands, ok, "subscript" if ok else "subscript-dinamis"
                return set(), False, f"subscript-dinamis:{m.src_of(e.slice, 60)}"
            return set(), False, f"subscript:{m.src_of(e, 60)}"
        if isinstance(e, ast.Call):
            nm = call_name(e)
            if nm == "getattr" and len(e.args) >= 2 and self.is_db(e.args[0], fn, m):
                cands, ok = self.str_candidates(e.args[1], fn, m)
                return cands, False, "getattr-dinamis"
            if nm in ("get_collection",) and e.args and (not isinstance(e.func, ast.Attribute) or self.is_db(e.func.value, fn, m)):
                cands, ok = self.str_candidates(e.args[0], fn, m)
                return cands, ok, "get_collection"
            # fungsi pembantu yang mengembalikan koleksi
            for tm, q, how in self.p.resolve_callee(m, e, fn):
                tf = tm.funcs[q]
                rs = [n.value for n in own_nodes(tf) if isinstance(n, ast.Return) and n.value is not None]
                res, allok = set(), True
                for r in rs:
                    a, ok, note = self.coll_of(r, tf, tm, depth + 1)
                    res |= a
                    allok = allok and ok
                if res:
                    return res, allok, f"fungsi-pembantu:{q}"
            return set(), False, f"panggilan:{m.src_of(e, 60)}"
        if isinstance(e, ast.IfExp):
            a, ca, na = self.coll_of(e.body, fn, m, depth + 1)
            b, cb, nb = self.coll_of(e.orelse, fn, m, depth + 1)
            return a | b, ca and cb, "kondisional"
        if isinstance(e, ast.Name):
            res, ok, notes = set(), True, []
            if fn is not None:
                self._cur_mod = m
                avs = self.assigns(e.id, fn, getattr(e, "lineno", 10 ** 9))
                for v in avs:
                    a, c, nn = self.coll_of(v, fn, m, depth + 1)
                    res |= a
                    ok = ok and c
                    notes.append(nn)
                for it, idx in self.loop_iters(e.id, fn):
                    # for coll in (db.a, db.b)
                    if isinstance(it, (ast.Tuple, ast.List)):
                        for el in it.elts:
                            tgt = el.elts[idx] if idx is not None and isinstance(el, ast.Tuple) and idx < len(el.elts) else el
                            a, c, nn = self.coll_of(tgt, fn, m, depth + 1)
                            res |= a
                            ok = ok and c
                    notes.append("loop")
                params = [a.arg for a in fn.args.args + fn.args.kwonlyargs]
                if not avs and e.id in params:
                    # koleksi sebagai parameter (objek koleksi atau nama string)
                    a, c = self.param_callsites_coll(fn, m, e.id, depth + 1)
                    return a, False, "parameter-koleksi"
                if not avs and not res:
                    outer = m.enclosing_func(fn)
                    if outer is not None:
                        return self.coll_of(e, outer, m, depth + 1)
            if res:
                return res, ok, "alias:" + ",".join(sorted(set(notes)))
            if e.id in m.mconst:
                return self.coll_of(m.mconst[e.id], None, m, depth + 1)
            return set(), False, f"nama:{e.id}"
        return set(), False, "tak-terselesaikan"

    def param_callsites_coll(self, fn, m, pname, depth):
        names = [a.arg for a in fn.args.posonlyargs + fn.args.args]
        pos = names.index(pname) if pname in names else None
        is_method = names and names[0] in ("self", "cls")
        res, allc = set(), True
        for cm, call in self.p.calls_by_name.get(fn.name, []):
            if not self._targets(cm, call, m, fn):
                continue
            val = None
            for kw in call.keywords:
                if kw.arg == pname:
                    val = kw.value
            if val is None and pos is not None:
                ip = pos - 1 if (is_method and isinstance(call.func, ast.Attribute)) else pos
                if 0 <= ip < len(call.args):
                    val = call.args[ip]
            if val is None:
                continue
            cfn = cm.enclosing_func(call)
            a, ok, _ = self.coll_of(val, cfn, cm, depth + 1)
            if not a:
                s, ok2 = self.str_candidates(val, cfn, cm, depth + 1)
                a, ok = s, ok2
            res |= a
            allc = allc and ok
        return res, allc

    # ---------------- dict
    def trace_dict(self, e, fn, m: Mod, before: int, depth=0, seen=None) -> dict:
        """Hasil: {keys:[...], kv:{key:[expr...]}, complete:bool, model:set, notes:[]}"""
        r = {"keys": [], "kv": defaultdict(list), "complete": True, "model": set(), "notes": [], "from_model": False}
        self._td(e, fn, m, before, depth, seen or set(), r)
        r["keys"] = list(dict.fromkeys(r["keys"]))
        return r

    def _addkey(self, r, k, v):
        r["keys"].append(k)
        r["kv"][k].append(v)

    def _td(self, e, fn, m, before, depth, seen, r):
        if e is None or depth > 6:
            r["complete"] = False
            return
        if isinstance(e, ast.Await):
            e = e.value
        if isinstance(e, ast.Dict):
            for k, v in zip(e.keys, e.values):
                if k is None:
                    r["notes"].append("spread:" + m.src_of(v, 40))
                    self._td(v, fn, m, before, depth + 1, seen, r)
                else:
                    ks = const_str(k)
                    if ks is None:
                        kc, ok = self.str_candidates(k, fn, m)
                        if kc:
                            for x in kc:
                                self._addkey(r, x, v)
                            if not ok:
                                r["complete"] = False
                        else:
                            r["complete"] = False
                            r["notes"].append("kunci-dinamis:" + m.src_of(k, 40))
                    else:
                        self._addkey(r, ks, v)
            return
        if isinstance(e, ast.Name):
            key = (id(fn), e.id)
            if key in seen:
                return
            seen = seen | {key}
            found = False
            if fn is not None:
                params = {a.arg: a for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs}
                for v in self.assigns(e.id, fn, before):
                    found = True
                    self._td(v, fn, m, before, depth + 1, seen, r)
                # mutasi: x["k"] = v ; x.update({...}) ; x.setdefault(k, v) ; x |= {...}
                for n in own_nodes(fn):
                    if getattr(n, "lineno", 0) > before:
                        continue
                    if isinstance(n, (ast.Assign, ast.AugAssign)):
                        tgts = n.targets if isinstance(n, ast.Assign) else [n.target]
                        for t in tgts:
                            if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and t.value.id == e.id:
                                ks = const_str(t.slice)
                                if ks:
                                    self._addkey(r, ks, n.value)
                                    found = True
                                else:
                                    kc, ok = self.str_candidates(t.slice, fn, m)
                                    if kc:
                                        for x in kc:
                                            self._addkey(r, x, n.value)
                                        found = True
                                        r["complete"] = r["complete"] and ok
                                    else:
                                        r["notes"].append("kunci-dinamis:" + m.src_of(t.slice, 40))
                                        r["complete"] = False
                            elif isinstance(n, ast.AugAssign) and isinstance(t, ast.Name) and t.id == e.id and isinstance(n.op, ast.BitOr):
                                self._td(n.value, fn, m, before, depth + 1, seen, r)
                    elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and n.func.value.id == e.id:
                        if n.func.attr == "update" and n.args:
                            self._td(n.args[0], fn, m, before, depth + 1, seen, r)
                            for kw in n.keywords:
                                if kw.arg:
                                    self._addkey(r, kw.arg, kw.value)
                        elif n.func.attr == "update" and n.keywords:
                            for kw in n.keywords:
                                if kw.arg:
                                    self._addkey(r, kw.arg, kw.value)
                        elif n.func.attr == "setdefault" and n.args and const_str(n.args[0]):
                            self._addkey(r, const_str(n.args[0]), n.args[1] if len(n.args) > 1 else ast.Constant(None))
                        elif n.func.attr == "pop":
                            r["notes"].append("pop")
                if not found and e.id in params:
                    ann = params[e.id].annotation
                    an = ast.unparse(ann) if ann is not None else ""
                    mm = re.findall(r"[A-Z][A-Za-z0-9_]+", an)
                    mf = None
                    for cn in mm:
                        if cn in self.p.models:
                            mf = cn
                            break
                    if mf:
                        r["model"].add(mf)
                        r["from_model"] = True
                        for fld in (self.p.model_fields(mf) or {}):
                            self._addkey(r, fld, ast.Constant("<model-default>"))
                        r["notes"].append(f"param-model:{mf}")
                    else:
                        r["complete"] = False
                        r["notes"].append(f"param:{e.id}")
                    return
                if not found:
                    outer = m.enclosing_func(fn)
                    if outer is not None:
                        self._td(e, outer, m, fn.lineno, depth + 1, seen, r)
                        return
            if not found:
                if e.id in m.mconst:
                    self._td(m.mconst[e.id], None, m, before, depth + 1, seen, r)
                else:
                    r["complete"] = False
                    r["notes"].append(f"nama-tak-ditemukan:{e.id}")
            return
        if isinstance(e, ast.Call):
            nm = call_name(e)
            if nm in ("model_dump", "dict", "model_dump_json") and isinstance(e.func, ast.Attribute):
                r["from_model"] = True
                base = e.func.value
                mn = self.model_of(base, fn, m, before)
                if mn:
                    r["model"].add(mn)
                    flds = self.p.model_fields(mn) or {}
                    excl = set()
                    for kw in e.keywords:
                        if kw.arg == "exclude" and isinstance(kw.value, (ast.Set, ast.List, ast.Tuple)):
                            excl = {const_str(x) for x in kw.value.elts}
                    for fld in flds:
                        if fld not in excl:
                            self._addkey(r, fld, ast.Constant("<model-default>"))
                    r["notes"].append(f"model-dump:{mn}")
                else:
                    r["complete"] = False
                    r["notes"].append("model-dump:kelas-tak-diketahui:" + m.src_of(base, 40))
                return
            if nm == "dict" and isinstance(e.func, ast.Name):
                for a in e.args:
                    self._td(a, fn, m, before, depth + 1, seen, r)
                for kw in e.keywords:
                    if kw.arg:
                        self._addkey(r, kw.arg, kw.value)
                    else:
                        self._td(kw.value, fn, m, before, depth + 1, seen, r)
                return
            if nm in ("copy", "deepcopy", "jsonable_encoder", "dict_without", "sanitize") and (e.args or isinstance(e.func, ast.Attribute)):
                tgt = e.args[0] if e.args else e.func.value
                self._td(tgt, fn, m, before, depth + 1, seen, r)
                return
            if nm in self.p.models and isinstance(e.func, (ast.Name, ast.Attribute)):
                r["from_model"] = True
                r["model"].add(nm)
                for fld in (self.p.model_fields(nm) or {}):
                    self._addkey(r, fld, ast.Constant("<model-default>"))
                return
            # fungsi pembantu yang mengembalikan dict (1 tingkat)
            if depth < 3:
                for tm, q, how in self.p.resolve_callee(m, e, fn):
                    tf = tm.funcs[q]
                    rs = [n.value for n in own_nodes(tf) if isinstance(n, ast.Return) and n.value is not None]
                    if rs and len(rs) <= 4 and how != "nama-unik":
                        r["notes"].append(f"dict-dari-fungsi:{q}")
                        for rv in rs:
                            self._td(rv, tf, tm, 10 ** 9, depth + 2, seen, r)
                        return
            r["complete"] = False
            r["notes"].append("panggilan:" + m.src_of(e, 60))
            return
        if isinstance(e, ast.IfExp):
            self._td(e.body, fn, m, before, depth + 1, seen, r)
            self._td(e.orelse, fn, m, before, depth + 1, seen, r)
            return
        if isinstance(e, ast.BoolOp):
            for v in e.values:
                self._td(v, fn, m, before, depth + 1, seen, r)
            return
        if isinstance(e, ast.BinOp) and isinstance(e.op, ast.BitOr):
            self._td(e.left, fn, m, before, depth + 1, seen, r)
            self._td(e.right, fn, m, before, depth + 1, seen, r)
            return
        if isinstance(e, ast.Subscript) or isinstance(e, ast.Attribute):
            r["complete"] = False
            r["notes"].append("ekspresi:" + m.src_of(e, 60))
            return
        r["complete"] = False
        r["notes"].append(type(e).__name__ + ":" + m.src_of(e, 50))

    def model_of(self, base, fn, m, before) -> str | None:
        """Ekspresi yang di-.model_dump() → nama kelas model."""
        if isinstance(base, ast.Call):
            nm = call_name(base)
            if nm in self.p.models:
                return nm
            if nm in ("model_validate", "model_construct", "parse_obj") and isinstance(base.func, ast.Attribute):
                return self.model_of(base.func.value, fn, m, before)
        if isinstance(base, ast.Name):
            if base.id in self.p.models:
                return base.id
            if fn is not None:
                for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs:
                    if a.arg == base.id and a.annotation is not None:
                        for cn in re.findall(r"[A-Z][A-Za-z0-9_]+", ast.unparse(a.annotation)):
                            if cn in self.p.models:
                                return cn
                for v in self.assigns(base.id, fn, before):
                    mn = self.model_of(v, fn, m, before)
                    if mn:
                        return mn
        if isinstance(base, ast.Attribute):
            # body.model_dump() dengan body param; payload.item.model_dump()
            return self.model_of(ast.Name(id=getattr(base.value, "id", "?")), fn, m, before) if isinstance(base.value, ast.Name) else None
        return None

    def trace_list_docs(self, e, fn, m, before, depth=0) -> list[dict]:
        """insert_many/bulk: list dokumen → daftar hasil trace_dict per elemen."""
        res = []
        if isinstance(e, ast.Await):
            e = e.value
        if isinstance(e, (ast.List, ast.Tuple)):
            for el in e.elts:
                res.append(self.trace_dict(el, fn, m, before, depth + 1))
        elif isinstance(e, (ast.ListComp, ast.GeneratorExp)):
            res.append(self.trace_dict(e.elt, fn, m, before, depth + 1))
        elif isinstance(e, ast.Name) and fn is not None:
            for v in self.assigns(e.id, fn, before):
                res += self.trace_list_docs(v, fn, m, before, depth + 1)
            for n in own_nodes(fn):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and n.func.value.id == e.id and n.func.attr in ("append", "insert", "extend") and getattr(n, "lineno", 0) <= before:
                    for a in n.args:
                        if n.func.attr == "extend":
                            res += self.trace_list_docs(a, fn, m, before, depth + 1)
                        else:
                            res.append(self.trace_dict(a, fn, m, before, depth + 1))
        if not res:
            res.append({"keys": [], "kv": {}, "complete": False, "model": set(), "notes": ["lista-dokumen-tak-terbaca:" + m.src_of(e, 50)], "from_model": False})
        return res


def expr_names(e) -> set[str]:
    """Semua Name.id / Attribute.attr / nama fungsi yang muncul di ekspresi."""
    out = set()
    for n in ast.walk(e):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
    return out


def jdump(obj, path):
    import json
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, default=lambda o: sorted(o) if isinstance(o, set) else repr(o))
