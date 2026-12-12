"""Harness audit data FnB ERP — boot aplikasi IN-PROCESS di atas mongomock (DB in-memory, terisolasi per proses).

Tidak ada server MongoDB: setiap proses Python punya DB sendiri di memori, jadi subagen tidak bisa saling merusak data.
Batasan (tulis di laporan): mongomock ≠ MongoDB sungguhan (tanpa transaksi — produksi juga standalone tanpa transaksi;
sebagian operator agregasi/collation berbeda; tidak ada concurrency multi-thread di server DB).

PENTING soal konkurensi: mongomock_motor TIDAK menyerahkan kendali ke event loop pada operasi DB, sehingga
asyncio.gather tidak akan pernah berselang-seling di antara baca→tulis dan race tersembunyi. Dengan yield_ops=True
(default) setiap operasi DB async didahului `await asyncio.sleep(0)` — meniru round-trip jaringan ke MongoDB sungguhan
(produksi: 1 worker uvicorn, event loop tunggal, MongoDB standalone). Pakai yield_ops=False untuk membandingkan.

Env: ERP_REPO (akar repo), AUDIT_WORK_DIR (keluaran/snapshot; default <tmp>/erp_audit). Snapshot dibuat otomatis
(seed="snapshot") bila belum ada di AUDIT_WORK_DIR, atau lewat `python harness/make_snapshot.py`.

Pemakaian:
    import sys; sys.path.insert(0, "<repo>/scripts/audit_data/harness")
    from boot import App
    async def main():
        async with App(db_name="audit_xxx", seed="snapshot") as app:     # seed: "snapshot" | "fresh" | "fresh+" | "none"; drop=False menahan DB; await app.reboot()
            c = await app.client("finance@fnbgroup.id")                    # httpx.AsyncClient sudah login (cookie)
            r = await c.get("/api/finance/journals")
            n = await app.db.journal_entries.count_documents({})          # akses DB langsung (motor-like)
    asyncio.run(main())

Akun demo: admin@ / executive@ / finance@ / procurement@ / hr.manager@ / hr.officer@ / cfs.manager@ / rst.manager@ /
bst.manager@ / lng.manager@ / bky.manager@ / cfs.area@ (domain fnbgroup.id). Kata sandi dibaca dari kode seed secara
internal — JANGAN mencetak/menulis nilainya ke laporan.
"""
import asyncio
import contextlib
import functools
import inspect
import io
import os
import pickle
import re
import runpy
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from auditpaths import BACKEND as _BACKEND, REPO as _REPO, WORK as _WORK  # noqa: E402

REPO = str(_REPO)                    # env ERP_REPO atau akar repo
BACKEND = str(_BACKEND)
HERE = os.path.dirname(os.path.abspath(__file__))
os.makedirs(_WORK, exist_ok=True)
SNAPSHOT = str(_WORK / "snapshot_head.pkl")   # env AUDIT_WORK_DIR; dibuat otomatis bila belum ada

SEEDS = ["seed.seed_demo", "seed.seed_phase7b_demo", "seed.seed_transactions", "seed.seed_missing_demo",
         "seed.seed_hr_demo", "seed.seed_inventory_opening", "@scripts/backfill_ap_opening.py", "seed.seed_phase11_demo",
         "seed.seed_crm_demo", "seed.seed_rewards", "seed.seed_outlet_budgets", "seed.seed_cms_content",
         "seed.seed_public_content", "seed.seed_emenu", "seed.seed_job_listings", "seed.seed_sprint1_tax",
         "seed.seed_finish_extras", "seed.seed_fixed_asset_normalize", "seed.seed_opex_demo", "seed.seed_ar_demo"]

_PATCHED = {}


def _demo_pw() -> str:
    src = open(f"{BACKEND}/seed/seed_demo.py", encoding="utf-8").read()
    return re.search(r'hash_password\("([^"]+)"\)', src).group(1)


def _install(db_name: str, yield_ops: bool, env: dict | None):
    """Patch motor/pymongo → mongomock SEBELUM modul backend diimpor. Idempoten dalam satu proses."""
    if _PATCHED:
        return _PATCHED
    sys.path.insert(0, BACKEND)
    os.chdir(BACKEND)
    work = os.environ.get("AUDIT_WORKDIR") or str(_WORK / f"tmp_{db_name}")   # AUDIT_WORKDIR = override per-skrip
    os.makedirs(work, exist_ok=True)
    defaults = {
        "MONGO_URL": "mongodb://mock:27017", "DB_NAME": db_name,
        "JWT_SECRET": "audit-harness-secret-not-for-prod-0123456789", "COOKIE_SECURE": "false",
        "SCHEDULER_ENABLED": "false", "CORS_ORIGINS": "*", "FEATURE_AI_ENABLED": "false",
        "UPLOAD_DIR": f"{work}/uploads", "BACKUP_DIR": f"{work}/backups", "SECRETS_KEY_FILE": f"{work}/.app_secret",
    }
    for k, v in {**defaults, **(env or {})}.items():
        os.environ[k] = v
    os.environ.pop("ANTHROPIC_API_KEY", None)          # audit tidak boleh memanggil Claude sungguhan (biaya)
    import mongomock, mongomock_motor, pymongo          # noqa: E401
    import motor.motor_asyncio as mma
    from tests.mongomock_compat import install as _mm_compat   # bulk `sort=` PyMongo ≥ 4.11 (P1-19)
    _mm_compat()
    sync = mongomock.MongoClient()
    aclient = mongomock_motor.AsyncMongoMockClient(mock_mongo_client=sync)

    class _A:
        def __new__(cls, *a, **k):
            return aclient

    class _S:
        def __new__(cls, *a, **k):
            return sync
    mma.AsyncIOMotorClient = _A
    pymongo.MongoClient = _S
    if yield_ops:
        bases = set()
        for name in dir(mongomock_motor):
            cls = getattr(mongomock_motor, name)
            if inspect.isclass(cls) and cls.__module__.startswith(("mongomock_motor", "motor")):
                bases.update(b for b in cls.__mro__ if b is not object)
        for cls in bases:
            for attr, fn in list(vars(cls).items()):
                if inspect.iscoroutinefunction(fn) and not attr.startswith("__") and not getattr(fn, "_audit_yield", 0):
                    def mk(f):
                        @functools.wraps(f)
                        async def w(*a, **k):
                            await asyncio.sleep(0)       # serahkan kendali seperti round-trip jaringan
                            r = await f(*a, **k)
                            await asyncio.sleep(0)
                            return r
                        w._audit_yield = 1
                        return w
                    setattr(cls, attr, mk(fn))
    _PATCHED.update(sync=sync, aclient=aclient, db_name=db_name)
    return _PATCHED


def run_seeds(log=None) -> list[str]:
    out = []
    for m in SEEDS:
        t = time.time()
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                if m.startswith("@"):
                    runpy.run_path(f"{REPO}/{m[1:]}", run_name="__main__")
                else:
                    runpy.run_module(m, run_name="__main__")
            out.append(f"OK   {m} ({time.time()-t:.0f}s)")
        except SystemExit as e:
            out.append(f"EXIT {m} code={e.code}")
        except Exception as e:  # noqa: BLE001
            out.append(f"FAIL {m}: {type(e).__name__}: {str(e)[:200]}")
            if log:
                traceback.print_exc(limit=3, file=log)
    return out


def load_snapshot(sync, db_name):
    with open(SNAPSHOT, "rb") as f:
        data = pickle.load(f)
    for colls in data.values():          # snapshot satu DB; dimuat ke db_name milik pemanggil
        for c, docs in colls.items():
            if docs:
                sync[db_name][c].insert_many(docs)


def save_snapshot(sync, db_name):
    db = sync[db_name]
    data = {db_name: {c: list(db[c].find({})) for c in db.list_collection_names()}}
    tmp = f"{SNAPSHOT}.{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        pickle.dump(data, f)
    os.replace(tmp, SNAPSHOT)           # atomik: proses paralel tak membaca berkas setengah jadi


class App:
    def __init__(self, db_name: str, seed: str = "snapshot", yield_ops: bool = True, env: dict | None = None,
                 lifespan: bool = True, drop: bool = True):
        assert re.fullmatch(r"audit_[a-z0-9_]+", db_name), "nama DB uji wajib audit_<nama>"
        self.db_name, self.seed, self.yield_ops, self.env, self.use_lifespan = db_name, seed, yield_ops, env, lifespan
        self.seed_log: list[str] = []
        self.drop = drop          # False = biarkan DB tetap ada di memori proses (mis. untuk boot kedua / idempotensi)
        self._clients = []

    async def __aenter__(self):
        p = _install(self.db_name, self.yield_ops, self.env)
        self.sync = p["sync"][self.db_name]
        if self.seed == "fresh+":                     # seed lagi di atas data yang sudah ada (uji idempotensi seed)
            self.seed_log = await asyncio.to_thread(run_seeds)
        elif self.seed == "fresh":
            self.seed_log = await asyncio.to_thread(run_seeds)
        elif self.seed == "snapshot":
            if not os.path.exists(SNAPSHOT):          # pertama kali: bangun snapshot dari seed repo (±2 menit)
                self.seed_log = await asyncio.to_thread(run_seeds)
                save_snapshot(p["sync"], self.db_name)
            else:
                load_snapshot(p["sync"], self.db_name)
        import server                      # noqa: E402  (impor setelah patch)
        from core import db as core_db
        self.server, self.core_db = server, core_db
        self._ls = server.lifespan(server.app) if self.use_lifespan else None
        if self._ls:
            await self._ls.__aenter__()
        self.db = core_db.get_db()
        return self

    def bind_outlets(self, g: dict, *codes: str):
        """Isi variabel modul (mis. CFS/RST/BST) dengan id outlet dari DB. id outlet acak per seed, jadi JANGAN di-hardcode.
        Pemakaian setelah boot:  app.bind_outlets(globals(), "CFS", "RST", "BST")"""
        for c in codes:
            o = self.sync.outlets.find_one({"code": c})
            assert o, f"outlet {c} tidak ada di seed"
            g[c] = o["id"]

    async def reboot(self):
        """Jalankan ulang lifespan (migrasi, index, seed approval, rbac) di DB yang sama — uji idempotensi boot."""
        if self._ls:
            await self._ls.__aexit__(None, None, None)
        self._ls = self.server.lifespan(self.server.app)
        await self._ls.__aenter__()
        self.db = self.core_db.get_db()

    async def client(self, email: str | None = None, password: str | None = None):
        import httpx
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.server.app), base_url="http://audit.local",
                              timeout=120)
        self._clients.append(c)
        if email:
            r = await c.post("/api/auth/login", json={"email": email, "password": password or _demo_pw()})
            if r.status_code != 200:
                raise RuntimeError(f"login {email} gagal: {r.status_code} {r.text[:200]}")
        return c

    async def __aexit__(self, *exc):
        for c in self._clients:
            await c.aclose()
        if self._ls:
            await self._ls.__aexit__(None, None, None)
        p = _PATCHED
        if p and self.drop:
            p["sync"].drop_database(self.db_name)   # DB uji di-drop di akhir (aturan keselamatan)
        return False
