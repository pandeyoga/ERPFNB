"""Paket keputusan P (pemilik, 2026-12-25): kasbon dicairkan keuangan + batasnya, gaji tengah bulan, pajak masa akhir.

Lewat route asli dengan peran bawaan instalasi produksi (izin sampai lewat `ensure_rbac_grants`), data lewat produsen
asli. Tanpa jaringan. Service charge & insentif: `test_keputusan_p_2.py`.
"""
import pytest

from core.clock import date_label, days_ago_str, period_label, shift_period, today_str
from tests.kasbon import approved_on
from tests.race import race, yield_db_ops
from tests.test_p3_hr_races import app, call, db, run  # noqa: F401 — app & db = fixture

ROLES = {"hr": "HR_OFFICER", "hr2": "HR_OFFICER", "hrm": "HR_MANAGER", "hrm2": "HR_MANAGER", "fm": "FINANCE_MANAGER", "fm2": "FINANCE_MANAGER",
         "fs": "FINANCE_STAFF", "om": "OUTLET_MANAGER"}


def rp(n: int) -> str:
    return f"{n:,}".replace(",", ".")


async def base(mdb, *, salary: int | None = 4_000_000) -> dict:
    """Instalasi produksi + satu orang per peran + toko + karyawan `e-1` (akun `me`) → {kunci: user}."""
    from core import db as core_db
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping, hr_service
    from services.rbac_sync import ensure_owner_role, ensure_rbac_grants
    await sp.init_production(email="admin@contoh.com", password=sp.generate_password())
    await ensure_owner_role()
    await ensure_rbac_grants()
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await mdb.outlets.insert_many([
        {"id": f"o-{i}", "code": f"T{i}", "name": f"Toko {i}", "brand_id": "b-1", "active": True, "status": "active",
         "deleted_at": None} for i in (1, 2)])
    out = {}
    for key, code in ROLES.items():
        role = await mdb.roles.find_one({"code": code, "deleted_at": None})
        out[key] = await add_user(mdb, key, [role["id"]], outlets=["o-1"] if key == "om" else ["*"])
    out["me"] = await add_user(mdb, "me", [], outlets=["o-1"])
    await add_employee(mdb, "e-1", user_id=out["me"]["id"])
    if salary:
        await hr_service.set_salary_master("e-1", {"basic_salary": salary, "bpjs_enrolled": False,
                                                   "ptkp_status": "TK/0"}, user=out["hrm"])
    out["bank"] = await cb.save_account(
        {"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA", "account_number": "123",
         "gl_account_id": (await mdb.chart_of_accounts.find_one({"code": "1110"}))["id"]}, user=out["fm"])
    return out


async def add_user(mdb, key: str, role_ids: list, *, outlets: list) -> dict:
    u = {"id": f"u-{key}", "email": f"{key}@contoh.com", "full_name": f"Orang {key}", "outlet_ids": outlets,
         "role_ids": role_ids, "status": "active", "deleted_at": None}
    await mdb.users.insert_one({**u})
    return u


async def add_employee(mdb, eid: str, *, outlet: str = "o-1", **kw) -> None:
    await mdb.employees.insert_one({"id": eid, "code": eid.upper(), "full_name": f"Karyawan {eid[2:]}", "outlet_id": outlet,
                                    "status": "active", "deleted_at": None, **kw})


async def limit(value: dict, *, user: dict) -> None:
    """Aturan Control limits tingkat Group lewat produsen aslinya."""
    from services import business_rules_service as br
    r = await br.create_rule({"rule_type": "control_limits_policy", "scope_type": "group", "scope_id": "*",
                              "rule_data": value, "effective_from": "2026-01-01"}, user=user)
    await br.activate_rule(r["id"], user=user)


async def ok(app, method, path, body=None, *, user) -> dict:  # noqa: F811
    r = await call(app, method, path, body, user=user)
    assert r.status_code == 200, (method, path, user["id"], r.status_code, r.text[:400])
    return r.json()["data"]


async def ask(app, u, amount: int, *, employee: str = "e-1", terms: int = 2, by: str = "hr", submit: bool = True) -> dict:  # noqa: F811
    a = await ok(app, "POST", "/api/hr/advances", {"employee_id": employee, "principal": amount, "terms_months": terms,
                                                   "advance_date": "2026-12-01"}, user=u[by])
    return await ok(app, "POST", f"/api/hr/advances/{a['id']}/submit", user=u[by]) if submit else a


def pay_body(u, **kw) -> dict:
    return {"bank_account_id": u["bank"]["id"], "payment_date": today_str(), **kw}


# ───────────────────────────── M-357: HR menyetujui, keuangan mencairkan ─────────────────────────────

def test_m357_hr_approval_moves_no_money_until_finance_pays(app, db):  # noqa: F811
    async def go():
        u = await base(db)
        a = await ask(app, u, 1_500_000)
        got = await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])
        assert got["status"] == "approved" and not got.get("disbursed_at")
        assert await db.journal_entries.count_documents({"source_type": "employee_advance"}) == 0
        # keuangan dikabari (tautannya halaman Finance), dan kasbonnya ada di daftar siap cair
        for who in ("fm", "fs"):
            n = await db.notifications.find_one({"user_id": u[who]["id"], "source_id": a["id"]})
            assert n and n["link"].startswith("/finance/"), who
            rows = await ok(app, "GET", "/api/hr/advances/to-pay", user=u[who])
            assert [r["id"] for r in rows] == [a["id"]] and rows[0]["employee_name"] == "Karyawan 1"
        # yang tidak berizin mencairkan, dan HR yang menyetujui
        for who in ("hrm", "hr", "om"):
            r = await call(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u), user=u[who])
            assert r.status_code == 403, who
        done = await ok(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u, payment_ref="TRF-9"), user=u["fs"])
        assert done["status"] == "repaying" and done["paid_by"] == u["fs"]["id"] and done["payment_ref"] == "TRF-9"
        # jadwal potongan berjalan dari tanggal bayar; jurnal di tanggal itu lewat akun rekening yang dipilih
        assert [s["period"] for s in done["schedule"]] == [shift_period(today_str()[:7], n) for n in (1, 2)]
        je = await db.journal_entries.find_one({"source_type": "employee_advance", "source_id": a["id"]})
        assert je["entry_date"] == today_str()
        credit = [ln for ln in je["lines"] if ln["cr_sen"]]
        assert [(ln["coa_id"], ln["cr_sen"]) for ln in credit] == [(u["bank"]["gl_account_id"], 150_000_000)]
        assert not await ok(app, "GET", "/api/hr/advances/to-pay", user=u["fm"])
        # karyawan tahu disetujui lalu uangnya keluar
        titles = [n["title"] async for n in db.notifications.find({"user_id": "u-me", "source_id": a["id"]})]
        assert any("disetujui" in t for t in titles) and any("dibayar" in t for t in titles), titles
    run(go())


def test_m357_payer_must_be_someone_else(app, db):  # noqa: F811
    """Pencair ≠ penyetuju ≠ pemohon ≠ penerima, walau orangnya memegang semua izin (`*`)."""
    async def go():
        u = await base(db)
        await db.roles.insert_one({"id": "r-all", "code": "UJI", "permissions": ["*"], "deleted_at": None})
        boss = await add_user(db, "boss", ["r-all"], outlets=["*"])
        other = await add_user(db, "other", ["r-all"], outlets=["*"])
        u.update(boss=boss, other=other)
        # penyetuju
        a = await ask(app, u, 1_000_000)
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=boss)
        r = await call(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u), user=boss)
        assert r.status_code == 403 and "menyetujui kasbon ini" in r.text, r.text
        # pembuat pengajuan
        a = await ask(app, u, 500_000, by="boss")
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=other)
        r = await call(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u), user=boss)
        assert r.status_code == 403 and "membuat pengajuan" in r.text, r.text
        # penerimanya sendiri (akun tertaut ke karyawan), juga tidak bisa menyetujui kasbonnya
        await add_employee(db, "e-2", user_id=boss["id"])
        from services import hr_service
        await hr_service.set_salary_master("e-2", {"basic_salary": 4_000_000, "bpjs_enrolled": False}, user=u["hrm"])
        a = await ask(app, u, 500_000, employee="e-2")
        r = await call(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=boss)
        assert r.status_code == 403 and "kasbon Anda sendiri" in r.text, r.text
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])
        r = await call(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u), user=boss)
        assert r.status_code == 403 and "kasbon Anda sendiri" in r.text, r.text
        assert await db.journal_entries.count_documents({"source_type": "employee_advance"}) == 0
        # layar menampilkan sebabnya, dan orang lain boleh
        mine = {r["id"]: r for r in await ok(app, "GET", "/api/hr/advances/to-pay", user=boss)}[a["id"]]
        assert mine["can_pay"] is False and "sendiri" in mine["pay_blocked"]
        assert {r["id"]: r for r in await ok(app, "GET", "/api/hr/advances/to-pay", user=u["fs"])}[a["id"]]["can_pay"] is True
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u), user=u["fs"])
    run(go())


def test_m357_two_payers_at_once_pay_once(app, db, monkeypatch):  # noqa: F811
    async def go():
        u = await base(db)
        a = await ask(app, u, 1_000_000)
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])
        yield_db_ops(monkeypatch)
        res, errs = await race(*(call(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u), user=u[k])
                                 for k in ("fm", "fs")))
        assert not errs and sorted(r.status_code for r in res) == [200, 409], [r.text[:200] for r in res]
        assert await db.journal_entries.count_documents({"source_type": "employee_advance", "source_id": a["id"]}) == 1
    run(go())


def test_m357_cancel_while_being_paid_one_wins(app, db, monkeypatch):  # noqa: F811
    """Dicairkan tepat saat HR membatalkan: cair dengan satu jurnal, atau batal tanpa jurnal."""
    async def go():
        u = await base(db)
        a = await ask(app, u, 1_000_000)
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])
        yield_db_ops(monkeypatch)
        res, errs = await race(
            call(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u), user=u["fs"]),
            call(app, "POST", f"/api/hr/advances/{a['id']}/cancel", {"reason": "Karyawan batal"}, user=u["hrm"]))
        assert not errs and sorted(r.status_code for r in res) == [200, 409], [r.text[:200] for r in res]
        st = (await db.employee_advances.find_one({"id": a["id"]}))["status"]
        n = await db.journal_entries.count_documents({"source_type": "employee_advance", "source_id": a["id"]})
        assert (st, n) in (("repaying", 1), ("cancelled", 0)), (st, n)
    run(go())


@pytest.mark.real_funds
def test_m357_low_account_balance_needs_a_written_reason(app, db):  # noqa: F811
    """M-019: rekening kosong di pembukuan → pencairan ditolak sampai alasannya ditulis; alasannya tersimpan."""
    async def go():
        u = await base(db)
        a = await ask(app, u, 1_000_000)
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])
        r = await call(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u), user=u["fs"])
        assert r.status_code == 409 and "INSUFFICIENT_FUNDS" in r.text and rp(1_000_000) in r.text, r.text
        assert (await db.employee_advances.find_one({"id": a["id"]}))["status"] == "approved"
        assert await db.journal_entries.count_documents({"source_type": "employee_advance"}) == 0
        done = await ok(app, "POST", f"/api/hr/advances/{a['id']}/disburse",
                        pay_body(u, low_funds_reason="Setoran toko masuk sore ini"), user=u["fs"])
        assert done["status"] == "repaying" and done["low_funds_notes"][0]["reason"] == "Setoran toko masuk sore ini"
        assert await db.audit_log.count_documents({"entity_id": a["id"], "action": "low_funds_override"}) == 1
    run(go())


def test_m357_payment_date_account_and_closed_period(app, db):  # noqa: F811
    async def go():
        u = await base(db)
        a = await ask(app, u, 1_000_000)
        url = f"/api/hr/advances/{a['id']}/disburse"
        r = await call(app, "POST", url, pay_body(u), user=u["fs"])                       # belum disetujui HR
        assert r.status_code == 409 and "persetujuan HR" in r.text
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])
        for bad in ({"payment_date": "2099-01-01"}, {"bank_account_id": "tidak-ada"}):
            r = await call(app, "POST", url, pay_body(u, **bad), user=u["fs"])
            assert r.status_code == 400, (bad, r.text[:200])
        # sebelum disetujui: ditolak dengan tanggal persetujuannya (dulu jurnalnya bisa masuk bulan lampau)
        r = await call(app, "POST", url, pay_body(u, payment_date=days_ago_str(1)), user=u["fs"])
        assert r.status_code == 400 and f"baru disetujui {date_label(today_str())}" in r.text, r.text[:200]
        await db.accounting_periods.insert_one({"id": "p-tutup", "period": "2026-11", "status": "closed", "deleted_at": None})
        await approved_on(db, a["id"], "2026-11-29")
        r = await call(app, "POST", url, pay_body(u, payment_date="2026-11-28"), user=u["fs"])
        assert r.status_code == 400 and "baru disetujui 29 Nov 2026" in r.text, r.text[:200]
        r = await call(app, "POST", url, pay_body(u, payment_date="2026-11-30"), user=u["fs"])
        assert r.status_code == 400 and "ditutup" in r.text, r.text[:200]
        assert (await db.employee_advances.find_one({"id": a["id"]}))["status"] == "approved"
        assert await db.journal_entries.count_documents({"source_type": "employee_advance"}) == 0
        await ok(app, "POST", url, pay_body(u), user=u["fs"])
    run(go())


def test_m357_approved_advance_can_be_cancelled_before_payment(app, db):  # noqa: F811
    async def go():
        u = await base(db)
        a = await ask(app, u, 1_000_000)
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])
        url = f"/api/hr/advances/{a['id']}/cancel"
        assert (await call(app, "POST", url, {"reason": ""}, user=u["fs"])).status_code == 400
        assert (await call(app, "POST", url, {"reason": "Karyawan batal"}, user=u["om"])).status_code == 403
        got = await ok(app, "POST", url, {"reason": "Karyawan batal meminjam"}, user=u["fs"])
        assert got["status"] == "cancelled"
        r = await call(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u), user=u["fm"])
        assert r.status_code == 409
        assert await db.notifications.find_one({"user_id": "u-me", "source_id": a["id"], "title": {"$regex": "tidak jadi"}})
        # jatahnya kembali
        await ask(app, u, 4_000_000)
    run(go())


def test_m357_unpaid_advance_is_not_deducted_from_payroll(app, db):  # noqa: F811
    """Uang belum keluar → payroll tidak memotong; sesudah dibayar, cicilan bulan depannya terpotong."""
    async def go():
        u = await base(db)
        a = await ask(app, u, 1_000_000)
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])

        async def cut() -> float:
            c = await ok(app, "POST", "/api/hr/payroll", {"period": "2026-11"}, user=u["hrm"])
            await ok(app, "POST", f"/api/hr/payroll/{c['id']}/cancel", {"reason": "uji coba"}, user=u["hrm"])
            return sum(x["amount"] for e in c["employees"] for x in e.get("advance_lines") or [])
        assert await cut() == 0
        await approved_on(db, a["id"], "2026-10-20")
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u, payment_date="2026-10-20"), user=u["fs"])
        assert await cut() == 500_000
    run(go())


def test_m357_advance_is_repaid_through_payroll_until_settled(app, db):  # noqa: F811
    """Cair → dipotong dua payroll berturut-turut → lunas: piutang kasbon di buku besar kembali nol, dan jatahnya kembali."""
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-10-01"}})
        await no_prior(app, u, "e-1")
        a = await ask(app, u, 1_000_001)                                  # ganjil: cicilan terakhir menyerap sisanya
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])
        await approved_on(db, a["id"], "2026-10-02")
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u, payment_date="2026-10-02"), user=u["fs"])
        je = await db.journal_entries.find_one({"source_type": "employee_advance", "source_id": a["id"]})
        debt = next(ln["coa_id"] for ln in je["lines"] if ln["dr_sen"])

        async def owed() -> int:
            rows = [ln async for j in db.journal_entries.find({"status": "posted", "deleted_at": None}) for ln in j["lines"]]
            return sum(ln["dr_sen"] - ln["cr_sen"] for ln in rows if ln["coa_id"] == debt)
        assert await owed() == 100_000_100
        seen = []
        for month in ("2026-10", "2026-11", "2026-12"):
            x = line(await payroll(app, u, month, post=True))
            adv = await ok(app, "GET", f"/api/hr/advances/{a['id']}", user=u["hrm"])
            seen.append((x["advance_repayment"], await owed(), adv["status"]))
            assert x["take_home"] == x["gross"] - x["deductions"] - x["advance_repayment"]
        assert seen == [(0, 100_000_100, "repaying"), (500_000.5, 50_000_050, "repaying"), (500_000.5, 0, "settled")]
        assert all(s["paid"] and s["paid_via"] == "payroll" for s in adv["schedule"])
        assert line(await payroll(app, u, "2027-01"))["advance_repayment"] == 0          # tidak dipotong lagi
        await ask(app, u, 4_000_000)
    run(go())


# ───────────────────────────── batas kasbon (Control limits) ─────────────────────────────

def test_advance_cap_counts_what_is_still_owed(app, db):  # noqa: F811
    """Bawaan 1 × gaji pokok: tepat di batas lolos, di atasnya ditolak dengan angka batasnya; sisa kasbon lain dihitung."""
    async def go():
        u = await base(db)
        body = {"employee_id": "e-1", "terms_months": 2}
        r = await call(app, "POST", "/api/hr/advances", {**body, "principal": 4_000_001}, user=u["hr"])
        assert r.status_code == 400 and rp(4_000_000) in r.text and "1 × gaji pokok" in r.text, r.text
        a = await ask(app, u, 3_000_000)
        b = await ask(app, u, 4_000_000)                       # belum ada yang disetujui: masih boleh diajukan
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])
        r = await call(app, "POST", f"/api/hr/advances/{b['id']}/approve", {}, user=u["hrm"])   # diperiksa lagi saat disetujui
        assert r.status_code == 400 and rp(3_000_000) in r.text and rp(1_000_000) in r.text, r.text
        assert (await db.employee_advances.find_one({"id": b["id"]}))["status"] == "awaiting_approval"
        # satu cicilan lunas → jatah bertambah sebesar cicilan itu
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u), user=u["fs"])
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/installments/2027-01/mark-paid", user=u["hrm"])
        r = await call(app, "POST", "/api/hr/advances", {**body, "principal": 2_500_001}, user=u["hr"])
        assert r.status_code == 400 and rp(2_500_000) in r.text, r.text
        await ok(app, "POST", "/api/hr/advances", {**body, "principal": 2_500_000}, user=u["hr"])
    run(go())


def test_advance_cap_two_approvals_at_once_cannot_both_pass(app, db, monkeypatch):  # noqa: F811
    async def go():
        u = await base(db)
        a, b = await ask(app, u, 3_000_000), await ask(app, u, 3_000_000)
        yield_db_ops(monkeypatch)
        res, errs = await race(call(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"]),
                               call(app, "POST", f"/api/hr/advances/{b['id']}/approve", {}, user=u["hrm2"]))
        assert not errs and sorted(r.status_code for r in res) == [200, 400], [r.text[:200] for r in res]
    run(go())


def test_advance_cap_follows_rule_and_needs_salary(app, db):  # noqa: F811
    async def go():
        u = await base(db)
        await limit({"advance_max_salary_multiple": 1.5}, user=u["fm"])
        body = {"employee_id": "e-1", "terms_months": 2}
        r = await call(app, "POST", "/api/hr/advances", {**body, "principal": 6_000_001}, user=u["hr"])
        assert r.status_code == 400 and "1,5 × gaji pokok" in r.text and rp(6_000_000) in r.text, r.text
        await ok(app, "POST", "/api/hr/advances", {**body, "principal": 6_000_000}, user=u["hr"])
        await add_employee(db, "e-3")
        r = await call(app, "POST", "/api/hr/advances", {**body, "employee_id": "e-3", "principal": 1_000}, user=u["hr"])
        assert r.status_code == 400 and "Gaji pokok Karyawan 3 belum diisi" in r.text, r.text
    run(go())


def test_advance_cap_can_be_switched_off(app, db):  # noqa: F811
    async def go():
        u = await base(db)
        await limit({"advance_max_salary_multiple": None}, user=u["fm"])
        await ok(app, "POST", "/api/hr/advances", {"employee_id": "e-1", "terms_months": 2, "principal": 90_000_000},
                 user=u["hr"])
    run(go())


def test_advance_cap_also_guards_own_request(app, db):  # noqa: F811
    async def go():
        u = await base(db)
        r = await call(app, "POST", "/api/me/advances", {"principal": 4_000_001, "terms_months": 2, "reason": "sekolah"},
                       user=u["me"])
        assert r.status_code == 400 and rp(4_000_000) in r.text, r.text
        a = await ok(app, "POST", "/api/me/advances", {"principal": 4_000_000, "terms_months": 2, "reason": "sekolah"},
                     user=u["me"])
        assert a["status"] == "awaiting_approval"
    run(go())


# ───────────────────────────── M-367: gaji per hari kalender ─────────────────────────────

async def no_prior(app, u, *eids: str) -> None:  # noqa: F811
    """HR mencatat: tidak ada penghasilan di tempat lain sebelum masuk (M-369)."""
    for eid in eids:
        await ok(app, "PUT", f"/api/hr/salary-master/{eid}", {"prior_income": "none"}, user=u["hrm"])


async def payroll(app, u, period: str, *, post: bool = False, **kw) -> dict:  # noqa: F811
    c = await ok(app, "POST", "/api/hr/payroll", {"period": period, **kw}, user=u["hrm"])
    if post:
        await ok(app, "POST", f"/api/hr/payroll/{c['id']}/approve", {}, user=u["hrm2"])
        await ok(app, "POST", f"/api/hr/payroll/{c['id']}/post", {}, user=u["hrm2"])
    return c


def line(cycle: dict, eid: str = "e-1") -> dict:
    return next(e for e in cycle["employees"] if e["employee_id"] == eid)


def test_m367_joined_or_left_mid_month_is_paid_by_calendar_day(app, db):  # noqa: F811
    """Masuk 10 Nov (21 dari 30 hari), keluar 15 Nov (15 hari), keduanya; sebulan penuh tidak berubah."""
    async def go():
        from services import hr_service
        u = await base(db)
        pay = {"basic_salary": 4_000_000, "bpjs_enrolled": True, "ptkp_status": "TK/0",
               "components": [{"code": "MKN", "name": "Tunjangan Makan", "amount": 300_000}]}
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-11-10"}})
        await add_employee(db, "e-2", join_date="2024-01-01")
        await add_employee(db, "e-3", join_date="2026-11-15", end_date="2026-11-15")
        await add_employee(db, "e-4", join_date="2026-11-01")
        await db.employees.update_one({"id": "e-3"}, {"$set": {"status": "terminated"}})
        for eid in ("e-1", "e-2", "e-3", "e-4"):
            await hr_service.set_salary_master(eid, pay, user=u["hrm"])
        await no_prior(app, u, "e-3")
        c = await payroll(app, u, "2026-11", outlet_id="o-1")
        one, full, day, first = (line(c, e) for e in ("e-1", "e-2", "e-3", "e-4"))
        assert (one["active_days"], one["month_days"], one["basic"], one["allowances_total"]) == (21, 30, 2_800_000, 210_000)
        assert (day["active_days"], day["basic"], day["allowances_total"]) == (1, 133_333, 10_000)
        for x in (full, first):                                       # tanggal 1 = sebulan penuh
            assert (x["active_days"], x["basic"], x["allowances_total"]) == (30, 4_000_000, 300_000) and "active_note" not in x
        assert one["bpjs_employee"] == full["bpjs_employee"] > 0       # iuran bulanan dari upah sebulan
        assert any("Karyawan 1: masuk 10 Nov 2026" in w and "21 dari 30 hari" in w for w in c["warnings"]), c["warnings"]
        assert not any("Karyawan 2" in w or "Karyawan 4" in w for w in c["warnings"] if "dihitung" in w)
        slip = (await ok(app, "GET", f"/api/hr/payroll/{c['id']}/payslip/e-1", user=u["hrm"]))["slip"]
        assert slip["earnings"][0]["label"] == "Gaji Pokok (21 dari 30 hari)" and slip["note"].startswith("Masuk 10 Nov 2026")
        assert sum(x["amount"] for x in slip["earnings"]) == slip["total_earnings"]
        assert (await ok(app, "GET", f"/api/hr/payroll/{c['id']}/payslip/e-2", user=u["hrm"]))["slip"]["note"] is None
    run(go())


def test_m367_overtime_and_advance_are_not_prorated(app, db):  # noqa: F811
    """Upah lembur per jam dari gaji sebulan penuh; cicilan kasbon dipotong utuh."""
    async def go():
        from services import self_service as ss
        u = await base(db, salary=3_460_000)                            # 1/173 = Rp 20.000 per jam
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-11-16"}})
        ot = await ss.request_overtime(u["me"], date="2026-11-20", start_time="18:00", end_time="20:00", reason="Stok")
        await ss.decide_overtime(ot["id"], user=u["hrm"], approve=True)
        a = await ask(app, u, 200_000, terms=1)
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])
        await approved_on(db, a["id"], "2026-10-20")
        await ok(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u, payment_date="2026-10-20"), user=u["fs"])
        x = line(await payroll(app, u, "2026-11"))
        assert x["basic"] == 1_730_000 and x["overtime_pay"] == 70_000 and x["advance_repayment"] == 200_000
    run(go())


def test_m367_people_without_working_days_are_reported_not_paid(app, db):  # noqa: F811
    """Tanggal Keluar sudah lewat, atau keluar tanpa tanggal padahal bulan lalu digaji → tidak digaji, HR diberi tahu."""
    async def go():
        from services import hr_service
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-10-01"}})
        for eid in ("e-2", "e-3"):
            await add_employee(db, eid, join_date="2026-10-01")
            await hr_service.set_salary_master(eid, {"basic_salary": 4_000_000, "bpjs_enrolled": False}, user=u["hrm"])
        await payroll(app, u, "2026-10", post=True)
        await db.employees.update_one({"id": "e-2"}, {"$set": {"status": "terminated"}})
        await db.employees.update_one({"id": "e-3"}, {"$set": {"end_date": "2026-10-31"}})       # status lupa diubah
        c = await payroll(app, u, "2026-11")
        assert [e["employee_id"] for e in c["employees"]] == ["e-1"]
        assert any("Karyawan 2" in w and "tanpa Tanggal Keluar" in w for w in c["warnings"]), c["warnings"]
        assert any("Karyawan 3" in w and "31 Okt 2026" in w for w in c["warnings"]), c["warnings"]
    run(go())


# ───────────────────────────── M-369: PPh 21 masa pajak terakhir ─────────────────────────────

def test_m369_december_needs_every_month_of_the_year(app, db):  # noqa: F811
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2024-01-01"}})
        r = await call(app, "POST", "/api/hr/payroll", {"period": "2026-12"}, user=u["hrm"])
        assert r.status_code == 400 and "PPH21_YEAR_INCOMPLETE" in r.text
        for part in ("Karyawan 1", "Jan 2026 s.d. Nov 2026", "cara lama"):
            assert part in r.text, (part, r.text)
        assert len(_pesan(r)) < 330, _pesan(r)               # menetap di formulir, jadi harus terbaca sekali pandang
        # masuk Oktober: hanya Okt & Nov yang ditagih; yang belum diposting juga menahan
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-10-05"}})
        await payroll(app, u, "2026-11")
        r = await call(app, "POST", "/api/hr/payroll", {"period": "2026-12"}, user=u["hrm"])
        assert r.status_code == 400 and "Okt 2026" in r.text and "Sep 2026" not in r.text and "belum diposting" in r.text, r.text
    run(go())


def test_payroll_too_far_ahead_says_when_it_can_be_posted(app, db):  # noqa: F811
    """Payroll beberapa bulan ke depan boleh dibuat, tetapi draf menyebut kapan baru bisa diposting."""
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2024-01-01"}})
        now = today_str()[:7]
        near, far = await payroll(app, u, shift_period(now, 1)), await payroll(app, u, shift_period(now, 3))
        note = [w for w in far["warnings"] if "bisa diposting" in w]
        assert len(note) == 1 and period_label(shift_period(now, 2)) in note[0], far["warnings"]
        assert not any("bisa diposting" in w for w in near["warnings"])
    run(go())


def test_m369_complete_year_and_new_joiner_pass(app, db):  # noqa: F811
    async def go():
        u = await base(db, salary=15_000_000)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-10-05"}})
        for p in ("2026-10", "2026-11"):
            await payroll(app, u, p, post=True)
        from services import hr_service
        await add_employee(db, "e-2", join_date="2026-12-10")            # tidak punya bulan sebelumnya
        await hr_service.set_salary_master("e-2", {"basic_salary": 3_100_000, "bpjs_enrolled": False}, user=u["hrm"])
        await no_prior(app, u, "e-1", "e-2")
        c = await payroll(app, u, "2026-12")
        assert line(c)["is_final_period"] and line(c)["pph21_detail"]["bulan"] == ["2026-10", "2026-11", "2026-12"]
        assert line(c, "e-2")["basic"] == 2_200_000 and line(c, "e-2")["active_days"] == 22
    run(go())


def test_m369_leaving_month_is_also_a_final_month(app, db):  # noqa: F811
    """Keluar 15 November tanpa payroll Oktober → November ditolak; bulan biasa tetap bisa dibuat."""
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-10-01"}})
        c = await payroll(app, u, "2026-11")
        await ok(app, "POST", f"/api/hr/payroll/{c['id']}/cancel", {"reason": "uji coba"}, user=u["hrm"])
        await db.employees.update_one({"id": "e-1"}, {"$set": {"end_date": "2026-11-15", "status": "terminated"}})
        r = await call(app, "POST", "/api/hr/payroll", {"period": "2026-11"}, user=u["hrm"])
        assert r.status_code == 400 and "Okt 2026" in r.text and "PPH21_YEAR_INCOMPLETE" in r.text, r.text
        await payroll(app, u, "2026-10", post=True)
        await no_prior(app, u, "e-1")
        x = line(await payroll(app, u, "2026-11"))
        assert x["is_final_period"] and x["basic"] == 2_000_000
    run(go())


def test_m369_income_before_joining_must_be_answered_before_the_final_month(app, db):  # noqa: F811
    """Jalan penguji: masuk 10 Feb, keluar 20 Mar → masa terakhir ditahan sampai HR menjawab soal penghasilan di tempat lama.
    Angkanya = contoh resmi PMK 168/2023 Lampiran I.2.2.2 bila dari bukti potong; tanpa bukti potong dihitung sendiri."""
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-02-10", "nik": "3171011201900001"}})
        await salary(app, u, "e-1", basic_salary=20_000_000, bpjs_enrolled=False)
        await payroll(app, u, "2026-02", post=True)                                      # bulan biasa tidak menanyakan
        await db.employees.update_one({"id": "e-1"}, {"$set": {"end_date": "2026-03-20", "status": "terminated"}})
        r = await call(app, "POST", "/api/hr/payroll", {"period": "2026-03"}, user=u["hrm"])
        assert r.status_code == 400 and r.json()["errors"][0]["code"] == "PRIOR_INCOME_UNKNOWN", r.text
        for part in ("Karyawan 1", "10 Feb 2026", "Salary Master", "tidak ada", "bukti potong"):
            assert part in _pesan(r), (part, _pesan(r))
        # angka tanpa nomor bukti potong, atau pajak melebihi penghasilannya, ditolak
        sm = "/api/hr/salary-master/e-1"
        for body, field in (({"prior_income": "slip", "prior_income_net": 0}, "prior_income_net"),
                            ({"prior_income": "slip", "prior_income_net": 90_000_000}, "prior_income_slip_no"),
                            ({"prior_income": "slip", "prior_income_net": 1_000, "prior_income_tax": 2_000,
                              "prior_income_slip_no": "2600A1"}, "prior_income_tax")):
            r = await call(app, "PUT", sm, body, user=u["hrm"])
            assert r.status_code == 400 and r.json()["errors"][0]["field"] == field, r.text
        assert (await ok(app, "GET", sm, user=u["hrm"]))["join_date"] == "2026-02-10"
        got = {}
        for choice, extra in (("none", {}), ("no_slip", {}),
                              ("slip", {"prior_income_net": 135_200_000, "prior_income_tax": 6_180_000,
                                        "prior_income_slip_no": "2600A1"})):
            saved = await ok(app, "PUT", sm, {"prior_income": choice, **extra}, user=u["hrm"])
            assert saved["prior_income"] == choice and saved["basic_salary"] == 20_000_000
            c = await payroll(app, u, "2026-03")
            got[choice] = (line(c)["pph21"], c["warnings"], line(c)["pph21_detail"])
            await ok(app, "POST", f"/api/hr/payroll/{c['id']}/cancel", {"reason": "bandingkan"}, user=u["hrm"])
        assert got["none"][0] == got["no_slip"][0] < got["slip"][0]
        assert not any("tempat kerja lama" in w for w in got["none"][1])
        assert any("Karyawan 1" in w and "tidak diserahkan" in w and "SPT Tahunan" in w for w in got["no_slip"][1])
        assert any("Rp 135.200.000" in w and "Rp 6.180.000" in w for w in got["slip"][1])
        d = got["slip"][2]
        from services._pph21 import engine
        assert d["neto"] == d["bruto_setahun"] - d["biaya_jabatan"] + 135_200_000 and d["bukti_potong_lama"] == "2600A1"
        assert d["pph21_terutang"] == float(engine.pasal17_tax(d["pkp"])) - 6_180_000
        # tahun berikutnya jawabannya tidak ditanyakan lagi, dan yang masuk Januari tidak pernah ditanya
        from services._hr_payroll import pph21 as calc
        emp = {"id": "x", "join_date": "2026-02-10"}
        assert calc.prior_income("2027-12", emp, {}) is None and calc.prior_income("2026-12", emp, {}) == ""
        assert calc.prior_income("2026-12", {"join_date": "2026-01-15"}, {}) is None
    run(go())


def test_m369_previous_withholding_slip_is_in_the_annual_slip_file(app, db):  # noqa: F811
    """Nomor bukti potong tempat kerja lama ikut di berkas BPA1 (`PrevWhTaxSlip`)."""
    from services._hr_payroll import ebupot21
    ln = {"employee_id": "e-1", "ptkp_status": "TK/0", "pph21_detail": {"bulan": ["2026-11", "2026-12"], "bukti_potong_lama": "2600A1"}}
    xml = ebupot21._bpa1([{"line": ln, "cycle": {}}], "2026-12", {"npwp": "1" * 16, "nitku": "1" * 22},
                         {"e-1": {"tin": "3171011201900001", "position": "Kasir"}})
    assert "<PrevWhTaxSlip>2600A1</PrevWhTaxSlip>" in xml


# ───────────────────────────── take home tidak pernah minus ─────────────────────────────

async def salary(app, u, eid: str, **kw) -> dict:  # noqa: F811
    return await ok(app, "PUT", f"/api/hr/salary-master/{eid}",
                    {"basic_salary": 5_000_000, "bpjs_enrolled": True, "ptkp_status": "TK/0", **kw}, user=u["hrm"])


async def account_sen(db, key: str) -> int:  # noqa: F811
    """Saldo akun (kredit − debit, sen) dari semua jurnal posted."""
    from services import gl_mapping
    acc = await gl_mapping.resolve(key)
    return sum([ln["cr_sen"] - ln["dr_sen"] async for j in db.journal_entries.find({"status": "posted", "deleted_at": None})
                for ln in j["lines"] if ln["coa_id"] == acc])


def _pesan(r) -> str:
    return r.json()["errors"][0]["message"]


def test_m367_salary_too_small_for_bpjs_is_blocked_until_hr_sets_the_first_month(app, db):  # noqa: F811
    """Jalan penguji: masuk 31 Jan 2027, gaji 5 juta → 1/31 = Rp 161.290, BPJS sebulan Rp 200.000. Tandanya ada di draf;
    setujui & posting ditolak dengan nama, angka, dan caranya; HR mengisi bulan mulai iuran lalu membuat ulang."""
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2027-01-31"}})
        await add_employee(db, "e-2", join_date="2026-01-01")
        for eid in ("e-1", "e-2"):
            await salary(app, u, eid)
        c = await payroll(app, u, "2027-01")
        x = line(c)
        assert (x["basic"], x["bpjs_employee"], x["take_home"]) == (161_290, 200_000, -38_710)
        why = c["negative_pay"][0]
        assert len(c["negative_pay"]) == 1 and why["employee_id"] == "e-1"
        for part in ("Karyawan 1", "Rp 161.290", "BPJS Rp 200.000", "minus Rp 38.710", "Salary Master", "Feb 2027", "buat ulang"):
            assert part in why["message"], (part, why["message"])
        r = await call(app, "POST", f"/api/hr/payroll/{c['id']}/approve", {}, user=u["hrm2"])
        assert r.status_code == 400 and r.json()["errors"][0]["code"] == "PAYROLL_NEGATIVE_PAY" and why["message"] in _pesan(r)
        # yang terlanjur disetujui (sebelum penjaga ini ada) juga tidak bisa diposting
        await db.payroll_cycles.update_one({"id": c["id"]}, {"$set": {"status": "approved"}})
        r = await call(app, "POST", f"/api/hr/payroll/{c['id']}/post", {}, user=u["hrm2"])
        assert r.status_code == 400 and "Karyawan 1" in _pesan(r)
        assert (await db.payroll_cycles.find_one({"id": c["id"]}))["status"] == "approved"
        assert await db.journal_entries.count_documents({"source_type": "payroll"}) == 0
        # jalan keluarnya di layar: bulan mulai iuran, batalkan, buat ulang
        sm = await salary(app, u, "e-1", bpjs_start_period="2027-02")
        assert sm["bpjs_start_period"] == "2027-02"
        await ok(app, "POST", f"/api/hr/payroll/{c['id']}/cancel", {"reason": "BPJS mulai Februari"}, user=u["hrm"])
        c = await payroll(app, u, "2027-01", post=True)
        x = line(c)
        assert (x["bpjs_employee"], x["bpjs_employer"], x["take_home"]) == (0, 0, 161_290) and not c["negative_pay"]
        assert any("Karyawan 1: iuran BPJS mulai Feb 2027" in w for w in c["warnings"]), c["warnings"]
        assert line(c, "e-2")["bpjs_employee"] == 200_000
        assert await account_sen(db, "salary_payable") == round(c["total_take_home"] * 100)
        assert line(await payroll(app, u, "2027-02"))["bpjs_employee"] == 200_000      # bulan berikutnya kembali biasa
    run(go())


def test_m367_leaving_on_the_first_day_is_checked_the_same_way(app, db):  # noqa: F811
    """Keluar 1 Mar (1/31 gaji), PPh 21 masa terakhir: iuran sebulan membuatnya minus → bulan terakhir iuran = Feb."""
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-01-01"}})
        await salary(app, u, "e-1", basic_salary=5_000_000)
        for month in ("2026-01", "2026-02"):
            await payroll(app, u, month, post=True)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"end_date": "2026-03-01", "status": "terminated"}})
        c = await payroll(app, u, "2026-03")
        x = line(c)
        assert x["is_final_period"] and x["pph21"] <= 0 and x["take_home"] < 0
        assert "Iuran BPJS terakhir" in c["negative_pay"][0]["message"] and "Feb 2026" in c["negative_pay"][0]["message"]
        r = await call(app, "PUT", "/api/hr/salary-master/e-1", {"bpjs_start_period": "2026-03", "bpjs_end_period": "2026-02"}, user=u["hrm"])
        assert r.status_code == 400 and "sesudah" in _pesan(r)
        await salary(app, u, "e-1", basic_salary=5_000_000, bpjs_end_period="2026-02")
        await ok(app, "POST", f"/api/hr/payroll/{c['id']}/cancel", {"reason": "Iuran berakhir Februari"}, user=u["hrm"])
        c = await payroll(app, u, "2026-03", post=True)
        assert line(c)["bpjs_employee"] == 0 and line(c)["take_home"] >= line(c)["basic"] == 161_290
        total = 0
        for p in await ok(app, "GET", "/api/hr/payroll", user=u["hrm"]):
            total += round(p["total_take_home"] * 100) if p["status"] == "posted" else 0
        assert await account_sen(db, "salary_payable") == total
    run(go())


def test_m367_tax_without_nik_larger_than_the_last_pay_names_the_nik(app, db):  # noqa: F811
    """Keluar 1 Des tanpa NIK/NPWP: PPh 21 setahun 20% lebih tinggi melebihi sisa gajinya, bukan karena BPJS."""
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-01-01"}})
        await salary(app, u, "e-1", basic_salary=10_000_000, ptkp_status="K/1", bpjs_enrolled=False)
        for m in range(1, 12):
            await payroll(app, u, f"2026-{m:02d}", post=True)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"end_date": "2026-12-01", "status": "terminated"}})
        c = await payroll(app, u, "2026-12")
        assert line(c)["take_home"] < 0 < line(c)["pph21"]
        assert "NIK" in c["negative_pay"][0]["message"] and "PPh 21 Rp" in c["negative_pay"][0]["message"]
        await ok(app, "POST", f"/api/hr/payroll/{c['id']}/cancel", {"reason": "NIK dilengkapi"}, user=u["hrm"])
        await db.employees.update_one({"id": "e-1"}, {"$set": {"nik": "3171011201900001"}})
        assert not (await payroll(app, u, "2026-12"))["negative_pay"]
    run(go())


async def paid_advance(app, db, u, amount: int, *, terms: int = 1, day: str = "2026-10-20", eid: str = "e-1") -> str:  # noqa: F811
    a = await ask(app, u, amount, terms=terms, employee=eid)
    await ok(app, "POST", f"/api/hr/advances/{a['id']}/approve", {}, user=u["hrm"])
    await approved_on(db, a["id"], day)
    await ok(app, "POST", f"/api/hr/advances/{a['id']}/disburse", pay_body(u, payment_date=day), user=u["fs"])
    return a["id"]


def test_advance_cut_shrinks_to_the_pay_left_and_the_rest_moves_on(app, db):  # noqa: F811
    """Masuk 16 Nov (gaji 2 juta), cicilan 3 juta: dipotong 2 juta, sisa 1 juta pindah ke Des; piutangnya cocok terus."""
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-11-16"}})
        aid = await paid_advance(app, db, u, 3_000_000)
        c = await payroll(app, u, "2026-11", post=True)
        x = line(c)
        assert (x["basic"], x["advance_repayment"], x["take_home"]) == (2_000_000, 2_000_000, 0) and not c["negative_pay"]
        note = (await ok(app, "GET", f"/api/hr/payroll/{c['id']}/payslip/e-1", user=u["hrm"]))["slip"]["note"]
        for part in ("Rp 3.000.000", "Rp 2.000.000", "Rp 1.000.000", "tetap terutang", "bulan berikutnya"):
            assert part in note, (part, note)
        assert any("Karyawan 1" in w and "tetap terutang" in w for w in c["warnings"])
        adv = await ok(app, "GET", f"/api/hr/advances/{aid}", user=u["hrm"])
        assert [(s["period"], s["amount"], s["paid"]) for s in adv["schedule"]] == \
            [("2026-11", 2_000_000, True), ("2026-12", 1_000_000, False)]
        assert "Rp 1.000.000" in adv["schedule"][0]["note"] and adv["status"] == "repaying"
        assert await account_sen(db, "employee_advance_receivable") == -100_000_000
        await db.employees.update_one({"id": "e-1"}, {"$set": {"nik": "3171011201900001"}})
        await no_prior(app, u, "e-1")
        c = await payroll(app, u, "2026-12", post=True)
        assert line(c)["advance_repayment"] == 1_000_000
        adv = await ok(app, "GET", f"/api/hr/advances/{aid}", user=u["hrm"])
        assert adv["status"] == "settled" and await account_sen(db, "employee_advance_receivable") == 0
    run(go())


def test_last_pay_takes_everything_still_owed(app, db):  # noqa: F811
    """Jalan penguji: keluar 20 Jan, sisa kasbon 2,5 juta dan baru 1 juta yang jatuh tempo. Gaji terakhir memotong semuanya
    bila cukup, lalu kasbonnya lunas."""
    async def go():
        u = await base(db, salary=6_000_000)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2024-01-01"}})
        aid = await paid_advance(app, db, u, 2_500_000, terms=3, day="2026-12-01")        # Jan, Feb, Mar
        # status keluar: diperingatkan dengan sebab yang benar, bukan "tidak ikut payroll lagi"
        url = "/api/master/employees/e-1"
        r = await call(app, "PATCH", url, {"status": "terminated", "end_date": "2027-01-20"}, user=u["hrm"])
        assert r.status_code == 409 and "EMPLOYEE_HAS_ADVANCE" in r.text and "Rp2.500.000" in _pesan(r)
        assert "tidak ikut payroll lagi" not in _pesan(r) and "seluruh sisa kasbon" in _pesan(r) and "Jadwal Cicilan" in _pesan(r)
        await ok(app, "PATCH", url, {"status": "terminated", "end_date": "2027-01-20", "confirm_open_advance": True}, user=u["hrm"])
        c = await payroll(app, u, "2027-01", post=True)
        x = line(c)
        assert x["advance_repayment"] == 2_500_000 and x["take_home"] == x["gross"] - x["deductions"] - 2_500_000 > 0
        assert "seluruh sisa kasbon Rp 2.500.000" in x["advance_note"]
        adv = await ok(app, "GET", f"/api/hr/advances/{aid}", user=u["hrm"])
        assert adv["status"] == "settled" and [s["period"] for s in adv["schedule"]] == ["2027-01", "2027-02", "2027-03"]
        assert await account_sen(db, "employee_advance_receivable") == 0
    run(go())


def test_last_pay_too_small_says_what_is_left_and_who_collects_it(app, db):  # noqa: F811
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2024-01-01"}})
        aid = await paid_advance(app, db, u, 3_000_000, terms=3, day="2026-12-01")        # 1 juta Jan, Feb, Mar
        await db.employees.update_one({"id": "e-1"}, {"$set": {"end_date": "2027-01-12", "status": "terminated"}})
        c = await payroll(app, u, "2027-01", post=True)
        x = line(c)
        cut = x["advance_repayment"]
        assert cut == x["gross"] - x["deductions"] and x["take_home"] == 0 and 1_000_000 < cut < 2_000_000
        left = "Rp " + rp(round(3_000_000 - cut))
        warn = next(w for w in c["warnings"] if "kasbon" in w)
        for part in ("Karyawan 1", "Rp 3.000.000", left, "Tagih langsung", "HR", "Jadwal Cicilan"):
            assert part in warn, (part, warn)
        assert left in x["advance_note"] and "langsung ke HR" in x["advance_note"] and "bulan berikutnya" not in x["advance_note"]
        adv = await ok(app, "GET", f"/api/hr/advances/{aid}", user=u["hrm"])
        assert sum(s["amount"] for s in adv["schedule"]) == 3_000_000 and adv["status"] == "repaying"
        assert "ditagih HR" in next(s["note"] for s in adv["schedule"] if s.get("note"))
        # HR mencatat sisanya sesudah uangnya diterima → lunas, piutangnya nol; bukan untuk kasbonnya sendiri
        await link(app, u, "hrm2", "e-1")
        for s in [s for s in adv["schedule"] if not s["paid"]]:
            r = await call(app, "POST", f"/api/hr/advances/{aid}/installments/{s['period']}/mark-paid", {}, user=u["hrm2"])
            assert r.status_code == 403 and "kasbon Anda sendiri" in _pesan(r), r.text
            adv = await ok(app, "POST", f"/api/hr/advances/{aid}/installments/{s['period']}/mark-paid", {}, user=u["hrm"])
        assert adv["status"] == "settled" and await account_sen(db, "employee_advance_receivable") == 0
    run(go())


def test_leaver_stays_in_salary_master_until_the_last_pay_is_posted(app, db):  # noqa: F811
    """Payroll menuntut gaji karyawan yang sudah keluar, jadi ia tetap tampil di Salary Master tanpa mengubah statusnya."""
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2024-01-01"}})
        await add_employee(db, "e-2", join_date="2027-01-04", end_date="2027-01-15", status="terminated")
        await add_employee(db, "e-3", join_date="2020-01-01", end_date="2024-01-15", status="terminated")

        async def shown() -> dict:
            return {r["employee_id"]: r for r in await ok(app, "GET", "/api/hr/salary-master", user=u["hr"])}
        rows = await shown()
        assert set(rows) == {"e-1", "e-2"} and rows["e-2"]["left_on"] == "2027-01-15" and rows["e-1"]["left_on"] is None
        r = await call(app, "POST", "/api/hr/payroll", {"period": "2027-01"}, user=u["hrm"])
        assert r.status_code == 400 and "Karyawan 2" in _pesan(r)
        await salary(app, u, "e-2", basic_salary=3_100_000, bpjs_enrolled=False)
        c = await payroll(app, u, "2027-01")
        assert line(c, "e-2")["basic"] == 1_200_000 and "e-2" in await shown()
        for step in ("approve", "post"):
            await ok(app, "POST", f"/api/hr/payroll/{c['id']}/{step}", {}, user=u["hrm2"])
        assert set(await shown()) == {"e-1"}
        assert (await db.employees.find_one({"id": "e-2"}))["status"] == "terminated"
    run(go())


def test_advance_rest_joins_the_next_installment(app, db):  # noqa: F811
    """Sisa cicilan digabung ke cicilan bulan berikutnya. Draf bulan berikutnya yang dibuat sebelum itu harus dibuat ulang."""
    async def go():
        u = await base(db)
        await limit({"advance_max_salary_multiple": 2}, user=u["fm"])
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-10-16"}})
        aid = await paid_advance(app, db, u, 6_000_000, terms=2, day="2026-09-20")          # 3 juta Okt, 3 juta Nov
        first, early = await payroll(app, u, "2026-10"), await payroll(app, u, "2026-11")
        for step in ("approve", "post"):
            await ok(app, "POST", f"/api/hr/payroll/{first['id']}/{step}", {}, user=u["hrm2"])
        got = round(line(first)["take_home"]), line(first)["advance_repayment"]
        assert got == (0, line(first)["basic"])                                             # 16/31 gaji, semuanya untuk kasbon
        adv = await ok(app, "GET", f"/api/hr/advances/{aid}", user=u["hrm"])
        assert [(s["period"], s["amount"], s["paid"]) for s in adv["schedule"]] == \
            [("2026-10", got[1], True), ("2026-11", 6_000_000 - got[1], False)]
        await ok(app, "POST", f"/api/hr/payroll/{early['id']}/approve", {}, user=u["hrm2"])
        r = await call(app, "POST", f"/api/hr/payroll/{early['id']}/post", {}, user=u["hrm2"])
        assert r.status_code == 400 and "generate ulang" in _pesan(r)
        await ok(app, "POST", f"/api/hr/payroll/{early['id']}/cancel", {"reason": "Kasbon berubah"}, user=u["hrm"])
        nov = await payroll(app, u, "2026-11", post=True)
        assert [ln["period"] for ln in line(nov)["advance_lines"]] == ["2026-11"]
        assert line(nov)["advance_repayment"] == min(4_000_000, 6_000_000 - got[1]) and line(nov)["take_home"] >= 0
        adv = await ok(app, "GET", f"/api/hr/advances/{aid}", user=u["hrm"])
        assert sum(s["amount"] for s in adv["schedule"]) == 6_000_000
        assert await account_sen(db, "employee_advance_receivable") == -sum(
            round(s["amount"] * 100) for s in adv["schedule"] if not s["paid"])
    run(go())


def test_salary_payable_equals_what_is_transferred(app, db):  # noqa: F811
    """Invarian: Utang Gaji di buku besar = Σ take home yang ditransfer, dengan masuk/keluar tengah bulan, gaji kecil, kasbon yang
    melebihi gaji, insentif, dan BPJS sekaligus. Tidak ada karyawan yang minus."""
    async def go():
        from tests.staff_days import validated_sales
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-11-16"}})
        await add_employee(db, "e-2", join_date="2026-11-01")
        await add_employee(db, "e-3", join_date="2026-11-01", end_date="2026-11-12", status="terminated")
        await add_employee(db, "e-4", join_date="2026-11-01")
        await salary(app, u, "e-2")
        await salary(app, u, "e-3", basic_salary=3_333_333, prior_income="none")
        await salary(app, u, "e-4", basic_salary=100_000)
        await paid_advance(app, db, u, 3_000_000)
        await validated_sales(db, "2026-11-10", 10_000_000, maker=u["fm2"], validator=u["fm"])
        s = await ok(app, "POST", "/api/hr/incentive-schemes", {"code": "S", "name": "S", "scope_type": "outlet", "scope_id": "o-1",
                     "rule_type": "pct_of_sales", "rule_data": {"pct": 0.03}, "employee_ids": ["e-1", "e-2", "e-4"]}, user=u["hrm"])
        r = await ok(app, "POST", "/api/hr/incentive-runs/calculate", {"scheme_id": s["id"], "period": "2026-11"}, user=u["hr"])
        for step in ("approve", "post"):
            await ok(app, "POST", f"/api/hr/incentive-runs/{r['id']}/{step}", user=u["fm"])
        c = await payroll(app, u, "2026-11", post=True)
        paid = [round(e["take_home"] * 100) for e in c["employees"]]
        assert len(paid) == 4 and min(paid) >= 0 and line(c)["take_home"] == 0 and line(c)["advance_repayment"] == 2_100_000
        assert await account_sen(db, "salary_payable") == sum(paid) == round(c["total_take_home"] * 100)
    run(go())


# ───────────────────────────── gaji milik sendiri ─────────────────────────────

async def link(app, u, key: str, eid: str) -> None:  # noqa: F811
    """Tautkan akun `key` ke data karyawan `eid` lewat Master Karyawan (jalan yang ditempuh penguji)."""
    await ok(app, "PATCH", f"/api/master/employees/{eid}", {"user_id": u[key]["id"]}, user=u["hrm"])


async def _denied(app, user, method: str, path: str, body=None, *, code: str = "OWN_PAY_CHANGE") -> str:  # noqa: F811
    r = await call(app, method, path, body, user=user)
    assert r.status_code == 403 and r.json()["errors"][0]["code"] == code, r.text
    return _pesan(r)


def test_own_salary_cannot_be_changed_through_any_door(app, db):  # noqa: F811
    async def go():
        from services import excel_import_service, hr_service
        u = await base(db)
        await add_employee(db, "e-2", bank_account_no="111", npwp="", email="hrm@contoh.com", join_date="2026-01-05")
        await salary(app, u | {"hrm": u["hrm2"]}, "e-2")
        await link(app, u, "hrm", "e-2")
        rows = await ok(app, "GET", "/api/hr/salary-master", user=u["hrm"])
        assert {r["employee_id"]: r["is_mine"] for r in rows} == {"e-1": False, "e-2": True}
        assert "gaji Anda sendiri" in await _denied(app, u["hrm"], "PUT", "/api/hr/salary-master/e-2", {"basic_salary": 9_000_000})
        for body in ({"bank_account_no": "999"}, {"npwp": "0123456789012000"}, {"join_date": "2026-01-01"},
                     {"end_date": "2026-12-31"}, {"ptkp_status": "K/3"}, {"user_id": None}):
            await _denied(app, u["hrm"], "PATCH", "/api/master/employees/e-2", body)
        await _denied(app, u["hrm"], "DELETE", "/api/master/employees/e-2")
        await ok(app, "PATCH", "/api/master/employees/e-2", {"phone": "0812", "bank_account_no": "111"}, user=u["hrm"])
        # tautan lewat email saja pun dihitung milik sendiri, dan tidak bisa dilepas dengan menautkan akun ke orang lain
        await db.employees.update_one({"id": "e-2"}, {"$set": {"user_id": None}})
        await _denied(app, u["hrm"], "PUT", "/api/hr/salary-master/e-2", {"basic_salary": 9_000_000})
        await db.employees.update_one({"id": "e-1"}, {"$set": {"user_id": None}})
        await _denied(app, u["hrm"], "PATCH", "/api/master/employees/e-1", {"user_id": u["hrm"]["id"]})
        # impor gaji: baris sendiri yang berubah ditolak dan disebut, yang sama dilewati, baris lain tetap masuk
        head = "employee_code,gaji_pokok,ptkp_status,bpjs_enrolled\n"
        res = await hr_service.import_salary_excel((head + "E-1,4500000,TK/0,no\nE-2,9000000,TK/0,yes\n").encode(), user=u["hrm"])
        assert res["updated"] == 1 and len(res["errors"]) == 1 and "gaji Anda sendiri" in res["errors"][0]
        res = await hr_service.import_salary_excel((head + "E-2,5000000,TK/0,yes\n").encode(), user=u["hrm"])
        assert res["errors"] == [] and res["updated"] == 0
        # impor Master Data
        row = {"code": "E-2", "full_name": "Karyawan 2", "outlet_code": "T1", "status": "active"}
        res = await excel_import_service.commit_import("employees", [{**row, "npwp": "0123456789012000"}], u["hrm"]["id"])
        assert res["updated"] == 0 and "Anda sendiri" in res["errors"][0]["error"], res
        sm = await db.salary_masters.find_one({"employee_id": "e-2"})
        assert sm["basic_salary"] == 5_000_000
        await salary(app, u | {"hrm": u["hrm2"]}, "e-2", basic_salary=9_000_000)            # orang HR lain: boleh
    run(go())


def test_own_pay_messages_name_people_who_can_really_change_it(app, db):  # noqa: F811
    """hr.officer boleh mengisi Salary Master tetapi tidak data karyawan: pesannya menyebut orang yang izinnya cukup dan
    tokonya mencakup karyawan itu."""
    async def go():
        u = await base(db)
        await add_employee(db, "e-2", bank_account_no="111")
        await db.employees.update_one({"id": "e-1"}, {"$set": {"user_id": None}})
        await link(app, u, "hrm", "e-2")
        far = await add_user(db, "jauh", u["hrm"]["role_ids"], outlets=["o-2"])            # manajer HR toko lain
        body = {"bank_account_no": "999"}
        said = await _denied(app, u["hrm"], "PATCH", "/api/master/employees/e-2", body)
        assert "Minta Administrator atau Orang hrm2" in said and "HR lain" not in said, said
        for key in ("hr", "hr2"):
            assert (await call(app, "PATCH", "/api/master/employees/e-2", body, user=u[key])).status_code == 403
        assert (await call(app, "PATCH", "/api/master/employees/e-2", body, user=far)).status_code in (403, 404)
        await ok(app, "PATCH", "/api/master/employees/e-2", body, user=u["hrm2"])
        await db.employees.update_one({"id": "e-2"}, {"$set": {"user_id": None, "email": "hrm@contoh.com"}})      # tertaut lewat email
        said = await _denied(app, u["hrm"], "PATCH", "/api/master/employees/e-1", {"user_id": u["hrm"]["id"]})
        assert "sudah tertaut" in said and "Minta Administrator atau Orang hrm2" in said, said
        # Salary Master: staf HR juga bisa; lebih dari tiga orang diringkas
        said = await _denied(app, u["hrm"], "PUT", "/api/hr/salary-master/e-2", {"basic_salary": 9_000_000})
        assert "Orang hr" in said and "atau 1 orang lain" in said and "Orang jauh" not in said, said
        await ok(app, "PUT", "/api/hr/salary-master/e-2", {"basic_salary": 6_000_000}, user=u["hr"])
        # tidak ada orang lain yang berizin: arahkan ke pemberian izinnya, bukan menyebut nama kosong
        await db.users.update_many({"id": {"$ne": u["hrm"]["id"]}}, {"$set": {"status": "inactive"}})
        said = await _denied(app, u["hrm"], "PATCH", "/api/master/employees/e-2", {"npwp": "0123456789012000"})
        assert "Belum ada orang lain" in said and "Admin › Pengguna" in said, said
    run(go())


def test_salary_changes_are_audited_with_old_new_and_who(app, db):  # noqa: F811
    async def go():
        from services import hr_service
        u = await base(db)
        await salary(app, u, "e-1", basic_salary=5_000_000)
        await hr_service.import_salary_excel(b"employee_code,gaji_pokok\nE-1,6000000\n", user=u["hrm2"])
        rows = await db.audit_log.find({"entity_type": "salary_master", "action": "update"}).sort("timestamp", 1).to_list(None)
        got = [(r["user_id"], r["before"]["basic_salary"], r["after"]["basic_salary"]) for r in rows]
        assert got == [(u["hrm"]["id"], 4_000_000, 5_000_000), (u["hrm2"]["id"], 5_000_000, 6_000_000)]
        # pembaca log tanpa izin nilai mentah hanya melihat nama isian yang berubah
        from services.user_admin_service import audit_summary
        assert "basic_salary" in audit_summary(rows[0])["changed_fields"] and "5000000" not in str(audit_summary(rows[0]))
    run(go())


def test_approver_sees_changed_salaries_and_cannot_approve_own_raise(app, db):  # noqa: F811
    """Jalan penguji: manajer HR tertaut ke datanya, gajinya naik 5 → 9 juta, staf HR membuat payroll."""
    async def go():
        u = await base(db)
        await add_employee(db, "e-2")
        await salary(app, u, "e-2")
        await link(app, u, "hrm", "e-2")

        async def make(period):
            return await ok(app, "POST", "/api/hr/payroll", {"period": period}, user=u["hr"])
        first = await make("2026-09")
        mine = await ok(app, "GET", f"/api/hr/payroll/{first['id']}", user=u["hrm"])
        assert mine["pay_changes"] == [] and "Anda isi sendiri" in mine["approve_blocked"]         # diisi sebelum ditautkan
        await _denied(app, u["hrm"], "POST", f"/api/hr/payroll/{first['id']}/approve", {}, code="SELF_APPROVAL")
        await ok(app, "POST", f"/api/hr/payroll/{first['id']}/approve", {}, user=u["hrm2"])
        second = await make("2026-10")                                           # tidak berubah: tetap boleh, payroll tidak macet
        assert (await ok(app, "GET", f"/api/hr/payroll/{second['id']}", user=u["hrm"]))["approve_blocked"] is None
        await ok(app, "POST", f"/api/hr/payroll/{second['id']}/approve", {}, user=u["hrm"])
        await salary(app, u | {"hrm": u["hrm2"]}, "e-2", basic_salary=9_000_000)
        await salary(app, u, "e-1", basic_salary=4_000_000, bpjs_enrolled=False, notes="tetap")
        third = await make("2026-11")
        seen = await ok(app, "GET", f"/api/hr/payroll/{third['id']}", user=u["hrm"])
        assert [(c["name"], c["from"], c["to"], c["changed_by_name"], c["since_period"]) for c in seen["pay_changes"]] == \
            [("Karyawan 2", 5_000_000, 9_000_000, "Orang hrm2", "2026-10")]
        assert "9.000.000" in seen["approve_blocked"] and "orang lain" in seen["approve_blocked"]
        await _denied(app, u["hrm"], "POST", f"/api/hr/payroll/{third['id']}/approve", {}, code="SELF_APPROVAL")
        maker = await ok(app, "GET", f"/api/hr/payroll/{third['id']}", user=u["hr"])
        assert "membuat payroll ini" in maker["approve_blocked"]
        await ok(app, "POST", f"/api/hr/payroll/{third['id']}/approve", {}, user=u["hrm2"])
    run(go())


def test_prorated_month_is_not_reported_as_a_salary_change(app, db):  # noqa: F811
    async def go():
        u = await base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-10-10"}})
        await payroll(app, u, "2026-10", post=True)
        assert (await payroll(app, u, "2026-11"))["pay_changes"] == []
    run(go())


# ───────────────────────────── akses pemilik (keputusan 2026-12-25) ─────────────────────────────

async def _owner(mdb) -> dict:
    return await add_user(mdb, "own", [(await mdb.roles.find_one({"code": "OWNER", "deleted_at": None}))["id"]], outlets=["*"])


def test_owner_decides_only_the_hr_managers_own_advance(app, db):  # noqa: F811
    """Izinnya sempit: kasbon staf biasa, payroll, dan daftar kasbon tetap tertutup bagi pemilik."""
    async def go():
        u = await base(db)
        own = await _owner(db)
        await add_employee(db, "e-2")
        await ok(app, "PUT", "/api/hr/salary-master/e-2", {"basic_salary": 6_000_000, "bpjs_enrolled": False}, user=u["hrm2"])
        await db.employees.update_one({"id": "e-2"}, {"$set": {"user_id": u["hrm"]["id"]}})
        staf = await ok(app, "POST", "/api/me/advances", {"principal": 1_000_000, "terms_months": 2, "reason": "sekolah"}, user=u["me"])
        assert not await db.notifications.find_one({"user_id": own["id"]})                  # kasbon biasa: urusan HR
        hr = await ok(app, "POST", "/api/me/advances", {"principal": 2_000_000, "terms_months": 2, "reason": "renovasi"}, user=u["hrm"])
        kabar = [n async for n in db.notifications.find({"source_id": hr["id"]})]
        siapa = {n["user_id"]: n["link"] for n in kabar}            # Super Admin ikut dikabari; peminjamnya tidak
        assert siapa[own["id"]] == "/my-approvals" and u["hrm"]["id"] not in siapa
        assert "Karyawan 2 mengajukan kasbon Rp 2.000.000" in kabar[0]["body"]

        antre = await ok(app, "GET", "/api/approvals/queue", user=own)
        rows = antre["items"] if isinstance(antre, dict) else antre
        assert [r["entity_id"] for r in rows if r["entity_type"] == "employee_advance"] == [hr["id"]]
        await _denied(app, u["hrm"], "POST", f"/api/hr/advances/{hr['id']}/approve", {}, code="SELF_APPROVAL")
        for path, body in ((f"/api/hr/advances/{staf['id']}/approve", {}), (f"/api/hr/advances/{staf['id']}/reject", {"reason": "uji"})):
            r = await call(app, "POST", path, body, user=own)
            assert r.status_code == 403, (path, r.text)
        for path in ("/api/hr/payroll", "/api/hr/advances", "/api/hr/salary-master"):
            assert (await call(app, "GET", path, user=own)).status_code == 403, path
        assert (await call(app, "POST", "/api/hr/payroll", {"period": "2026-11"}, user=own)).status_code == 403
        done = await ok(app, "POST", f"/api/hr/advances/{hr['id']}/approve", {}, user=own)
        assert done["status"] == "approved" and done["approved_by"] == own["id"]
        # manajer HR lain tetap bisa memutusnya juga
        lain = await ok(app, "POST", "/api/me/advances", {"principal": 500_000, "terms_months": 1, "reason": "obat"}, user=u["hrm"])
        await ok(app, "POST", f"/api/hr/advances/{lain['id']}/approve", {}, user=u["hrm2"])
    run(go())


def test_owner_changes_control_limits_and_no_other_rule(app, db):  # noqa: F811
    async def go():
        await base(db)
        own, url = await _owner(db), "/api/admin/business-rules"
        batas = {"rule_type": "control_limits_policy", "scope_type": "group", "scope_id": "*", "name": "Batas", "active": True,
                 "rule_data": {"advance_max_salary_multiple": 2}}
        rule = await ok(app, "POST", url, batas, user=own)
        await ok(app, "PATCH", f"{url}/{rule['id']}", {"rule_data": {"advance_max_salary_multiple": 3}}, user=own)
        eff = await ok(app, "GET", f"{url}/effective?rule_type=control_limits_policy", user=own)
        assert next(f["value"] for f in eff["fields"] if f["field"] == "advance_max_salary_multiple") == 3
        lain = {"rule_type": "petty_cash_policy", "scope_type": "group", "scope_id": "*", "rule_data": {}}
        tolak = [("POST", url, lain), ("GET", f"{url}?rule_type=petty_cash_policy", None), ("GET", f"{url}/timeline", None),
                 ("POST", url, {**lain, "rule_type": "approval_workflow"}), ("POST", f"{url}/seed-defaults", {"rule_type": "config"}),
                 # aturan Control limits tidak bisa dijadikan jalan ke jenis aturan lain
                 ("PATCH", f"{url}/{rule['id']}", lain), ("POST", f"{url}/{rule['id']}/duplicate", lain),
                 ("POST", f"{url}/{rule['id']}/duplicate", {"rule_type": "approval_workflow"})]
        for method, path, body in tolak:
            r = await call(app, method, path, body, user=own)
            assert r.status_code == 403, (method, path, body, r.status_code, r.text[:200])
        assert (await db.business_rules.find_one({"id": rule["id"]}))["rule_type"] == "control_limits_policy"
    run(go())
