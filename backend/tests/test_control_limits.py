"""Batas kontrol yang bisa diganti pemilik (`services/control_limits.py`, keputusan 2026-12-25). Tanpa jaringan."""
import asyncio
from pathlib import Path

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import ValidationError
from services import business_rules_service as rules
from services.control_limits import DEFAULT_LIMITS, get_limits, validate_limits

ADMIN = {"id": "u-admin", "email": "admin@example.test", "permissions": ["*"], "outlet_ids": ["o1", "o2"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["control_limits"]
    monkeypatch.setattr(core_db, "_db", mdb)
    return mdb


async def _rule(scope_type, scope_id, **data):
    return await rules.create_rule({"rule_type": "control_limits_policy", "scope_type": scope_type, "scope_id": scope_id,
                                    "rule_data": data, "name": "Batas", "active": True}, user=ADMIN)


def test_tanpa_aturan_memakai_bawaan(db):
    async def go():
        assert await get_limits() == DEFAULT_LIMITS
    run(go())


def test_yang_lebih_khusus_menang_per_batas(db):
    """Toko yang hanya mengganti satu batas tetap mengikuti brand/Group untuk batas lainnya."""
    async def go():
        await db.outlets.insert_one({"id": "o1", "brand_id": "b1", "code": "O1", "name": "Toko 1"})
        await _rule("group", "*", opname_approval_idr=1_000_000, cash_deposit_days=5)
        await _rule("brand", "b1", opname_approval_idr=750_000)
        await _rule("outlet", "o1", transfer_loss_approval_idr=100_000)
        got = await get_limits(outlet_id="o1")
        assert (got["opname_approval_idr"], got["transfer_loss_approval_idr"], got["cash_deposit_days"]) == (750_000, 100_000, 5)
        assert got["card_settlement_days"] == DEFAULT_LIMITS["card_settlement_days"]
        assert (await get_limits())["opname_approval_idr"] == 1_000_000
    run(go())


def test_batas_kasbon_boleh_dikosongkan(db):
    async def go():
        await _rule("group", "*", advance_max_salary_multiple=None)
        assert (await get_limits())["advance_max_salary_multiple"] is None
    run(go())


@pytest.mark.parametrize("data, teks", [
    ({"opname_approval_idr": -1}, "tidak boleh negatif"),
    ({"opname_approval_idr": None}, "wajib diisi"),
    ({"opname_approval_idr": "abc"}, "harus angka"),
    ({"incentive_max_pct": 5}, "paling besar 100%"),
    ({"cash_deposit_days": 1.5}, "bilangan bulat"),
    ({"opnam": 1}, "tidak dikenal"),
])
def test_isian_salah_ditolak(data, teks):
    with pytest.raises(ValidationError) as e:
        validate_limits(data)
    assert teks in str(e.value.message if hasattr(e.value, "message") else e.value)


def test_layar_mengenal_semua_isian_yang_dijalankan():
    """Setiap isian yang dipakai server punya label & kotak isian di layar; bawaannya selalu diambil dari server."""
    from services._business_rules.inherit import KINDS
    src = (Path(__file__).parents[2] / "frontend/src/components/shared/ruleFields.js").read_text()
    for kind, spec in KINDS.items():
        assert f"  {kind}: " in src
        assert [k for k in spec.defaults if any(f'"{part}"' not in src for part in k.split(".") if part != "enabled")] == []


def test_tombol_buat_default_membuat_batas_kontrol(db):
    async def go():
        await rules.seed_defaults(user=ADMIN)
        kinds = {r["rule_type"] async for r in db.business_rules.find({}, {"rule_type": 1})}
        assert "control_limits_policy" in kinds and "sales_input_schema" not in kinds
    run(go())
