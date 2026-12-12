"""Inisialisasi database produksi baru (seed_production): konfigurasi dasar + Super Admin tanpa data demo, admin bisa
login & punya akses penuh, GL mapping per toko punya "default" (toko baru otomatis terpetakan), aman dijalankan ulang,
reset password semua pengguna (data demo). Tanpa jaringan (mongomock)."""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["seed_prod"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def test_init_production_admin_can_login_and_journals_resolve(db):
    from core.security import get_user_permissions, verify_password
    from seed import seed_production as sp
    from services import auth_service, gl_mapping

    async def go():
        pw = sp.generate_password()
        assert len(pw) >= 12 and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw)
        out = await sp.init_production(email="Owner@Contoh.com", password=pw, full_name="Pemilik", company="PT Contoh Rasa")
        assert out["created"] and out["email"] == "owner@contoh.com"
        assert await db.users.count_documents({}) == 1                                    # tanpa akun demo
        assert not await db.brands.count_documents({}) and not await db.outlets.count_documents({})
        assert not await db.items.count_documents({}) and not await db.employees.count_documents({})
        assert (await db.groups.find_one({}))["name"] == "PT Contoh Rasa"
        admin = await db.users.find_one({})
        assert verify_password(pw, admin["password_hash"]) and admin["status"] == "active"
        assert "*" in await get_user_permissions(admin)
        res = await auth_service.login("owner@contoh.com", pw)                            # login sungguhan
        assert res
        assert await db.number_series.find_one({"code": "PO"}) and await db.tax_codes.find_one({"code": "PPN-11"})
        assert await db.chart_of_accounts.count_documents({}) > 40
        inv = await gl_mapping.resolve("inventory", scope_outlet_id="toko-baru")          # toko dibuat belakangan
        pc = await gl_mapping.resolve("petty_cash")
        assert inv == (await db.chart_of_accounts.find_one({"code": "1301"}))["id"]
        assert pc == (await db.chart_of_accounts.find_one({"code": "1102"}))["id"]
        again = await sp.init_production(email="lain@contoh.com", password="Rahasia#123")  # aman diulang
        assert again["created"] is False and await db.users.count_documents({}) == 1
        with pytest.raises(ValueError):
            await sp.init_production(email="bukan-email", password="Rahasia#123")
    run(go())


def test_reset_all_passwords_for_demo_data(db):
    from core.security import hash_password, verify_password
    from seed import seed_production as sp

    async def go():
        await db.users.insert_many([{"id": f"u{i}", "email": f"u{i}@x", "password_hash": hash_password("Demo@2026"),
                                     "deleted_at": None, "failed_login_count": 3} for i in range(3)])
        await db.refresh_tokens.insert_one({"id": "t1"})
        assert await sp.reset_all_passwords("Baru#2026xyz") == 3
        for u in await db.users.find({}).to_list(10):
            assert verify_password("Baru#2026xyz", u["password_hash"]) and not verify_password("Demo@2026", u["password_hash"])
        assert not await db.refresh_tokens.count_documents({})                           # sesi lama keluar
        with pytest.raises(ValueError):
            await sp.reset_all_passwords("pendek")
    run(go())


def test_login_page_demo_panel_only_with_public_demo_password(db):
    """Panel "Akun demo" di halaman login hanya tampil bila akun demo bawaan masih memakai password publik."""
    from core.security import hash_password
    from seed import seed_production as sp
    from services import auth_service

    async def go():
        auth_service._demo_cache["at"] = 0.0
        assert await auth_service.demo_accounts_active() is False                       # produksi: tidak ada akun demo
        await db.users.insert_one({"id": "d1", "email": "admin@fnbgroup.id", "status": "active", "deleted_at": None,
                                   "password_hash": hash_password("Demo@2026")})
        auth_service._demo_cache["at"] = 0.0
        assert await auth_service.demo_accounts_active() is True                        # data demo lokal
        await sp.reset_all_passwords("Acak#2026xyz")                                    # install.sh mode demo
        auth_service._demo_cache["at"] = 0.0
        assert await auth_service.demo_accounts_active() is False
    run(go())
