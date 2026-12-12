"""Beranda AI-native: "Perlu tindakan" & checklist persiapan sesuai izin pengguna. Tanpa jaringan (mongomock)."""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["home"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    return mdb


def test_home_summary_per_role(db):
    from seed import seed_production as sp
    from services import home_service

    async def go():
        await sp.init_production(email="owner@contoh.com", password="Rahasia#12345", company="PT Uji")
        admin = await db.users.find_one({})
        s = await home_service.summary(admin)
        steps = {x["id"]: x["done"] for x in s["setup"]}
        assert steps["coa"] is True and steps["brand"] is False and steps["outlet"] is False   # instalasi baru
        assert s["perlu_tindakan"] == [] and s["ai"]["izin"] is True

        await db.ai_actions.insert_one({"id": "a1", "user_id": admin["id"], "status": "pending"})
        await db.anomaly_events.insert_one({"id": "e1", "deleted_at": None, "status": "open", "severity": "severe"})
        s = await home_service.summary(admin)
        ids = {x["id"]: x for x in s["perlu_tindakan"]}
        assert ids["ai_proposals"]["count"] == 1 and ids["findings"]["tone"] == "danger"

        staff = {"id": "u2", "email": "staf@x", "role_ids": [], "permissions": ["outlet.daily_sales.read"], "outlet_ids": []}
        s = await home_service.summary(staff)
        assert s["setup"] == [] and s["ai"]["izin"] is False                                    # bukan admin, tanpa AI
        assert not [x for x in s["perlu_tindakan"] if x["id"] in ("findings", "ai_proposals")]
    run(go())
