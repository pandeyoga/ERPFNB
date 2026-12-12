"""Pembantu uji transaksi offline (audit data 2026-12-12: L-19, L-20, R1-05, R1-10, R4-13).

mongomock tidak mengenal sesi/transaksi (argumen `session=` ditolak). `TxDb(mdb)` membungkus database mongomock-motor
sehingga jalur transaksi `core.tx` bisa diuji tanpa MongoDB nyata:

- `command("hello")` menjawab seperti replica set (`setName: rs0`) → `core.tx` memakai transaksi sungguhan;
  `TxDb(mdb, supports_tx=False)` menjawab seperti standalone → jalur fallback (perilaku lama);
- `client.start_session()` memberi `FakeSession`: `start_transaction` memotret seluruh isi database, `abort_transaction`
  (atau sesi berakhir tanpa commit — seperti server membatalkan transaksi yatim) memulihkan potret itu. Hasilnya semantik
  "semua atau tidak sama sekali" untuk alur satu task;
- setiap operasi koleksi mencatat sesi yang diterima di `db.calls` (`(koleksi, operasi, sesi)`), lalu memanggil mongomock
  tanpa `session=`;
- `db.fail_on(koleksi, operasi, galat)` menyuntik galat SEKALI pada operasi itu (injeksi galat di tengah alur);
  `db.commit_faults.append((galat, transaksi_batal))` menyuntik galat pada commit berikutnya.

Isolasi antar-transaksi yang berjalan bersamaan TIDAK disimulasikan — gunakan untuk alur satu task.
"""
from __future__ import annotations

import copy

from motor.motor_asyncio import AsyncIOMotorCollection

from core.db import _SESSION_OPS

_SYNC_OPS = frozenset({"find", "aggregate", "find_raw_batches", "aggregate_raw_batches", "watch"})


class FakeSession:
    def __init__(self, db: "TxDb"):
        self._db = db
        self._snap = None
        self._in_tx = False
        self.has_ended = False
        self.options: dict = {}

    @property
    def in_transaction(self) -> bool:
        return self._in_tx

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.end_session()

    def start_transaction(self, **kw):
        assert not self._in_tx, "transaksi bersarang pada satu sesi"
        self._snap = self._db.snapshot()
        self._in_tx = True
        self.options = kw
        self._db.tx_started += 1

    def _rollback(self) -> None:
        if self._in_tx:
            self._db.restore(self._snap)
        self._in_tx, self._snap = False, None

    async def commit_transaction(self):
        assert self._in_tx, "commit tanpa transaksi"
        if self._db.commit_faults:
            exc, aborted = self._db.commit_faults.pop(0)
            if aborted:          # mis. WriteConflict saat commit: server sudah membatalkan transaksi
                self._rollback()
            raise exc
        self._in_tx, self._snap = False, None
        self._db.commits += 1

    async def abort_transaction(self):
        self._rollback()
        self._db.aborts += 1

    async def end_session(self):
        if self._in_tx:          # server membatalkan transaksi yang belum di-commit saat sesi berakhir
            await self.abort_transaction()
        self.has_ended = True


class FakeClient:
    def __init__(self, db: "TxDb"):
        self._db = db

    async def start_session(self, **_kw):
        s = FakeSession(self._db)
        self._db.sessions.append(s)
        return s


class TxCollection:
    def __init__(self, col, db: "TxDb"):
        self._col, self._db = col, db

    @property
    def name(self) -> str:
        return self._col.name

    def __getattr__(self, op: str):
        attr = getattr(self._col, op)
        if op not in _SESSION_OPS:
            return attr
        db, coll = self._db, self._col.name

        def call(*a, **k):
            session = k.pop("session", None)
            db.calls.append((coll, op, session))
            for i, (c, o, exc) in enumerate(db.faults):
                if c == coll and o == op:
                    del db.faults[i]
                    if op in _SYNC_OPS:
                        raise exc

                    async def boom():
                        raise exc
                    return boom()
            return attr(*a, **k)
        return call


class TxDb:
    """Database mongomock-motor yang (pura-pura) bagian dari replica set."""

    def __init__(self, mdb, *, supports_tx: bool = True):
        self._mdb = mdb
        self.name = mdb.name
        self.supports_tx = supports_tx
        self.client = FakeClient(self)
        self.calls: list[tuple] = []
        self.faults: list[tuple] = []
        self.commit_faults: list[tuple] = []
        self.sessions: list[FakeSession] = []
        self.tx_started = self.commits = self.aborts = 0

    # ── replica set palsu ────────────────────────────────────────────────────────────────────────────────────────
    async def command(self, cmd, *a, **k):
        name = cmd if isinstance(cmd, str) else next(iter(cmd))
        if name in ("hello", "isMaster", "ismaster"):
            out = {"ok": 1.0, "isWritablePrimary": True, "maxWireVersion": 21}
            if self.supports_tx:
                out.update(setName="rs0", logicalSessionTimeoutMinutes=30)
            return out
        return await self._mdb.command(cmd, *a, **k)

    def snapshot(self) -> dict:
        d = self._mdb.delegate
        return {n: copy.deepcopy(list(d[n].find({}))) for n in d.list_collection_names()}

    def restore(self, snap: dict) -> None:
        d = self._mdb.delegate
        for n in d.list_collection_names():
            if n not in snap:
                d.drop_collection(n)
                continue
            d[n].delete_many({})
            if snap[n]:
                d[n].insert_many(copy.deepcopy(snap[n]))

    def fail_on(self, coll: str, op: str, exc: BaseException) -> None:
        self.faults.append((coll, op, exc))

    def sessions_for(self, coll: str, op: str) -> list:
        return [s for c, o, s in self.calls if c == coll and o == op]

    # ── akses koleksi ────────────────────────────────────────────────────────────────────────────────────────────
    def __getattr__(self, name: str):
        attr = getattr(self._mdb, name)
        return TxCollection(attr, self) if isinstance(attr, AsyncIOMotorCollection) else attr

    def __getitem__(self, name: str):
        return TxCollection(self._mdb[name], self)

    def get_collection(self, name: str, *a, **k):
        return TxCollection(self._mdb.get_collection(name, *a, **k), self)
