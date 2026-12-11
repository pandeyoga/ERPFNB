"""Pemetaan Akun (audit 30 Nov F3b): katalog berlabel + status, validasi jenis/postable, simpan mempertahankan override
per toko, isi otomatis dari kode akun standar, Finance (`finance.coa.manage`) boleh menulis COA. Tanpa jaringan."""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["glmap"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


FM = {"id": "u-fm", "email": "fm@contoh.com", "outlet_ids": ["*"], "role_ids": [], "permissions": ["finance.coa.manage"]}


def test_list_save_autofill(db):
    from core.exceptions import ValidationError
    from seed import seed_production as sp
    from services import gl_mapping, gl_mapping_admin as gma

    async def go():
        await sp.init_production(email="owner@contoh.com", password="Rahasia#12345")
        await gl_mapping.ensure_default_accounts()
        coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({}, {"code": 1, "id": 1})}
        state = await gma.list_mapping()
        assert state["summary"]["invalid"] == 0 and state["summary"]["missing_required"] == 0
        assert {r["group"] for r in state["rows"]} == set(gma.GROUPS)

        with pytest.raises(ValidationError):                       # akun beban untuk kas → jenis salah
            await gma.save_mapping({"cash_on_hand": coa["5101"]}, user=FM)
        with pytest.raises(ValidationError):                       # akun header
            await gma.save_mapping({"cash_on_hand": coa["1100"]}, user=FM)
        with pytest.raises(ValidationError):                       # wajib tidak boleh dikosongkan
            await gma.save_mapping({"output_vat": None}, user=FM)

        # per toko: default berubah, override toko tetap
        raw = (await db.system_settings.find_one({"key": "gl_mapping"}))["value"]
        raw["petty_cash"] = {"default": coa["1102"], "outlet-x": coa["1102"]}
        await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {"value": raw}})
        out = await gma.save_mapping({"petty_cash": coa["1101"], "cash_on_hand": coa["1110"]}, user=FM)
        pc = next(r for r in out["rows"] if r["key"] == "petty_cash")
        assert pc["coa_code"] == "1101" and pc["outlet_overrides"] == 1
        assert await gl_mapping.resolve("petty_cash", scope_outlet_id="outlet-x") == coa["1102"]
        assert await gl_mapping.resolve("cash_on_hand") == coa["1110"]                 # cache di-invalidate

        # isi otomatis: kunci rusak/kosong diisi dari kode bawaan, yang benar tidak ditimpa
        raw = (await db.system_settings.find_one({"key": "gl_mapping"}))["value"]
        raw["output_vat"] = "hilang"
        raw.pop("bank_charges", None)
        await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {"value": raw}})
        gl_mapping.invalidate_cache()
        res = await gma.autofill(user=FM)
        assert set(res["filled"]) >= {"output_vat", "bank_charges"} and "cash_on_hand" not in res["filled"]
        assert await gl_mapping.resolve("cash_on_hand") == coa["1110"]
        assert res["summary"]["invalid"] == 0
        assert await db.audit_log.count_documents({"entity_type": "gl_mapping"}) >= 2
    run(go())


def test_finance_can_write_coa_only(db):
    from core.exceptions import ForbiddenError
    from routers import master

    master._guard_write("chart-of-accounts", FM)
    with pytest.raises(ForbiddenError):
        master._guard_write("vendors", FM)
