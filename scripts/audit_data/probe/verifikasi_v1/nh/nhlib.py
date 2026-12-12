"""Pustaka bersama eksperimen R4 (jalur tidak bahagia) — FnB Group ERP @ e89753d.

Semua eksperimen memakai harness in-process (mongomock, DB `audit_nonhappy`, dibuang di akhir) dan endpoint sungguhan
lewat httpx ASGITransport. Tidak ada rahasia dicetak: login memakai kata sandi demo yang dibaca harness secara internal.

Isi:
- call/data/err/items: pembungkus request + envelope;
- approve_all: menjalankan seluruh step persetujuan dengan beberapa peran;
- Rec: pencatat hasil per eksperimen (hipotesis → setup → aksi → hasil → vonis) ke JSON;
- fault(...): injeksi kegagalan/latensi pada operasi koleksi mongomock (raise / CancelledError / delay) dengan filter
  nama koleksi + predikat argumen — untuk eksperimen "gagal di tengah alur" dan "latensi asimetris".
"""
import asyncio
import contextlib
import json
import os
import sys
import time
import traceback

import pathlib; sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "harness"))
from auditpaths import REPO, BACKEND, WORK, work  # noqa: E402
NH = work("verifikasi_v1/nh")           # keluaran di AUDIT_WORK_DIR (bukan di repo)
OUT = work("verifikasi_v1/nh", "out")
import boot  # noqa: E402

ENV = {"RATE_LIMIT_LOGIN": "100000"}   # tujuan eksperimen bukan rate limit login


def quiet():
    """Kurangi log akses JSON di stdout (tidak mengubah perilaku aplikasi)."""
    import logging
    for n in ("aurora.access", "aurora", "aurora.db", "aurora.migrations"):
        logging.getLogger(n).setLevel(logging.WARNING)


def data(j):
    return j.get("data") if isinstance(j, dict) and "data" in j else j


def items(j):
    d = data(j)
    if isinstance(d, dict) and "items" in d:
        return d["items"]
    return d if isinstance(d, list) else []


def err(j):
    if isinstance(j, dict) and j.get("errors"):
        e = j["errors"][0]
        return f"{e.get('code')}: {str(e.get('message'))[:180]}"
    if isinstance(j, dict) and "detail" in j:
        return str(j["detail"])[:180]
    return str(j)[:180]


async def call(c, method, path, **kw):
    r = await c.request(method, path, **kw)
    try:
        j = r.json()
    except Exception:  # noqa: BLE001
        j = {"_raw": r.text[:300]}
    ok = r.status_code < 300 and not (isinstance(j, dict) and j.get("success") is False)
    return r.status_code, j, ok


def brief(res):
    """[(status, ok, json)] → ringkas: [kode, pesan galat bila gagal]."""
    return [(s, None if ok else err(j)) for s, j, ok in res]


async def approve_all(C, path, doc_id, roles, *, state_path=None, max_steps=6):
    st = {}
    log = []
    for _ in range(max_steps):
        s, j, ok = await call(C["admin"], "GET", state_path or f"{path}/{doc_id}/approval-state")
        st = (data(j) or {}) if ok else {}
        if not ok:
            s2, j2, _ = await call(C["admin"], "GET", f"{path}/{doc_id}")
            st = (data(j2) or {}).get("approval_state") or {}
        if not st.get("has_workflow") or st.get("is_complete"):
            return st, log
        for role in roles:
            s, j, ok = await call(C[role], "POST", f"{path}/{doc_id}/approve", json={})
            log.append((role, s, None if ok else err(j)))
            if ok:
                break
        else:
            return st, log
    return st, log


class Rec:
    def __init__(self, name):
        self.name = name
        self.res = {}
        self.t0 = time.time()

    def add(self, eid, **kw):
        self.res.setdefault(eid, {}).update(kw)
        return self.res[eid]

    async def run(self, eid, coro_fn, *a, **kw):
        t = time.time()
        try:
            out = await coro_fn(*a, **kw)
            if isinstance(out, dict):
                self.add(eid, **out)
        except Exception as e:  # noqa: BLE001
            self.add(eid, EXCEPTION=f"{type(e).__name__}: {e}", tb=traceback.format_exc()[-1500:])
        self.add(eid, _detik=round(time.time() - t, 2))
        print(f"[{self.name}] {eid}: " + json.dumps({k: v for k, v in self.res.get(eid, {}).items()
                                                      if k not in ("tb",)}, default=str, ensure_ascii=False)[:1800],
              flush=True)

    def dump(self):
        os.makedirs(OUT, exist_ok=True)
        with open(f"{OUT}/{self.name}.json", "w") as f:
            json.dump({"_total_detik": round(time.time() - self.t0, 1), **self.res}, f, indent=1, default=str,
                      ensure_ascii=False)


# ----------------------------------------------------------------------------------------------------------------
# Injeksi kegagalan pada operasi koleksi (level kelas mongomock_motor → berlaku untuk semua akses get_db()).
_FAULT_LOG: list = []


@contextlib.contextmanager
def fault(coll: str, method: str, *, mode: str = "raise", nth: int = 1, times: int = 1, pred=None,
          delay: float = 0.05):
    """Saat `<coll>.<method>` dipanggil untuk ke-`nth` kalinya (yang lolos `pred(args, kwargs)`), lakukan `mode`:
    - "raise"  → RuntimeError("AUDIT injected failure") SEBELUM operasi (operasi tidak terjadi);
    - "after"  → operasi terjadi, LALU RuntimeError (meniru timeout setelah tulis sukses);
    - "cancel" → asyncio.CancelledError (meniru proses mati/di-restart: `except Exception` tidak menangkapnya);
    - "delay"  → tidur `delay` detik sebelum operasi (latensi asimetris).
    `times` = berapa kali berturut-turut efek diterapkan mulai ke-nth."""
    import mongomock_motor
    cls = mongomock_motor.AsyncMongoMockCollection
    orig = getattr(cls, method)
    had_own = method in vars(cls)
    counter = {"n": 0, "hit": 0}

    async def wrapper(self, *a, **k):
        name = getattr(self, "name", None)
        if name == coll and (pred is None or pred(a, k)):
            counter["n"] += 1
            if nth <= counter["n"] < nth + times:
                counter["hit"] += 1
                _FAULT_LOG.append((coll, method, mode, counter["n"]))
                if mode == "raise":
                    raise RuntimeError(f"AUDIT injected failure {coll}.{method} #{counter['n']}")
                if mode == "cancel":
                    raise asyncio.CancelledError(f"AUDIT simulated crash at {coll}.{method}")
                if mode == "delay":
                    await asyncio.sleep(delay)
                if mode == "after":
                    r = await orig(self, *a, **k)
                    raise RuntimeError(f"AUDIT injected failure AFTER {coll}.{method} #{counter['n']}")
        return await orig(self, *a, **k)

    setattr(cls, method, wrapper)
    try:
        yield counter
    finally:
        if had_own:
            setattr(cls, method, orig)
        else:
            delattr(cls, method)


async def gather_n(n, fn):
    """Jalankan fn(i) n kali bersamaan; kembalikan list hasil (exception ditangkap sebagai tuple)."""
    async def one(i):
        try:
            return await fn(i)
        except BaseException as e:  # noqa: BLE001
            return (-1, {"exception": f"{type(e).__name__}: {e}"}, False)
    return await asyncio.gather(*[one(i) for i in range(n)])


def counts(res):
    out = {}
    for s, j, ok in res:
        out[s] = out.get(s, 0) + 1
    return out


# ----------------------------------------------------------------------------------------------------------------
ROLES = {"admin": "admin@fnbgroup.id", "exec": "executive@fnbgroup.id", "finance": "finance@fnbgroup.id",
         "procurement": "procurement@fnbgroup.id", "hrm": "hr.manager@fnbgroup.id", "hro": "hr.officer@fnbgroup.id",
         "cfs": "cfs.manager@fnbgroup.id", "rst": "rst.manager@fnbgroup.id", "area": "cfs.area@fnbgroup.id"}


async def clients(app, roles=None, dup=("admin", "finance", "procurement", "hrm", "cfs")):
    C = {}
    for r in roles or ROLES:
        C[r] = await app.client(ROLES[r])
    for r in dup:   # sesi kedua akun yang sama (dua tab / dua perangkat)
        if r in C:
            C[r + "2"] = await app.client(ROLES[r])
    return C


async def ctx(app, C):
    db = app.db
    X = {"db": db}
    me = {}
    for r in ("cfs", "rst", "area"):
        s, j, ok = await call(C[r], "GET", "/api/auth/me")
        me[r] = data(j) or {}
    X["cfs"] = me["cfs"].get("default_outlet_id") or (me["cfs"].get("outlet_ids") or [None])[0]
    X["rst"] = me["rst"].get("default_outlet_id") or (me["rst"].get("outlet_ids") or [None])[0]
    X["vendors"] = [v async for v in db.vendors.find({"deleted_at": None}, {"_id": 0})]
    X["banks"] = [b async for b in db.bank_accounts.find({"deleted_at": None, "gl_account_id": {"$ne": None}}, {"_id": 0})]
    X["coa_exp"] = await db.chart_of_accounts.find_one({"code": "5101"}, {"_id": 0}) or \
        await db.chart_of_accounts.find_one({"type": "expense", "is_postable": {"$ne": False}}, {"_id": 0})
    X["pms"] = [p async for p in db.payment_methods.find({"deleted_at": None}, {"_id": 0})]
    X["petty"] = await db.payment_methods.find_one({"code": "PETTY"}, {"_id": 0})
    X["items"] = [i async for i in db.items.find({"deleted_at": None}, {"_id": 0}).limit(60)]
    X["gl"] = ((await db.system_settings.find_one({"key": "gl_mapping"})) or {}).get("value") or {}
    X["users"] = {r: await db.users.find_one({"email": ROLES[r]}, {"_id": 0, "password_hash": 0}) for r in ROLES}
    return X


async def onhand(db, outlet_id, item_id):
    tot = 0.0
    async for m in db.inventory_movements.find({"outlet_id": outlet_id, "item_id": item_id, "deleted_at": None},
                                                {"qty": 1}):
        try:
            tot += float(m.get("qty") or 0)
        except (TypeError, ValueError):
            pass
    return tot


async def stocked_item(db, outlet_id, min_qty=20):
    best = None
    async for it in db.items.find({"deleted_at": None}, {"_id": 0}).limit(80):
        q = await onhand(db, outlet_id, it["id"])
        if q >= min_qty:
            return it, q
        if best is None or q > best[1]:
            best = (it, q)
    return best


def je_sum(je):
    return round(sum(float(l.get("dr") or 0) for l in (je or {}).get("lines") or []), 2)


async def je_count(db, **q):
    return await db.journal_entries.count_documents({"deleted_at": None, "status": "posted", **q})


async def admin_user(db):
    from core.security import get_user_permissions
    u = await db.users.find_one({"email": ROLES["admin"]}, {"_id": 0, "password_hash": 0})
    u["permissions"] = sorted(await get_user_permissions(u))
    return u


async def user_with_perms(db, role):
    from core.security import get_user_permissions
    u = await db.users.find_one({"email": ROLES[role]}, {"_id": 0, "password_hash": 0})
    u["permissions"] = sorted(await get_user_permissions(u))
    return u
