"""Pembantu uji konkurensi offline (audit data 2026-12-12, P0-13).

mongomock-motor menjalankan operasi DB tanpa pernah menyerahkan event loop, sehingga dua coroutine `asyncio.gather` tidak
pernah berselang-seling di antara "baca status" dan "tulis status" — race yang nyata di produksi (satu worker uvicorn,
MongoDB lewat jaringan) jadi tersembunyi. `yield_db_ops(monkeypatch)` membungkus setiap operasi async mongomock-motor
dengan `await asyncio.sleep(0)` sebelum dan sesudahnya (meniru round-trip jaringan), hanya selama satu tes.

    def test_klik_ganda(db, monkeypatch):
        yield_db_ops(monkeypatch)
        hasil = run(asyncio.gather(approve(x), approve(x), return_exceptions=True))
        assert sum(not isinstance(r, Exception) for r in hasil) == 1
"""
from __future__ import annotations

import asyncio
import functools
import inspect

import mongomock_motor


def _bases() -> set:
    out: set = set()
    for name in dir(mongomock_motor):
        cls = getattr(mongomock_motor, name)
        if inspect.isclass(cls) and cls.__module__.startswith(("mongomock_motor", "motor")):
            out.update(b for b in cls.__mro__ if b is not object)
    return out


def _wrap(fn):
    @functools.wraps(fn)
    async def w(*a, **k):
        await asyncio.sleep(0)
        r = await fn(*a, **k)
        await asyncio.sleep(0)
        return r
    w._race_yield = True
    return w


def yield_db_ops(monkeypatch) -> None:
    """Aktifkan selang-seling operasi DB untuk tes ini (dipulihkan otomatis oleh monkeypatch)."""
    for cls in _bases():
        for attr, fn in list(vars(cls).items()):
            if inspect.iscoroutinefunction(fn) and not attr.startswith("__") and not getattr(fn, "_race_yield", False):
                monkeypatch.setattr(cls, attr, _wrap(fn))


async def race(*coros):
    """Jalankan coroutine bersamaan; kembalikan (hasil_sukses, galat)."""
    res = await asyncio.gather(*coros, return_exceptions=True)
    return [r for r in res if not isinstance(r, BaseException)], [r for r in res if isinstance(r, BaseException)]
