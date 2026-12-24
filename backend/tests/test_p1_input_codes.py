"""S-22 (R6-04, E-48) regex dari input pengguna + S-32 (R6-10) kode referral/voucher CSPRNG & unik (audit data 2026-12-12).

S-22: nilai pengguna (nama baris KDO/BDO, parameter `period`/`year`) dipakai mentah sebagai `$regex` → `"Ayam (potong"`
500, `".*"` cocok ke item mana pun, `period="2026-1."` mencampur bulan. Sekarang lewat `utils/mongo_regex.py`
(`re.escape`); tes statis menjaga agar tidak ada `$regex` non-literal tanpa escape di kode aplikasi.
S-32: kode referral 4 karakter & voucher dari `random` → `secrets` (8/10 karakter) + index unik + buat ulang bila
bertabrakan. Tanpa jaringan.
"""
import ast
import asyncio
import os
import re

import mongomock_motor
import pytest

from core import db as core_db

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1_input_codes"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


# ── S-22 ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def _is_escaped(node) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "escape":
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "join":
        return len(node.args) == 1 and isinstance(node.args[0], ast.GeneratorExp) and _is_escaped(node.args[0].elt)
    if isinstance(node, ast.JoinedStr):
        return all(isinstance(v, ast.Constant) or _is_escaped(getattr(v, "value", None)) for v in node.values)
    return False


def _raw_regex_sites() -> list[str]:
    out = []
    for sub in ("services", "routers", "core", "utils", "models"):
        for d, _dirs, files in os.walk(os.path.join(BACKEND, sub)):
            for f in files:
                if not f.endswith(".py"):
                    continue
                path = os.path.join(d, f)
                tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Dict):
                        continue
                    for k, v in zip(node.keys, node.values):
                        if isinstance(k, ast.Constant) and k.value == "$regex" and not _is_escaped(v):
                            out.append(f"{os.path.relpath(path, BACKEND)}:{node.lineno}")
    return out


# Kunci internal (bukan input pengguna) — kode mati, tidak dipanggil (penomoran cuti memakai utils.number_series).
_ALLOWED_RAW = {"models/leave_request.py"}


def test_tidak_ada_regex_mentah_dari_variabel():
    bad = [s for s in _raw_regex_sites() if s.split(":")[0] not in _ALLOWED_RAW]
    assert bad == [], "pakai utils.mongo_regex.prefix_match/exact_ci atau re.escape: " + ", ".join(bad)


def test_helper_regex_mencocokkan_teks_apa_adanya():
    from utils.mongo_regex import exact_ci, prefix_match

    async def go():
        c = mongomock_motor.AsyncMongoMockClient()["rx"]["items"]
        await c.insert_many([{"name": "Ayam (potong)", "d": "2026-12-03"}, {"name": "Beras", "d": "2026-11-03"}])
        assert [d["name"] async for d in c.find({"name": exact_ci("ayam (POTONG)")})] == ["Ayam (potong)"]
        assert [d async for d in c.find({"name": exact_ci(".*")})] == []
        assert [d async for d in c.find({"name": exact_ci("Ayam (potong")})] == []
        assert [d["d"] async for d in c.find({"d": prefix_match("2026-12")})] == ["2026-12-03"]
        assert [d async for d in c.find({"d": prefix_match("2026-1.")})] == []
        assert [d async for d in c.find({"d": prefix_match("....")})] == []
    run(go())


def test_daftar_voucher_period_wildcard_tidak_mencampur_bulan(db):
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    fm = {"id": "u-fm", "email": "fm@contoh.com", "outlet_ids": ["*"], "role_ids": [],
          "permissions": ["finance.cash_bank.read", "finance.cash_bank.manage", "finance.voucher.create",
                          "finance.voucher.approve", "finance.voucher.approve_high"]}

    async def go():
        await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
        kas = await cb.save_account({"code": "KAS-1", "name": "Kas", "type": "cash", "gl_account_id": coa["1101"]},
                                    user=fm)
        await cb.create_voucher({"direction": "in", "account_id": kas["id"], "date": "2026-12-03",
                                 "lines": [{"coa_id": coa["1110"], "amount": 10_000}], "submit": False}, user=fm)
        assert len(await cb.list_vouchers(period="2026-12")) == 1
        assert await cb.list_vouchers(period="2026-1.") == []          # dulu: regex "." mencocokkan bulan 10–12
        assert await cb.list_vouchers(period=".*") == []
    run(go())


# ── S-32 ──────────────────────────────────────────────────────────────────────────────────────────────────────────
_ALPHA = "[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]"


def test_format_kode_dan_tidak_berulang(monkeypatch):
    import random
    from services import customer_service, reward_service

    def boom(*a, **k):
        raise AssertionError("random dipakai untuk kode")
    for name in ("choices", "choice", "randint", "random", "sample"):
        monkeypatch.setattr(random, name, boom)
    refs = {customer_service.generate_referral_code() for _ in range(2000)}
    vouchers = {reward_service.generate_voucher_code() for _ in range(2000)}
    assert len(refs) == 2000 and len(vouchers) == 2000
    assert all(re.fullmatch(f"TORA-{_ALPHA}{{8}}", r) for r in refs)
    assert all(re.fullmatch(f"{_ALPHA}{{10}}", v) for v in vouchers)


def test_index_unik_kode_dibuat(db):
    run(core_db.ensure_indexes())
    assert core_db.INDEX_FAILURES == []
    cust = run(db.customers.index_information())["customers_referral_code_unique"]
    red = run(db.redemptions.index_information())["redemptions_voucher_code_unique"]
    assert cust["unique"] and cust["partialFilterExpression"] == {"referral_code": {"$type": "string"}}
    assert red["unique"] and red["partialFilterExpression"] == {"voucher_code": {"$type": "string"}}


def test_referral_bertabrakan_dibuat_ulang_bukan_galat_email(db, monkeypatch):
    from models.customer import CustomerCreate
    from services import customer_service as cs

    async def go():
        await core_db.ensure_indexes()
        codes = iter(["TORA-AAAAAAAA", "TORA-AAAAAAAA", "TORA-BBBBBBBB"])
        monkeypatch.setattr(cs, "generate_referral_code", lambda: next(codes))
        a = await cs.create_customer(db, CustomerCreate(email="a@contoh.com", full_name="A", password="Rahasia#123"))
        b = await cs.create_customer(db, CustomerCreate(email="b@contoh.com", full_name="B", password="Rahasia#123"))
        assert a.referral_code == "TORA-AAAAAAAA" and b.referral_code == "TORA-BBBBBBBB"
        assert await db.customers.count_documents({}) == 2
        with pytest.raises(ValueError):           # galat unik lain (email) tetap diteruskan sebagai pesan pengguna
            await cs.create_customer(db, CustomerCreate(email="a@contoh.com", full_name="A2", password="Rahasia#123"))
    run(go())


def test_voucher_bertabrakan_dibuat_ulang_setelah_poin_dipotong(db, monkeypatch):
    from models.customer import CustomerCreate
    from models.reward import RewardCreate
    from services import customer_service as cs, loyalty_service, reward_service as rs

    async def go():
        await core_db.ensure_indexes()
        c = await cs.create_customer(db, CustomerCreate(email="m@contoh.com", full_name="M", password="Rahasia#123"))
        await loyalty_service.create_transaction(db=db, customer_id=c.id, transaction_type="earn", points=500,
                                                 description="uji", reference_type="test", reference_id="t1")
        reward = await rs.create_reward(db, RewardCreate(name="Diskon", description="x", points_required=100,
                                                         category="voucher", discount_type="percentage", discount_value=10))
        codes = iter(["DUPCODE234", "DUPCODE234", "NEWCODE567"])
        monkeypatch.setattr(rs, "generate_voucher_code", lambda: next(codes))
        r1 = await rs.redeem_reward(db, c.id, reward.id)
        r2 = await rs.redeem_reward(db, c.id, reward.id)
        assert (r1.voucher_code, r2.voucher_code) == ("DUPCODE234", "NEWCODE567")
        assert await db.redemptions.count_documents({}) == 2
        assert (await db.customers.find_one({"id": c.id}))["total_points"] == 300
    run(go())
