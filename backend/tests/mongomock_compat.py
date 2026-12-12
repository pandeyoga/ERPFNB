"""Penyelaras mongomock 4.3 dengan PyMongo ≥ 4.11 untuk tes offline (audit data 2026-12-12 P1-19 / S-25).

PyMongo ≥ 4.11 memberi argumen `sort=` ke `add_update`/`add_replace` milik builder bulk (`UpdateOne`/`ReplaceOne` di
`bulk_write`), sedangkan `mongomock.collection.BulkOperationBuilder` (versi terakhir 4.3.0) belum mengenalnya → TypeError
di tes, padahal kode produksi benar. Di sini `sort=None` (nilai bawaan PyMongo) dibuang; `sort` berisi nilai ditolak keras
agar tes tidak diam-diam lolos untuk perilaku yang tidak disimulasikan mongomock.

Dipasang sekali oleh `tests/conftest.py`; idempoten. Tidak dipakai kode produksi.
"""
from __future__ import annotations

import functools

_INSTALLED = False


def _drop_sort(fn):
    @functools.wraps(fn)
    def wrapper(self, *args, sort=None, **kwargs):
        if sort is not None:
            raise NotImplementedError("mongomock tidak mendukung sort= pada operasi bulk (UpdateOne/ReplaceOne)")
        return fn(self, *args, **kwargs)
    wrapper._mongomock_compat = True
    return wrapper


def install() -> None:
    global _INSTALLED
    if _INSTALLED:
        return
    try:
        from mongomock.collection import BulkOperationBuilder
    except ImportError:  # pragma: no cover — tes HTTP live tanpa mongomock
        return
    for name in ("add_update", "add_replace"):
        fn = getattr(BulkOperationBuilder, name)
        if not getattr(fn, "_mongomock_compat", False):
            setattr(BulkOperationBuilder, name, _drop_sort(fn))
    _INSTALLED = True
