"""Paket J (uji layar), bagian hadiah loyalty: jenis & nilai potongan voucher (M-284), hadiah barang yang bisa diserahkan
kasir (M-285), pesan WhatsApp member baru. Tanpa jaringan; data lewat route admin, pendaftaran member & penukaran asli.
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from core.clock import today_local
from tests.inprocess_api import client, make_user, run
from tests.race import yield_db_ops
from tests.test_uat_j import PHONE, PW, _erp_outlet, _err, _ok, db  # noqa: F401 — `db` = fixture

REWARDS, REDEEM = "/api/admin/loyalty/rewards", "/api/loyalty/rewards/redeem"
UNSET_LABEL = "Nilai potongan belum diatur"


async def _member(c, adm, points: int = 5000) -> dict:
    """Member terdaftar lewat formulir + poin dari penyesuaian admin → header sesi (dan `mid`)."""
    r = await c.post("/api/loyalty/register", json={"email": "budi@contoh.com", "full_name": "Budi Contoh", "phone": PHONE,
                                                    "password": PW, "consent_membership": True})
    mid = _ok(r)["customer"]["id"]
    cookie = "; ".join(f"{k}={v}" for k, v in r.cookies.items())
    c.cookies.clear()
    _ok(await c.post(f"/api/admin/loyalty/customers/{mid}/adjust-points", headers=adm,
                     json={"points": points, "description": "Modal uji"}))
    return {"mid": mid, "hdr": {"Cookie": cookie}}


async def _reward(c, adm, **over) -> dict:
    return _ok(await c.post(REWARDS, headers=adm, json={"name": "Voucher", "description": "d", "category": "voucher",
                                                       "points_required": 10, **over}))


async def _redeem(c, m, reward_id: str) -> dict:
    return _ok(await c.post(REDEEM, headers=m["hdr"], json={"reward_id": reward_id}))


async def _verify(c, hdr, code: str) -> dict:
    return _ok(await c.get(f"/api/outlet/vouchers/verify/{code}", headers=hdr))


def _draft(outlet_id: str, code: str | None) -> dict:
    return {"outlet_id": outlet_id, "sales_date": today_local().isoformat(), "voucher_code": code,
            "channels": [{"channel": "dine_in", "label": "Dine-in", "gross": 200000, "discount": 0, "net": 200000}],
            "revenue_buckets": [{"bucket": "food", "label": "Food", "amount": 200000}], "payment_breakdown": []}


# ───────────────────────────── M-284 ─────────────────────────────

def test_m284_voucher_reward_must_state_its_benefit(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            base = {"name": "V", "description": "d", "category": "voucher", "points_required": 10}
            for bad in ({}, {"discount_type": "percentage"}, {"discount_type": "percentage", "discount_value": 0},
                        {"discount_type": "percentage", "discount_value": 120}, {"discount_type": "fixed"},
                        {"discount_type": "fixed", "discount_value": -5}, {"discount_type": "lainnya", "discount_value": 5},
                        {"category": "merchandise", "discount_type": "fixed", "discount_value": 5000},
                        {"discount_type": "item", "validity_days": 0}):
                r = await c.post(REWARDS, headers=adm, json={**base, **bad})
                assert r.status_code in (400, 422) and _err(r)["message"], (bad, r.text)
            assert await db.rewards.count_documents({}) == 0
            pct = await _reward(c, adm, discount_type="percentage", discount_value=12.5)
            rp = await _reward(c, adm, discount_type="fixed", discount_value=25000)
            item = await _reward(c, adm, discount_type="item")
            goods = await _reward(c, adm, category="merchandise")                       # barang: tidak perlu diisi
            labels = [x["benefit_label"] for x in (pct, rp, item, goods)]
            assert labels[:2] == ["Potongan 12,5%", "Potongan Rp25.000"]
            assert "Potongan" not in labels[2] + labels[3] and labels[3]
            assert goods["discount_type"] == "item"
            # perubahan tidak bisa membuat voucher tanpa nilai; kolom yang boleh kosong bisa dikosongkan lagi
            url = f"{REWARDS}/{rp['id']}"
            assert (await c.put(url, headers=adm, json={"discount_value": None})).status_code == 400
            assert (await c.put(url, headers=adm, json={"discount_type": "percentage"})).status_code == 400   # 25000%
            assert _ok(await c.put(url, headers=adm, json={"stock": 5, "validity_days": 7}))["stock"] == 5
            back = _ok(await c.put(url, headers=adm, json={"stock": None, "validity_days": None}))
            assert (back["stock"], back["validity_days"]) == (None, None)
            assert _ok(await c.put(url, headers=adm, json={"discount_type": "item"}))["discount_value"] is None
    run(go())


def test_m284_station_member_and_admin_see_the_same_benefit(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            m = await _member(c, adm)
            want = {}
            for name, over in (("Diskon 20% Minuman", {"discount_type": "percentage", "discount_value": 20}),
                               ("Potongan lima belas ribu", {"discount_type": "fixed", "discount_value": 15000}),
                               ("Free Upgrade Kopi", {"discount_type": "item"})):
                rw = await _reward(c, adm, name=name, **over)
                got = await _redeem(c, m, rw["id"])
                want[got["voucher_code"]] = (over["discount_type"], over.get("discount_value"), rw["benefit_label"], rw["id"])
                assert got["benefit_label"] == rw["benefit_label"]
            # nilai voucher yang sudah ditukar tidak ikut berubah saat admin mengubah rewardnya
            first = next(iter(want.values()))
            _ok(await c.put(f"{REWARDS}/{first[3]}", headers=adm, json={"discount_value": 50}))
            for code, (dtype, value, label, _) in want.items():
                v = await _verify(c, adm, code)
                assert (v["valid"], v["discount_type"], v["discount_value"], v["benefit_label"]) == (True, dtype, value, label)
                assert "10000" not in v["message"] and "fixed" not in v["message"]
            for url, hdr in ((f"/api/outlet/vouchers/customer/{m['mid']}", adm),
                             ("/api/loyalty/rewards/my/redemptions", m["hdr"])):
                rows = _ok(await c.get(url, headers=hdr))
                assert all(r["expires_at"].endswith(("Z", "+00:00")) for r in rows), url     # browser tahu ini UTC
                assert {r["voucher_code"]: r["benefit_label"] for r in rows} == {k: w[2] for k, w in want.items()}, url
            rows = (await c.get("/api/admin/loyalty/redemptions", headers=adm)).json()["items"]
            assert {r["voucher_code"]: r["benefit_label"] for r in rows} == {k: w[2] for k, w in want.items()}
    run(go())


def test_m284_daily_sales_takes_only_price_discounts(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid, m = await _erp_outlet(c, adm, "T1", "Toko Satu"), await _member(c, adm)
            codes = {}
            for key, over in (("pct", {"discount_type": "percentage", "discount_value": 20}),
                              ("item", {"discount_type": "item", "name": "Free Dessert"})):
                codes[key] = (await _redeem(c, m, (await _reward(c, adm, **over))["id"]))["voucher_code"]
            v = _ok(await c.post("/api/outlet/vouchers/validate", headers=adm, json={"code": codes["pct"]}))
            assert v["valid"] and (v["discount_type"], v["discount_value"]) == ("percentage", 20)
            d = _ok(await c.post("/api/outlet/daily-sales/draft", headers=adm, json=_draft(oid, codes["pct"])))
            assert d["voucher_discount_amount"] == 40000
            v = _ok(await c.post("/api/outlet/vouchers/validate", headers=adm, json={"code": codes["item"]}))
            assert v["valid"] is False and "Voucher Redemption" in v["message"]
            r = await c.post("/api/outlet/daily-sales/draft", headers=adm, json=_draft(oid, codes["item"]))
            assert r.status_code == 400 and "Voucher Redemption" in _err(r)["message"]
            assert (await _verify(c, adm, codes["item"]))["valid"] is True                 # tetap bisa diserahkan kasir
    run(go())


def test_m284_old_voucher_without_data_is_marked_not_rp10000(db):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid, m = await _erp_outlet(c, adm, "T1", "Toko Satu"), await _member(c, adm)
            rw = await _reward(c, adm, discount_type="item")
            code = (await _redeem(c, m, rw["id"]))["voucher_code"]
            for coll in (db.rewards, db.redemptions):       # data lama: kode sudah di tangan member sebelum isinya diatur
                await coll.update_many({}, {"$unset": {"discount_type": "", "discount_value": ""}})
            v = await _verify(c, adm, code)
            assert (v["valid"], v["discount_type"], v["discount_value"], v["benefit_label"]) == (True, None, None, UNSET_LABEL)
            assert "belum diatur" in v["message"]
            row = _ok(await c.get(REWARDS, headers=adm))[0]
            assert row["benefit_label"] == UNSET_LABEL
            r = await c.post("/api/outlet/daily-sales/draft", headers=adm, json=_draft(oid, code))
            assert r.status_code == 400 and "belum diatur" in _err(r)["message"]
            # mengubah hal lain pada reward lama tetap bisa; setelah admin mengisi nilainya, voucher lama ikut terisi
            _ok(await c.put(f"{REWARDS}/{rw['id']}", headers=adm, json={"description": "baru"}))
            _ok(await c.put(f"{REWARDS}/{rw['id']}", headers=adm, json={"discount_type": "fixed", "discount_value": 30000}))
            d = _ok(await c.post("/api/outlet/daily-sales/draft", headers=adm, json=_draft(oid, code)))
            assert d["voucher_discount_amount"] == 30000
    run(go())


def test_m284_max_discount_setting_caps_rupiah_not_percent(db, monkeypatch):
    from services import voucher_service

    async def rules():
        return {"allow_multiple_per_sale": False, "require_customer_phone": False, "max_discount_amount": 15.0,
                "accepted_formats_hint": ""}
    monkeypatch.setattr(voucher_service, "get_voucher_rules", rules)

    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            m = await _member(c, adm)
            pct = await _redeem(c, m, (await _reward(c, adm, discount_type="percentage", discount_value=20))["id"])
            rp = await _redeem(c, m, (await _reward(c, adm, discount_type="fixed", discount_value=20))["id"])
            v = await _verify(c, adm, pct["voucher_code"])
            assert (v["discount_value"], v["max_discount_amount"]) == (20, 15)          # dulu: 20% menjadi 15%
            assert (await _verify(c, adm, rp["voucher_code"]))["discount_value"] == 15
    run(go())


# ───────────────────────────── M-285 ─────────────────────────────

def test_m285_goods_reward_has_code_and_is_handed_over_once(db, monkeypatch):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid, m = await _erp_outlet(c, adm, "T1", "Toko Satu"), await _member(c, adm)
            cashier = await make_user(db, ["loyalty.read", "loyalty.redemption.create", "loyalty.transaction.create"],
                                      outlet_ids=[oid])
            rw = await _reward(c, adm, name="Tumbler", category="merchandise", stock=3)
            got = await _redeem(c, m, rw["id"])
            assert got["voucher_code"] and got["expires_at"] is None
            mine = _ok(await c.get("/api/loyalty/rewards/my/redemptions", headers=m["hdr"]))
            assert [(x["voucher_code"], x["expires_at"]) for x in mine] == [(got["voucher_code"], None)]
            listed = _ok(await c.get(f"/api/outlet/vouchers/customer/{m['mid']}", headers=cashier))
            assert [x["voucher_code"] for x in listed] == [got["voucher_code"]]
            assert (await _verify(c, cashier, got["voucher_code"]))["valid"] is True
            yield_db_ops(monkeypatch)
            rs = [_ok(r) for r in await asyncio.gather(*(c.post(
                "/api/outlet/vouchers/claim", headers=cashier, json={"code": got["voucher_code"]}) for _ in range(3)))]
            assert sorted(r["success"] for r in rs) == [False, False, True]
            assert {r["status"] for r in rs if not r["success"]} == {"already_claimed"}
            row = await db.redemptions.find_one({"id": got["id"]})
            assert (row["status"], row["claimed_outlet_id"], row["claimed_by_user_id"]) == (
                "claimed", oid, cashier["X-Test-User"])
            assert (await _verify(c, cashier, got["voucher_code"]))["status"] == "used"
            assert _ok(await c.get(f"/api/outlet/vouchers/customer/{m['mid']}", headers=cashier)) == []
    run(go())


def test_m285_old_goods_redemptions_get_a_code_at_startup(db):
    from services.reward_service import assign_missing_redemption_codes

    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            m = await _member(c, adm)
            rw = await _reward(c, adm, category="merchandise")
            old, done = await _redeem(c, m, rw["id"]), await _redeem(c, m, rw["id"])
            await db.redemptions.update_many({}, {"$set": {"voucher_code": None}})                 # keadaan data lama
            await db.redemptions.update_one({"id": done["id"]}, {"$set": {"status": "claimed"}})
            # kasir tidak menerima baris tanpa kode yang tidak bisa diproses
            assert (await assign_missing_redemption_codes())["changed"] == 1
            assert (await assign_missing_redemption_codes())["changed"] == 0
            code = (await db.redemptions.find_one({"id": old["id"]}))["voucher_code"]
            assert code and (await db.redemptions.find_one({"id": done["id"]}))["voucher_code"] is None
            oid = await _erp_outlet(c, adm, "T1", "Toko Satu")
            r = _ok(await c.post("/api/outlet/vouchers/claim", headers=adm, json={"code": code, "outlet_id": oid}))
            assert r["success"] is True
    run(go())


@pytest.mark.parametrize("category,over,days", [
    ("voucher", {"discount_type": "item"}, 30), ("voucher", {"discount_type": "item", "validity_days": 7}, 7),
    ("merchandise", {"validity_days": 90}, 90), ("merchandise", {}, None)])
def test_reward_validity_days_sets_expiry(db, category, over, days):
    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            got = await _redeem(c, await _member(c, adm), (await _reward(c, adm, category=category, **over))["id"])
        if days is None:
            assert got["expires_at"] is None
            return
        left = datetime.fromisoformat(got["expires_at"].replace("Z", "+00:00"))
        left = (left if left.tzinfo else left.replace(tzinfo=timezone.utc)) - datetime.now(timezone.utc)
        assert timedelta(days=days, minutes=-5) < left <= timedelta(days=days)
    run(go())


# ───────────────────────────── J-2: pesan WhatsApp member baru ─────────────────────────────

def test_new_member_whatsapp_does_not_promise_forgot_password(db, monkeypatch):
    from services import whatsapp_service
    sent = []

    async def yes():
        return True

    async def send(*, to, text, **_k):
        sent.append(text)
        return {"sent": True, "status": "ok"}
    monkeypatch.setattr(whatsapp_service, "is_configured", yes)
    monkeypatch.setattr(whatsapp_service, "send_message", send)

    async def go():
        adm = await make_user(db, ["*"])
        async with client() as c:
            oid = await _erp_outlet(c, adm, "T1", "Toko Satu")
            _ok(await c.post("/api/outlet/loyalty/cashier/add-points", headers=adm, json={
                "phone": PHONE, "amount_idr": 100000, "order_ref": "S-1", "outlet_id": oid, "consent_membership": True}))
    run(go())
    # M-289: sandi dibuat lewat tautan (pesan pertama), bukan petunjuk di pesan poin
    assert len(sent) == 2 and "/loyalty/password#" in sent[0] and "+10 poin" in sent[1]
    text = sent[1].lower()
    assert "lupa password" not in text and "ubah password" not in text and "nomor hp ini" in text
