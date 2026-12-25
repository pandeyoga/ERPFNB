"""P3 / F5 (ADR-0012, docs/money/RENCANA_INTEGER_SEN.md §6 F5): payroll, HR & pajak → integer sen.

- Golden: data dibuat lewat produsen asli (Salary Master, lembur disetujui, penjualan harian → service charge &
  insentif, kasbon, payroll November (TER) & Desember (Pasal 17), AR invoice ber-PPN → faktur, pembayaran ber-PPh 23/4(2)
  → withholding), lalu keluaran pajak & slip dibandingkan dengan sidik yang diambil dari kode SEBELUM konversi: slip gaji,
  BPMP/BPA1 XML & CSV e-Bupot 21, XML Coretax & CSV e-Faktur lama, CSV e-Bupot Unifikasi identik BYTE; angka pajak (PPh 21
  TER, PKP turun ke ribuan, PPN tingkat dokumen) tidak berubah. Field `_sen`/`_money_v` tidak bocor ke respons.
- Penulis F5 menulis-ganda (`money.dual`) + tanda `_money_v`; invarian `money_mirror` hijau untuk koleksi F5.
- Migrasi: dokumen lama tanpa `_sen` (termasuk larik bersarang `employees[].allowances[]`) → backfill → pembaca sama.
Tanpa jaringan.
"""
import asyncio
import hashlib
import json
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import mongomock_motor
import pytest

from core import db as core_db
from tests.kasbon import no_advance_cap, pay_advance
from tests.staff_days import fill_days


def _user(code: str, **kw) -> dict:
    return {"id": f"u-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-f5"], "permissions": ["*", "finance.sod.override"], **kw}


A, B = _user("a"), _user("b")                       # A pembuat, B penyetuju (SoD)
MGR = _user("m1", outlet_ids=["o-1"], permissions=["hr.overtime.approve"])
STAFF = _user("s1", permissions=[])
NPWP_ENTITAS = "0012345678901000"                   # sintetis 16 digit
NPWP_PEMBELI = "0098765432109000"
NIKS = {"e-1": "3201010101900011", "e-2": "3201010101900012", "e-3": "3201010101900013"}   # sintetis


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_money_f5"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


FROZEN = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("Asia/Jakarta"))


@pytest.fixture()
def frozen(monkeypatch):
    from core import clock
    monkeypatch.setattr(clock, "now_local", lambda: FROZEN.astimezone(clock.TZ))
    return FROZEN


async def _base(db) -> dict:
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping, tax_profile_service as tps
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_one({"id": "r-f5", "code": "UJI_F5", "permissions": ["*", "finance.sod.override"],
                               "deleted_at": None})
    for u in (A, B, MGR, STAFF):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=A)
    await tps.save_version({"effective_from": "2025-01-01", "is_pkp": True, "npwp": NPWP_ENTITAS,
                            "pkp_name": "PT Contoh Rasa", "pkp_address": "Jl. Contoh 1, Jakarta"}, user=A)
    return {"coa": coa, "bank": bank}


async def _payroll_world(db) -> dict:
    """Payroll November (TER) & Desember (masa terakhir) lewat produsen asli, nominal ber-sen."""
    from services import outlet_service, self_service as ss
    from services._hr import advances as adv, incentive as inc, service_charge as sc
    from services._hr_payroll.cycle import approve_payroll, create_payroll, post_payroll
    from services._hr_payroll.salary_master import set_salary_master
    ctx = await _base(db)
    emps = [("e-1", 7_654_321.55, "K/1", True, [{"code": "TUNJ_JABATAN", "name": "Tunjangan Jabatan",
                                                  "amount": 500_000.25},
                                                 {"code": "TUNJ_MAKAN", "name": "Tunjangan Makan", "amount": 333_333.33}]),
            ("e-2", 12_345_678.9, "TK/0", True, []),
            ("e-3", 4_100_000, "TK/0", False, [{"code": "TUNJ_TRANSPORT", "name": "Tunjangan Transport",
                                                "amount": 250_000.5}])]
    for eid, basic, ptkp, bpjs, comps in emps:
        await db.employees.insert_one({"id": eid, "code": eid.upper(), "full_name": f"Karyawan {eid}", "outlet_id": "o-1",
                                       "status": "active", "nik": NIKS[eid], "position": "Staf", "deleted_at": None,
                                       "join_date": "2026-11-01", **({"user_id": STAFF["id"]} if eid == "e-1" else {})})
        await set_salary_master(eid, {"basic_salary": basic, "bpjs_enrolled": bpjs, "ptkp_status": ptkp,
                                      "prior_income": "none", "components": comps}, user=A)
    # lembur e-1: 3 jam disetujui manajer toko
    ot = await ss.request_overtime(STAFF, date="2026-11-03", start_time="18:00", end_time="21:00", reason="Opname")
    await ss.decide_overtime(ot["id"], user=MGR, approve=True)
    # kasbon e-3: 1.000.000 / 3 bulan (cicilan terakhir menyerap sisa)
    a = await adv.create_advance({"employee_id": "e-3", "principal": 1_000_000, "terms_months": 3,
                                  "advance_date": "2026-10-05", "reason": "Keperluan keluarga"}, user=A)
    await adv.submit_advance_for_approval(a["id"], user=A)
    await adv.approve_advance(a["id"], user=B)
    await pay_advance(db, a["id"])
    # penjualan harian tervalidasi → service charge & insentif November
    pm = await db.payment_methods.find_one({"code": "CASH"})
    for day, rev, scv in (("2026-11-10", 6_123_456.78, 306_172.84), ("2026-11-20", 4_111_111.11, 205_555.57)):
        ds = await outlet_service.upsert_daily_sales_draft({
            "outlet_id": "o-1", "sales_date": day, "transaction_count": 10, "service_charge": scv, "tax_amount": 0,
            "revenue_buckets": [{"bucket": "food", "amount": rev}],
            "payment_breakdown": [{"payment_method_id": pm["id"], "amount": round(rev + scv, 2)}]}, user=A)
        await outlet_service.submit_daily_sales(ds["id"], user=A)
        await outlet_service.validate_daily_sales(ds["id"], user=B)
    await fill_days("2026-11")
    s = await sc.calculate_service_charge({"period": "2026-11", "outlet_id": "o-1"}, user=A)
    await sc.approve_service_charge(s["id"], user=B)
    await sc.post_service_charge(s["id"], user=B)
    scheme = await inc.create_scheme({"code": "SALES15", "name": "Insentif 1,5%", "scope_type": "outlet",
                                      "scope_id": "o-1", "rule_type": "pct_of_sales", "rule_data": {"pct": 0.015},
                                      "employee_ids": ["e-1", "e-2"]}, user=A)
    r = await inc.calculate_incentive({"scheme_id": scheme["id"], "period": "2026-11"}, user=A)
    await inc.approve_incentive(r["id"], user=B)
    await inc.post_incentive(r["id"], user=B)
    cycles = {}
    for period in ("2026-11", "2026-12"):
        p = await create_payroll({"period": period, "outlet_id": "o-1", "payroll_date": f"{period}-25"}, user=A)
        await approve_payroll(p["id"], user=B)
        cycles[period] = await post_payroll(p["id"], user=B)
    return {**ctx, "cycles": cycles, "sc_id": s["id"], "inc_id": r["id"], "adv_id": a["id"]}


async def _tax_world(db, ctx: dict) -> dict:
    """Faktur keluaran (AR invoice ber-PPN) & withholding PPh 23 / 4(2) Desember lewat produsen asli."""
    from services import approval_service, payment_service as ps
    from services._ar.customer import create_customer
    from services._ar.invoice import create_invoice, mark_sent
    cust = await create_customer({"name": "PT Katering Pembeli", "address": "Jl. Pembeli 2, Bandung",
                                  "npwp": NPWP_PEMBELI}, user_id=A["id"])
    inv = []
    for d, lines, sent in (
            ("2026-12-03", [{"description": "Paket katering", "qty": 1, "unit_price": 12_000_000, "include_ppn": True}],
             False),
            ("2026-12-04", [{"description": "Jasa katering", "qty": 3, "unit_price": 33_333.33, "include_ppn": True,
                             "goods_or_service": "jasa"},
                            {"description": "Sewa alat", "qty": 2.5, "unit_price": 123_456.78, "include_ppn": True}],
             True)):
        i = await create_invoice({"customer_id": cust["id"], "invoice_date": d, "auto_post": not sent,
                                  "lines": lines}, user_id=A["id"])
        if sent:
            i = await mark_sent(i["id"], user_id=A["id"])
        inv.append(i)
    await db.vendors.insert_many([
        {"id": "v-sewa", "code": "V-SEWA", "name": "PT Sewa Alat", "npwp": "01.111.222.3-444.000", "deleted_at": None},
        {"id": "v-gedung", "code": "V-GEDUNG", "name": "Ibu Pemilik Ruko", "npwp": "3171234567890002", "deleted_at": None}])
    for vid, wh, sub, rate, amt in (("v-sewa", "pph23", "sewa", 2, 10_123_456.78),
                                    ("v-gedung", "pph42", "sewa_bangunan", 10, 7_777_777.77)):
        pay = await ps.create_payment({"payee_type": "vendor", "payee_id": vid, "amount": amt,
                                       "description": f"{wh} {sub}", "gl_debit_id": ctx["coa"]["5304"],
                                       "bank_account_id": ctx["bank"]["id"], "request_date": "2026-12-10",
                                       "wh_type": wh, "wh_subtype": sub, "wh_rate": rate}, user=A)
        doc = await ps.submit_payment(pay["id"], user=A)
        if doc["status"] != "approved":
            await approval_service.approve("payment_request", pay["id"], user=B)
        await ps.mark_paid(pay["id"], {"payment_date": "2026-12-10", "payment_ref": "TRF"}, user=B)
    return {"invoices": inv}


_VOLATILE = {"id", "_id", "created_at", "updated_at", "approved_at", "posted_at", "submitted_at", "decided_at",
             "calculated_at", "claimed_at", "settled_at", "paid_at", "disbursed_at", "exported_at",
             "last_exported_at", "journal_entry_id", "cycle_id", "advance_id", "overtime_ids", "employee_id"}


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _canon(x):
    """JSON kanonik tanpa id/stempel waktu (berbeda tiap jalan, bukan angka). Angka dibandingkan sebagai NILAI: int → float
    (kode lama kadang menghasilkan `0` dari `round(sum([]), 2)`, cermin `money.dual` selalu float `0.0` — sama di JS)."""
    if isinstance(x, dict):
        return {k: _canon(v) for k, v in sorted(x.items()) if k not in _VOLATILE and not k.endswith("_by")}
    if isinstance(x, (list, tuple)):
        return [_canon(v) for v in x]
    if isinstance(x, str):
        return _UUID.sub("<uuid>", x)
    if isinstance(x, int) and not isinstance(x, bool):
        return float(x)
    return x


def _h(x) -> str:
    b = x.encode() if isinstance(x, str) else json.dumps(_canon(x), sort_keys=True, default=str).encode()
    return hashlib.sha256(b).hexdigest()[:20]


def _no_sen(x) -> bool:
    if isinstance(x, dict):
        return all(not (k.endswith("_sen") or k == "_money_v") and _no_sen(v) for k, v in x.items())
    if isinstance(x, list):
        return all(_no_sen(v) for v in x)
    return True


async def _payroll_outputs(db, w: dict) -> dict:
    from services import journal_service  # noqa: F401  (rantai impor sama dengan router)
    from services._hr import incentive as inc, service_charge as sc
    from services._hr_payroll import ebupot21
    from services._hr_payroll.cycle import get_payroll
    from services._hr_payroll.dashboard import hr_dashboard
    from services._hr_payroll.payslip import get_payroll_payslip_data
    from services._hr_payroll.salary_master import get_salary_master, list_salary_masters
    out: dict = {}
    for period, c in w["cycles"].items():
        cyc = await get_payroll(c["id"])
        for k in ("approve_unposted_confirm", "post_unposted_confirm"):
            assert cyc.pop(k) is None   # IJ-1: jejak konfirmasi (sesudah golden diambil), diuji di tests/test_uat_r.py
        assert cyc.pop("negative_pay") == []   # sesudah golden diambil, diuji di tests/test_keputusan_p.py
        for ln in cyc["employees"]:   # M-367: hari aktif (sesudah golden diambil), diuji di tests/test_keputusan_p.py
            assert ln.pop("active_days") == ln.pop("month_days")
            assert ln.pop("monthly_pay") == round(ln["basic"] + ln["allowances_total"], 2)
            assert ln.pop("pay_changed_by") and ln.pop("pay_changed_at")
        out[f"cycle_{period}"] = cyc
        for eid in ("e-1", "e-2", "e-3"):
            slip = await get_payroll_payslip_data(c["id"], eid)
            slip.pop("slip")   # M-368: baris penyajian (sesudah golden diambil), diuji di tests/test_uat_i_2.py
            assert slip["employee"].pop("active_days") == slip["employee"].pop("month_days")
            out[f"slip_{period}_{eid}"] = slip
        je = await db.journal_entries.find_one({"source_type": "payroll", "source_id": c["id"]})
        out[f"je_{period}"] = sorted([(ln.get("coa_code") or ln["coa_id"], ln["dr"], ln["cr"]) for ln in je["lines"]],
                                     key=str)
        out[f"ebupot21_csv_{period}"] = (await ebupot21.export(period, "csv"))["content"]
        out[f"ebupot21_summary_{period}"] = await ebupot21.summary(period)
    out["bpmp_xml_2026-11"] = (await ebupot21.export("2026-11", "bpmp_xml"))["content"]
    out["bpa1_xml_2026-12"] = (await ebupot21.export("2026-12", "bpa1_xml"))["content"]
    out["salary_masters"] = await list_salary_masters()
    assert [r.pop("is_mine") for r in out["salary_masters"]].count(True) == 0      # sesudah golden diambil (gaji sendiri)
    assert {r.pop("left_on") for r in out["salary_masters"]} == {None}             # idem (karyawan yang sudah keluar)
    out["salary_master_e1"] = await get_salary_master("e-1")
    assert [out["salary_master_e1"].pop(k) for k in ("bpjs_start_period", "bpjs_end_period")] == [None, None]     # idem (M-367)
    [out["salary_master_e1"].pop(k, None) for k in ("pay_changed_by", "pay_changed_at")]       # idem (gaji sendiri)
    prior = [out["salary_master_e1"].pop(k) for k in ("join_date", "prior_income", "prior_income_year", "prior_income_net",
                                                      "prior_income_tax", "prior_income_slip_no")]       # idem (M-369)
    assert prior == ["2026-11-01", "none", "2026", 0, 0, None]
    out["dashboard"] = await hr_dashboard()
    out["sc"] = await sc.get_service_charge(w["sc_id"])
    out["incentive"] = await inc.get_run(w["inc_id"])
    assert out["incentive"].pop("outlet_name") == "Toko Satu"      # sesudah golden diambil (M-365)
    assert out["incentive"].pop("approve_blocked") is None         # idem (M-365 × M-462): penjualan dasarnya tidak berubah
    assert (out["incentive"].pop("post_warnings"), out["incentive"].pop("post_blocked")) == ([], None)     # idem: sudah diposting
    out["incentive_totals"] = await inc.outlet_period_totals(period="2026-11")
    for src, sid in (("service_charge", w["sc_id"]), ("incentive", w["inc_id"]), ("employee_advance", w["adv_id"])):
        je = await db.journal_entries.find_one({"source_type": src, "source_id": sid})
        out[f"je_{src}"] = sorted([(ln.get("coa_code") or ln["coa_id"], ln["dr"], ln["cr"]) for ln in je["lines"]],
                                  key=str)
    return out


async def _tax_outputs(db) -> dict:
    from services import ebupot_service as eb, efaktur_service as ef, tax_service
    out: dict = {"efaktur_preview": await ef.preview_dataset("2026-12", "keluaran")}
    job = await ef.create_export_job(period="2026-12", job_type="keluaran", user_id=A["id"])
    out["efaktur_xml"] = job["files"]["xml_keluaran"]
    out["efaktur_job"] = {k: job[k] for k in ("total_dpp", "total_ppn", "faktur_count", "formats")}
    out["efaktur_csv_legacy"] = ef.generate_legacy_csv(await ef._keluaran_docs("2026-12"))
    out["tax_invoices"] = (await ef.list_tax_invoices(period="2026-12"))[0]
    out["ebupot_preview"] = await eb.preview_ebupot("2026-12")
    j = await eb.export_ebupot("2026-12", A["id"])
    out["ebupot_csv"] = j["csv"]
    out["ebupot_job"] = {k: j[k] for k in ("total_dpp", "total_pph", "by_type", "row_count")}
    out["withholding_summary"] = await tax_service.withholding_summary(year="2026")
    out["withholding_list"] = (await tax_service.list_withholding(period="2026-12"))[0]
    return out


GOLDEN = {   # diambil dari kode SEBELUM konversi F5 (commit 9234643, jam beku) dengan P3_GOLDEN_PRINT=1
    "bpa1_xml_2026-12": "b69941a5445ce686c7a6",
    "bpmp_xml_2026-11": "a6958bf9fb5d0331d338",
    "cycle_2026-11": "76b76f478574f1d0810d",
    "cycle_2026-12": "143c24c9c288f090fd13",
    "dashboard": "3f67d344f5d1f046ec88",
    "ebupot21_csv_2026-11": "596defeca1bac90c66d0",
    "ebupot21_csv_2026-12": "e3b0aa391cd58770956b",
    "ebupot21_summary_2026-11": "eb0325d2079547628a0f",
    "ebupot21_summary_2026-12": "7290bb10888adf4a2b64",
    "ebupot_csv": "234e6acf73a4c34e0be6",
    "ebupot_job": "d94ea48bbfbfc44c8bbe",
    "ebupot_preview": "a5826585b889ef0cab16",
    "efaktur_csv_legacy": "9b2d18a5f6c8a13b4146",
    "efaktur_job": "2934aeee05fff92387ad",
    "efaktur_preview": "6339f4b513f5d9e41d7a",
    "efaktur_xml": "8cbe4f2fae75cc759eb6",
    "incentive": "1e94e07606f89063dc73",
    "incentive_totals": "070eb7913f7deafd63d2",
    "je_2026-11": "71d55893f22fd920d944",
    "je_2026-12": "4687df3d9a1e594d360b",
    "je_employee_advance": "354b4d59488edb25386c",
    "je_incentive": "3a143f8dd24cc3f360d9",
    "je_service_charge": "4d798b390eb2944686df",
    "salary_master_e1": "ac90abdde88b3df62b71",
    "salary_masters": "a84b2f649239544ed146",
    "sc": "33f01e712543472fa9e6",
    "slip_2026-11_e-1": "9cae14fdb9343b652647",
    "slip_2026-11_e-2": "102a6e952d32ebcf823a",
    "slip_2026-11_e-3": "4c6fc4f2e55ea73ad979",
    "slip_2026-12_e-1": "044d173e59997a4c2375",
    "slip_2026-12_e-2": "b2f8ab26bde25ffd17a6",
    "slip_2026-12_e-3": "63db796d29753f96df34",
    "tax_invoices": "6da2d342ac91ca9f090a",
    "withholding_list": "342e178a07049e3eadc1",
    "withholding_summary": "311ccca6dc541f5408ce",
}


def _check(got: dict):
    fp = {k: _h(v) for k, v in got.items()}
    if os.environ.get("P3_GOLDEN_PRINT"):
        print("GOLDEN_PART = " + json.dumps(fp, indent=1, sort_keys=True))
        return
    missing = {k for k in fp if k not in GOLDEN}
    assert not missing, missing
    assert {k: fp[k] for k in fp} == {k: GOLDEN[k] for k in fp}
    assert all(_no_sen(v) for v in got.values() if not isinstance(v, str))


def test_f5_golden_payroll_slip_ebupot21_identical(db, frozen):
    """§6 F5: slip gaji, BPMP/BPA1 XML & CSV e-Bupot 21, jurnal payroll/SC/insentif/kasbon, Salary Master, dasbor —
    identik dengan kode sebelum konversi (byte untuk berkas, JSON kanonik untuk respons)."""
    async def go():
        w = await _payroll_world(db)
        return w, await _payroll_outputs(db, w)

    _w, got = run(go())
    _check(got)


def test_f5_golden_efaktur_ebupot_identical(db, frozen):
    """§6 F5: XML Coretax & CSV e-Faktur lama, CSV e-Bupot Unifikasi, ringkasan PPh potong — identik byte."""
    async def go():
        ctx = await _base(db)
        await _tax_world(db, ctx)
        return await _tax_outputs(db)

    _check(run(go()))


# ───────────────────────────── tulis-ganda, migrasi, perubahan perilaku ─────────────────────────────

F5_COLLS = ("payroll_cycles", "salary_masters", "employee_advances", "reimbursements", "incentive_runs",
            "service_charge_periods", "tax_invoices", "withholding_transactions", "efaktur_export_jobs",
            "ebupot_export_jobs")


def _strip(x):
    """Bentuk dokumen lama (sebelum F5): tanpa `*_sen` & tanda `_money_v`, cermin rupiah apa adanya."""
    if isinstance(x, dict):
        return {k: _strip(v) for k, v in x.items() if not (k.endswith("_sen") or k == "_money_v")}
    if isinstance(x, list):
        return [_strip(v) for v in x]
    return x


async def _reimburse(db):
    from services import self_service as ss
    return await ss.request_reimbursement(STAFF, date="2026-12-05", category="transport", amount=125_000.55,
                                          description="Parkir & tol pengiriman")


def test_f5_writers_dual_write_and_mirror_clean(db, frozen):
    """P3/F5 A: semua penulis F5 menulis `*_sen` + cermin + tanda (`money_mirror` hijau), termasuk larik bersarang
    `employees[].allowances[]`/`advance_lines[]`; jurnal payroll/SC/insentif/kasbon ber-sen & seimbang tepat; jadwal
    kasbon Σ = pokok dalam sen."""
    from services._money.migrate import mirror_report

    async def go():
        w = await _payroll_world(db)
        await _tax_world(db, w)
        await _reimburse(db)
        await _tax_outputs(db)            # job ekspor e-Faktur & e-Bupot ikut tertulis
        return w, await mirror_report()

    w, rep = run(go())
    for coll in F5_COLLS:
        assert run(db[coll].count_documents({})) > 0, coll
        assert rep[coll] == {}, (coll, rep[coll])
    cyc = run(db.payroll_cycles.find_one({"id": w["cycles"]["2026-11"]["id"]}))
    e1, e3 = cyc["employees"][0], cyc["employees"][2]
    assert [a["amount_sen"] for a in e1["allowances"]] == [50_000_025, 33_333_333]
    assert e3["advance_lines"][0]["amount_sen"] == 33_333_333
    for ln in cyc["employees"]:     # total = Σ komponen (sen), tanpa pembulatan ulang
        assert ln["gross_sen"] == ln["basic_sen"] + ln["allowances_total_sen"] + ln["service_share_sen"] + \
            ln["incentive_share_sen"] + ln["overtime_pay_sen"]
        assert ln["take_home_sen"] == ln["gross_sen"] - ln["deductions_sen"] - ln["advance_repayment_sen"]
    assert cyc["total_take_home_sen"] == sum(ln["take_home_sen"] for ln in cyc["employees"])
    adv = run(db.employee_advances.find_one({"id": w["adv_id"]}))
    assert [s["amount_sen"] for s in adv["schedule"]] == [33_333_333, 33_333_333, 33_333_334]
    for src in ("payroll", "service_charge", "incentive", "employee_advance"):
        async def _jes(s=src):
            return await db.journal_entries.find({"source_type": s}).to_list(None)
        for je in run(_jes()):
            assert sum(ln["dr_sen"] for ln in je["lines"]) == sum(ln["cr_sen"] for ln in je["lines"]), src
            assert not any(ln.get("rounding_adjustment") for ln in je["lines"]), src


def test_f5_migration_legacy_docs_backfill_same_outputs(db, frozen):
    """P3/F5 A: dokumen F5 berbentuk lama (dibuat produsen asli lalu `*_sen`/tanda dibuang = data sebelum rilis) →
    `migrate.backfill` → `money_mirror` hijau dan SEMUA keluaran (slip, e-Bupot 21, e-Faktur, e-Bupot) identik golden.
    Larik bersarang `employees[].allowances[]` ikut; baris `pph21_bruto` = None (payroll tanpa PPh 21, perilaku lama)
    tidak membuat verifikasi gagal (dulu `_stored` menganggapnya selisih)."""
    from services._money.migrate import backfill, mirror_report
    from services._money.spec import MONEY_SPEC

    async def go():
        w = await _payroll_world(db)
        await _tax_world(db, w)
        await _reimburse(db)
        for coll in F5_COLLS:
            async for d in db[coll].find({}):
                await db[coll].replace_one({"_id": d["_id"]}, _strip(d))
        legacy = await db.payroll_cycles.find_one({"id": w["cycles"]["2026-11"]["id"]}, {"_id": 0})
        legacy.update({"id": "pc-lama", "doc_no": "PAYR-LAMA", "period": "2025-06", "status": "cancelled",
                       "pph21_method": "none"})
        legacy["employees"][0]["pph21_bruto"] = None
        await db.payroll_cycles.insert_one(legacy)
        before = await mirror_report()
        reports = {coll: await backfill(coll, MONEY_SPEC[coll]) for coll in F5_COLLS}
        return w, before, reports, await mirror_report()

    w, before, reports, after = run(go())
    assert all(before[c].get("unmarked") for c in F5_COLLS if c not in ("efaktur_export_jobs", "ebupot_export_jobs"))
    assert all(after[c] == {} for c in F5_COLLS), after
    assert reports["payroll_cycles"]["sum_sen"]["employees.allowances.amount"] > 0
    lama = run(db.payroll_cycles.find_one({"id": "pc-lama"}))
    assert "pph21_bruto_sen" not in lama["employees"][0] and lama["employees"][1]["pph21_bruto_sen"] > 0
    assert lama["employees"][0]["allowances"][0]["amount_sen"] == 50_000_025
    run(db.payroll_cycles.delete_one({"id": "pc-lama"}))
    _check(run(_payroll_outputs(db, w)))
    _check(run(_tax_outputs(db)))


async def _sc_world(db) -> dict:
    """Toko dengan 4 karyawan & dua penjualan harian ber-service charge (Σ porsi per karyawan dulu ≠ distributable)."""
    from services import outlet_service
    await _base(db)
    for i in range(1, 5):
        await db.employees.insert_one({"id": f"k-{i}", "code": f"K-{i}", "full_name": f"Karyawan {i}", "outlet_id": "o-1",
                                       "status": "active", "deleted_at": None, "join_date": "2024-01-01"})
    pm = await db.payment_methods.find_one({"code": "CASH"})
    for day, rev, scv in (("2026-11-10", 6_123_456.78, 306_172.84), ("2026-11-20", 4_111_111.11, 205_555.56)):
        ds = await outlet_service.upsert_daily_sales_draft({
            "outlet_id": "o-1", "sales_date": day, "transaction_count": 10, "service_charge": scv, "tax_amount": 0,
            "revenue_buckets": [{"bucket": "food", "amount": rev}],
            "payment_breakdown": [{"payment_method_id": pm["id"], "amount": round(rev + scv, 2)}]}, user=A)
        await outlet_service.submit_daily_sales(ds["id"], user=A)
        await outlet_service.validate_daily_sales(ds["id"], user=B)
    return {}


def _c(x) -> int:
    from core.money import legacy_to_cents
    return legacy_to_cents(x)


def test_f5_service_charge_allocations_sum_to_distributable(db, frozen):
    """P3/F5 A (perubahan perilaku, ADR-0012 `allocate`): porsi SC per karyawan = sisa terbesar → Σ porsi = distributable
    = kredit Utang Gaji di jurnal SC. Dulu tiap porsi dibulatkan sendiri: 4 × 121.535,49 = 486.141,96 ≠ 486.141,98
    (2 sen dijurnal tetapi tidak pernah dibayar lewat payroll)."""
    from services._hr import service_charge as sc

    async def go():
        await _sc_world(db)
        await fill_days("2026-11")
        s = await sc.calculate_service_charge({"period": "2026-11", "outlet_id": "o-1"}, user=A)
        await sc.approve_service_charge(s["id"], user=B)
        await sc.post_service_charge(s["id"], user=B)
        je = await db.journal_entries.find_one({"source_type": "service_charge", "source_id": s["id"]})
        return await sc.get_service_charge(s["id"]), je

    s, je = run(go())
    assert _c(s["distributable"]) == 48_614_198
    assert sum(_c(a["amount"]) for a in s["allocations"]) == _c(s["distributable"])
    assert sorted(_c(a["amount"]) for a in s["allocations"]) == [12_153_549, 12_153_549, 12_153_550, 12_153_550]
    payable = [ln for ln in je["lines"] if ln["memo"] == "Service share to employees"]
    assert _c(payable[0]["cr"]) == sum(_c(a["amount"]) for a in s["allocations"])


def test_f5_incentive_tiny_total_never_negative(db, frozen):
    """P3/F5 A: insentif amat kecil (2 sen untuk 4 karyawan) — dulu porsi 0,01 × 3 dan karyawan terakhir −0,01
    (dipotong dari gaji). Sekarang bagi rata tanpa porsi negatif, Σ = total."""
    from services._hr import incentive as inc

    async def go():
        await _sc_world(db)
        scheme = await inc.create_scheme({"code": "MINI", "name": "Insentif mini", "scope_type": "outlet",
                                          "scope_id": "o-1", "rule_type": "flat_per_target",
                                          "rule_data": {"target_sales": 0, "flat_amount": 0.02},
                                          "employee_ids": ["k-1", "k-2", "k-3", "k-4"]}, user=A)
        return await inc.calculate_incentive({"scheme_id": scheme["id"], "period": "2026-11"}, user=A)

    r = run(go())
    amounts = [_c(a["amount"]) for a in r["allocations"]]
    assert min(amounts) >= 0 and sum(amounts) == _c(r["total_amount"]) == 2


def test_f5_bpjs_half_sen_tie_rounds_half_up():
    """P3/F5 A (perubahan perilaku): iuran BPJS per komponen dibulatkan HALF_UP dari hasil kali eksak (ADR-0012). Seri
    ½ sen persis — 2% × 2.500.000,75 = 50.000,015 — dulu ikut biner float (50.000,01), sekarang 50.000,02. Total
    pegawai/pemberi kerja tetap pembulatan Σ eksak (aturan lama)."""
    from services.hr_constants import _calc_bpjs
    b = _calc_bpjs(2_500_000.75, True)
    assert b["detail"]["jht_employee"] == 50_000.02 and b["detail"]["jp_employer"] == 50_000.02
    assert b["employee"] == 100_000.03 and b["employer"] == 263_500.08
    from services.hr_constants import bpjs_cents
    assert bpjs_cents(1_000_000_000, True)["employee_sen"] == 39_559_600     # JP dibatasi upah maksimum
    assert bpjs_cents(0, True) == {"employee_sen": 0, "employer_sen": 0, "detail_sen": {}}


def test_f5_advance_schedule_cents_half_up(db, frozen):
    """P3/F5 A: jadwal kasbon dalam sen — cicilan = pokok/bulan HALF_UP, cicilan terakhir menyerap selisih, Σ = pokok.
    100,05 / 2 bulan → 50,03 + 50,02 (dulu `round` biner 50,02 + 50,03)."""
    from services._hr import advances as adv

    async def go():
        await _base(db)
        await db.employees.insert_one({"id": "e-9", "code": "E-9", "full_name": "Karyawan 9", "outlet_id": "o-1",
                                       "status": "active", "deleted_at": None})
        await no_advance_cap()
        a = await adv.create_advance({"employee_id": "e-9", "principal": 100.05, "terms_months": 2,
                                      "advance_date": "2026-12-01", "reason": "Uji"}, user=A)
        return a, await db.employee_advances.find_one({"id": a["id"]})

    a, raw = run(go())
    assert [s["amount"] for s in a["schedule"]] == [50.03, 50.02] and a["monthly_installment"] == 50.03
    assert raw["principal_sen"] == 10_005 and sum(s["amount_sen"] for s in raw["schedule"]) == 10_005
    assert _no_sen(a)
