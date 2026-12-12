"""Fixture bersama tes regresi audit data 2026-12-12 (T1). Tanpa jaringan/DB nyata: mongomock_motor.

Konvensi: tes menguji PERILAKU BENAR. Temuan yang belum diperbaiki ditandai
`@pytest.mark.xfail(strict=True, reason="<ID gabungan> / <ID asal> — ringkas")`; begitu perbaikan masuk, tes jadi XPASS
(strict → GAGAL) sehingga tanda xfail wajib dilepas. Jangan menambah tes xfail untuk temuan yang sedang dikerjakan
agen P0 (mereka menulis tes regresinya sendiri).
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db


def run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["audit_regression"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


@pytest.fixture()
def seeded(db):
    """Produksi minimal lewat produsen asli (CLAUDE.md: tes kontrak)."""
    from seed import seed_production as sp
    from services import gl_mapping

    async def go():
        await sp.init_production(email="owner@contoh.com", password="Rahasia#12345")
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
    run(go())
    return db


@pytest.fixture()
def series(db):
    """Deret nomor dokumen minimal (PO/GR/OPN/PR) seperti hasil seed produksi."""
    async def go():
        for c in ("PO", "GR", "OPN", "PR", "PAY", "TRF", "ADJ"):
            await db.number_series.insert_one({"id": "ns-" + c, "code": c, "format": c + "-{0000}", "padding": 4,
                                               "current_value": 0, "reset": "never", "deleted_at": None})
    run(go())
    return db
