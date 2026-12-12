"""Menjalankan core.db.ensure_indexes terhadap DB PEREKAM (bukan Mongo/mongomock) untuk mendapatkan index yang DIDEKLARASIKAN kode
(termasuk loop, helper unique_partial, index id/doc_no/retensi generik) beserta baris pemanggil. Tidak ada DB nyata disentuh."""
import asyncio, json, os, sys
os.environ.update({"MONGO_URL": "mongodb://none:27017", "DB_NAME": "audit_inventaris_rec", "JWT_SECRET": "x" * 40, "SCHEDULER_ENABLED": "false"})
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from astcommon import INV_OUT, BACKEND  # noqa: E402
sys.path.insert(0, BACKEND)
os.chdir(BACKEND)
OUT = os.path.join(INV_OUT, "_work", "declared_core.json")

def norm_keys(keys):
    if isinstance(keys, str):
        return [[keys, 1]]
    return [[k, v] for k, v in keys]

class Cur:
    def __init__(self, items=()): self.items = list(items)
    def __aiter__(self):
        self._it = iter(self.items); return self
    async def __anext__(self):
        try: return next(self._it)
        except StopIteration: raise StopAsyncIteration
    def sort(self, *a, **k): return self
    def limit(self, *a, **k): return self
    async def to_list(self, *a, **k): return list(self.items)

class RecColl:
    def __init__(self, name, store):
        self.name, self.store = name, store
    def _idx(self): return self.store.setdefault(self.name, {})
    async def create_index(self, keys, **kw):
        k = norm_keys(keys)
        name = kw.get("name") or "_".join(f"{a}_{b}" for a, b in k)
        fr = sys._getframe(1)
        src = None
        while fr:
            fn = fr.f_code.co_filename
            if fn.endswith("core/db.py") and fr.f_code.co_name not in ("create_index", "_unique_or_warn", "unique_partial", "_ensure_identity_indexes", "_ensure_retention_indexes", "ensure_indexes") or fn.endswith("core/db.py") and fr.f_code.co_name in ("_ensure_identity_indexes", "_ensure_retention_indexes", "_unique_or_warn", "unique_partial", "ensure_indexes"):
                src = f"core/db.py:{fr.f_lineno}:{fr.f_code.co_name}"
                # naik terus ke ensure_indexes bila pemanggil adalah helper → pakai baris pemanggil helper
                if fr.f_code.co_name in ("unique_partial", "_unique_or_warn"):
                    fr = fr.f_back; continue
                break
            fr = fr.f_back
        existing = self._idx().get(name)
        rec = {"name": name, "key": k, "unique": bool(kw.get("unique")), "partial": kw.get("partialFilterExpression"),
               "ttl": kw.get("expireAfterSeconds"), "sumber": src}
        if existing is None:
            self._idx()[name] = rec
        return name
    async def index_information(self):
        d = {"_id_": {"key": [("_id", 1)]}}
        for n, r in self._idx().items():
            d[n] = {"key": [tuple(x) for x in r["key"]], "unique": r["unique"], **({"partialFilterExpression": r["partial"]} if r["partial"] else {})}
        return d
    async def drop_index(self, name):
        self._idx().pop(name, None)
    def aggregate(self, *a, **k): return Cur()
    def find(self, *a, **k): return Cur()
    async def find_one(self, *a, **k): return None
    async def update_many(self, *a, **k): return None
    async def insert_one(self, *a, **k): return None
    def __getattr__(self, n): raise AttributeError(n)

class RecDb:
    def __init__(self): self.store = {}
    def __getattr__(self, n):
        if n.startswith("_"): raise AttributeError(n)
        return RecColl(n, self.store)
    def __getitem__(self, n): return RecColl(n, self.store)
    async def command(self, *a, **k): return {"ok": 1}

async def main():
    import core.db as cdb
    rec = RecDb()
    cdb._db = rec
    await cdb.ensure_indexes()
    # catat juga stale indexes yang dicoba dibuang
    out = {"indexes": rec.store, "stale_index_drop_map": cdb._STALE_INDEXES, "id_not_unique": cdb._ID_NOT_UNIQUE, "doc_no_unique": list(cdb._DOC_NO_UNIQUE),
           "index_failures": cdb.INDEX_FAILURES}
    json.dump(out, open(OUT, "w"), indent=1, default=repr)
    print("koleksi dgn index deklarasi:", len(rec.store), "total index:", sum(len(v) for v in rec.store.values()))
asyncio.run(main())
