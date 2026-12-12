"""R6 — Matriks otorisasi OTOMATIS untuk SETIAP route (HEAD e89753d). In-process, DB `audit_r6` (mongomock), tanpa jaringan.

Jalankan:  python3 scripts/audit_data/authz/authz_matrix.py   (≈ beberapa menit; butuh inventaris/routes.json di AUDIT_WORK_DIR)
Keluaran:  $AUDIT_WORK_DIR/authz/authz_matrix.json, authz_matrix.csv

Fase 1 (GATE, semua 873 route): anon + pengguna tanpa-izin dengan id fiktif. Dependensi auth/izin FastAPI dievaluasi sebelum
        validasi body & handler, jadi hasil seharusnya 401 (anon) / 403 (tanpa izin) — tidak perlu id nyata.
Fase 2 (LINGKUP, route ber-path-param): cari id nyata dari koleksi terkait (milik outlet LAIN dari CFS / pemilik lain)
        dengan admin; lalu panggil dengan tiap token. 2xx + id di luar lingkup token = BOCOR/UBAH LINTAS LINGKUP.
        Setelah panggilan tulis, koleksi yang berubah dipulihkan dari baseline (DB tetap bersih).
"""
import asyncio, copy, csv, json, os, re, socket, sys, time, uuid, collections, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "harness"))
from auditpaths import WORK, work  # noqa: E402

# --- jaring pengaman: tidak ada koneksi keluar ---
for _k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_k, None)
_orig_connect = socket.socket.connect
def _guard(self, addr):
    if self.family == socket.AF_UNIX or (isinstance(addr, tuple) and str(addr[0]) in ("127.0.0.1", "::1", "localhost")):
        return _orig_connect(self, addr)
    raise OSError("audit: koneksi keluar diblokir")
socket.socket.connect = _guard
_orig_gai = socket.getaddrinfo
def _gai(host, *a, **k):
    if str(host) in ("localhost", "127.0.0.1", "::1", "audit.local"):
        return _orig_gai("127.0.0.1" if host == "audit.local" else host, *a, **k)
    raise socket.gaierror("audit: DNS diblokir")
socket.getaddrinfo = _gai

from boot import App  # noqa: E402

ROUTES = json.load(open(WORK / "inventaris" / "routes.json"))["routes"]   # hasil inventaris/run_all.sh
OUT = work("authz")
TOKENS = ["anon", "noperm", "staff_cfs", "cfs.manager", "cfs.area", "hr.officer", "procurement", "proc_cfs", "fin_cfs", "hr_cfs", "inv_cfs"]
PER_CALL_TIMEOUT = 25
LIT = {"period": "2026-06", "month": "2026-06", "year": "2026", "date": "2026-06-01"}
SCOPE_OUTLET_KEYS = re.compile(r"(^|_)outlet_ids?$|^store_id$")
OWNER_KEYS = ("user_id", "employee_id", "created_by", "customer_id", "member_id", "requested_by", "owner_id")

DIRTY = set()


def patch_dirty():
    import mongomock.collection as mc
    for name in ("insert_one", "insert_many", "update_one", "update_many", "replace_one", "delete_one", "delete_many",
                 "find_one_and_update", "find_one_and_replace", "find_one_and_delete", "bulk_write", "drop"):
        f = getattr(mc.Collection, name, None)
        if f is None or getattr(f, "_r6", 0):
            continue
        def mk(fn):
            def w(self, *a, **k):
                DIRTY.add(self.name)
                return fn(self, *a, **k)
            w._r6 = 1
            return w
        setattr(mc.Collection, name, mk(f))


def snap_db(sync):
    return {n: copy.deepcopy(sync[n]._store._documents) for n in sync.list_collection_names()}


def restore(sync, snap):
    for n in list(DIRTY):
        if n in snap:
            sync[n]._store._documents = copy.deepcopy(snap[n])
        else:
            sync[n]._store._documents = type(next(iter(snap.values())))()
    DIRTY.clear()


# ---------- sintesis nilai dari OpenAPI ----------
def resolve(sc, comps, depth=0):
    if not isinstance(sc, dict):
        return {}
    if "$ref" in sc:
        return resolve(comps.get(sc["$ref"].split("/")[-1], {}), comps, depth + 1)
    for k in ("allOf",):
        if k in sc:
            m = {}
            for s in sc[k]:
                r = resolve(s, comps, depth + 1)
                m.update({kk: vv for kk, vv in r.items() if kk != "properties"})
                m.setdefault("properties", {}).update(r.get("properties", {}))
                m["required"] = list(set(m.get("required", [])) | set(r.get("required", [])))
            return m
    for k in ("anyOf", "oneOf"):
        if k in sc:
            opts = [s for s in sc[k] if s.get("type") != "null"] or sc[k]
            return resolve(opts[0], comps, depth + 1)
    return sc


def synth(sc, comps, name="", depth=0):
    if depth > 4:
        return None
    sc = resolve(sc, comps)
    if "default" in sc and sc["default"] is not None:
        return sc["default"]
    if "enum" in sc:
        return sc["enum"][0]
    t = sc.get("type")
    n = (name or "").lower()
    if t == "object" or "properties" in sc:
        req = sc.get("required", [])
        return {k: synth(v, comps, k, depth + 1) for k, v in sc.get("properties", {}).items() if k in req}
    if t == "array":
        return []
    if t == "integer":
        return max(sc.get("minimum", 1), 1) if "minimum" in sc or "exclusiveMinimum" not in sc else int(sc["exclusiveMinimum"]) + 1
    if t == "number":
        return float(sc.get("minimum", 1) or 1) if "exclusiveMinimum" not in sc else float(sc["exclusiveMinimum"]) + 1
    if t == "boolean":
        return True
    if t == "string":
        f = sc.get("format")
        if f == "date" or "date" in n:
            return "2026-06-01"
        if f == "date-time":
            return "2026-06-01T08:00:00+07:00"
        if "email" in n:
            return "audit@example.invalid"
        if "period" in n or "month" in n:
            return "2026-06"
        if "time" in n:
            return "08:00"
        s = "x" * max(sc.get("minLength", 1), 1)
        return s
    return "x"


def build_op(app_openapi):
    comps = app_openapi.get("components", {}).get("schemas", {})
    ops = {}
    for path, item in app_openapi["paths"].items():
        for m, op in item.items():
            if m.upper() not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                continue
            body = None
            mp = False
            rb = op.get("requestBody")
            if rb:
                content = rb.get("content", {})
                if "application/json" in content:
                    body = synth(content["application/json"].get("schema", {}), comps)
                elif content:
                    mp = True
            q = {}
            for p in op.get("parameters", []):
                if p.get("in") == "query" and p.get("required"):
                    q[p["name"]] = LIT.get(p["name"], synth(p.get("schema", {}), comps, p["name"]))
            ops[(m.upper(), path)] = {"body": body, "multipart": mp, "query": q}
    return ops


# ---------- peta koleksi ----------
def norm(s):
    s = re.sub(r"(_id|id)$", "", s.lower()).strip("_")
    return re.sub(r"ies$", "y", re.sub(r"s$", "", s))


ABBR = {"prs": "purchase_requests", "pos": "purchase_orders", "grs": "goods_receipts", "gr": "goods_receipts",
        "pr": "purchase_requests", "po": "purchase_orders", "je": "journal_entries", "journals": "journal_entries",
        "adjustments": "stock_adjustments", "opname": "stock_opname", "payments": "ap_payments", "payment": "ap_payments",
        "leaves": "leave_requests", "leave": "leave_requests", "reimbursements": "reimbursements", "overtime": "overtime_requests"}


def toks(s):
    out = set()
    for t in re.split(r"[^a-z0-9]+", s.lower()):
        if len(t) > 1 and t not in ("api", "id", "by", "get", "list", "all"):
            out.add(re.sub(r"ies$", "y", re.sub(r"(?<!s)s$", "", t)))
    return out


def candidates(route, param, coll_names):
    """Koleksi kandidat untuk path param: byid_koleksi dulu, lalu skor kemiripan token path/param vs nama koleksi."""
    out = []
    if len(route["path_params"]) == 1:
        out += [c for c in route.get("byid_koleksi", []) if c in coll_names]
    segs = route["path"].split("/")
    prev = ""
    for i, sg in enumerate(segs):
        if sg.startswith("{" + param):
            prev = segs[i - 1] if i else ""
    for a in (prev, norm(param)):
        t = ABBR.get(a.lower())
        if t and t in coll_names and t not in out:
            out.append(t)
    want = toks(prev) | (toks(param) - {"id"})
    other = toks(" ".join(x for x in segs if not x.startswith("{") and x != prev))
    scored = []
    for c in coll_names:
        ct = toks(c)
        sc = 3 * len(ct & want) + len(ct & other) * 0.5
        if ct & want and sc > 0:
            scored.append((-sc, len(c), c))
    for _, _, c in sorted(scored):
        if c not in out:
            out.append(c)
    for c in route.get("byid_koleksi", []):
        if c in coll_names and c not in out:
            out.append(c)
    return out


def doc_scope(doc):
    outs, brands, owners = set(), set(), set()
    for k, v in doc.items():
        if SCOPE_OUTLET_KEYS.search(k) or k.endswith("outlet_id"):
            if isinstance(v, str):
                outs.add(v)
            elif isinstance(v, list):
                outs.update(x for x in v if isinstance(x, str))
        elif k in ("brand_id", "brand_ids"):
            if isinstance(v, str):
                brands.add(v)
            elif isinstance(v, list):
                brands.update(x for x in v if isinstance(x, str))
        elif k in OWNER_KEYS and isinstance(v, str):
            owners.add(v)
    return outs, brands, owners


def classify(status, row):
    return status


async def main():
    t0 = time.time()
    env = {"RATE_LIMIT_LOGIN": "100000", "RATE_LIMIT_API": "1000000", "RATE_LIMIT_BYPASS_LOOPBACK": "true"}
    async with App(db_name="audit_r6", seed="snapshot", yield_ops=False, env=env) as app:
        sync = app.sync
        from core.security import hash_password
        from boot import _demo_pw
        patch_dirty()
        users = {u["email"]: u for u in sync.users.find({})}
        roles = {r["name"]: r for r in sync.roles.find({})}
        cfs = users["cfs.manager@fnbgroup.id"]
        cfs_outlet = cfs["outlet_ids"][0]
        now = users["admin@fnbgroup.id"]["created_at"]
        pw = hash_password(_demo_pw())

        def mkuser(email, role_names, outlet_ids, brand_ids):
            u = {k: v for k, v in cfs.items() if k != "_id"}
            u.update(id=str(uuid.uuid4()), email=email, full_name=email.split("@")[0], role_ids=[roles[r]["id"] for r in role_names],
                     outlet_ids=outlet_ids, brand_ids=brand_ids, password_hash=pw, status="active", failed_login_count=0,
                     locked_until=None, mfa_enabled=False)
            sync.users.insert_one(u)
            return u
        noperm = mkuser("audit.noperm@fnbgroup.id", [], cfs["outlet_ids"], cfs["brand_ids"])
        staff = mkuser("audit.staff@fnbgroup.id", ["Outlet Staff"], cfs["outlet_ids"], cfs["brand_ids"])
        proc_cfs = mkuser("audit.proc.cfs@fnbgroup.id", ["Procurement Manager"], cfs["outlet_ids"], cfs["brand_ids"])
        fin_cfs = mkuser("audit.fin.cfs@fnbgroup.id", ["Finance Manager"], cfs["outlet_ids"], cfs["brand_ids"])
        hr_cfs = mkuser("audit.hr.cfs@fnbgroup.id", ["HR Manager"], cfs["outlet_ids"], cfs["brand_ids"])
        inv_cfs = mkuser("audit.inv.cfs@fnbgroup.id", ["Inventory Manager"], cfs["outlet_ids"], cfs["brand_ids"])
        emp = sync.employees.find_one({"outlet_id": cfs_outlet})
        sync.employees.update_one({"id": emp["id"]}, {"$set": {"user_id": staff["id"]}})

        clients = {"anon": await app.client()}
        for tk, em in [("noperm", noperm["email"]), ("staff_cfs", staff["email"]), ("cfs.manager", "cfs.manager@fnbgroup.id"),
                       ("cfs.area", "cfs.area@fnbgroup.id"), ("hr.officer", "hr.officer@fnbgroup.id"),
                       ("procurement", "procurement@fnbgroup.id"), ("proc_cfs", proc_cfs["email"]), ("fin_cfs", fin_cfs["email"]),
                       ("hr_cfs", hr_cfs["email"]), ("inv_cfs", inv_cfs["email"]), ("admin", "admin@fnbgroup.id")]:
            clients[tk] = await app.client(em)
        tuser = {"anon": None, "noperm": noperm, "staff_cfs": staff, "cfs.manager": cfs, "cfs.area": users["cfs.area@fnbgroup.id"],
                 "hr.officer": users["hr.officer@fnbgroup.id"], "procurement": users["procurement@fnbgroup.id"],
                 "proc_cfs": proc_cfs, "fin_cfs": fin_cfs, "hr_cfs": hr_cfs, "inv_cfs": inv_cfs,
                 "admin": users["admin@fnbgroup.id"]}
        tperms = {}
        for tk, u in tuser.items():
            if u is None:
                tperms[tk] = set()
                continue
            ps = set()
            for rid in u["role_ids"]:
                r = sync.roles.find_one({"id": rid})
                ps.update(r.get("permissions", []))
            tperms[tk] = ps
        base = snap_db(sync)
        DIRTY.clear()
        base_cookies = {tk: dict(c.cookies) for tk, c in clients.items()}
        coll_names = set(base.keys())
        ids_by_coll = {c: [d for d in base[c].values() if isinstance(d, dict) and isinstance(d.get("id"), str)] for c in base}
        openapi_ops = build_op(app.server.app.openapi())
        print("siap", round(time.time() - t0, 1), "s;", len(ROUTES), "route;", len(openapi_ops), "op openapi", flush=True)

        async def call(tk, method, url, body=None, query=None, mp=False):
            c = clients[tk]
            c.cookies.clear()
            for _k, _v in base_cookies[tk].items():
                c.cookies.set(_k, _v, domain="audit.local", path="/")
            kw = {}
            if query:
                kw["params"] = query
            try:
                if mp:
                    kw["files"] = {"file": ("a.txt", b"x", "text/plain")}
                elif method in ("POST", "PUT", "PATCH"):
                    kw["json"] = body if body is not None else {}
                r = await asyncio.wait_for(c.request(method, url, **kw), PER_CALL_TIMEOUT)
                try:
                    j = r.json()
                except Exception:
                    j = None
                msg = ""
                if isinstance(j, dict):
                    msg = str(j.get("detail") or j.get("error") or j.get("message") or ((j.get("errors") or [{}])[0] or {}).get("message") or "")[:140]
                return r.status_code, msg, len(r.content), j
            except asyncio.TimeoutError:
                return 0, "timeout", 0, None
            except Exception as e:  # noqa: BLE001
                return -1, f"{type(e).__name__}: {str(e)[:100]}", 0, None

        def url_for(route, values):
            u = route["path"]
            for p, v in values.items():
                u = re.sub(r"\{" + re.escape(p) + r"(:path)?\}", str(v), u)
            return u

        def has_perm(tk, route):
            if route["auth"] == "publik":
                return True
            if tk == "anon":
                return False
            ps = tperms[tk]
            if "*" in ps:
                return True
            if route["auth"] in ("login-saja", "pelanggan-loyalty"):
                return True
            iz = route.get("izin") or []
            if route["auth"] == "peran":
                return False
            if not iz:
                return True
            return any(p in ps for p in iz) if route.get("izin_mode") == "salah-satu" else all(p in ps for p in iz)

        # ---------------- Fase 0: BOOTSTRAP data lewat API produsen (admin) untuk koleksi yang kosong di snapshot ----------------
        rst_out = next(o for o in users["rst.manager@fnbgroup.id"]["outlet_ids"])
        rst_brand = users["rst.manager@fnbgroup.id"]["brand_ids"][0]
        SKIP_B = re.compile(r"login|logout|password|restore|wipe|import|backup|scheduler|/ai/|whatsapp|/wa/|send|webhook|telegram|delete|reset|mfa|token|refresh|switch|impersonate|purge|seed")
        boot_log = {"percobaan": 0, "berhasil": 0, "koleksi_baru": collections.Counter()}
        sources = {}
        for r in ROUTES:
            if "POST" not in r["metode"] or r["path_params"] or SKIP_B.search(r["path"]):
                continue
            op = openapi_ops.get(("POST", r["path"]), {})
            if op.get("multipart"):
                continue
            boot_log["percobaan"] += 1
            st, msg, ln, j = await call("admin", "POST", r["path"], op.get("body"), op.get("query"), False)
            newdocs = {}
            if st in (200, 201, 202):
                boot_log["berhasil"] += 1
                for cn in list(DIRTY):
                    cur = sync[cn]._store._documents
                    nd = {k: v for k, v in cur.items() if k not in base.get(cn, {})}
                    if nd and cn not in ("audit_log", "log_entries", "notifications", "sessions", "auth_sessions", "login_history"):
                        newdocs[cn] = nd
            restore(sync, base)
            for cn, nd in newdocs.items():
                for k, v in nd.items():
                    v = copy.deepcopy(v)
                    if "outlet_id" in v:
                        v["outlet_id"] = rst_out
                    if "brand_id" in v and v.get("brand_id"):
                        v["brand_id"] = rst_brand
                    base.setdefault(cn, type(next(iter(base.values())))())[k] = v
                    sync[cn]._store._documents[k] = copy.deepcopy(v)
                    ids_by_coll.setdefault(cn, []).append(v) if isinstance(v.get("id"), str) else None
                    sources.setdefault((cn, v.get("id")), "api-bootstrap")
                boot_log["koleksi_baru"][cn] += len(nd)
        DIRTY.clear()
        coll_names |= set(base.keys())
        print("bootstrap", boot_log["percobaan"], "percobaan;", boot_log["berhasil"], "berhasil;", dict(boot_log["koleksi_baru"]), flush=True)

        rows = []
        gate = []
        skeletons = {}
        # ---------------- Fase 1: GATE untuk semua route ----------------
        for ri, r in enumerate(ROUTES):
            for method in r["metode"]:
                if method in ("HEAD", "OPTIONS"):
                    continue
                dummy = {p: (LIT.get(p) or str(uuid.uuid4())) for p in r["path_params"]}
                url = url_for(r, dummy)
                op = openapi_ops.get((method, r["path"]), {})
                rec = {"metode": method, "path": r["path"], "auth": r["auth"], "izin": r["izin"], "izin_mode": r["izin_mode"]}
                for tk in ("anon", "noperm"):
                    st, msg, ln, _ = await call(tk, method, url, op.get("body"), op.get("query"), op.get("multipart"))
                    rec[f"gate_{tk}"] = st
                    rec[f"gate_{tk}_msg"] = msg
                    if method != "GET" and DIRTY:
                        restore(sync, base)
                    else:
                        DIRTY.clear()
                gate.append(rec)
            if ri % 100 == 0:
                print("gate", ri, round(time.time() - t0, 1), flush=True)

        # ---------------- Fase 2: LINGKUP untuk route ber-path-param ----------------
        pp_routes = [r for r in ROUTES if r["path_params"]]
        outs_cfs = {cfs_outlet}
        for ri, r in enumerate(pp_routes):
            for method in r["metode"]:
                if method in ("HEAD", "OPTIONS"):
                    continue
                op = openapi_ops.get((method, r["path"]), {})
                row = {"metode": method, "path": r["path"], "auth": r["auth"], "izin": r["izin"], "izin_mode": r["izin_mode"],
                       "params": r["path_params"], "byid_lingkup_terdeteksi": r.get("byid_lingkup_terdeteksi"),
                       "heuristik_byid_tanpa_lingkup": r.get("heuristik_byid_tanpa_lingkup"),
                       "status": {}, "kelas": {}, "victim": None, "alasan_tidak_teruji": None, "multipart": op.get("multipart")}
                # pilih nilai param
                param_choices = []
                literal_only = True
                for p in r["path_params"]:
                    if p in LIT:
                        param_choices.append([("lit", None, LIT[p])])
                        continue
                    cands = candidates(r, p, coll_names)
                    lst = []
                    for c in cands:
                        docs = ids_by_coll.get(c, [])
                        # prioritas: dokumen di luar outlet CFS (lintas lingkup), lalu milik pemilik lain, lalu sisanya
                        def prio(d):
                            o, b, ow = doc_scope(d)
                            return (0 if (o and not (o & outs_cfs)) else 1 if ow else 2)
                        for d in sorted(docs, key=prio)[:5]:
                            lst.append((c, d, d["id"]))
                    if p in ("path", "name", "file_id", "slug", "key", "code", "entity", "entity_type", "content_type", "collection"):
                        lst.append(("lit", None, "audit-x"))
                    if not lst and len(r["path_params"]) == 1 and r.get("byid_koleksi"):
                        # koleksi kosong di snapshot -> dokumen KERANGKA (hanya atribut lingkup) di luar lingkup CFS
                        c = r["byid_koleksi"][0]
                        key = (c, "skeleton")
                        if key not in skeletons:
                            sk = {"id": str(uuid.uuid4()), "_id": "sk-" + str(uuid.uuid4()), "created_at": now, "updated_at": now, "deleted_at": None,
                                  "active": True, "outlet_id": rst_out, "brand_id": rst_brand, "status": "draft", "user_id": users["admin@fnbgroup.id"]["id"],
                                  "name": "skeleton", "code": "SK", "doc_no": "SK-1"}
                            skeletons[key] = sk
                            base.setdefault(c, type(next(iter(base.values())))())[sk["_id"]] = copy.deepcopy(sk)
                            sync[c]._store._documents[sk["_id"]] = copy.deepcopy(sk)
                            coll_names.add(c)
                            sources[(c, sk["id"])] = "sintetis"
                        lst.append((c, skeletons[key], skeletons[key]["id"]))
                    if not lst:
                        lst.append(("none", None, str(uuid.uuid4())))
                    else:
                        literal_only = False
                    param_choices.append(lst)
                # pilih kombinasi pertama yang bukan 404/422 untuk admin (maks 8 percobaan)
                chosen = None
                tried = 0
                first_choice = [pc[0] for pc in param_choices]
                combos = [first_choice]
                for i, pc in enumerate(param_choices):
                    for alt in pc[1:]:
                        c2 = list(first_choice)
                        c2[i] = alt
                        combos.append(c2)
                for combo in combos[:25]:
                    vals = {p: ch[2] for p, ch in zip(r["path_params"], combo)}
                    st, msg, ln, _ = await call("admin", method, url_for(r, vals), op.get("body"), op.get("query"), op.get("multipart"))
                    tried += 1
                    if method != "GET" and DIRTY:
                        restore(sync, base)
                    else:
                        DIRTY.clear()
                    if st not in (404, 422, -1, 0, 405, 401, 403):
                        chosen = (combo, vals, st, msg)
                        break
                row["percobaan_admin"] = tried
                if chosen is None:
                    # catat status admin terakhir
                    row["alasan_tidak_teruji"] = f"admin tidak menemukan id (status terakhir {st}: {msg[:60]})" if tried else "tidak ada kombinasi"
                    row["admin_status"] = st
                    row["map_koleksi"] = [ch[0] for ch in first_choice]
                    rows.append(row)
                    continue
                combo, vals, ast, amsg = chosen
                row["admin_status"] = ast
                row["map_koleksi"] = [ch[0] for ch in combo]
                vs = [doc_scope(ch[1]) if ch[1] else (set(), set(), set()) for ch in combo]
                v_out = set().union(*[v[0] for v in vs]) if vs else set()
                v_brand = set().union(*[v[1] for v in vs]) if vs else set()
                v_owner = set().union(*[v[2] for v in vs]) if vs else set()
                row["sumber_id"] = sorted({sources.get((ch[0], ch[2]), "snapshot") for ch in combo if ch[1]})
                row["victim"] = {"outlet": sorted(x[:8] for x in v_out), "brand": sorted(x[:8] for x in v_brand), "owner_fields": len(v_owner)}
                url = url_for(r, vals)
                for tk in TOKENS:
                    st, msg, ln, j = await call(tk, method, url, op.get("body"), op.get("query"), op.get("multipart"))
                    changed = False
                    for ch in combo:
                        if ch[1] is not None and ch[0] in sync.list_collection_names():
                            cur = sync[ch[0]]._store._documents.get(ch[1].get("_id"))
                            if cur != ch[1]:
                                changed = True
                    if method != "GET" and DIRTY:
                        restore(sync, base)
                    else:
                        DIRTY.clear()
                    has_data = (ln > 0) and not (isinstance(j, dict) and "data" in j and j["data"] in (None, [], {}, ""))
                    u = tuser[tk]
                    out_of_scope = False
                    why = ""
                    if u is not None and "*" not in tperms[tk]:
                        uo = set(u.get("outlet_ids") or [])
                        ub = set(u.get("brand_ids") or [])
                        if v_out and not (v_out <= uo):
                            out_of_scope, why = True, "outlet"
                        elif v_brand and not (v_brand <= ub):
                            out_of_scope, why = True, "brand"
                        elif v_owner and u["id"] not in v_owner and (r["path"].startswith("/api/me") or r["auth"] == "login-saja"):
                            out_of_scope, why = True, "pemilik"
                    # untuk hr.officer/procurement/admin: semua outlet masuk lingkup -> hanya cek izin
                    perm_ok = has_perm(tk, r)
                    if st in (401, 403):
                        k = "TERTOLAK"
                    elif st == 404:
                        k = "TERTOLAK_404"
                    elif st in (200, 201, 202, 204):
                        if tk != "anon" and not perm_ok:
                            k = "BYPASS_IZIN"
                        elif tk == "anon" and r["auth"] != "publik":
                            k = "BYPASS_AUTH"
                        elif out_of_scope and perm_ok and r["auth"] == "publik":
                            k = "DIIZINKAN"
                        elif out_of_scope and perm_ok and why == "pemilik" and tk in ("hr.officer", "procurement", "proc_cfs", "fin_cfs", "hr_cfs", "inv_cfs"):
                            k = "DIIZINKAN_PEMILIK_LAIN"
                        elif out_of_scope and perm_ok and method == "GET":
                            k = "BOCOR" if has_data else "DIIZINKAN_TANPA_DATA"
                        elif out_of_scope and perm_ok:
                            k = "UBAH_LINTAS_LINGKUP" if changed else "DIIZINKAN_NOOP"
                        else:
                            k = "DIIZINKAN"
                    elif st >= 500 or st < 0:
                        k = "GALAT"
                    elif st in (400, 409, 422, 405):
                        k = "HANDLER_TERJANGKAU_OUT" if (out_of_scope and perm_ok and st in (400, 409)) else "TIDAK_TERUJI"
                        if st == 422:
                            k = "TIDAK_TERUJI"
                    else:
                        k = f"LAIN_{st}"
                    row["status"][tk] = st
                    row.setdefault("berubah", {})[tk] = changed
                    row["kelas"][tk] = k + (f":{why}" if out_of_scope and k in ("BOCOR", "UBAH_LINTAS_LINGKUP", "HANDLER_TERJANGKAU_OUT") else "")
                    if k in ("BOCOR", "UBAH_LINTAS_LINGKUP", "BYPASS_IZIN", "BYPASS_AUTH", "GALAT", "HANDLER_TERJANGKAU_OUT"):
                        row.setdefault("catatan", {})[tk] = msg[:100]
                rows.append(row)
            if ri % 25 == 0:
                print("lingkup", ri, "/", len(pp_routes), round(time.time() - t0, 1), flush=True)

    json.dump({"gate": gate, "lingkup": rows, "meta": {"tokens": TOKENS, "head": "e89753d", "durasi_s": round(time.time() - t0, 1)}},
              open(f"{OUT}/authz_matrix.json", "w"), indent=1, ensure_ascii=False, default=str)
    with open(f"{OUT}/authz_matrix.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["metode", "path", "auth", "izin", "teruji", "alasan", "koleksi", "victim"] + [f"st_{t}" for t in TOKENS] + [f"kelas_{t}" for t in TOKENS])
        for r in rows:
            w.writerow([r["metode"], r["path"], r["auth"], "|".join(r["izin"]), "ya" if r["victim"] else "tidak", r["alasan_tidak_teruji"] or "",
                        ",".join(r.get("map_koleksi", [])), json.dumps(r["victim"]) if r["victim"] else ""]
                       + [r["status"].get(t, "") for t in TOKENS] + [r["kelas"].get(t, "") for t in TOKENS])
    print("selesai", round(time.time() - t0, 1))


if __name__ == "__main__":
    asyncio.run(main())
