"""Paket keputusan P (pemilik, 2026-12-25), bagian 2: service charge menurut hari kerja & disetujui keuangan, batas insentif.

Lewat route asli dengan peran bawaan instalasi produksi; data lewat produsen asli. Tanpa jaringan.
"""
import pytest

from tests.race import race, yield_db_ops
from tests.staff_days import validated_sales
from tests.test_keputusan_p import add_employee, base, limit, ok
from tests.test_p3_hr_races import _code, _show, app, call, db, run  # noqa: F401 — app & db = fixture

SC = "/api/hr/service-charges"
WD = "/api/hr/workdays"
INC = "/api/hr/incentive-runs"
P = "2026-11"
FIN = "/finance/staff-pay?tab="


def msg(r) -> str:
    return r.json()["errors"][0]["message"]


async def sales(db, u, sc: int, rev: int = 10_000_000, *, outlet: str = "o-1", day: str = f"{P}-10") -> None:  # noqa: F811
    await validated_sales(db, day, rev, sc, outlet_id=outlet, maker=u["om"], validator=u["fm"])


def days_body(submit: bool = True, *, outlet: str = "o-1", period: str = P, **days) -> dict:
    return {"period": period, "outlet_id": outlet, "submit": submit,
            "rows": [{"employee_id": k.replace("_", "-"), "days": v} for k, v in days.items()]}


async def team(db) -> dict:  # noqa: F811
    """Instalasi + 4 orang di Toko 1: e-1..e-3 lama, e-4 baru masuk 17 Nov."""
    u = await base(db)
    await add_employee(db, "e-2")
    await add_employee(db, "e-3")
    await add_employee(db, "e-4", join_date=f"{P}-17")
    return u


async def counted(app, u, *, by: str = "hr", **days) -> dict:  # noqa: F811
    await ok(app, "PUT", WD, days_body(**(days or {"e_1": 22, "e_2": 22, "e_3": 22, "e_4": 12})), user=u["om"])
    return await ok(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-1", "lb_pct": 0, "ld_pct": 0}, user=u[by])


# ───────────────────────────── M-362: hari kerja diisi manajer toko ─────────────────────────────

def test_m362_store_fills_days_sends_them_and_shares_follow_days(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        await sales(db, u, 14_570_720)
        sheet = await ok(app, "GET", f"{WD}?period={P}&outlet_id=o-1", user=u["om"])
        assert sheet["status"] == "empty" and [r["days"] for r in sheet["rows"]] == [None] * 4   # bawaan kosong
        assert [r["max_days"] for r in sheet["rows"]] == [30, 30, 30, 14]
        assert "17 Nov 2026" in sheet["rows"][3]["note"]
        # setengah jalan: tersimpan, tetapi belum bisa dikirim maupun dihitung
        draft = await ok(app, "PUT", WD, days_body(False, e_1=22, e_4=12), user=u["om"])
        assert draft["status"] == "draft" and draft["missing"] == 2
        r = await call(app, "PUT", WD, days_body(True, e_1=22), user=u["om"])
        assert r.status_code == 400 and "Karyawan 2, Karyawan 3" in msg(r)
        r = await call(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-1"}, user=u["hr"])
        assert r.status_code == 409 and _code(r) == "WORKDAYS_NOT_READY"
        assert "Toko 1" in msg(r) and "Karyawan 2, Karyawan 3" in msg(r) and "Karyawan 1" not in msg(r)
        assert await db.service_charge_periods.count_documents({}) == 0
        # lengkap tetapi belum dikirim
        await ok(app, "PUT", WD, days_body(False, e_2=22, e_3=22), user=u["om"])
        r = await call(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-1"}, user=u["hr"])
        assert r.status_code == 409 and "belum dikirim" in msg(r)
        sent = await ok(app, "PUT", WD, days_body(True), user=u["om"])
        assert sent["status"] == "submitted" and sent["submitted_by_name"] == "Orang om" and sent["total_days"] == 78
        n = await db.notifications.find_one({"user_id": u["hr"]["id"], "source_type": "service_charge_workdays"})
        assert n and "Toko 1" in n["title"] + n["body"] and n["link"].startswith("/hr/compensation?tab=service-charge")
        d = await ok(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-1", "lb_pct": 0, "ld_pct": 0}, user=u["hr"])
        got = {a["employee_id"]: (a["days_worked"], a["amount"]) for a in d["allocations"]}
        assert got["e-4"] == (12, 2_241_649.23) and got["e-1"][1] == pytest.approx(4_109_690.26, abs=0.01)
        assert round(sum(a[1] for a in got.values()), 2) == 14_570_720 == d["distributable"]
    run(go())


def test_m362_day_limits_scope_and_who_may_fill(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        await add_employee(db, "e-5", status="terminated", end_date=f"{P}-04")
        await add_employee(db, "e-6", status="terminated", end_date="2026-10-31")
        await add_employee(db, "e-7", outlet="o-2")
        rows = (await ok(app, "GET", f"{WD}?period={P}&outlet_id=o-1", user=u["om"]))["rows"]
        assert {r["employee_id"]: r["max_days"] for r in rows} == {"e-1": 30, "e-2": 30, "e-3": 30, "e-4": 14, "e-5": 4}
        await ok(app, "PUT", WD, days_body(False, e_4=14, e_5=4, e_1=30, e_2=0, e_3=12.5), user=u["om"])     # tepat di batas
        for bad, text in (({"e_4": 15}, "Karyawan 4 paling banyak 14 hari"), ({"e_5": 4.5}, "Karyawan 5 paling banyak 4 hari"),
                          ({"e_1": 30.5}, "Karyawan 1 paling banyak 30 hari"), ({"e_1": 3.2}, "setengah hari"),
                          ({"e_7": 3}, "tidak tercatat di Toko 1")):
            r = await call(app, "PUT", WD, days_body(False, **bad), user=u["om"])
            assert r.status_code == 400 and text in msg(r), (bad, r.text)
        r = await call(app, "PUT", WD, days_body(False, e_1=-1), user=u["om"])
        assert r.status_code == 422
        for method, path, body in (("GET", f"{WD}?period={P}&outlet_id=o-2", None), ("PUT", WD, days_body(False, outlet="o-2", e_7=3))):
            assert (await call(app, method, path, body, user=u["om"])).status_code == 403
        assert (await call(app, "PUT", WD, days_body(False, e_1=3), user=u["fs"])).status_code == 403
        r = await call(app, "PUT", WD, days_body(False, period="2027-02", e_1=3), user=u["om"])
        assert r.status_code == 400 and "belum berjalan" in msg(r)
    run(go())


def test_m362_hr_corrections_are_recorded_and_force_a_recount(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000)
        d = await counted(app, u)
        # sesudah dikirim, toko tidak bisa mengubah sendiri; HR bisa dan jejaknya tersimpan
        r = await call(app, "PUT", WD, days_body(False, e_1=10), user=u["om"])
        assert r.status_code == 409 and "sudah dikirim ke HR" in msg(r)
        fixed = await ok(app, "PUT", WD, days_body(False, e_1=20), user=u["hrm"])
        assert fixed["status"] == "submitted" and fixed["total_days"] == 76
        ch = fixed["changes"][-1]
        assert (ch["employee_name"], ch["from"], ch["to"], ch["by_name"]) == ("Karyawan 1", 22, 20, "Orang hrm") and ch["at"]
        n = await db.notifications.find_one({"user_id": u["om"]["id"], "source_type": "service_charge_workdays"})
        assert n and "Karyawan 1: 22 menjadi 20 hari" in n["body"]
        # hitungan lama tidak bisa disetujui
        r = await call(app, "POST", f"{SC}/{d['id']}/approve", user=u["fm"])
        assert r.status_code == 409 and "hitung ulang" in msg(r)
        again = await ok(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-1"}, user=u["hr"])
        assert again["id"] == d["id"]
        await ok(app, "POST", f"{SC}/{d['id']}/approve", user=u["fm"])
        await ok(app, "POST", f"{SC}/{d['id']}/post", user=u["fm"])
        r = await call(app, "PUT", WD, days_body(False, e_1=19), user=u["hrm"])
        assert r.status_code == 409 and "sudah dibukukan" in msg(r)
        rows = await ok(app, "GET", f"{WD}/summary?period={P}", user=u["hr"])
        assert {r["outlet_id"]: (r["status"], r["staff"], r["missing"]) for r in rows} == {
            "o-1": ("submitted", 4, 0), "o-2": ("no_staff", 0, 0)}
    run(go())


def test_m362_new_employee_after_sending_is_named(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000)
        await counted(app, u)
        await add_employee(db, "e-9")
        r = await call(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-1"}, user=u["hr"])
        assert r.status_code == 409 and "Karyawan 9" in msg(r) and "Karyawan 1" not in msg(r)
        await ok(app, "PUT", WD, days_body(False, e_9=0), user=u["hr"])           # HR mengisi yang kurang
        d = await ok(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-1"}, user=u["hr"])
        assert {a["employee_id"]: a["amount"] for a in d["allocations"]}["e-9"] == 0
        await ok(app, "PUT", WD, days_body(False, e_1=0, e_2=0, e_3=0, e_4=0), user=u["hr"])
        r = await call(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-1"}, user=u["hr"])
        assert r.status_code == 409 and "semuanya 0" in msg(r)
    run(go())


# ───────────────────────────── M-364: toko tanpa karyawan ditahan ─────────────────────────────

def test_m364_store_without_staff_is_held(app, db):  # noqa: F811
    async def go():
        u = await base(db)
        u["om"]["outlet_ids"] = ["o-1", "o-2"]
        await db.users.update_one({"id": u["om"]["id"]}, {"$set": {"outlet_ids": ["o-1", "o-2"]}})
        await sales(db, u, 800_000, outlet="o-2")
        d = await ok(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-2"}, user=u["hr"])
        assert d["allocations"] == [] and "Toko 2" in d["approve_blocked"] and "Karyawan" in d["approve_blocked"]
        r = await call(app, "POST", f"{SC}/{d['id']}/approve", user=u["fm"])
        assert r.status_code == 409 and "Toko 2" in msg(r) and _code(r) == "SERVICE_CHARGE_HELD"
        q = await ok(app, "GET", "/api/approvals/queue", user=u["fm"])
        assert not [x for x in q if x["entity_type"] == "service_charge"]
        assert not await db.notifications.find_one({"user_id": u["fm"]["id"], "source_id": d["id"]})
        await add_employee(db, "e-8", outlet="o-2")
        r = await call(app, "POST", f"{SC}/{d['id']}/approve", user=u["fm"])
        assert r.status_code == 409
        await ok(app, "PUT", WD, days_body(True, outlet="o-2", e_8=20), user=u["om"])
        d2 = await ok(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-2"}, user=u["hr"])
        assert d2["id"] == d["id"] and not d2["approve_blocked"]
        await ok(app, "POST", f"{SC}/{d['id']}/approve", user=u["fm"])
    run(go())


# ───────────────────────────── penyetuju: manajer keuangan, bukan penghitungnya ─────────────────────────────

def test_sc_approval_belongs_to_finance_and_someone_else(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000)
        d = await counted(app, u, by="hrm")
        # keuangan dikabari dan melihatnya di Pusat Persetujuan
        n = await db.notifications.find_one({"user_id": u["fm"]["id"], "source_id": d["id"]})
        assert n and n["link"] == f"{FIN}service-charge"
        item = [x for x in await ok(app, "GET", "/api/approvals/queue", user=u["fm"]) if x["entity_type"] == "service_charge"]
        assert len(item) == 1 and item[0]["entity_id"] == d["id"] and item[0]["link"] == f"{FIN}service-charge"
        assert item[0]["amount"] == d["distributable"]
        assert (await ok(app, "GET", f"{SC}?period={P}", user=u["fm"]))[0]["id"] == d["id"]
        for who in ("hr", "hrm", "om", "fs"):
            for step in ("approve", "post", "reject"):
                body = {"reason": "alasan uji"} if step == "reject" else None
                r = await call(app, "POST", f"{SC}/{d['id']}/{step}", body, user=u[who])
                assert r.status_code == 403, (who, step)
        # orang yang memegang keduanya tetap tidak bisa menyetujui hitungannya sendiri — walau punya pengecualian SoD
        await db.roles.insert_one({"id": "r-all", "code": "UJI", "permissions": ["*", "finance.sod.override"], "deleted_at": None})
        from tests.test_keputusan_p import add_user
        both = await add_user(db, "both", ["r-all"], outlets=["*"])
        mine = await ok(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-1"}, user=both)
        assert not [x for x in await ok(app, "GET", "/api/approvals/queue", user=both) if x["entity_type"] == "service_charge"]
        r = await call(app, "POST", f"{SC}/{mine['id']}/approve", user=both)
        assert r.status_code == 403 and "orang lain" in msg(r)
        r = await call(app, "POST", "/api/approvals/quick-action",
                       {"entity_type": "service_charge", "entity_id": d["id"], "action": "approve"}, user=both)
        assert r.status_code == 403
        await ok(app, "POST", "/api/approvals/quick-action",
                 {"entity_type": "service_charge", "entity_id": d["id"], "action": "approve"}, user=u["fm"])
        told = await db.notifications.find_one({"user_id": both["id"], "source_id": d["id"], "title": {"$regex": "Disetujui"}})
        assert told
        r = await call(app, "POST", f"{SC}/{d['id']}/post", user=both)              # penghitung juga tidak membukukan
        assert r.status_code == 403 and "orang lain" in msg(r)
        posted = await ok(app, "POST", f"{SC}/{d['id']}/post", user=u["fm"])
        assert posted["status"] == "posted" and posted["approved_by"] == u["fm"]["id"]
        await ok(app, "POST", f"{SC}/{d['id']}/cancel", {"reason": "Salah hitung hari"}, user=u["hrm"])
    run(go())


def test_sc_rejection_goes_back_to_hr(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000)
        d = await counted(app, u)
        r = await call(app, "POST", f"{SC}/{d['id']}/reject", {"reason": " "}, user=u["fm"])
        assert r.status_code == 400
        got = await ok(app, "POST", f"{SC}/{d['id']}/reject", {"reason": "Hari Karyawan 2 keliru"}, user=u["fm"])
        assert got["status"] == "rejected" and got["reject_reason"] == "Hari Karyawan 2 keliru"
        n = await db.notifications.find_one({"user_id": u["hr"]["id"], "source_id": d["id"]})
        assert n and "Hari Karyawan 2 keliru" in n["body"] and n["link"].startswith("/hr/compensation?tab=service-charge")
        assert (await call(app, "POST", f"{SC}/{d['id']}/approve", user=u["fm"])).status_code in (400, 409)
        again = await ok(app, "POST", f"{SC}/calculate", {"period": P, "outlet_id": "o-1"}, user=u["hr"])
        assert again["id"] == d["id"] and again["status"] == "calculated" and not again.get("reject_reason")
        await ok(app, "POST", f"{SC}/{d['id']}/approve", user=u["fm"])
    run(go())


def test_sc_two_managers_at_once_and_recount_during_approval(app, db, monkeypatch):  # noqa: F811
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000)
        d = await counted(app, u)
        yield_db_ops(monkeypatch)
        appr = await race(*(call(app, "POST", f"{SC}/{d['id']}/approve", user=u[w]) for w in ("fm", "fm2", "fm", "fm2")))
        assert sorted(r.status_code for r in appr[0])[0] == 200 and [r.status_code for r in appr[0]].count(200) == 1, _show(appr)
        post = await race(*(call(app, "POST", f"{SC}/{d['id']}/post", user=u[w]) for w in ("fm", "fm2", "fm")))
        assert [r.status_code for r in post[0]].count(200) == 1, _show(post)
        assert await db.journal_entries.count_documents({"source_type": "service_charge"}) == 1
    run(go())


def test_m362_correction_during_posting_never_books_other_days(app, db, monkeypatch):  # noqa: F811
    """HR membetulkan hari kerja tepat saat keuangan memposting: yang dibukukan selalu sama dengan hari yang tercatat."""
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000)
        d = await counted(app, u)
        await ok(app, "POST", f"{SC}/{d['id']}/approve", user=u["fm"])
        yield_db_ops(monkeypatch)
        res, errs = await race(call(app, "PUT", WD, days_body(False, e_1=10), user=u["hrm"]),
                               call(app, "POST", f"{SC}/{d['id']}/post", user=u["fm"]))
        assert not errs, errs
        fix, post = res
        doc = await db.service_charge_periods.find_one({"id": d["id"]})
        sheet = await db.service_charge_workdays.find_one({"period": P, "outlet_id": "o-1"})
        booked = {a["employee_id"]: a["days_worked"] for a in doc["allocations"]}
        noted = {r["employee_id"]: r["days"] for r in sheet["rows"]}
        assert (doc["status"] == "posted") == (post.status_code == 200), (fix.text, post.text)
        assert doc["status"] != "posted" or booked == noted, (fix.text, post.text)
        assert await db.journal_entries.count_documents({"source_type": "service_charge"}) == int(post.status_code == 200)
    run(go())


def test_approve_and_reject_at_once_one_decision_wins(app, db, monkeypatch):  # noqa: F811
    """Dua manajer memutus bersamaan (setujui ∥ tolak): satu keputusan yang jadi, penghitung menerima satu kabar."""
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000)
        sc = await counted(app, u)
        sid = (await scheme(app, u, 0.05)).json()["data"]["id"]
        inc = await ok(app, "POST", f"{INC}/calculate", {"scheme_id": sid, "period": P}, user=u["hr"])
        yield_db_ops(monkeypatch)
        why = {"reason": "Angkanya keliru"}
        a = await race(call(app, "POST", f"/api/hr/service-charges/{sc['id']}/approve", user=u["fm"]),
                       call(app, "POST", f"/api/hr/service-charges/{sc['id']}/reject", why, user=u["fm2"]))
        b = await race(call(app, "POST", f"/api/hr/incentive-runs/{inc['id']}/approve", user=u["fm"]),
                       call(app, "POST", f"/api/hr/incentive-runs/{inc['id']}/reject", why, user=u["fm2"]))
        for res, doc in ((a, sc), (b, inc)):
            assert [r.status_code for r in res[0]].count(200) == 1, _show(res)
            assert await db.notifications.count_documents({"user_id": u["hr"]["id"], "source_id": doc["id"]}) == 1
    run(go())


# ───────────────────────────── M-365: insentif paling besar 5% penjualan, disetujui keuangan ─────────────────────────────

async def scheme(app, u, pct: float = 0.05, *, code: str = "S1", staff=("e-1", "e-2"), by: str = "hrm", **rule):  # noqa: F811
    return await call(app, "POST", "/api/hr/incentive-schemes", {
        "code": code, "name": f"Skema {code}", "scope_type": "outlet", "scope_id": "o-1",
        "rule_type": rule.pop("rule_type", "pct_of_sales"), "rule_data": rule or {"pct": pct},
        "employee_ids": list(staff)}, user=u[by])


def test_m365_limit_when_saving_scheme(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        assert (await scheme(app, u, 0.05, code="PAS")).status_code == 200              # tepat di batas
        for code, kw in (("LEBIH", {"pct": 0.0501}), ("PENUH", {"pct": 1})):
            r = await scheme(app, u, code=code, **kw)
            assert r.status_code == 400 and "5%" in msg(r), r.text
        r = await scheme(app, u, code="JENJANG", rule_type="tiered_sales",
                         tiers=[{"min_sales": 0, "pct": 0.02}, {"min_sales": 5_000_000, "pct": 0.06}])
        assert r.status_code == 400 and "6%" in msg(r) and "5%" in msg(r)
        r = await scheme(app, u, code="KOSONG", staff=())
        assert r.status_code == 400 and "penerima" in msg(r)
        await limit({"incentive_max_pct": 0.1}, user=u["fm"])                            # diganti pemilik di pengaturan
        assert (await scheme(app, u, 0.1, code="BARU")).status_code == 200
        r = await scheme(app, u, 0.11, code="BARU2")
        assert r.status_code == 400 and "10%" in msg(r)
    run(go())


def test_m365_limit_when_calculating(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        await sales(db, u, 0, 10_000_000)
        calc = lambda s: call(app, "POST", f"{INC}/calculate", {"scheme_id": s, "period": P}, user=u["hr"])  # noqa: E731
        sid = lambda r: r.json()["data"]["id"]  # noqa: E731
        flat = {"rule_type": "flat_per_target", "target_sales": 1_000_000}
        over = sid(await scheme(app, u, code="LEBIH", flat_amount=500_001, **flat))
        r = await calc(over)
        assert r.status_code == 400 and "Rp 500.001" in msg(r) and "Rp 500.000" in msg(r) and "5%" in msg(r)
        assert await db.incentive_runs.count_documents({}) == 0
        half = await calc(sid(await scheme(app, u, code="A", flat_amount=300_000, **flat)))
        assert half.status_code == 200
        # dua skema untuk toko & bulan yang sama dijumlahkan, jadi batas tidak bisa dilewati dengan memecah skema
        second = sid(await scheme(app, u, code="B", flat_amount=200_001, **flat))
        r = await calc(second)
        assert r.status_code == 400 and "Rp 300.000" in msg(r)
        exact = await calc(sid(await scheme(app, u, code="C", flat_amount=200_000, **flat)))
        assert exact.status_code == 200 and exact.json()["data"]["total_amount"] == 200_000
        # skema lama tanpa penerima
        await db.incentive_schemes.update_one({"id": over}, {"$set": {"employee_ids": [], "rule_data": {"flat_amount": 1}}})
        r = await calc(over)
        assert r.status_code == 400 and "penerima" in msg(r)
    run(go())


def test_m365_group_scheme_and_store_scheme_share_one_limit(app, db):  # noqa: F811
    """Skema Group memakai penjualan semua toko; ditambah skema toko, jumlahnya tetap ≤ 5% semua penjualan."""
    async def go():
        u = await team(db)
        await sales(db, u, 0, 10_000_000)
        r = await call(app, "POST", "/api/hr/incentive-schemes", {
            "code": "GRP", "name": "Group", "scope_type": "global", "rule_type": "pct_of_sales", "rule_data": {"pct": 0.03},
            "employee_ids": ["e-1"]}, user=u["hrm"])
        assert r.status_code == 200, r.text
        g = await call(app, "POST", f"{INC}/calculate", {"scheme_id": r.json()["data"]["id"], "period": P}, user=u["hrm"])
        assert g.status_code == 200 and g.json()["data"]["total_amount"] == 300_000, g.text
        for code, pct, want in (("T3", 0.03, 400), ("T2", 0.02, 200)):
            sid = (await scheme(app, u, pct, code=code)).json()["data"]["id"]
            x = await call(app, "POST", f"{INC}/calculate", {"scheme_id": sid, "period": P}, user=u["hr"])
            assert x.status_code == want, x.text
    run(go())


def test_m365_approval_belongs_to_finance_and_someone_else(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        await sales(db, u, 0, 10_000_000)
        s = (await scheme(app, u, 0.05)).json()["data"]
        r = await ok(app, "POST", f"{INC}/calculate", {"scheme_id": s["id"], "period": P}, user=u["hrm"])
        assert r["total_amount"] == 500_000 == sum(a["amount"] for a in r["allocations"])
        n = await db.notifications.find_one({"user_id": u["fm"]["id"], "source_id": r["id"]})
        assert n and n["link"] == f"{FIN}incentive"
        q = [x for x in await ok(app, "GET", "/api/approvals/queue", user=u["fm"]) if x["entity_type"] == "incentive_run"]
        assert len(q) == 1 and q[0]["amount"] == 500_000 and q[0]["link"] == f"{FIN}incentive"
        assert (await ok(app, "GET", f"{INC}/{r['id']}", user=u["fm"]))["id"] == r["id"]
        for who in ("hr", "hrm", "fs", "om"):
            for step in ("approve", "post", "reject"):
                x = await call(app, "POST", f"{INC}/{r['id']}/{step}", {"reason": "uji saja"} if step == "reject" else None, user=u[who])
                assert x.status_code == 403, (who, step)
        await ok(app, "POST", f"{INC}/{r['id']}/reject", {"reason": "Penerimanya keliru"}, user=u["fm"])
        n = await db.notifications.find_one({"user_id": u["hrm"]["id"], "source_id": r["id"]})
        assert n and "Penerimanya keliru" in n["body"] and n["link"].startswith("/hr/compensation?tab=incentive")
        again = await ok(app, "POST", f"{INC}/calculate", {"scheme_id": s["id"], "period": P}, user=u["hrm"])
        assert again["id"] == r["id"] and again["status"] == "calculated"
        await ok(app, "POST", "/api/approvals/quick-action",
                 {"entity_type": "incentive_run", "entity_id": r["id"], "action": "approve"}, user=u["fm"])
        posted = await ok(app, "POST", f"{INC}/{r['id']}/post", user=u["fm"])
        assert posted["status"] == "posted" and posted["journal_entry_id"]
        # hitungan lama di atas batas (sebelum aturan ini) tidak lolos lewat pintu persetujuan
        await db.incentive_runs.update_one({"id": r["id"]}, {"$set": {"status": "calculated"}})
        await limit({"incentive_max_pct": 0.04}, user=u["fm"])
        x = await call(app, "POST", f"{INC}/{r['id']}/approve", user=u["fm2"])
        assert x.status_code == 400 and "4%" in msg(x)
    run(go())


def test_m365_two_schemes_at_once_cannot_pass_the_limit(app, db, monkeypatch):  # noqa: F811
    async def go():
        u = await team(db)
        await sales(db, u, 0, 10_000_000)
        ids = [(await scheme(app, u, 0.03, code=c)).json()["data"]["id"] for c in ("A", "B")]
        yield_db_ops(monkeypatch)
        res = await race(*(call(app, "POST", f"{INC}/calculate", {"scheme_id": i, "period": P}, user=u["hr"]) for i in ids))
        assert sorted(r.status_code for r in res[0]) == [200, 400], _show(res)
        assert await db.incentive_runs.count_documents({}) == 1
    run(go())


# ───────────────────────────── M-365 × M-462: dasar penjualan berubah sesudah insentif dihitung ─────────────────────────────

async def reopened(app, db, u, *, outlet: str = "o-1", by: str = "fm2") -> str:  # noqa: F811
    s = await db.daily_sales.find_one({"outlet_id": outlet, "sales_date": f"{P}-10"})
    await ok(app, "POST", f"/api/outlet/daily-sales/{s['id']}/reopen", {"reason": "Salah ketik omzet"}, user=u[by])
    return s["id"]


def test_m365_changed_sales_hold_the_incentive_until_recounted(app, db):  # noqa: F811
    """Hitung → hari penjualannya dibuka kembali → disahkan dengan angka lain: tidak bisa diposting maupun disetujui (halaman
    Uang Karyawan dan Pusat Persetujuan) sampai HR menghitung ulang."""
    async def go():
        u = await team(db)
        await sales(db, u, 0, 10_000_000)
        s = (await scheme(app, u, 0.05)).json()["data"]
        count = lambda: ok(app, "POST", f"{INC}/calculate", {"scheme_id": s["id"], "period": P}, user=u["hr"])  # noqa: E731
        r = await count()
        quick = lambda: call(app, "POST", "/api/approvals/quick-action",  # noqa: E731
                             {"entity_type": "incentive_run", "entity_id": r["id"], "action": "approve"}, user=u["fm"])
        post = lambda: call(app, "POST", f"{INC}/{r['id']}/post", user=u["fm"])  # noqa: E731
        assert (await quick()).status_code == 200
        # sudah disetujui, lalu harinya dibuka kembali
        await reopened(app, db, u)
        x = await post()
        assert x.status_code == 409 and _code(x) == "SALES_BASIS_CHANGED" and "10 Nov 2026 (Toko 1)" in msg(x) and "dibuka kembali" in msg(x), x.text
        # disahkan lagi dengan angka lain
        await sales(db, u, 0, 8_000_000)
        x = await post()
        assert x.status_code == 409 and "Rp 10.000.000" in msg(x) and "Rp 8.000.000" in msg(x) and "menghitung ulang" in msg(x), x.text
        seen = await ok(app, "GET", f"{INC}/{r['id']}", user=u["fm"])
        assert seen["status"] == "approved" and seen["approve_blocked"] == msg(x)            # layar menyebut sebab yang sama
        assert await db.journal_entries.count_documents({"source_type": "incentive"}) == 0
        # dihitung ulang selagi harinya terbuka lagi: persetujuan ditahan lewat kedua pintu
        assert (await count())["total_amount"] == 400_000
        await reopened(app, db, u)
        for x in (await quick(), await call(app, "POST", f"{INC}/{r['id']}/approve", user=u["fm"])):
            assert x.status_code == 409 and "dibuka kembali" in msg(x), x.text
        await sales(db, u, 0, 9_000_000)
        assert "Rp 9.000.000" in msg(await quick())
        assert (await count())["total_amount"] == 450_000
        assert (await quick()).status_code == 200
        done = await post()
        assert done.status_code == 200 and done.json()["data"]["status"] == "posted", done.text
        assert done.json()["data"]["approve_blocked"] is None
        je = await db.journal_entries.find_one({"source_type": "incentive", "source_id": r["id"]})
        assert sum(ln["dr_sen"] for ln in je["lines"]) == 45_000_000
    run(go())


def test_m365_only_its_own_sales_hold_an_incentive(app, db):  # noqa: F811
    """Hari toko lain yang dibuka kembali tidak menahan insentif toko ini, tetapi menahan insentif Group."""
    async def go():
        u = await team(db)
        await sales(db, u, 0, 10_000_000)
        await validated_sales(db, f"{P}-10", 10_000_000, outlet_id="o-2", maker=u["fm2"], validator=u["fm"])
        own = (await scheme(app, u, 0.01)).json()["data"]["id"]
        group = (await ok(app, "POST", "/api/hr/incentive-schemes", {
            "code": "GRP", "name": "Group", "scope_type": "global", "rule_type": "pct_of_sales", "rule_data": {"pct": 0.01},
            "employee_ids": ["e-1"]}, user=u["hrm"]))["id"]
        runs = [await ok(app, "POST", f"{INC}/calculate", {"scheme_id": i, "period": P}, user=u["hrm"]) for i in (own, group)]
        await reopened(app, db, u, outlet="o-2")
        got = [await call(app, "POST", f"{INC}/{r['id']}/approve", user=u["fm"]) for r in runs]
        assert [x.status_code for x in got] == [200, 409], [x.text for x in got]
        assert "Toko 2" in msg(got[1])
    run(go())


@pytest.mark.parametrize("kind", ["incentive", "service_charge"])
def test_reopening_sales_while_posting_never_leaves_a_stale_posting(app, db, monkeypatch, kind):  # noqa: F811
    """Penjualan dibuka kembali tepat saat uang karyawan diposting: salah satu yang jadi, tidak pernah keduanya."""
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000, 10_000_000)
        if kind == "incentive":
            sid = (await scheme(app, u, 0.05)).json()["data"]["id"]
            d, url = await ok(app, "POST", f"{INC}/calculate", {"scheme_id": sid, "period": P}, user=u["hr"]), INC
        else:
            d, url = await counted(app, u), SC
        await ok(app, "POST", f"{url}/{d['id']}/approve", user=u["fm"])
        s = await db.daily_sales.find_one({"outlet_id": "o-1"})
        yield_db_ops(monkeypatch)
        res, errs = await race(
            call(app, "POST", f"/api/outlet/daily-sales/{s['id']}/reopen", {"reason": "Salah ketik omzet"}, user=u["fm2"]),
            call(app, "POST", f"{url}/{d['id']}/post", user=u["fm"]))
        assert not errs and sorted(r.status_code for r in res) == [200, 409], (errs, [r.text[:300] for r in res])
        posted = (await ok(app, "GET", f"{url}/{d['id']}", user=u["fm"]))["status"] == "posted"
        assert posted == ((await db.daily_sales.find_one({"id": s["id"]}))["status"] == "validated")
    run(go())


# ───────────────────────────── insentif yang sudah diposting bisa dibatalkan (syarat melanjutkan M-462) ─────────────────────────────

WHY = {"reason": "Penjualan 10 Nov keliru"}


async def posted_incentive(app, db, u) -> dict:  # noqa: F811
    await sales(db, u, 0, 10_000_000)
    sid = (await scheme(app, u, 0.05)).json()["data"]["id"]
    r = await ok(app, "POST", f"{INC}/calculate", {"scheme_id": sid, "period": P}, user=u["hr"])
    await ok(app, "POST", f"{INC}/{r['id']}/approve", user=u["fm"])
    return await ok(app, "POST", f"{INC}/{r['id']}/post", user=u["fm"])


async def expense(db) -> int:  # noqa: F811
    """Beban insentif di buku besar (sen), jurnal asli dan pembaliknya."""
    je = await db.journal_entries.find_one({"source_type": "incentive"})
    acc = next(ln["coa_id"] for ln in je["lines"] if ln["dr_sen"])
    return sum([ln["dr_sen"] - ln["cr_sen"] async for j in db.journal_entries.find({"status": "posted"}) for ln in j["lines"]
                if ln["coa_id"] == acc])


def test_posted_incentive_is_cancelled_then_sales_reopened_and_recounted(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        r = await posted_incentive(app, db, u)
        url, day = f"{INC}/{r['id']}/cancel", await db.daily_sales.find_one({"outlet_id": "o-1"})
        x = await call(app, "POST", f"/api/outlet/daily-sales/{day['id']}/reopen", {"reason": "Salah ketik"}, user=u["fm2"])
        assert x.status_code == 409 and "Batalkan dulu" in msg(x) and "Uang Karyawan" in msg(x), x.text
        for who in ("fs", "om"):
            assert (await call(app, "POST", url, WHY, user=u[who])).status_code == 403, who
        assert (await call(app, "POST", url, {"reason": "ya"}, user=u["fm2"])).status_code == 400
        assert await expense(db) == 50_000_000
        done = await ok(app, "POST", url, WHY, user=u["fm2"])
        assert done["status"] == "cancelled" and done["cancel_reason"] == WHY["reason"] and await expense(db) == 0
        n = await db.notifications.find_one({"user_id": u["hr"]["id"], "source_id": r["id"], "title": {"$regex": "^Dibatalkan"}})
        assert n and WHY["reason"] in n["body"]
        assert (await call(app, "POST", url, WHY, user=u["fm2"])).status_code == 409
        # M-462 bisa dilanjutkan; hitungan baru = dokumen baru dan hanya itu yang ikut payroll
        await reopened(app, db, u)
        await sales(db, u, 0, 8_000_000)
        new = await ok(app, "POST", f"{INC}/calculate", {"scheme_id": r["scheme_id"], "period": P}, user=u["hr"])
        assert new["id"] != r["id"] and new["doc_no"] == f"{r['doc_no']}-R2" and new["total_amount"] == 400_000
        x = await call(app, "POST", f"{INC}/{new['id']}/cancel", WHY, user=u["fm"])
        assert x.status_code == 409 and "belum diposting" in msg(x)
        await ok(app, "POST", f"{INC}/{new['id']}/approve", user=u["fm"])
        await ok(app, "POST", f"{INC}/{new['id']}/post", user=u["fm"])
        assert await expense(db) == 40_000_000
        pay = await draft_payroll(app, db, u)
        assert sum(e["incentive_share"] for e in pay["employees"]) == 400_000
        await ok(app, "POST", f"/api/hr/payroll/{pay['id']}/approve", {}, user=u["hrm2"])
        x = await call(app, "POST", f"{INC}/{new['id']}/cancel", WHY, user=u["fm"])
        assert x.status_code == 409 and pay["doc_no"] in msg(x) and "disetujui" in msg(x), x.text
        assert (await db.incentive_runs.find_one({"id": new["id"]}))["status"] == "posted"
    run(go())


async def draft_payroll(app, db, u) -> dict:  # noqa: F811
    from services import hr_service
    for eid in ("e-1", "e-2", "e-3", "e-4"):
        await db.employees.update_one({"id": eid, "join_date": None}, {"$set": {"join_date": f"{P}-01"}})
        await hr_service.set_salary_master(eid, {"basic_salary": 4_000_000, "bpjs_enrolled": False}, user=u["hrm"])
    return await ok(app, "POST", "/api/hr/payroll", {"period": P}, user=u["hrm"])


def test_posted_incentive_in_a_closed_month_stays(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        r = await posted_incentive(app, db, u)
        await db.accounting_periods.update_one({"period": P}, {"$set": {"status": "closed"}})
        x = await call(app, "POST", f"{INC}/{r['id']}/cancel", WHY, user=u["fm2"])
        assert x.status_code == 400 and "ditutup" in msg(x), x.text
        assert (await db.incentive_runs.find_one({"id": r["id"]}))["status"] == "posted" and await expense(db) == 50_000_000
    run(go())


@pytest.mark.parametrize("other", ["cancel", "payroll"])
def test_cancelling_an_incentive_at_the_same_time_as(app, db, monkeypatch, other):  # noqa: F811
    """Dua pembatalan: satu pembalik. Pembatalan ∥ payroll disetujui: tidak pernah dibatalkan sekaligus dibayar."""
    async def go():
        u = await team(db)
        r = await posted_incentive(app, db, u)
        url = f"/api/hr/incentive-runs/{r['id']}/cancel"
        pay = await draft_payroll(app, db, u) if other == "payroll" else None
        yield_db_ops(monkeypatch)
        rival = call(app, "POST", f"/api/hr/payroll/{pay['id']}/approve", {}, user=u["hrm2"]) if pay else \
            call(app, "POST", url, WHY, user=u["fm"])
        res, errs = await race(call(app, "POST", url, WHY, user=u["fm2"]), rival)
        codes = [x.status_code for x in res]
        assert not errs and codes.count(200) == 1, (errs, [x.text[:300] for x in res])
        gone = (await db.incentive_runs.find_one({"id": r["id"]}))["status"] == "cancelled"
        assert await expense(db) == (0 if gone else 50_000_000)
        if pay:
            assert gone == ((await db.payroll_cycles.find_one({"id": pay["id"]}))["status"] != "approved")
        else:
            assert gone and await db.journal_entries.count_documents({"source_type": "reversal"}) == 1
    run(go())


# ───────────────────────────── uji layar paket P: batas per tanggal hitung, dasar penjualan, hari kerja kembali ke toko ─────

def test_m365_limit_follows_the_day_the_incentive_is_calculated(app, db):  # noqa: F811
    """Jalan penguji: batas diganti di tengah bulan. Hitungan sesudahnya memakai batas baru, hitungan sebelumnya tetap diperiksa
    dengan batas di tanggal hitungnya; pesan penolakan menyebut angka batas dan sejak kapan berlaku."""
    async def go():
        from core.clock import date_label, days_ago_str, today_str
        from services import business_rules_service as br
        from services.control_limits import get_limit
        u = await team(db)
        await sales(db, u, 0, 10_000_000)
        flat = (await scheme(app, u, code="F", rule_type="flat_per_target", target_sales=1, flat_amount=600_000)).json()["data"]
        calc = lambda: call(app, "POST", f"{INC}/calculate", {"scheme_id": flat["id"], "period": P}, user=u["hr"])  # noqa: E731
        r = await calc()
        assert r.status_code == 400 and "5%" in msg(r) and "batas bawaan" in msg(r), msg(r)

        async def rule(pct: float, since: str) -> None:
            x = await br.create_rule({"rule_type": "control_limits_policy", "scope_type": "group", "scope_id": "*",
                                      "rule_data": {"incentive_max_pct": pct}, "effective_from": since}, user=u["fm"], replace=True)
            await br.activate_rule(x["id"], user=u["fm"], replace=True)
        await rule(0.055, days_ago_str(3))                       # sesudah tanggal 1 bulan insentifnya
        r = await calc()
        assert r.status_code == 400 and "5,5%" in msg(r) and date_label(days_ago_str(3)) in msg(r), msg(r)
        r = await scheme(app, u, 0.07, code="LEBIH")
        assert r.status_code == 400 and "5,5%" in msg(r) and date_label(days_ago_str(3)) in msg(r), msg(r)
        await rule(0.075, today_str())
        got = await calc()
        assert got.status_code == 200, got.text
        cap, by = await get_limit("incentive_max_pct")
        assert (cap, by["effective_from"]) == (0.075, today_str())
        # hitungan 2 hari lalu diperiksa dengan batas di tanggal hitungnya, juga saat disetujui hari ini
        rid = got.json()["data"]["id"]
        await db.incentive_runs.update_one({"id": rid}, {"$set": {"calculated_at": f"{days_ago_str(2)}T03:00:00+00:00"}})
        r = await call(app, "POST", f"{INC}/{rid}/approve", user=u["fm"])
        assert r.status_code == 400 and "5,5%" in msg(r) and date_label(days_ago_str(2)) in msg(r), msg(r)
    run(go())


def test_m365_scheme_can_be_changed_and_switched_off(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        await sales(db, u, 0, 10_000_000)
        s = (await scheme(app, u, 0.05)).json()["data"]
        url = f"/api/hr/incentive-schemes/{s['id']}"
        r = await call(app, "PATCH", url, {"rule_data": {"pct": 0.06}}, user=u["hr"])
        assert r.status_code == 400 and "6%" in msg(r)
        r = await call(app, "PATCH", url, {"employee_ids": []}, user=u["hr"])
        assert r.status_code == 400 and "penerima" in msg(r)
        got = await ok(app, "PATCH", url, {"rule_data": {"pct": 0.025}, "employee_ids": ["e-1"], "name": "Skema baru"}, user=u["hr"])
        assert (got["rule_data"]["pct"], got["employee_ids"], got["name"], got["code"]) == (0.025, ["e-1"], "Skema baru", s["code"])
        run_ = await ok(app, "POST", f"{INC}/calculate", {"scheme_id": s["id"], "period": P}, user=u["hr"])
        assert run_["total_amount"] == 250_000 and [a["employee_id"] for a in run_["allocations"]] == ["e-1"]
        log = await db.audit_log.find_one({"entity_type": "incentive_scheme", "entity_id": s["id"], "action": "update"})
        assert log["before"]["rule_data"] == {"pct": 0.05} and log["after"]["rule_data"] == {"pct": 0.025}
        await ok(app, "PATCH", url, {"active": False}, user=u["hr"])
        r = await call(app, "POST", f"{INC}/calculate", {"scheme_id": s["id"], "period": P}, user=u["hr"])
        assert r.status_code == 400 and "tidak aktif" in msg(r)
        await limit({"incentive_max_pct": 0.02}, user=u["fm"])          # batas diturunkan selagi mati: tidak bisa dihidupkan lagi
        r = await call(app, "PATCH", url, {"active": True}, user=u["hr"])
        assert r.status_code == 400 and "2%" in msg(r)
        assert (await call(app, "PATCH", url, {"active": False}, user=u["om"])).status_code == 403
        assert (await call(app, "PATCH", "/api/hr/incentive-schemes/tidak-ada", {"active": False}, user=u["hr"])).status_code == 404
    run(go())


def test_m365_zero_incentive_is_not_waiting_to_be_posted(app, db):  # noqa: F811
    """Target tidak tercapai → Rp 0: tidak ada yang dibayar, jadi tidak dihitung menunggu di beranda HR."""
    async def go():
        from services._hr.incentive import count_pending_runs, pending_runs
        u = await team(db)
        await sales(db, u, 0, 10_000_000)
        flat = {"rule_type": "flat_per_target", "flat_amount": 100_000}
        for code, target in (("NOL", 90_000_000), ("ADA", 1_000_000)):
            s = (await scheme(app, u, code=code, target_sales=target, **flat)).json()["data"]
            await ok(app, "POST", f"{INC}/calculate", {"scheme_id": s["id"], "period": P}, user=u["hr"])
        assert await db.incentive_runs.count_documents({}) == 2
        assert await count_pending_runs(P) == 1 and [r["total_amount"] for r in await pending_runs(P)] == [100_000]
    run(go())


SC_CALC = {"period": P, "outlet_id": "o-1", "lb_pct": 0, "ld_pct": 0}


def test_sc_changed_sales_cannot_be_posted_anyway(app, db):  # noqa: F811
    """"Tetap posting" hanya untuk bulan yang belum selesai. Penjualan yang sudah berubah harus dihitung ulang dulu."""
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000)
        s = await counted(app, u)
        # jalan penguji paket D: HR menghitung → penjualan dibuka kembali → disetujui orang kedua, lewat kedua pintu
        await reopened(app, db, u)
        quick = {"entity_type": "service_charge", "entity_id": s["id"], "action": "approve"}
        for path, body in ((f"{SC}/{s['id']}/approve", None), ("/api/approvals/quick-action", quick)):
            r = await call(app, "POST", path, body, user=u["fm"])
            assert r.status_code == 409 and "dibuka kembali" in msg(r), r.text
        await sales(db, u, 1_000_000)                            # disahkan lagi dengan angka yang sama → tidak perlu hitung ulang
        await ok(app, "POST", f"{SC}/{s['id']}/approve", user=u["fm"])
        await reopened(app, db, u)
        r = await call(app, "POST", f"{SC}/{s['id']}/post", {"confirm_incomplete": True}, user=u["fm"])
        assert r.status_code == 409 and _code(r) == "SERVICE_CHARGE_HELD" and "dibuka kembali" in msg(r), r.text
        await sales(db, u, 800_000)
        for body in (None, {"confirm_incomplete": True}):
            r = await call(app, "POST", f"{SC}/{s['id']}/post", body, user=u["fm"])
            assert r.status_code == 409 and _code(r) == "SERVICE_CHARGE_HELD" and "menghitung ulang" in msg(r), r.text
        seen = await ok(app, "GET", f"{SC}/{s['id']}", user=u["fm"])
        assert seen["approve_blocked"] == msg(r) and not seen["post_warnings"]
        assert await db.journal_entries.count_documents({"source_type": "service_charge"}) == 0
        again = await ok(app, "POST", f"{SC}/calculate", SC_CALC, user=u["hr"])
        assert again["id"] == s["id"] and again["gross_service"] == 800_000
        for step in ("approve", "post"):
            await ok(app, "POST", f"{SC}/{s['id']}/{step}", user=u["fm"])
    run(go())


def test_m362_hr_returns_the_sheet_to_the_store(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000)
        back = lambda why, who="hr": call(app, "POST", f"{WD}/return", {"period": P, "outlet_id": "o-1", "reason": why}, user=u[who])  # noqa: E731
        r = await back("Hari Karyawan 2 keliru")
        assert r.status_code == 409 and "belum dikirim" in msg(r), r.text
        s = await counted(app, u)
        assert (await back("ya")).status_code == 400
        assert (await back("Hari Karyawan 2 keliru", "om")).status_code == 403
        assert (await back("Hari Karyawan 2 keliru")).status_code == 200
        sheet = await ok(app, "GET", f"{WD}?period={P}&outlet_id=o-1", user=u["om"])
        assert sheet["status"] == "draft" and sheet["return_reason"] == "Hari Karyawan 2 keliru" and sheet["returned_by_name"]
        n = await db.notifications.find_one({"user_id": u["om"]["id"], "body": {"$regex": "Hari Karyawan 2 keliru"}})
        assert n and n["link"].startswith("/outlet/workdays")
        r = await call(app, "POST", f"{SC}/{s['id']}/approve", user=u["fm"])         # hitungan dari lembar itu ditahan
        assert r.status_code == 409 and _code(r) == "SERVICE_CHARGE_HELD", r.text
        await ok(app, "PUT", WD, days_body(submit=False, e_2=20), user=u["om"])      # simpan dulu: alasannya masih terlihat
        assert (await ok(app, "GET", f"{WD}?period={P}&outlet_id=o-1", user=u["om"]))["return_reason"]
        sent = await ok(app, "PUT", WD, days_body(e_2=20), user=u["om"])
        assert sent["status"] == "submitted" and not sent["return_reason"]
        await ok(app, "POST", f"{SC}/calculate", SC_CALC, user=u["hr"])
        for step in ("approve", "post"):
            await ok(app, "POST", f"{SC}/{s['id']}/{step}", user=u["fm"])
        assert (await back("Terlambat membetulkan")).status_code == 409
    run(go())


def test_m362_return_and_posting_at_once_one_wins(app, db, monkeypatch):  # noqa: F811
    """Dikembalikan ke toko tepat saat keuangan memposting: terkunci atau ditahan, tidak pernah dibukukan dari lembar yang
    sudah dikembalikan."""
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000)
        s = await counted(app, u)
        await ok(app, "POST", f"{SC}/{s['id']}/approve", user=u["fm"])
        yield_db_ops(monkeypatch)
        res = await race(call(app, "POST", "/api/hr/workdays/return", {"period": P, "outlet_id": "o-1", "reason": "Hari keliru"}, user=u["hr"]),
                         call(app, "POST", f"{SC}/{s['id']}/post", user=u["fm"]))
        assert sorted(r.status_code for r in res[0]) == [200, 409], _show(res[0])
        sheet = await db.service_charge_workdays.find_one({"period": P, "outlet_id": "o-1"})
        posted = await db.journal_entries.count_documents({"source_type": "service_charge", "source_id": s["id"]})
        assert (sheet["status"], posted) in (("draft", 0), ("submitted", 1))
    run(go())


def test_wrong_status_messages_use_the_words_on_screen(app, db):  # noqa: F811
    """Pesan penolakan memakai nama status seperti di layar, bukan kode ("calculated", "draft")."""
    async def go():
        u = await team(db)
        await sales(db, u, 1_000_000)
        s = await counted(app, u)
        i = await ok(app, "POST", f"{INC}/calculate", {"scheme_id": (await scheme(app, u)).json()["data"]["id"], "period": P}, user=u["hr"])
        for r in (await call(app, "POST", f"{SC}/{s['id']}/post", user=u["fm"]), await call(app, "POST", f"{INC}/{i['id']}/post", user=u["fm"])):
            assert r.status_code == 400 and "berstatus Menunggu persetujuan" in msg(r), msg(r)
    run(go())


# ───────────────────────────── uji ulang paket P: insentif sebelum bulan selesai, skema 0, payroll yang sudah lewat ─────

def test_m365_posting_before_month_end_needs_the_same_confirmation_as_service_charge(app, db):  # noqa: F811
    async def go():
        import calendar

        from core.clock import date_label, today_str
        u = await team(db)
        now, day = today_str()[:7], f"{today_str()[:7]}-01"
        await sales(db, u, 1_000_000, 10_000_000, day=day)
        s = (await scheme(app, u, 0.05)).json()["data"]
        r = await ok(app, "POST", f"{INC}/calculate", {"scheme_id": s["id"], "period": now}, user=u["hr"])
        said = " ".join(r["post_warnings"])
        assert r["post_blocked"] is None
        n = calendar.monthrange(int(now[:4]), int(now[5:]))[1]
        assert f"baru 1 dari {n} hari" in said and date_label(day) in said and "minta HR menghitung ulang" in said, said
        await ok(app, "POST", f"{INC}/{r['id']}/approve", user=u["fm"])
        no = await call(app, "POST", f"{INC}/{r['id']}/post", user=u["fm"])
        assert no.status_code == 409 and _code(no) == "INCENTIVE_INCOMPLETE" and msg(no) == said, no.text
        assert await db.journal_entries.count_documents({"source_type": "incentive"}) == 0
        # satu aturan: service charge toko & bulan yang sama memakai kalimat yang sama
        await ok(app, "PUT", WD, days_body(period=now, e_1=1, e_2=1, e_3=1, e_4=1), user=u["om"])
        c = await ok(app, "POST", f"{SC}/calculate", {**SC_CALC, "period": now}, user=u["hr"])
        assert c["post_warnings"] == r["post_warnings"]
        # "Tetap posting" tidak melewati penjualan yang berubah
        await db.incentive_runs.update_one({"id": r["id"]}, {"$set": {"base_sales": 9_000_000, "base_sales_sen": 900_000_000}})
        held = await call(app, "POST", f"{INC}/{r['id']}/post", {"confirm_incomplete": True}, user=u["fm"])
        assert held.status_code == 409 and _code(held) == "SALES_BASIS_CHANGED", held.text
        await db.incentive_runs.update_one({"id": r["id"]}, {"$set": {"base_sales": 10_000_000, "base_sales_sen": 1_000_000_000}})
        await ok(app, "POST", f"{INC}/{r['id']}/post", {"confirm_incomplete": True}, user=u["fm"])
        doc = await db.incentive_runs.find_one({"id": r["id"]})
        assert doc["incomplete_confirm"]["by"] == u["fm"]["id"] and doc["incomplete_confirm"]["reasons"] == r["post_warnings"]
        log = await db.audit_log.find_one({"entity_type": "incentive_run", "entity_id": r["id"], "action": "post"})
        assert said in log["reason"] and await expense(db) == 50_000_000
    run(go())


def test_m365_scheme_worth_nothing_is_refused(app, db):  # noqa: F811
    async def go():
        u = await team(db)
        flat = {"rule_type": "flat_per_target", "target_sales": 1_000_000}
        for code, kw, said in (("NOL", {"pct": 0}, "Persen dari penjualan harus lebih dari 0"),
                               ("RATA", {**flat, "flat_amount": 0}, "Nominal flat harus lebih dari Rp 0"),
                               ("JENJANG", {"rule_type": "tiered_sales", "tiers": [{"min_sales": 0, "pct": 0}]}, "jenjang")):
            r = await scheme(app, u, code=code, **kw)
            assert r.status_code == 400 and said in msg(r), r.text
        assert await db.incentive_schemes.count_documents({}) == 0
        ada = await scheme(app, u, code="ADA", rule_type="tiered_sales",       # jenjang bawah 0% = belum mencapai target
                           tiers=[{"min_sales": 0, "pct": 0}, {"min_sales": 5_000_000, "pct": 0.02}])
        assert ada.status_code == 200, ada.text
        # skema 0% yang telanjur ada tetap bisa dimatikan, tetapi tidak dihidupkan lagi sebelum persennya diisi
        s = (await scheme(app, u, 0.01, code="LAMA")).json()["data"]
        url = f"/api/hr/incentive-schemes/{s['id']}"
        r = await call(app, "PATCH", url, {"rule_data": {"pct": 0}}, user=u["hr"])
        assert r.status_code == 400 and "lebih dari 0" in msg(r)
        await db.incentive_schemes.update_one({"id": s["id"]}, {"$set": {"rule_data": {"pct": 0}}})
        await ok(app, "PATCH", url, {"active": False}, user=u["hr"])
        assert (await call(app, "PATCH", url, {"active": True}, user=u["hr"])).status_code == 400
        await ok(app, "PATCH", url, {"active": True, "rule_data": {"pct": 0.01}}, user=u["hr"])
    run(go())


def test_m365_says_payroll_has_passed_when_calculating_not_only_when_posting(app, db):  # noqa: F811
    """INC-2026-12-X32422: payroll bulan itu sudah diputuskan, jadi HR dan keuangan tahu sebelum menyetujui."""
    async def go():
        u = await team(db)
        await sales(db, u, 0, 10_000_000)
        s = (await scheme(app, u, 0.05)).json()["data"]
        calc = lambda: ok(app, "POST", f"{INC}/calculate", {"scheme_id": s["id"], "period": P}, user=u["hr"])  # noqa: E731
        pay = await draft_payroll(app, db, u)
        await ok(app, "POST", f"/api/hr/payroll/{pay['id']}/approve", {}, user=u["hrm2"])
        r = await calc()
        assert pay["doc_no"] in r["post_blocked"] and "Batalkan payroll itu" in r["post_blocked"], r["post_blocked"]
        await ok(app, "POST", f"/api/hr/payroll/{pay['id']}/post", {"confirm_unposted_variable": True}, user=u["hrm2"])
        r = await calc()
        assert "sudah diposting" in r["post_blocked"] and "Minta Finance membayar" in r["post_blocked"]
        kabar = [n["body"] async for n in db.notifications.find({"user_id": u["fm"]["id"], "source_id": r["id"]})]
        assert any(r["post_blocked"] in b for b in kabar), kabar
        assert (await ok(app, "GET", f"{INC}/{r['id']}", user=u["fm"]))["post_blocked"] == r["post_blocked"]
        await ok(app, "POST", f"{INC}/{r['id']}/approve", user=u["fm"])          # tetap bisa disetujui: dasar Payment-nya
        no = await call(app, "POST", f"{INC}/{r['id']}/post", {"confirm_incomplete": True}, user=u["fm"])
        assert no.status_code == 400 and msg(no) == r["post_blocked"], no.text
    run(go())
