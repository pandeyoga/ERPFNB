"""Kesehatan index unik (audit data 2026-12-12: P1-6 / L-36 bagian index, L-07 / R1-07).

Dulu index unik yang gagal dibuat karena data lama kembar hanya di-log (`_unique_or_warn` di luar `ensure_indexes`
bahkan tidak tercatat di INDEX_FAILURES) → /api/health tetap `ok`, penjaga keunikan diam-diam tidak ada. Sekarang:
semua kegagalan tercatat; /api/health tetap HTTP 200 (liveness — install.sh/deploy-e2e.sh) tetapi `status: degraded`
dengan daftar `koleksi.index` (tanpa isi galat yang bisa memuat nilai data); rincian tersanitasi di Admin › Monitoring
(/api/admin/metrics). Data kembar dibuat lewat produsen asli (notifikasi ber-id tetap). Tanpa jaringan.
"""
import asyncio

import httpx
import mongomock_motor
import pytest

from core import db as core_db


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1_index_health"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.setattr(core_db, "INDEX_FAILURES", [])
    return mdb


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


def test_unique_or_warn_outside_ensure_indexes_is_recorded(db):
    """`_unique_or_warn` dipanggil migrasi dengan koleksi mentah (services/data_migrations.py) — dulu hanya log."""
    async def go():
        await db.customers.insert_many([{"id": "c1", "phone_key": "0811"}, {"id": "c2", "phone_key": "0811"}])
        await core_db._unique_or_warn(db.customers, [("phone_key", 1)], "customers_phone_key_unique")
        await core_db._unique_or_warn(db.customers, [("phone_key", 1)], "customers_phone_key_unique")   # tidak dobel
        assert [(f["collection"], f["index"]) for f in core_db.INDEX_FAILURES] == [
            ("customers", "customers_phone_key_unique")]

    run(go())


def test_health_is_degraded_but_alive_when_unique_index_fails(db, app):
    """Notifikasi kembar (id sama, data lama) → index unik `id` gagal saat startup → /api/health 200 + degraded +
    nama index; `db_transactions` tetap ada (deploy-e2e.sh); nilai kembar tidak bocor ke endpoint publik. Admin ›
    Monitoring menampilkan rinciannya."""
    from core.security import create_access_token
    from services import notification_service

    async def go():
        for _ in range(2):
            await notification_service.push(user_id="u1", type="info", title="Halo", notif_id="kembar-rahasia-01")
        await core_db.ensure_indexes()
        failed = {(f["collection"], f["index"]) for f in core_db.INDEX_FAILURES}
        assert any(c == "notifications" for c, _ in failed), failed
        names = sorted(f"{c}.{i}" for c, i in failed)

        await db.roles.insert_one({"id": "r-sa", "code": "SUPER_ADMIN", "permissions": ["*"], "deleted_at": None})
        await db.users.insert_one({"id": "u-sa", "email": "sa@uji.test", "role_ids": ["r-sa"], "status": "active",
                                   "is_active": True, "deleted_at": None, "outlet_ids": ["*"]})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.internal") as c:
            r = await c.get("/api/health")
            assert r.status_code == 200
            data = r.json()["data"]
            assert data["status"] == "degraded" and "index_failures" in data["degraded_reasons"]
            assert data["index_failures"] == names and "db_transactions" in data
            assert "kembar-rahasia-01" not in r.text and "E11000" not in r.text
            hdr = {"Authorization": f"Bearer {create_access_token('u-sa', {'email': 'sa@uji.test'})}"}
            m = await c.get("/api/admin/metrics", headers=hdr)
            assert m.status_code == 200, m.text
            rows = m.json()["data"]["index_failures"]
            assert {(x["collection"], x["index"]) for x in rows} == failed and all(x["error"] for x in rows)

        core_db.INDEX_FAILURES.clear()
        from services.metrics_service import health_extended
        assert (await health_extended())["status"] == "ok"

    run(go())


def test_index_error_details_are_sanitized():
    """Pesan E11000 asli memuat nilai field unik (nomor dokumen, email, telepon) — disamarkan di Monitoring."""
    from services.metrics_service import sanitize_error
    raw = ("E11000 duplicate key error collection: erp.customers index: customers_email_unique dup key: "
           "{ email: \"pelanggan@contoh.test\" }, full error: {'index': 0, 'code': 11000, "
           "'keyValue': {'email': 'pelanggan@contoh.test'}}")
    out = sanitize_error(raw)
    assert "pelanggan@contoh.test" not in out and "customers_email_unique" in out and "dup key: {…}" in out
