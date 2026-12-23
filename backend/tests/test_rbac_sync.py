"""Izin bawaan peran (`services/rbac_sync.py`) — tanpa jaringan.

Bug (2026-12-23): `install.sh` menyalakan backend di DB kosong SEBELUM seed membuat peran. `ensure_rbac_grants` menandai semua
izin "sudah diterapkan" walau perannya belum ada → di setiap instalasi baru semua peran selain Super Admin kehilangan izin
bawaannya (FINANCE_MANAGER 30 izin) dan restart tidak memperbaikinya. Peran OWNER bahkan tidak dibuat seed produksi.
Semua tes yang ada memanggil sinkronisasi SESUDAH peran dibuat, jadi tidak ada yang menangkapnya.
"""
import json
import re

import pytest

from services import rbac_sync
from tests.inprocess_api import fresh_db, run

PW = "Uji#Acak-2026x"


async def _boot():
    await rbac_sync.ensure_owner_role()
    await rbac_sync.ensure_rbac_grants()
    await rbac_sync.ensure_role_defaults()


async def _seed_prod():
    from seed import seed_production as sp
    return await sp.init_production(email="pemilik@contoh.com", password=PW)


async def _missing(db) -> dict:
    """{kode peran: izin bawaan yang tidak dimiliki / tidak tercatat sebagai bawaan}; kosong = lengkap."""
    out = {}
    for code, perms in rbac_sync.GRANTS.items():
        r = await db.roles.find_one({"code": code, "deleted_at": None})
        if not r:
            out[code] = "peran tidak ada"
            continue
        if "*" in r["permissions"]:
            continue
        lack = [p for p in perms if p not in r["permissions"] or p not in (r.get("default_permissions") or [])]
        if lack:
            out[code] = lack
    return out


@pytest.mark.parametrize("boot_dulu", [True, False], ids=["install.sh: boot lalu seed", "seed lalu boot"])
def test_instalasi_baru_semua_peran_dapat_izin_bawaan(monkeypatch, boot_dulu):
    db = fresh_db(monkeypatch, f"rbac_{boot_dulu}")

    async def go():
        if boot_dulu:
            await _boot()                                       # DB kosong
        await _seed_prod()
        tanpa_restart = await _missing(db)                       # install.sh tidak merestart backend sesudah seed
        await _boot()
        return tanpa_restart, await _missing(db)
    assert run(go()) == ({}, {})


def test_mode_demo_dua_kali_seed_izin_lengkap(monkeypatch):
    """`install.sh` mode demo: boot di DB kosong → seed demo (peran dihapus & dibuat ulang tiap seed), tanpa restart."""
    db = fresh_db(monkeypatch, "rbac_demo")
    from seed import seed_demo
    from tests.test_p2_seed_demo import _offline
    _offline(monkeypatch, seed_demo)

    async def go():
        await _boot()
        await seed_demo.seed()
        pertama = await _missing(db)
        await seed_demo.seed()
        return pertama, await _missing(db), await db.roles.count_documents({"code": "OWNER"})
    assert run(go()) == ({}, {}, 1)


def test_instalasi_lama_yang_terlanjur_rusak_dipulihkan_saat_boot(monkeypatch):
    """Keadaan persis akibat versi lama: ledger penuh, peran tanpa izin bawaan, snapshot bawaan ikut kurang, tanpa OWNER."""
    db = fresh_db(monkeypatch, "rbac_rusak")
    from seed.seed_demo import ROLES

    async def go():
        semua = sorted(f"{c}:{p}" for c, ps in rbac_sync.GRANTS.items() for p in ps)
        await db.system_settings.insert_one({"key": "rbac_grants_applied", "value": semua})
        for r in ROLES:
            if r["code"] == "OWNER":
                continue
            await db.roles.insert_one({"id": f"r-{r['code']}", **r, "permissions": list(r["permissions"]),
                                       "default_permissions": list(r["permissions"]), "deleted_at": None})
        rusak = await _missing(db)
        await _boot()
        return rusak, await _missing(db), await db.users.count_documents({"role_ids": {"$ne": []}})
    rusak, sesudah, _ = run(go())
    assert len(rusak["FINANCE_MANAGER"]) >= 30 and rusak["OWNER"] == "peran tidak ada"
    assert sesudah == {}


def test_izin_yang_dicabut_admin_tidak_kembali(monkeypatch):
    db = fresh_db(monkeypatch, "rbac_cabut")

    async def go():
        await _seed_prod()
        await db.roles.update_one({"code": "FINANCE_MANAGER"}, {"$pull": {"permissions": "tax.efaktur.export"}})
        # peran buatan admin dengan kode yang sama (bukan bawaan): izinnya milik admin, ledger mencegah pemberian ulang
        await db.roles.update_one({"code": "GM"}, {"$set": {"is_system": False, "permissions": ["x.y"]},
                                                   "$unset": {"default_permissions": ""}})
        await _boot()
        await _boot()
        fm = await db.roles.find_one({"code": "FINANCE_MANAGER"})
        gm = await db.roles.find_one({"code": "GM"})
        return fm, gm
    fm, gm = run(go())
    assert "tax.efaktur.export" not in fm["permissions"] and "tax.efaktur.export" in fm["default_permissions"]
    assert gm["permissions"] == ["x.y"]


def test_peran_owner_tidak_dibuat_ulang_dan_tidak_di_db_kosong(monkeypatch):
    db = fresh_db(monkeypatch, "rbac_owner")

    async def go():
        kosong = await rbac_sync.ensure_owner_role()
        await _seed_prod()
        ada = await rbac_sync.ensure_owner_role()
        await db.roles.update_one({"code": "OWNER"}, {"$set": {"deleted_at": "2026-12-01T00:00:00+00:00"}})   # dihapus admin
        dihapus = await rbac_sync.ensure_owner_role()
        return kosong, ada, dihapus, await db.roles.count_documents({"code": "OWNER"})
    assert run(go()) == (False, False, False, 1)


def test_keputusan_pemilik_cms_owner_dan_lb_fund_finance_manager(monkeypatch):
    db = fresh_db(monkeypatch, "rbac_keputusan")

    async def go():
        await _seed_prod()
        return {r["code"]: set(r["permissions"]) async for r in db.roles.find({})}
    roles = run(go())
    cms = {"admin.cms.read", "admin.cms.write"}
    assert cms <= roles["OWNER"]
    assert [c for c, p in roles.items() if p & cms and "*" not in p] == ["OWNER"]
    assert "hr.lb_fund.read" in roles["FINANCE_MANAGER"]
    # Finance Staff sengaja tidak: izin `hr.*` membuka portal SDM & ringkasannya
    assert not [p for p in roles["FINANCE_STAFF"] if p.startswith("hr.")]


# ───────────── urutan boot/seed tidak boleh memengaruhi isi DB (mencakup SEMUA langkah startup, bukan hanya izin) ─────────────

_LEWATI = {"audit_logs", "schema_migrations", "db_locks", "app_logs", "error_logs"}
_BERUBAH = re.compile(r"(^|_)(id|ids|at|ts)$|^_id$|password_hash|^created_by$|^updated_by$")


def _norm(v):
    if isinstance(v, dict):
        return {str(k): _norm(x) for k, x in v.items() if not _BERUBAH.search(str(k))}
    if isinstance(v, list):
        return sorted(json.dumps(_norm(x), sort_keys=True, default=str) for x in v)
    return "<id>" if isinstance(v, str) and re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", v) else v


async def _isi(db) -> dict:
    out = {}
    for c in await db.list_collection_names():
        if c not in _LEWATI:
            rows = sorted([json.dumps(_norm(d), sort_keys=True, default=str) async for d in db[c].find({})])
            if rows:
                out[c] = rows
    return out


def _server_tanpa_mongo(monkeypatch):
    """`server` yang lifespan-nya bisa dijalankan dengan DB palsu yang sudah terpasang."""
    import server
    from core import object_storage

    async def _nihil(*_a, **_k):
        return None
    monkeypatch.setattr(server, "init_db", _nihil)
    monkeypatch.setattr(server, "close_db", _nihil)
    monkeypatch.setattr(object_storage, "init_storage", lambda *a, **k: None)
    return server


def test_startup_mencatat_peran_wajib_2fa_yang_tak_dikenal(monkeypatch):
    """MFA_REQUIRED_ROLES di .env salah ketik → dulu 2FA diam-diam tidak dipaksakan. Diperiksa sesudah peran dibuat."""
    from core import runtime_config
    from services import mfa_service
    server = _server_tanpa_mongo(monkeypatch)
    db = fresh_db(monkeypatch, "mfa_boot")
    lines = []
    monkeypatch.setattr(mfa_service.logger, "error", lambda msg, *a: lines.append(msg % a))
    monkeypatch.setenv("MFA_REQUIRED_ROLES", "OWNER,SUPERADMIN")
    runtime_config.invalidate()

    async def go():
        await db.roles.insert_one({"id": "r-sa", "code": "SUPER_ADMIN", "name": "Super Admin", "permissions": ["*"],
                                   "deleted_at": None})
        async with server.app.router.lifespan_context(server.app):
            pass
    try:
        run(go())
    finally:
        runtime_config.invalidate()
    assert len(lines) == 1 and "tak dikenal: SUPERADMIN " in lines[0]      # OWNER sudah dibuat boot yang sama


def test_startup_di_db_kosong_lalu_seed_sama_dengan_seed_lalu_startup(monkeypatch):
    server = _server_tanpa_mongo(monkeypatch)

    def skenario(nama, boot_dulu):
        db = fresh_db(monkeypatch, nama)

        async def startup():
            async with server.app.router.lifespan_context(server.app):
                pass

        async def go():
            if boot_dulu:
                await startup()
            await _seed_prod()
            await startup()
            return await _isi(db)
        return run(go())
    a, b = skenario("urut_a", True), skenario("urut_b", False)
    assert set(a) == set(b)
    beda = {c: (sorted(set(a[c]) - set(b[c]))[:2], sorted(set(b[c]) - set(a[c]))[:2]) for c in a if a[c] != b[c]}
    assert beda == {}
