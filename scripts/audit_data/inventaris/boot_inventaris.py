"""Boot nyata (harness, DB audit_inventaris, seed=snapshot) → live.json: route aktual, index aktual, validator, jumlah dokumen.
Hanya BACA. Tidak mencetak rahasia. Keluaran: $AUDIT_WORK_DIR/inventaris/live.json"""
import asyncio, inspect, json, os, sys, collections
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "harness"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from auditpaths import BACKEND  # noqa: E402
from astcommon import INV_OUT  # noqa: E402
OUT = os.path.join(INV_OUT, "live.json")
from boot import App  # noqa

def jsonable(o):
    if isinstance(o, (str, int, float, bool)) or o is None: return o
    if isinstance(o, (list, tuple, set)): return [jsonable(x) for x in o]
    if isinstance(o, dict): return {str(k): jsonable(v) for k, v in o.items()}
    return repr(o)

def cell_vals(fn):
    out = {}
    if getattr(fn, "__closure__", None):
        for n, c in zip(fn.__code__.co_freevars, fn.__closure__):
            try: out[n] = c.cell_contents
            except ValueError: pass
    return out

def flat_deps(dep, seen=None, out=None):
    out = [] if out is None else out
    for d in dep.dependencies:
        fn = d.call
        q = getattr(fn, "__qualname__", repr(fn)); mod = getattr(fn, "__module__", "")
        rec = {"name": q, "module": mod}
        cv = cell_vals(fn)
        if q.startswith("require_perm.") or q.startswith("require_any_perm."):
            rec["kind"] = "require_perm" if q.startswith("require_perm.") else "require_any_perm"
            rec["perms"] = list(cv.get("perms", ()))
        elif q.startswith("require_role"):
            rec["kind"] = "require_role"; rec["args"] = jsonable({k: v for k, v in cv.items() if k != "fn"})
        else:
            rec["kind"] = "dep"
            if cv: rec["closure_keys"] = sorted(cv)[:8]
        try: rec["file"] = os.path.relpath(inspect.getsourcefile(fn), str(BACKEND)); rec["line"] = fn.__code__.co_firstlineno
        except Exception: pass
        out.append(rec)
        flat_deps(d, seen, out)
    return out

async def main():
    async with App(db_name="audit_inventaris", seed="snapshot") as app:
        from fastapi.routing import APIRoute
        from core import db as core_db
        res = {"routes": [], "other_routes": [], "collections": {}, "index_failures": jsonable(core_db.INDEX_FAILURES)}
        for r in app.server.app.routes:
            if isinstance(r, APIRoute):
                ep = r.endpoint
                try: f = os.path.relpath(inspect.getsourcefile(ep), str(BACKEND)); ln = ep.__code__.co_firstlineno
                except Exception: f, ln = None, None
                deps = flat_deps(r.dependant)
                bodies = []
                for b in r.dependant.body_params:
                    _t = getattr(b.field_info, "annotation", None); bodies.append({"name": b.name, "type": getattr(_t, "__name__", repr(_t))})
                res["routes"].append({
                    "methods": sorted(r.methods), "path": r.path, "name": r.name, "endpoint": getattr(ep, "__qualname__", ""),
                    "module": getattr(ep, "__module__", ""), "file": f, "line": ln, "deps": deps,
                    "path_params": [p.name for p in r.dependant.path_params], "query_params": [p.name for p in r.dependant.query_params],
                    "body_params": bodies, "response_model": getattr(r.response_model, "__name__", None) if r.response_model else None,
                    "tags": list(r.tags or []), "status_code": r.status_code, "is_async": inspect.iscoroutinefunction(ep),
                    "route_deps_decorator": bool(r.dependencies)})
            else:
                res["other_routes"].append({"type": type(r).__name__, "path": getattr(r, "path", None), "name": getattr(r, "name", None)})
        res["app_level_dependencies"] = [getattr(d.dependency, "__qualname__", repr(d.dependency)) for d in app.server.app.router.dependencies]
        res["middleware"] = [getattr(m.cls, "__name__", repr(m.cls)) for m in app.server.app.user_middleware]
        db = app.db
        names = await db.list_collection_names()
        for n in sorted(names):
            c = db[n]
            try: cnt = await c.count_documents({})
            except Exception as e: cnt = f"ERR {e}"
            try: idx = await c.index_information()
            except Exception as e: idx = {"ERR": str(e)}
            res["collections"][n] = {"count": cnt, "indexes": jsonable(idx)}
        # validator / options
        try:
            opts = {}
            cur = db.list_collections()
            async for ci in cur: opts[ci["name"]] = jsonable(ci.get("options", {}))
            res["collection_options"] = opts; res["options_source"] = "list_collections"
        except Exception as e:
            res["collection_options"] = {}; res["options_source"] = f"GAGAL list_collections: {type(e).__name__}: {e}"
        # inner sync fallback
        try:
            sdb = app.sync
            o2 = {}
            for ci in sdb.list_collections(): o2[ci["name"]] = jsonable(ci.get("options", {}))
            res["collection_options_sync"] = o2
        except Exception as e:
            res["collection_options_sync"] = f"GAGAL: {e}"
        res["registry_strict"] = getattr(core_db, "STRICT_COLLECTIONS", None)
        from core import collections as reg
        res["registry_names"] = sorted(reg.COLLECTIONS)
        json.dump(res, open(OUT, "w"), ensure_ascii=False, indent=1, default=repr)
        print("routes", len(res["routes"]), "other", len(res["other_routes"]), "collections", len(res["collections"]), "index_failures", len(res["index_failures"]))
asyncio.run(main())
