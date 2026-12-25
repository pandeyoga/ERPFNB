"""Uji lapangan paket I — service charge (M-363, M-383) dan slip gaji (M-368), tanpa jaringan.

- M-363: posting sebelum bulan selesai minta konfirmasi sadar yang tercatat; service charge yang sudah diposting bisa
  dibatalkan (jurnal dibalik, L&B keluar lagi) selama belum ikut payroll yang disetujui, lalu dihitung ulang.
- M-383: persen potongan mengikuti aturan admin bila tidak diisi; layar bisa membaca aturan & asalnya.
- M-368: baris slip gaji (lembur, tiap tunjangan, PPh 21 yang dikembalikan) berjumlah tepat dengan total & take home.
Data lewat produsen asli (penjualan harian, `hr_service`, aturan bisnis); balapan memakai `tests/race.py`.
"""
import datetime as dt

import pytest

from tests.kasbon import pay_advance
from tests.race import race, yield_db_ops
from tests.staff_days import fill_days
from tests.test_p3_hr_races import A, B, STAFF, _base, _code, _one_winner, app, call, db, run  # noqa: F401 (fixture)

N = 4
SC = "/api/hr/service-charges"


@pytest.fixture()
def today(monkeypatch):
    """24 Des 2026 — hari payroll disiapkan, bulan belum selesai."""
    from core import clock
    now = {"v": dt.datetime(2026, 12, 24, 9, 0, tzinfo=clock.TZ)}
    monkeypatch.setattr(clock, "now_local", lambda: now["v"])
    return now


async def _sales(db, day: str, sc: int, rev: int = 1_000_000) -> None:
    from services import outlet_service
    pm = await db.payment_methods.find_one({"code": "CASH"})
    ds = await outlet_service.upsert_daily_sales_draft({
        "outlet_id": "o-1", "sales_date": day, "transaction_count": 10, "service_charge": sc, "tax_amount": 0,
        "revenue_buckets": [{"bucket": "food", "amount": rev}],
        "payment_breakdown": [{"payment_method_id": pm["id"], "amount": rev + sc}]}, user=A)
    await outlet_service.submit_daily_sales(ds["id"], user=A)
    await outlet_service.validate_daily_sales(ds["id"], user=B)


async def _approved(app, period="2026-12", **body) -> dict:
    await fill_days(period)
    s = (await call(app, "POST", f"{SC}/calculate", {"period": period, "outlet_id": "o-1", **body})).json()["data"]
    r = await call(app, "POST", f"{SC}/{s['id']}/approve", user=B)
    assert r.status_code == 200, r.text
    return s


async def _gl(db) -> dict:
    """Saldo buku besar per akun (sen) dari semua jurnal."""
    out: dict = {}
    async for je in db.journal_entries.find({"deleted_at": None}):
        for ln in je["lines"]:
            out[ln["coa_id"]] = out.get(ln["coa_id"], 0) + ln["dr_sen"] - ln["cr_sen"]
    return {k: v for k, v in out.items() if v}


# ───────────────────────────── M-363: posting sebelum bulan selesai ─────────────────────────────

def test_m363_posting_before_month_end_needs_recorded_confirmation(app, db, today):
    async def go():
        await _base(db)
        await _sales(db, "2026-12-10", 100_000)
        s = await _approved(app)
        detail = (await call(app, "GET", f"{SC}/{s['id']}")).json()["data"]
        first = await call(app, "POST", f"{SC}/{s['id']}/post", user=B)
        je0 = await db.journal_entries.count_documents({"source_type": "service_charge"})
        sure = await call(app, "POST", f"{SC}/{s['id']}/post", {"confirm_incomplete": True}, user=B)
        doc = await db.service_charge_periods.find_one({"id": s["id"]})
        log = await db.audit_log.find_one({"entity_type": "service_charge", "action": "post"})
        return detail, first, je0, sure, doc, log

    detail, first, je0, sure, doc, log = run(go())
    assert first.status_code == 409 and _code(first) == "SERVICE_CHARGE_INCOMPLETE" and je0 == 0, first.text
    msg = first.json()["errors"][0]["message"]
    assert "belum selesai" in msg and "1 dari 31 hari" in msg and "10 Des 2026" in msg
    assert detail["post_warnings"]
    assert sure.status_code == 200, sure.text
    assert doc["status"] == "posted" and doc["incomplete_confirm"]["by"] == B["id"]
    assert "belum selesai" in log["reason"]


def test_m363_finished_month_posts_without_question_but_stale_numbers_warn(app, db, today):
    async def go():
        await _base(db)
        await _sales(db, "2026-12-10", 100_000)
        s = await _approved(app)
        today["v"] = today["v"].replace(year=2027, month=1, day=3)
        await _sales(db, "2026-12-30", 50_000)                 # penjualan baru sesudah dihitung
        stale = await call(app, "POST", f"{SC}/{s['id']}/post", user=B)
        s = await _approved(app)                                # hitung ulang + setujui lagi
        ok = await call(app, "POST", f"{SC}/{s['id']}/post", user=B)
        return stale, ok

    stale, ok = run(go())
    assert stale.status_code == 409 and "hitung ulang" in stale.json()["errors"][0]["message"]
    assert ok.status_code == 200 and ok.json()["data"]["gross_service"] == 150_000
    assert "incomplete_confirm" not in ok.json()["data"]


def test_m363_cancel_reverses_everything_and_allows_recalculation(app, db, today):
    async def go():
        from services import hr_service
        await _base(db)
        await _sales(db, "2026-12-10", 100_000)
        before = await _gl(db)
        s = await _approved(app)
        await call(app, "POST", f"{SC}/{s['id']}/post", {"confirm_incomplete": True}, user=B)
        lb_posted = await hr_service.list_lb_fund()
        no_reason = await call(app, "POST", f"{SC}/{s['id']}/cancel", {"reason": " "}, user=B)
        done = await call(app, "POST", f"{SC}/{s['id']}/cancel", {"reason": "Sisa bulan belum ikut"}, user=B)
        after = await _gl(db)
        lb = await hr_service.list_lb_fund()
        today["v"] = today["v"].replace(year=2027, month=1, day=3)
        await _sales(db, "2026-12-30", 50_000)
        with_sale = await _gl(db)
        s2 = await _approved(app)
        await call(app, "POST", f"{SC}/{s2['id']}/post", user=B)
        jes = await db.journal_entries.find({"source_type": "service_charge", "source_id": s2["id"]}).to_list(None)
        rows = (await call(app, "GET", SC)).json()["data"]
        await call(app, "POST", f"{SC}/{s2['id']}/cancel", {"reason": "Batal lagi untuk uji"}, user=B)
        return before, lb_posted, no_reason, done, after, lb, s, s2, jes, rows, with_sale, await _gl(db)

    before, lb_posted, no_reason, done, after, lb, s, s2, jes, rows, with_sale, final = run(go())
    assert lb_posted[1]["balance"] == 5_000
    assert no_reason.status_code == 400 and done.status_code == 200, (no_reason.text, done.text)
    d = done.json()["data"]
    assert d["status"] == "cancelled" and d["cancelled_by"] == B["id"] and d["reversal_je_id"]
    assert after == before and lb[1]["balance"] == 0                       # jurnal & dana L&B kembali seperti semula
    assert s2["id"] != s["id"] and s2["doc_no"] != s["doc_no"] and s2["gross_service"] == 150_000
    assert len(jes) == 1                                                   # dokumen baru → jurnal baru
    assert {r["status"] for r in rows} == {"cancelled", "posted"}          # yang batal tetap terlihat
    assert final == with_sale


def test_m363_cancel_refused_once_in_approved_payroll(app, db, today):
    async def go():
        from services import hr_service
        await _base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-12-01"}})      # M-369: payroll pertama Desember
        await hr_service.set_salary_master("e-1", {"prior_income": "none"}, user=A)
        await _sales(db, "2026-12-10", 100_000)
        s = await _approved(app)
        early = await call(app, "POST", f"{SC}/{s['id']}/cancel", {"reason": "Belum diposting"}, user=B)
        await call(app, "POST", f"{SC}/{s['id']}/post", {"confirm_incomplete": True}, user=B)
        p = await hr_service.create_payroll({"period": "2026-12", "outlet_id": "o-1"}, user=A)
        await hr_service.approve_payroll(p["id"], user=B)
        blocked = await call(app, "POST", f"{SC}/{s['id']}/cancel", {"reason": "Terlambat"}, user=B)
        st = (await db.service_charge_periods.find_one({"id": s["id"]}))["status"]
        await hr_service.cancel_payroll(p["id"], "Buat ulang", user=A)
        p2 = await hr_service.create_payroll({"period": "2026-12", "outlet_id": "o-1"}, user=A)   # draft tidak menghalangi
        free = await call(app, "POST", f"{SC}/{s['id']}/cancel", {"reason": "Sisa bulan"}, user=B)
        stale = None
        try:
            await hr_service.approve_payroll(p2["id"], user=B)
        except Exception as e:   # noqa: BLE001 — pesan diperiksa di bawah
            stale = str(e)
        return early, blocked, st, p, free, stale

    early, blocked, st, p, free, stale = run(go())
    assert early.status_code == 409 and "belum diposting" in early.json()["errors"][0]["message"]
    assert blocked.status_code == 409 and p["doc_no"] in blocked.json()["errors"][0]["message"] and st == "posted"
    assert free.status_code == 200, free.text
    assert "berubah sejak payroll dibuat" in stale                         # payroll draft lama tidak bisa membayar SC batal


def test_m363_cancel_race_reverses_once(app, db, today, monkeypatch):
    """POST /api/hr/service-charges/{sc_id}/cancel ×N → 1 jurnal pembalik, 1 mutasi L&B keluar, sisanya 409."""
    async def go():
        await _base(db)
        await _sales(db, "2026-12-10", 100_000)
        s = await _approved(app)
        await call(app, "POST", f"{SC}/{s['id']}/post", {"confirm_incomplete": True}, user=B)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(call(app, "POST", f"/api/hr/service-charges/{s['id']}/cancel",
                                     {"reason": f"Klik ganda {i}"}, user=B) for i in range(N)))
        return (ok, errs, await db.journal_entries.count_documents({"source_type": "reversal"}),
                await db.lb_fund_ledger.count_documents({"direction": "out"}))

    ok, errs, rev, lb = run(go())
    assert _one_winner(ok, errs)["status"] == "cancelled"
    assert (rev, lb) == (1, 1)


def test_m363_failed_reversal_keeps_document_posted(app, db, today, monkeypatch):
    """Periode sudah ditutup → pembalikan ditolak, dokumen kembali "posted" dan dana L&B tidak berubah."""
    async def go():
        from core.exceptions import ConflictError
        from services._finance import journals
        from services import hr_service
        await _base(db)
        await _sales(db, "2026-12-10", 100_000)
        s = await _approved(app)
        await call(app, "POST", f"{SC}/{s['id']}/post", {"confirm_incomplete": True}, user=B)

        async def terkunci(*_a, **_k):
            raise ConflictError("Periode 2026-12 sudah ditutup")
        with monkeypatch.context() as m:
            m.setattr(journals, "assert_period_unlocked", terkunci)
            r = await call(app, "POST", f"{SC}/{s['id']}/cancel", {"reason": "Coba batal"}, user=B)
        doc = await db.service_charge_periods.find_one({"id": s["id"]})
        lb = await hr_service.list_lb_fund()
        again = await call(app, "POST", f"{SC}/{s['id']}/cancel", {"reason": "Coba batal"}, user=B)
        return r, doc, lb, again

    r, doc, lb, again = run(go())
    assert r.status_code == 409 and doc["status"] == "posted" and "claimed_at" not in doc
    assert lb[1]["balance"] == 5_000 and again.status_code == 200


# ───────────────────────────── M-383: potongan mengikuti aturan admin ─────────────────────────────

def test_m383_deductions_follow_admin_rule_and_say_where_from(app, db, today):
    async def go():
        from services import business_rules_service as br
        await _base(db)
        await _sales(db, "2026-12-10", 100_000)
        url = f"{SC}/policy?outlet_id=o-1&period=2026-12"
        await fill_days("2026-12")
        default = (await call(app, "GET", url)).json()["data"]
        rule = await br.create_rule({"rule_type": "service_charge_policy", "scope_type": "group", "scope_id": "*",
                                     "rule_data": {"service_charge_pct": 0.05, "lb_pct": 0.02, "ld_pct": 0.01},
                                     "effective_from": "2026-11-01"}, user=A)
        policy = (await call(app, "GET", url)).json()["data"]
        s = (await call(app, "POST", f"{SC}/calculate", {"period": "2026-12", "outlet_id": "o-1"})).json()["data"]
        m = (await call(app, "POST", f"{SC}/calculate",
                        {"period": "2026-12", "outlet_id": "o-1", "lb_pct": 0.05})).json()["data"]
        back = (await call(app, "POST", f"{SC}/calculate", {"period": "2026-12", "outlet_id": "o-1"})).json()["data"]
        scoped = {**STAFF, "id": "u-p3-lain", "email": "lain@contoh.com", "outlet_ids": ["o-2"], "role_ids": ["r-sc"]}
        await db.roles.insert_one({"id": "r-sc", "code": "SC", "permissions": ["hr.service_charge.calculate"],
                                   "deleted_at": None})
        await db.users.insert_one({**scoped, "status": "active", "deleted_at": None})
        other = await call(app, "GET", url, user=scoped)
        return default, rule, policy, s, m, back, other

    default, rule, policy, s, m, back, other = run(go())
    assert (default["lb_pct"], default["ld_pct"], default["source"]) == (0.05, 0, "default")
    assert (policy["lb_pct"], policy["ld_pct"], policy["source"]) == (0.02, 0.01, "group")
    assert s["lb_amount"] == 2_000 and s["ld_amount"] == 1_000 and s["policy_id"] == rule["id"]
    assert m["lb_amount"] == 5_000 and m["pct_manual"] is True            # diubah tangan → tercatat, bukan "ikut aturan"
    assert back["lb_amount"] == 2_000 and not back.get("pct_manual")
    assert other.status_code == 403


# ───────────────────────────── M-368: slip gaji berjumlah cocok ─────────────────────────────

def _sen(rows) -> int:
    return sum(round(r["amount"] * 100) for r in rows)


def test_m368_slip_lines_add_up_with_overtime_refund_and_npwp(app, db, today):
    """Tiap baris slip berjumlah tepat dengan total & take home — termasuk lembur, tunjangan bernama, kasbon, dan
    PPh 21 yang dikembalikan di masa pajak terakhir. NPWP ikut dari data induk."""
    async def go():
        from services import hr_service, self_service as ss
        await _base(db)
        master = {"basic_salary": 20_000_000, "bpjs_enrolled": True, "prior_income": "none", "ptkp_status": "TK/0", "npwp": "001234567890000",
                  "components": [{"code": "TUNJ_MAKAN", "name": "Tunjangan Makan", "amount": 500_000}]}
        await hr_service.set_salary_master("e-1", master, user=A)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-11-01"}})      # M-369: tanpa payroll Jan–Okt
        nov = await hr_service.create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)
        await hr_service.approve_payroll(nov["id"], user=B)
        await hr_service.post_payroll(nov["id"], user=B)
        await hr_service.set_salary_master("e-1", {**master, "basic_salary": 4_000_000}, user=A)   # Des: pajak setahun turun
        ot = await ss.request_overtime(STAFF, date="2026-12-05", start_time="18:00", end_time="20:30", reason="Stok opname")
        await ss.decide_overtime(ot["id"], user=B, approve=True)
        adv = await hr_service.create_advance({"employee_id": "e-1", "principal": 200_000, "terms_months": 2,
                                               "advance_date": "2026-11-20"}, user=A)
        await hr_service.submit_advance_for_approval(adv["id"], user=A)
        await hr_service.approve_advance(adv["id"], user=B)
        await pay_advance(db, adv["id"])
        des = await hr_service.create_payroll({"period": "2026-12", "outlet_id": "o-1"}, user=A)
        draft = await call(app, "GET", f"/api/me/payslips/{des['id']}", user=STAFF)
        await hr_service.approve_payroll(des["id"], user=B)
        out = [(await call(app, "GET", f"/api/hr/payroll/{c['id']}/payslip/e-1")).json()["data"] for c in (nov, des)]
        return out, draft, (await call(app, "GET", f"/api/me/payslips/{des['id']}", user=STAFF))

    (nov, des), draft, mine = run(go())
    for d in (nov, des):
        e, slip = d["employee"], d["slip"]
        assert _sen(slip["earnings"]) == round(e["gross"] * 100) == round(slip["total_earnings"] * 100)
        assert _sen(slip["deductions"]) == round(slip["total_deductions"] * 100)
        assert round((slip["total_earnings"] - slip["total_deductions"]) * 100) == round(e["take_home"] * 100)
        assert slip["npwp"] == "001234567890000"
        assert not [r for r in slip["earnings"] + slip["deductions"] if r["label"].startswith("Komponen lain")]
    assert nov["slip"]["status"] == "posted" and des["slip"]["status"] == "approved"
    got = {r["label"]: r["amount"] for r in des["slip"]["earnings"] + des["slip"]["deductions"]}
    assert got["Lembur 2,5 jam"] == des["employee"]["overtime_pay"] > 0 and got["Tunjangan Makan"] == 500_000
    assert des["employee"]["pph21"] < 0 and got["Pengembalian PPh 21"] == des["employee"]["pph21"]
    assert got["Cicilan Kasbon"] == 100_000 and got["BPJS Kesehatan"] > 0
    assert draft.status_code == 409 and "belum disetujui" in draft.json()["errors"][0]["message"]
    assert mine.status_code == 200 and mine.json()["data"]["slip"] == des["slip"]


def test_m368_old_cycle_without_details_still_adds_up():
    """Siklus lama (sebelum lembur/rincian dicatat): selisihnya tampil sebagai baris, tidak hilang."""
    from services._hr_payroll.payslip import slip_lines
    s = slip_lines({"basic": 3_000_000, "gross": 3_250_000, "deductions": 50_000, "take_home": 3_200_000})
    assert s["earnings"][-1] == {"label": "Komponen lain", "amount": 250_000}
    assert s["deductions"] == [{"label": "Komponen lain", "amount": 50_000}] and s["total_earnings"] == 3_250_000
