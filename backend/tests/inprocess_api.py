"""Pembantu uji API in-process (tanpa jaringan): aplikasi FastAPI asli di atas mongomock + token Bearer.

    db = fresh_db(monkeypatch, "nama_db")          # mongomock + mode ketat registri koleksi
    hdr = run(make_user(db, ["*"]))                  # pengguna aktif + peran dengan izin tsb → header Authorization
    async with client() as c: r = await c.get("/api/...", headers=hdr)

Pengguna dibuat dengan bentuk yang sama seperti `routers/admin.create_user` (status, role_ids, outlet_ids, deleted_at);
izin selalu lewat dokumen `roles` (sama dengan `core.security.get_user_permissions`).
"""
from __future__ import annotations

import asyncio
import uuid

import httpx
import mongomock_motor

from core import db as core_db


def run(coro):
    return asyncio.run(coro)


def fresh_db(monkeypatch, name: str):
    mdb = mongomock_motor.AsyncMongoMockClient()[name]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.setattr(core_db, "STRICT_COLLECTIONS", True)
    from core import runtime_config
    from core.rate_limiter import limiter
    runtime_config.invalidate()
    limiter._store.clear()      # kuota per menit hidup sepanjang proses: pemakaian berkas tes lain → 429 palsu
    return mdb


def app():
    import server
    return server.app


def client(application=None) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=application or app()), base_url="http://erp.internal",
                             timeout=60)


async def make_user(db, perms: list[str], *, outlet_ids: list[str] | None = None, status: str = "active",
                    uid: str | None = None, email: str | None = None) -> dict:
    """Buat peran + pengguna; kembalikan header Bearer (atribut `_user_id` disisipkan di dict untuk dipakai tes)."""
    from core.security import create_access_token
    uid = uid or f"u-{uuid.uuid4().hex[:8]}"
    rid = f"r-{uid}"
    await db.roles.insert_one({"id": rid, "code": rid.upper(), "name": rid, "permissions": list(perms),
                               "deleted_at": None})
    await db.users.insert_one({"id": uid, "email": email or f"{uid}@contoh.test", "full_name": uid, "status": status,
                               "role_ids": [rid], "outlet_ids": list(outlet_ids if outlet_ids is not None else ["*"]),
                               "brand_ids": [], "deleted_at": None, "failed_login_count": 0, "locked_until": None})
    return {"Authorization": f"Bearer {create_access_token(uid, {'email': email or f'{uid}@contoh.test'})}",
            "X-Test-User": uid}
