"""P3 / F6 (ADR-0012, docs/money/RENCANA_INTEGER_SEN.md §2–§6): loyalty, voucher, FOC, reservasi & budget toko → sen.

Koleksi: `reservations` (DP), `vouchers` (nilai/terpakai), `customers` (total belanja — poin BUKAN uang),
`loyalty_transactions` (nominal transaksi), `foc_entries`, `lb_fund_ledger`, `outlet_budgets`,
`budget_increase_requests`. `rewards`/`redemptions`: tidak ada field uang ledger (poin & katalog diskon).

- Golden: data dibuat lewat produsen asli (`create_reservation`/`update_deposit`/`update_status`, `issue_vouchers`/
  `redeem_voucher`, `create_foc`, `_lb_ledger_add`, `set_budget`/`bulk_set`/`approve_increase_request`, seed demo CRM
  `build_demo`, `customer_service.create_customer`, `loyalty_service.create_transaction`), lalu semua pembaca F6
  (ringkasan DP keuangan, daftar reservasi, voucher, FOC, LB fund, dasbor HR, budget toko + monitor + heatmap + cek PR,
  analitik CRM) dibandingkan dengan sidik angka yang diambil dari kode SEBELUM konversi — respons rupiah identik.
- Mesin migrasi: dokumen lama tanpa `*_sen` → `migrate_all()` → sen persis, pembaca = golden, `money_mirror` hijau.
- Perilaku uang dalam sen: DP & pengembalian = DP sen persis, redeem ≤ nilai voucher (sen, atomik), tambahan budget
  `inc_pipeline` atomik (paralel tidak hilang). Tanpa jaringan.
"""
import asyncio
import hashlib
import json
import os
import random
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import mongomock_motor
import pytest

from core import db as core_db

OWNER = {"id": "u-f6-owner", "email": "f6-owner@contoh.com", "full_name": "Pemilik F6", "outlet_ids": ["*"],
         "role_ids": ["r-f6-owner"], "permissions": ["*", "finance.sod.override"]}
APPROVER = {"id": "u-f6-exec", "email": "f6-exec@contoh.com", "full_name": "Eksekutif F6", "outlet_ids": ["*"],
            "role_ids": ["r-f6-owner"], "permissions": ["*"]}
F6 = ("reservations", "vouchers", "customers", "loyalty_transactions", "foc_entries", "lb_fund_ledger",
      "outlet_budgets", "budget_increase_requests")
FUTURE = "2026-12-28"


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_money_f6"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


FROZEN = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("Asia/Jakarta"))


@pytest.fixture()
def frozen(monkeypatch):
    """Jam dibekukan (pace budget, batas batal reservasi, analitik CRM, seed demo) → sidik angka stabil di CI."""
    from core import clock
    from seed import seed_crm_demo
    from services import crm_analytics_service

    monkeypatch.setattr(clock, "now_local", lambda: FROZEN.astimezone(clock.TZ))
    monkeypatch.setattr(crm_analytics_service, "NOW", lambda: FROZEN.astimezone(ZoneInfo("UTC")))
    monkeypatch.setattr(seed_crm_demo, "NOW", FROZEN.astimezone(ZoneInfo("UTC")))
    monkeypatch.setattr(seed_crm_demo.pwd_context, "hash", lambda pw: "bcrypt-dinonaktifkan-di-tes")
    return FROZEN


async def _base(db) -> dict:
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_one({"id": "r-f6-owner", "code": "F6_OWNER", "permissions": OWNER["permissions"],
                               "deleted_at": None})
    for u in (OWNER, APPROVER):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.brands.insert_one({"id": "b-1", "code": "BR1", "name": "Brand Satu", "deleted_at": None})
    await db.outlets.insert_many([{"id": f"o-{i}", "code": f"T{i}", "name": f"Toko {i}", "brand_id": "b-1",
                                   "active": True, "deleted_at": None} for i in (1, 2)])
    return {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}


def _resv_body(i: int, **kw) -> dict:
    return {"outlet_id": "o-1" if i % 2 else "o-2", "reservation_date": FUTURE, "reservation_time": f"{9 + i}:00",
            "pax": 2 + i, "customer_name": f"Tamu {i}", "customer_phone": f"081234{i:06d}", **kw}


async def _no_show(rid: str) -> None:
    """Tidak Hadir baru bisa dicatat pada harinya (WIB); tanggal dikembalikan supaya laporan golden tetap sebanding."""
    from core.clock import today_str
    from services._reservation.status import update_status
    col = core_db.get_db().reservations
    await col.update_one({"id": rid}, {"$set": {"reservation_date": today_str()}})
    await update_status(rid, "no_show", user_id=OWNER["id"])
    await col.update_one({"id": rid}, {"$set": {"reservation_date": FUTURE}})


async def _reservations() -> dict:
    from services._reservation.crud import create_reservation, update_reservation
    from services._reservation.status import update_deposit, update_status

    async def mk(i, **kw):
        return await create_reservation(_resv_body(i, **kw), created_by=OWNER["id"], auto_link_member=False)

    r = {}
    r["pending"] = await mk(1, deposit_amount=250_000.55, deposit_status="pending")
    await update_reservation(r["pending"]["id"], {"deposit_amount": 260_000.45}, user_id=OWNER["id"])
    r["paid"] = await mk(2, deposit_amount=125_000.10, deposit_status="paid", dp_payment_method="cash")
    r["refunded"] = await mk(3, deposit_amount=333_333.33, deposit_status="pending")
    await update_deposit(r["refunded"]["id"], user_id=OWNER["id"], deposit_status="paid",
                         dp_payment_method="transfer_bank", dp_reference="TRF-3")
    await update_deposit(r["refunded"]["id"], user_id=OWNER["id"], deposit_status="refunded",
                         dp_payment_method="transfer_bank", reason="batal")
    r["refund_pending"] = await mk(4, deposit_amount=99_999.99, deposit_status="paid", dp_payment_method="cash")
    await update_status(r["refund_pending"]["id"], "cancelled", user_id=OWNER["id"], reason="tamu batal")
    r["forfeited"] = await mk(5, deposit_amount=500_000.01, deposit_status="paid", dp_payment_method="cash")
    await update_status(r["forfeited"]["id"], "confirmed", user_id=OWNER["id"])
    await _no_show(r["forfeited"]["id"])
    await update_deposit(r["forfeited"]["id"], user_id=OWNER["id"], deposit_status="forfeited", reason="tidak datang")
    r["applied"] = await mk(6, deposit_amount=75_000.5, deposit_status="pending")
    await update_deposit(r["applied"]["id"], user_id=OWNER["id"], deposit_status="paid", deposit_amount=80_000.75,
                         dp_payment_method="cash")
    await update_status(r["applied"]["id"], "confirmed", user_id=OWNER["id"])
    await update_deposit(r["applied"]["id"], user_id=OWNER["id"], deposit_status="applied", sales_date=FUTURE)
    r["none"] = await mk(7)
    return r


async def _vouchers_foc_lb() -> dict:
    from services._hr.foc import create_foc
    from services._hr.lb_fund import _lb_ledger_add
    from services._hr.voucher import issue_vouchers, redeem_voucher
    b1 = await issue_vouchers({"value": 50_000.25, "qty": 3, "purpose": "marketing", "outlet_id": "o-1",
                               "expire_date": "2027-06-30"}, user=OWNER)
    b2 = await issue_vouchers({"value": 75_000, "qty": 2, "purpose": "customer_comp", "outlet_id": "o-2",
                               "post_journal": False}, user=OWNER)
    await redeem_voucher(b1["vouchers"][0]["code"], {"amount": 20_000.10, "outlet_id": "o-1", "ref": "STR-1"},
                         user=OWNER)
    await redeem_voucher(b2["vouchers"][0]["code"], {"outlet_id": "o-2"}, user=OWNER)
    await _lb_ledger_add(entry_date="2026-12-01", direction="in", amount=1_000_000.33, source_type="service_charge",
                         source_id="sc-f6", outlet_id="o-1", description="L&B uji")
    f1 = await create_foc({"outlet_id": "o-1", "foc_type": "customer_comp", "amount": 150_000.15,
                           "foc_date": "2026-12-05", "beneficiary": "Tamu komplain"}, user=OWNER)
    f2 = await create_foc({"outlet_id": "o-2", "foc_type": "staff_meal", "foc_date": "2026-12-06",
                           "items": [{"item_name": "Nasi", "qty": 2, "total": 12_500.5},
                                     {"item_name": "Teh", "qty": 1, "total": 7_499.49}]}, user=OWNER)
    await _lb_ledger_add(entry_date="2026-12-07", direction="out", amount=0.1, source_type="adjustment",
                         outlet_id="o-2", description="koreksi")
    return {"b1": b1, "b2": b2, "f1": f1, "f2": f2}


async def _budgets() -> dict:
    from services._outlet_budget import crud, increase
    per = {"period_type": "monthly", "period_key": "2026-12", "period_start": "2026-12-01",
           "period_end": "2026-12-31"}
    b1 = await crud.set_budget({**per, "outlet_id": "o-1", "kdo_budget": 9_000_000.1, "fdo_budget": 5_000_000.05,
                                "bdo_budget": 2_500_000.25, "notes": "awal"}, user=OWNER)
    b1 = await crud.set_budget({**per, "outlet_id": "o-1", "kdo_budget": 10_000_000.1, "fdo_budget": 5_000_000.05,
                                "bdo_budget": 0.0, "alert_threshold_pct": 75.0}, user=OWNER)
    b2 = await crud.set_budget({**per, "outlet_id": "o-2", "budget_mode": "combined",
                                "combined_budget": 12_345_678.9}, user=OWNER)
    await crud.bulk_set({"period_type": "weekly", "period_key": "2026-W50", "period_start": "2026-12-07",
                         "period_end": "2026-12-13", "items": [
                             {"outlet_id": "o-1", "kdo_budget": 2_000_000.5, "fdo_budget": 1_000_000.25},
                             {"outlet_id": "o-2", "budget_mode": "combined", "combined_budget": 3_000_000.75}]},
                        user=OWNER)
    q1 = await increase.create_increase_request({"budget_id": b1["id"], "outlet_id": "o-1", "bucket": "kdo",
                                                 "requested_amount": 1_000_000.5, "reason": "Event",
                                                 "related_pr_id": "pr-x", "related_pr_amount": 1_250_000.4},
                                                user=OWNER)
    await increase.approve_increase_request(q1["id"], user=APPROVER, approved_amount=750_000.25, note="sebagian")
    q2 = await increase.create_increase_request({"budget_id": b2["id"], "outlet_id": "o-2", "bucket": "fdo",
                                                 "requested_amount": 400_000.4, "reason": "Promo"}, user=OWNER)
    await increase.approve_increase_request(q2["id"], user=APPROVER)
    q3 = await increase.create_increase_request({"budget_id": b1["id"], "outlet_id": "o-1", "bucket": "bdo",
                                                 "requested_amount": 99.99, "reason": "Kecil"}, user=OWNER)
    await increase.reject_increase_request(q3["id"], user=APPROVER, note="tidak perlu")
    await increase.create_increase_request({"budget_id": b1["id"], "outlet_id": "o-1", "bucket": "fdo",
                                            "requested_amount": 123_456.78, "reason": "Menunggu"}, user=OWNER)
    return {"b1": b1, "b2": b2}


async def _crm(db) -> None:
    from models.customer import CustomerCreate
    from seed import seed_crm_demo
    from services import customer_service, loyalty_service
    random.seed(6)
    customers, txns = seed_crm_demo.build_demo(24)
    await db.customers.insert_many(customers)
    await db.loyalty_transactions.insert_many(txns)
    c = await customer_service.create_customer(db, CustomerCreate(email="pelanggan.f6@contoh.com",
                                                                   full_name="Pelanggan F6", phone="081299990006",
                                                                   password="Rahasia-uji-F6-1"))
    await loyalty_service.create_transaction(db, c.id, "earn", 120, "Belanja", reference_type="outlet:struk",
                                             reference_id="STR-F6-1", created_by=OWNER["id"], outlet_id="o-1")


async def _build(db) -> dict:
    coa = await _base(db)
    ctx = {"coa": coa, "resv": await _reservations(), **await _vouchers_foc_lb(), **await _budgets()}
    await _crm(db)
    return ctx


_SKIP_KEYS = {"ms", "duration_ms", "generated_at", "as_of", "ran_at"}


def _numbers(x, out: list) -> list:
    if isinstance(x, bool) or x is None:
        return out
    if isinstance(x, (int, float)):
        out.append(round(float(x), 2) + 0.0)
    elif isinstance(x, dict):
        for k, v in x.items():
            if k not in _SKIP_KEYS:
                _numbers(v, out)
    elif isinstance(x, (list, tuple)):
        for v in x:
            _numbers(v, out)
    return out


def _fingerprint(x) -> str:
    nums = sorted(_numbers(x, []))
    return f"{len(nums)}:{round(sum(nums), 2)}:" + hashlib.sha256(json.dumps(nums).encode()).hexdigest()[:16]


_P4_KEYS = {"retained", "dp_refund_amount", "dp_retained_amount"}


def _pre_p4(x):
    """Golden diambil sebelum P4 (pengembalian sebagian DP): kunci baru P4 (`retained` di ringkasan DP,
    `dp_refund_amount`/`dp_retained_amount` di reservasi) dibuang; kunci lama tetap harus identik."""
    if isinstance(x, dict):
        return {k: _pre_p4(v) for k, v in x.items() if k not in _P4_KEYS}
    if isinstance(x, (list, tuple)):
        return [_pre_p4(v) for v in x]
    return x


_M082_READERS = ("budgets", "budget_one", "monitor", "monitor_w", "current", "pr_ok", "pr_over", "pr_zero", "pr_comb")


def _pre_m082(x):
    """Golden diambil sebelum M-082 (anggaran menghitung semua pembelian): bagian baru "lain" & "belanja mendadak" dibuang;
    angka dapur/bar/floor, total, sisa, dan proyeksi lama tetap harus identik."""
    if isinstance(x, dict):
        return {k: _pre_m082(v) for k, v in x.items() if k not in ("other", "urgent", "other_budget", "actual_other", "actual_urgent")}
    return [_pre_m082(v) for v in x] if isinstance(x, (list, tuple)) else x


async def _readers(ctx) -> dict:
    from services import crm_analytics_service as crm
    from services._finance.balances import gl_net
    from services._hr.foc import list_foc
    from services._hr.lb_fund import list_lb_fund
    from services._hr.voucher import list_vouchers
    from services._hr_payroll.dashboard import hr_dashboard
    from services._outlet_budget import crud, increase, lookup, monitoring, pr_check
    from services._reservation.crud import list_reservations
    from services._reservation.reports import finance_deposit_summary
    coa = ctx["coa"]
    pr = {"source": "kdo", "outlet_id": "o-1", "request_date": "2026-12-10"}
    out = {
        "dep_all": _pre_p4(await finance_deposit_summary()),
        "dep_period": _pre_p4(await finance_deposit_summary(period="2026-12", outlet_id=["o-1"])),
        "resv_list": _pre_p4(await list_reservations(per_page=50)),
        "gl_deposit": await gl_net([coa["2170"]]),
        "vouchers": await list_vouchers(),
        "vouchers_o1": await list_vouchers(outlet_ids=["o-1"]),
        "foc": await list_foc(),
        "lb": await list_lb_fund(),
        "lb_o1": await list_lb_fund(outlet_ids=["o-1"]),
        "hr_dash": await hr_dashboard(),
        "hr_dash_o2": await hr_dashboard(outlet_ids=["o-2"]),
        "budgets": await crud.list_budgets(),
        "budget_one": await crud.get_budget(ctx["b1"]["id"]),
        "monitor": await monitoring.monitor_overview(period_type="monthly", period_key="2026-12"),
        "monitor_w": await monitoring.monitor_overview(period_type="weekly", period_key="2026-W50"),
        "heatmap": await monitoring.heatmap(period_type="monthly", period_keys=["2026-12"]),
        "current": await lookup.current_periods_for_outlets(["o-1", "o-2"]),
        "increase": await increase.list_increase_requests(),
        "pr_ok": await pr_check.check_pr_against_budget({**pr, "lines": [{"qty": 3, "unit_cost": 1_000_000.1}]}),
        "pr_over": await pr_check.check_pr_against_budget({**pr, "lines": [{"qty": 12, "est_cost": 1_000_000.1}]}),
        "pr_zero": await pr_check.check_pr_against_budget({**pr, "source": "bdo", "lines": [{"qty": 1,
                                                                                              "unit_cost": 5}]}),
        "pr_comb": await pr_check.check_pr_against_budget({**pr, "outlet_id": "o-2", "source": "fdo",
                                                           "lines": [{"qty": 2, "unit_cost": 6_500_000.3}]}),
        "crm_overview": await crm.overview(),
        "crm_top": await crm.top_customers(),
        "crm_top_visits": await crm.top_customers(sort_by="visit_count"),
        "crm_clv": await crm.clv(),
        "crm_rfm": await crm.rfm(),
        "crm_segments": await crm.segments(),
        "crm_trends": await crm.trends(),
        "crm_retention": await crm.retention(),
        "crm_cohorts": await crm.cohorts(),
    }
    return {k: _pre_m082(v) if k in _M082_READERS else v for k, v in out.items()}


GOLDEN = {   # diambil dari kode SEBELUM konversi (jam beku) dengan P3_GOLDEN_PRINT=1
 "budget_one": "6:31500075.8:eb3989744137e3ca",
 "budgets": "172:209979474.1:1fd157a302826264",
 "crm_clv": "23:92847402.0:d6b2007193cfa91a",
 "crm_cohorts": "20:1306.3:56b2467a142ff24f",
 "crm_overview": "17:81617633.1:e14d94c577fee936",
 "crm_retention": "62:1550.0:06c8340029e51ed4",
 "crm_rfm": "18:168.9:790d4f19cd70eec8",
 "crm_segments": "9:150.0:53d848a19762a551",
 "crm_top": "90:151159502.0:1d02eec5cc2e0a59",
 "crm_top_visits": "90:144193360.0:e7877c71b0e43269",
 "crm_trends": "49:68617525.0:c0006bba27e86e5d",
 "current": "172:209979474.1:1fd157a302826264",
 "dep_all": "24:4420010.98:75989248d4f71c51",
 "dep_period": "17:3280005.37:3a20e5cf6f83a173",
 "foc": "9:190026.13:cdd46074ac46eec9",
 "gl_deposit": "1:-305000.84:0e430af10bcb0b39",
 "heatmap": "6:28495679.7:4adac12f07046b43",
 "hr_dash": "9:1025003.58:1c26a9db3bc3a65c",
 "hr_dash_o2": "9:75000.9:a7c336169c3d6cf2",
 "increase": "7:3923558.72:1993fa5d47dcaa56",
 "lb": "10:4700055.25:ad3c28786eafa0f8",
 "lb_o1": "8:3850054.17:1a512ebd6dd71ef1",
 "monitor": "100:230970280.5:028a4b7cfa9d0f06",
 "monitor_w": "100:48000564.0:223a231e5ebe11b4",
 "pr_comb": "15:51491439.8:1bd7b31746d14e35",
 "pr_ok": "14:45250076.45:012af5c3875abacf",
 "pr_over": "15:55500078.2:f33dce83b6cdebb5",
 "pr_zero": "14:31500080.8:a982ce26afafbd1d",
 "resv_list": "21:1398441.63:a33b0fbcb2467acc",
 "vouchers": "13:395056.85:f9570162e822af2c",
 "vouchers_o1": "9:170054.85:c06b37b189144d0d"
}


async def _f6_consistent(db) -> None:
    """Semua dokumen koleksi sen bertanda versi & `*_sen` = cermin rupiah (invarian harian `money_mirror`)."""
    from services._money.migrate import mirror_report
    rep = await mirror_report()
    assert not any(rep.values()), rep
    for coll in F6:
        assert await db[coll].count_documents({}) > 0, coll
        assert await db[coll].count_documents({"_money_v": {"$ne": 1}}) == 0, coll


def test_f6_golden_readers_identical_after_conversion(db, frozen):
    """§6 F6: pembaca `$sum`/kondisi F6 kini atas `*_sen` → angka rupiah identik dengan kode lama; semua produsen F6
    menulis sen + tanda versi (`money_mirror` hijau)."""
    async def go():
        ctx = await _build(db)
        got = {k: _fingerprint(v) for k, v in (await _readers(ctx)).items()}
        await _f6_consistent(db)
        return got

    got = run(go())
    if os.environ.get("P3_GOLDEN_PRINT"):
        print("GOLDEN = " + json.dumps(got, indent=1, sort_keys=True))
    assert got == GOLDEN


def _legacy(x):
    """Bentuk dokumen sebelum F6: tanpa `*_sen` & tanda versi (rekursif)."""
    if isinstance(x, dict):
        return {k: _legacy(v) for k, v in x.items() if not (k.endswith("_sen") or k == "_money_v")}
    return [_legacy(v) for v in x] if isinstance(x, list) else x


def _no_null_sen(d: dict) -> dict:
    """`x_sen: None` (nominal opsional kosong, mis. approved_amount sebelum disetujui) = sama dengan tidak ada."""
    return {k: v for k, v in d.items() if not (k.endswith("_sen") and v is None)}


def test_f6_migration_backfills_legacy_docs_exactly_and_idempotently(db, frozen):
    """§3: dokumen produsen F6 yang dibuang `*_sen`-nya → `migrate_all()` (server.lifespan) mengisi ulang PERSIS nilai
    yang ditulis produsen (cermin tidak diubah), float bergeser lama dibulatkan HALF_UP, nilai kosong ber-default 0
    hanya untuk field `zero_default`; pembaca = golden; jalan kedua tidak mengubah apa pun (ONCE + `_money_v`)."""
    from services._money.migrate import backfill, migrate_all
    from services._money.spec import MONEY_SPEC

    async def go():
        ctx = await _build(db)
        before = {}
        for coll in MONEY_SPEC:
            async for d in db[coll].find({}):
                before[(coll, d["_id"])] = d
                await db[coll].replace_one({"_id": d["_id"]}, _legacy(d))
        await db.vouchers.insert_one({"id": "v-lama", "code": "VLAMA", "status": "issued", "value": 0.1 + 0.2,
                                      "redeemed_amount": None, "deleted_at": None, "outlet_id": "o-1"})
        await db.reservations.insert_one({"id": "r-lama", "status": "pending", "deposit_status": "none",
                                          "deleted_at": None})
        await db.lb_fund_ledger.insert_one({"id": "lb-lama", "direction": "in", "amount": "1.005",
                                            "balance_after": 1.005, "deleted_at": None})
        out = await migrate_all()
        assert set(out) == set(MONEY_SPEC)
        extra = {"vouchers": 1, "reservations": 1, "lb_fund_ledger": 1}
        for coll in F6:
            assert out[coll]["changed"] == extra.get(coll, 0) + sum(1 for c, _ in before if c == coll), coll
        for (coll, _id), d in before.items():
            assert _no_null_sen(await db[coll].find_one({"_id": _id})) == _no_null_sen(d), (coll, d.get("id"))
        v = await db.vouchers.find_one({"id": "v-lama"})
        assert (v["value_sen"], v["redeemed_amount_sen"], v["value"], v["redeemed_amount"]) == (30, 0, 0.1 + 0.2, None)
        r = await db.reservations.find_one({"id": "r-lama"})
        assert r["deposit_amount_sen"] == 0 and "deposit_amount" not in r
        lb = await db.lb_fund_ledger.find_one({"id": "lb-lama"})
        assert (lb["amount_sen"], lb["balance_after_sen"]) == (101, 101)          # HALF_UP sekali
        for coll, i in (("vouchers", "v-lama"), ("reservations", "r-lama"), ("lb_fund_ledger", "lb-lama")):
            await db[coll].delete_one({"id": i})
        await _f6_consistent(db)
        assert {k: _fingerprint(v) for k, v in (await _readers(ctx)).items()} == GOLDEN
        assert all(v is None for v in (await migrate_all()).values())          # ONCE: sudah diterapkan
        assert (await backfill("vouchers", MONEY_SPEC["vouchers"]))["changed"] == 0

    run(go())


async def call(app, method: str, path: str, body=None):
    import uuid
    from core.security import create_access_token
    h = {"Authorization": f"Bearer {create_access_token(OWNER['id'], {'email': OWNER['email'], 'tv': 0})}",
         "Idempotency-Key": f"f6-{uuid.uuid4().hex}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        return await c.request(method, path, headers=h, json=body)


def test_f6_api_responses_stay_rupiah_without_sen_fields(db, app, frozen):
    """API tetap rupiah (bentuk sama), `*_sen`/`_money_v` tidak bocor (core/db.serialize / response_model) — reservasi,
    laporan DP, voucher, FOC, LB fund, dasbor HR, budget toko, analitik CRM, pelanggan loyalty; tulis lewat HTTP."""
    async def go():
        ctx = await _build(db)
        rid, bid = ctx["resv"]["paid"]["id"], ctx["b1"]["id"]
        cust = await db.customers.find_one({"email": "pelanggan.f6@contoh.com"})
        for path in ("/api/reservations", f"/api/reservations/{rid}", "/api/reservations/reports/deposits",
                     "/api/hr/vouchers", "/api/hr/foc", "/api/hr/lb-fund", "/api/hr/dashboard",
                     "/api/outlet-budget/budgets", f"/api/outlet-budget/budgets/{bid}",
                     "/api/outlet-budget/increase-requests",
                     "/api/outlet-budget/monitor/overview?period_type=monthly&period_key=2026-12",
                     "/api/outlet-budget/monitor/heatmap?period_type=monthly&period_keys=2026-12",
                     "/api/admin/crm/analytics/overview", "/api/admin/crm/analytics/top-customers",
                     "/api/admin/crm/analytics/clv", "/api/admin/crm/analytics/trends",
                     "/api/admin/loyalty/customers", f"/api/admin/loyalty/customers/{cust['id']}"):
            r = await call(app, "GET", path)
            assert r.status_code == 200, (path, r.text[:300])
            assert "_sen" not in r.text and "_money_v" not in r.text, path
        assert (await call(app, "GET", f"/api/reservations/{rid}")).json()["data"]["deposit_amount"] == 125_000.1

        r = await call(app, "POST", "/api/hr/vouchers/issue", {"qty": 1, "value": 12_345.67, "outlet_id": "o-1"})
        assert r.status_code == 200 and "_sen" not in r.text, r.text[:300]
        code = r.json()["data"]["vouchers"][0]["code"]
        raw = await db.vouchers.find_one({"code": code})
        assert (raw["value_sen"], raw["value"], raw["redeemed_amount_sen"]) == (1_234_567, 12_345.67, 0)
        r = await call(app, "POST", f"/api/hr/vouchers/{code}/redeem", {"amount": 12_345.68, "outlet_id": "o-1"})
        assert r.status_code in (400, 422) and "melebihi" in r.text, r.text[:300]
        r = await call(app, "POST", f"/api/hr/vouchers/{code}/redeem", {"amount": 12_345.67, "outlet_id": "o-1"})
        assert r.status_code == 200 and r.json()["data"]["redeemed_amount"] == 12_345.67, r.text[:300]
        assert (await db.vouchers.find_one({"code": code}))["redeemed_amount_sen"] == 1_234_567
        await _f6_consistent(db)

    run(go())


def test_f6_deposit_journals_and_refund_are_exact_dp_sen(db, frozen):
    """DP = kewajiban: jurnal terima, kembalikan & hangus = DP sen tersimpan PERSIS (tidak lebih/kurang); nominal DP
    lunas tidak bisa diubah (bandingan sen persis); nominal tak valid/≤ 0 ditolak tanpa menyentuh dokumen."""
    from core.exceptions import ValidationError
    from services._reservation.crud import create_reservation
    from services._reservation.status import update_deposit, update_status

    async def je_sen(source_type, rid):
        je = await db.journal_entries.find_one({"source_type": source_type, "source_id": rid})
        dr = sum(ln["dr_sen"] for ln in je["lines"])
        assert dr == sum(ln["cr_sen"] for ln in je["lines"]) == je["total_dr_sen"]
        return dr

    async def go():
        await _base(db)
        a = await create_reservation(_resv_body(1, deposit_amount=333_333.335, deposit_status="paid",
                                                dp_payment_method="cash"), created_by=OWNER["id"],
                                     auto_link_member=False)
        raw = await db.reservations.find_one({"id": a["id"]})
        assert (raw["deposit_amount_sen"], raw["deposit_amount"]) == (33_333_334, 333_333.34)     # HALF_UP sekali
        with pytest.raises(ValidationError, match="tidak bisa diubah"):
            await update_deposit(a["id"], user_id=OWNER["id"], deposit_status="paid", deposit_amount=333_333.33)
        await update_deposit(a["id"], user_id=OWNER["id"], deposit_status="paid", deposit_amount=333_333.34,
                             dp_reference="REF-SAMA")                                # nominal sama persis → diterima
        await update_deposit(a["id"], user_id=OWNER["id"], deposit_status="refunded", dp_payment_method="cash")
        assert await je_sen("reservation_deposit", a["id"]) == await je_sen(
            "reservation_deposit_refund", a["id"]) == 33_333_334

        b = await create_reservation(_resv_body(2, deposit_amount=0.01, deposit_status="paid",
                                                dp_payment_method="cash"), created_by=OWNER["id"],
                                     auto_link_member=False)
        await update_status(b["id"], "confirmed", user_id=OWNER["id"])
        await _no_show(b["id"])
        await update_deposit(b["id"], user_id=OWNER["id"], deposit_status="forfeited")
        assert await je_sen("reservation_deposit", b["id"]) == await je_sen("reservation_deposit_forfeit", b["id"]) == 1

        c = await create_reservation(_resv_body(3), created_by=OWNER["id"], auto_link_member=False)
        for bad in (0, -5, 0.004, "abc", float("nan")):
            with pytest.raises(ValidationError):
                await update_deposit(c["id"], user_id=OWNER["id"], deposit_status="pending", deposit_amount=bad)
        raw = await db.reservations.find_one({"id": c["id"]})
        assert (raw["deposit_status"], raw["deposit_amount_sen"], raw["deposit_amount"]) == ("none", 0, 0.0)
        await _f6_consistent_partial(db, ("reservations",))

    run(go())


async def _f6_consistent_partial(db, colls) -> None:
    from services._money.migrate import mirror_report
    rep = await mirror_report()
    assert not any(rep[c] for c in rep), rep
    for coll in colls:
        assert await db[coll].count_documents({"_money_v": {"$ne": 1}}) == 0, coll


def test_f6_concurrent_budget_increases_all_applied_in_sen(db, monkeypatch):
    """Dua permintaan tambahan BERBEDA pada budget & bucket yang sama disetujui bersamaan → keduanya masuk (update
    pipeline atomik `inc_pipeline`, bukan baca-tambah-tulis), cermin rupiah = sen/100; dokumen budget lama tanpa sen
    ditolak (tidak dianggap 0)."""
    from core.exceptions import AuroraException
    from tests.race import race, yield_db_ops
    from services._outlet_budget import crud, increase

    async def go():
        await _base(db)
        per = {"period_type": "monthly", "period_key": "2026-12", "period_start": "2026-12-01",
               "period_end": "2026-12-31", "outlet_id": "o-1"}
        bud = await crud.set_budget({**per, "kdo_budget": 1_000_000.01, "fdo_budget": 0.02}, user=OWNER)
        reqs = [await increase.create_increase_request({"budget_id": bud["id"], "outlet_id": "o-1", "bucket": "kdo",
                                                        "requested_amount": amt, "reason": "Event"}, user=OWNER)
                for amt in (100_000.1, 200_000.2, 0.07)]
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(increase.approve_increase_request(q["id"], user=APPROVER) for q in reqs))
        assert len(ok) == 3 and not errs, errs
        raw = await db.outlet_budgets.find_one({"id": bud["id"]})
        assert (raw["kdo_budget_sen"], raw["total_budget_sen"]) == (130_000_038, 130_000_040)
        assert (raw["kdo_budget"], raw["total_budget"]) == (1_300_000.38, 1_300_000.4)
        await _f6_consistent_partial(db, ("outlet_budgets", "budget_increase_requests"))

        old = await crud.set_budget({**per, "outlet_id": "o-2", "kdo_budget": 5}, user=OWNER)
        await db.outlet_budgets.update_one({"id": old["id"]}, {"$unset": {"kdo_budget_sen": ""}})
        q = await increase.create_increase_request({"budget_id": old["id"], "outlet_id": "o-2", "bucket": "kdo",
                                                    "requested_amount": 1, "reason": "x"}, user=OWNER)
        with pytest.raises(AuroraException):
            await increase.approve_increase_request(q["id"], user=APPROVER)
        assert (await db.outlet_budgets.find_one({"id": old["id"]}))["kdo_budget"] == 5.0
        assert (await db.budget_increase_requests.find_one({"id": q["id"]}))["status"] == "pending"

    run(go())


def test_f6_voucher_redeem_bound_is_atomic_in_sen(db, monkeypatch):
    """Terpakai ≤ nilai dalam sen persis: 1 sen di atas nilai ditolak; redeem bersamaan → satu menang, nominal sen
    tersimpan = yang menang; lb fund saldo berjalan & FOC dari item dijumlah dalam sen."""
    from core.exceptions import ValidationError
    from tests.race import race, yield_db_ops
    from services._hr.foc import create_foc
    from services._hr.lb_fund import _lb_ledger_add, lb_fund_balance
    from services._hr.voucher import issue_vouchers, redeem_voucher

    async def go():
        await _base(db)
        b = await issue_vouchers({"value": 0.3, "qty": 2, "purpose": "marketing", "outlet_id": "o-1",
                                  "post_journal": False}, user=OWNER)
        c1, c2 = (v["code"] for v in b["vouchers"])
        assert (await db.vouchers.find_one({"code": c1}))["value_sen"] == 30
        with pytest.raises(ValidationError, match="melebihi"):
            await redeem_voucher(c1, {"amount": 0.31}, user=OWNER)
        yield_db_ops(monkeypatch)
        ok, errs = await race(redeem_voucher(c1, {"amount": 0.1 + 0.2}, user=OWNER),
                              redeem_voucher(c1, {"amount": 0.29}, user=OWNER))
        assert len(ok) == 1 and len(errs) == 1, errs
        raw = await db.vouchers.find_one({"code": c1})
        assert raw["status"] == "redeemed" and raw["redeemed_amount_sen"] == round(ok[0]["redeemed_amount"] * 100)
        await redeem_voucher(c2, {}, user=OWNER)                             # kosong = senilai voucher
        assert (await db.vouchers.find_one({"code": c2}))["redeemed_amount_sen"] == 30

        for amt in (0.1, 0.2, 0.3):
            await _lb_ledger_add(entry_date="2026-12-01", direction="in", amount=amt, source_type="adjustment",
                                 outlet_id="o-1", description="uji")
        await _lb_ledger_add(entry_date="2026-12-02", direction="out", amount=0.6, source_type="adjustment",
                             outlet_id="o-1", description="uji")
        last = await db.lb_fund_ledger.find_one({"amount_sen": 60, "direction": "out"})
        assert last["balance_after_sen"] == 0 and await lb_fund_balance() == 0.0
        f = await create_foc({"outlet_id": "o-1", "foc_type": "staff_meal", "foc_date": "2026-12-06",
                              "items": [{"item_name": "A", "qty": 1, "total": 0.1}, {"item_name": "B", "qty": 1,
                                                                                     "total": 0.2}]}, user=OWNER)
        assert (await db.foc_entries.find_one({"id": f["id"]}))["amount_sen"] == 30
        await _f6_consistent_partial(db, ("vouchers", "lb_fund_ledger", "foc_entries"))

    run(go())
