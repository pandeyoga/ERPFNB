"""P0-12 (audit data 2026-12-12; prasyarat L-01 / L-02 / L-04): COA & pemetaan akun bawaan produksi harus lengkap.

Dulu installer produksi (`seed.seed_production.init_production`) membuat COA tanpa akun aset tetap, akumulasi & beban
penyusutan, beban piutang tak tertagih, laba/rugi pelepasan aset, utang PPh 21/23/4(2), dan `gl_mapping` tanpa kunci
`bad_debt_expense`, `withholding_pph*`, kunci aset → penyusutan, write-off & PPh potong selalu gagal mencari akun (V1).
Tes kontrak: data dibuat lewat produsen asli (init_production, ensure_default_accounts), konsumen = layar Pemetaan Akun
(`gl_mapping_admin.list_mapping`) dan resolver jurnal (`gl_mapping.resolve`). Tanpa jaringan (mongomock).
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db

NEW_KEYS = {
    "fixed_asset": "1501", "accumulated_depreciation": "1601", "depreciation_expense": "6101",
    "asset_disposal_gain": "4040", "asset_disposal_loss": "6510", "revaluation_surplus": "3004",
    "bad_debt_expense": "6500", "withholding_pph21": "2112", "withholding_pph23": "2113", "withholding_pph42": "2114",
}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p0_coa_mapping"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


FM = {"id": "u-fm", "email": "fm@contoh.com", "outlet_ids": ["*"], "role_ids": [], "permissions": ["finance.coa.manage"]}


async def _init():
    from seed import seed_production as sp
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())


def test_production_install_has_complete_required_mapping(db):
    """P0-12: instalasi produksi baru → summary `missing_required = 0` dan kunci baru terpetakan ke akun standar."""
    from services import gl_mapping, gl_mapping_admin as gma

    async def go():
        await _init()                                            # TANPA ensure_default_accounts: installer sendiri lengkap
        coa = {c["code"]: c async for c in db.chart_of_accounts.find({"deleted_at": None}, {"_id": 0})}
        state = await gma.list_mapping()
        rows = {r["key"]: r for r in state["rows"]}
        for key, code in NEW_KEYS.items():
            assert key in rows, f"{key} tidak ada di katalog Pemetaan Akun"
            assert rows[key]["status"] == "ok" and rows[key]["coa_code"] == code, (key, rows[key])
            assert await gl_mapping.resolve(key) == coa[code]["id"]
        for key in ("fixed_asset", "accumulated_depreciation", "depreciation_expense", "bad_debt_expense",
                    "withholding_pph21", "withholding_pph23", "withholding_pph42"):
            assert rows[key]["required"], key
        assert state["summary"]["missing_required"] == 0 and state["summary"]["invalid"] == 0
        assert state["summary"]["missing_keys"] == []
        # akun kontra-aset bersaldo normal sisi induknya (seperti 4010 Discount) → neraca mengurangi total aset
        assert coa["1601"]["type"] == "asset" and coa["1601"]["is_postable"]
        assert coa["6101"]["type"] == "expense" and coa["6500"]["type"] == "expense"
        assert {coa[c]["type"] for c in ("2112", "2113", "2114")} == {"liability"}
        # kode akun per kategori aset (models/fixed_asset.ASSET_CATEGORIES) ada di COA standar
        from models.fixed_asset import ASSET_CATEGORIES
        assert all(c["coa_code"] in coa and coa[c["coa_code"]]["is_postable"] for c in ASSET_CATEGORIES)
    run(go())


def test_migration_fills_old_install_without_overwriting_user_choices(db):
    """P0-12: instalasi lama (COA/mapping tanpa akun baru) → ensure_default_accounts menambah akun & kunci, idempoten,
    tidak menimpa pilihan pengguna, tidak memakai akun berkode sama yang jenisnya lain, tidak mengisi ulang kunci
    opsional yang sengaja dikosongkan pengguna."""
    from services import gl_mapping, gl_mapping_admin as gma

    async def go():
        await _init()
        # bentuk instalasi lama: akun & kunci P0-12 belum ada
        old_codes = set(NEW_KEYS.values()) - {"1501"} | {"1600", "6000"}
        await db.chart_of_accounts.delete_many({"code": {"$in": sorted(old_codes)}})
        s = await db.system_settings.find_one({"key": "gl_mapping"})
        legacy = {k: v for k, v in s["value"].items() if k not in NEW_KEYS}
        await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {"value": legacy},
                                                                    "$unset": {"defaults_applied": ""}})
        gl_mapping.invalidate_cache()
        before = await gma.list_mapping()
        assert before["summary"]["missing_required"] >= 7                     # pemeriksaan kelengkapan menandai
        assert "bad_debt_expense" in before["summary"]["missing_keys"]

        # pilihan pengguna sebelum migrasi: beban piutang ke akun sendiri; kode 6101 dipakai pengguna untuk akun lain
        await db.chart_of_accounts.insert_many([
            {"id": "coa-user-bd", "code": "6999", "name": "Cadangan Kerugian Piutang", "type": "expense",
             "normal_balance": "Dr", "is_postable": True, "active": True, "deleted_at": None},
            {"id": "coa-user-6101", "code": "6101", "name": "Pendapatan Sewa Ruang", "type": "revenue",
             "normal_balance": "Cr", "is_postable": True, "active": True, "deleted_at": None},
        ])
        await gma.save_mapping({"bad_debt_expense": "coa-user-bd"}, user=FM)

        added = await gl_mapping.ensure_default_accounts()
        assert "bad_debt_expense" not in added and "depreciation_expense" not in added
        assert {"accumulated_depreciation", "withholding_pph23", "withholding_pph42", "asset_disposal_loss"} <= set(added)
        assert await gl_mapping.resolve("bad_debt_expense") == "coa-user-bd"            # tidak ditimpa
        u6101 = await db.chart_of_accounts.find_one({"id": "coa-user-6101"})
        assert u6101["type"] == "revenue" and u6101["name"] == "Pendapatan Sewa Ruang"   # akun pengguna tidak diubah
        state = await gma.list_mapping()
        assert state["summary"]["missing_keys"] == ["depreciation_expense"]              # harus dipilih manual
        hdr = await db.chart_of_accounts.find_one({"code": "1600"})
        acc = await db.chart_of_accounts.find_one({"code": "1601"})
        assert hdr and hdr["is_postable"] is False and acc["parent_id"] == hdr["id"]

        n_coa = await db.chart_of_accounts.count_documents({})
        assert await gl_mapping.ensure_default_accounts() == []                          # idempoten
        assert await db.chart_of_accounts.count_documents({}) == n_coa

        # kunci opsional yang dikosongkan pengguna tidak diisi ulang tiap startup
        await gma.save_mapping({"revaluation_surplus": None}, user=FM)
        assert await gl_mapping.ensure_default_accounts() == []
        assert not (await gl_mapping.get_mapping()).get("revaluation_surplus")
    run(go())


def test_missing_mapping_is_a_4xx_with_guidance(db):
    """P0-12 / L-01 / L-02: kunci wajib kosong → transaksi ditolak 4xx yang menunjuk layar Pemetaan Akun (dulu 500)."""
    from core.exceptions import AuroraException
    from services import gl_mapping

    async def go():
        await _init()
        s = await db.system_settings.find_one({"key": "gl_mapping"})
        await db.system_settings.update_one({"key": "gl_mapping"},
                                            {"$set": {"value": {k: v for k, v in s["value"].items()
                                                                if k != "bad_debt_expense"}}})
        gl_mapping.invalidate_cache()
        with pytest.raises(AuroraException) as ei:
            await gl_mapping.resolve("bad_debt_expense")
        assert 400 <= ei.value.status_code < 500 and ei.value.code == "GL_MAPPING_MISSING"
        assert "Pemetaan Akun" in ei.value.message
    run(go())
