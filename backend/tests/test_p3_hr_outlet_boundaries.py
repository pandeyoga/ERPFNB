"""P3 (G8/G9) — regresi pemindahan akses DB router HR/outlet ke service & body bermodel, lewat HTTP (app asli).

- Beranda Portal Outlet (`GET /api/outlet/home`) kini memakai rumus saldo kas kecil yang sama dengan halaman Kas Kecil
  (`outlet_service.petty_cash_balance`): dulu agregat sendiri di router menghitung penyesuaian KELUAR sebagai tambahan.
- `PATCH /api/hr/job-listings/{id}` dulu menulis field apa pun dari body (`deleted_at`, `updated_by`, …) → kini hanya
  field form lowongan (`models/hr_in.JobListingIn`, field asing 422).
- Route uang HR menolak field asing / nilai di luar batas di batas API (422), bukan diteruskan ke service.
Data lewat produsen asli (`outlet_service.add_petty_cash` + `approve_petty_cash`, route job-listings). Tanpa jaringan.
"""
import pytest

from tests.test_p3_hr_races import A, B, _base, app, call, db, run  # noqa: F401 — fixture & harness bersama


def test_outlet_home_petty_cash_uses_ledger_formula(app, db):  # noqa: F811
    """Isi ulang 500.000 + penyesuaian KELUAR 100.000 (keduanya disetujui) → beranda = 400.000 = saldo Kas Kecil
    (dulu beranda 600.000)."""
    from services import outlet_service

    async def go():
        await _base(db)
        rep = await outlet_service.add_petty_cash({"outlet_id": "o-1", "type": "replenish", "amount": 500_000,
                                                   "txn_date": "2026-11-20", "description": "Isi ulang"}, user=A)
        await outlet_service.approve_petty_cash(rep["id"], user=B)
        adj = await outlet_service.add_petty_cash({"outlet_id": "o-1", "type": "adjustment", "direction": "out",
                                                   "amount": 100_000, "txn_date": "2026-11-21",
                                                   "description": "Selisih hitung kas"}, user=A)
        await outlet_service.approve_petty_cash(adj["id"], user=B)
        one = await call(app, "GET", "/api/outlet/home?outlet_id=o-1")
        agg = await call(app, "GET", "/api/outlet/home")
        return one, agg, await outlet_service.petty_cash_balance("o-1")

    one, agg, ledger = run(go())
    assert one.status_code == 200 and agg.status_code == 200, (one.text, agg.text)
    assert ledger == 400_000
    assert one.json()["data"]["petty_cash_balance"] == {"o-1": 400_000}
    assert agg.json()["data"]["petty_cash_balance"] == {"o-1": 400_000}
    for key in ("sales_today", "sales_yesterday", "pending_pr_count", "open_urgent_purchase_count", "scope",
                "pending_approvals", "urgent_purchases", "outlet_ids", "today"):
        assert key in one.json()["data"]                     # bentuk respons tetap


def test_job_listing_patch_only_form_fields(app, db):  # noqa: F811
    """PATCH lowongan dengan `deleted_at` (field non-form) → 422 dan dokumen tidak berubah; field form tetap bisa."""
    async def go():
        await _base(db)
        made = await call(app, "POST", "/api/hr/job-listings", {"title": "Barista", "location": "Toko Satu"})
        jid = made.json()["data"]["id"]
        bad = await call(app, "PATCH", f"/api/hr/job-listings/{jid}", {"deleted_at": "2026-12-01", "is_active": False})
        after_bad = await db.job_listings.find_one({"id": jid})
        good = await call(app, "PATCH", f"/api/hr/job-listings/{jid}", {"is_active": False})
        return made, bad, after_bad, good, await db.job_listings.find_one({"id": jid})

    made, bad, after_bad, good, doc = run(go())
    assert made.status_code == 200 and made.json()["data"]["job_type"] == "Full-time"
    assert bad.status_code == 422, bad.text
    assert after_bad.get("deleted_at") is None and after_bad["is_active"] is True
    assert good.status_code == 200 and doc["is_active"] is False and doc.get("deleted_at") is None


@pytest.mark.parametrize("path, body", [
    ("/api/hr/payroll", {"period": "2026-11", "outlet_id": "o-1", "total_gross": 1}),         # field asing
    ("/api/hr/service-charges/calculate", {"period": "2026-11", "outlet_id": "o-1", "lb_pct": 5}),  # Rate 0–1
    ("/api/hr/foc", {"outlet_id": "o-1", "foc_type": "marketing", "amount": "seratus"}),       # bukan angka
    ("/api/hr/incentive-schemes", {"code": "X", "name": "X", "rule_type": "acak"}),            # kosakata tetap
])
def test_hr_money_bodies_rejected_at_boundary(app, db, path, body):  # noqa: F811
    async def go():
        await _base(db)
        r = await call(app, "POST", path, body)
        n = sum([await db.payroll_cycles.count_documents({}), await db.service_charge_periods.count_documents({}),
                 await db.foc_entries.count_documents({}), await db.incentive_schemes.count_documents({})])
        return r, n

    r, n = run(go())
    assert r.status_code == 422, r.text
    assert n == 0
