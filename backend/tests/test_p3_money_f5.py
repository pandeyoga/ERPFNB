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
                                       "join_date": "2024-01-01", **({"user_id": STAFF["id"]} if eid == "e-1" else {})})
        await set_salary_master(eid, {"basic_salary": basic, "bpjs_enrolled": bpjs, "ptkp_status": ptkp,
                                      "components": comps}, user=A)
    # lembur e-1: 3 jam disetujui manajer toko
    ot = await ss.request_overtime(STAFF, date="2026-11-03", start_time="18:00", end_time="21:00", reason="Opname")
    await ss.decide_overtime(ot["id"], user=MGR, approve=True)
    # kasbon e-3: 1.000.000 / 3 bulan (cicilan terakhir menyerap sisa)
    a = await adv.create_advance({"employee_id": "e-3", "principal": 1_000_000, "terms_months": 3,
                                  "advance_date": "2026-10-05", "reason": "Keperluan keluarga"}, user=A)
    await adv.submit_advance_for_approval(a["id"], user=A)
    await adv.approve_advance(a["id"], user=B)
    # penjualan harian tervalidasi → service charge & insentif November
    pm = await db.payment_methods.find_one({"code": "CASH"})
    for day, rev, scv in (("2026-11-10", 6_123_456.78, 306_172.84), ("2026-11-20", 4_111_111.11, 205_555.57)):
        ds = await outlet_service.upsert_daily_sales_draft({
            "outlet_id": "o-1", "sales_date": day, "transaction_count": 10, "service_charge": scv, "tax_amount": 0,
            "revenue_buckets": [{"bucket": "food", "amount": rev}],
            "payment_breakdown": [{"payment_method_id": pm["id"], "amount": round(rev + scv, 2)}]}, user=A)
        await outlet_service.submit_daily_sales(ds["id"], user=A)
        await outlet_service.validate_daily_sales(ds["id"], user=B)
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
    """JSON kanonik tanpa id/stempel waktu (berbeda tiap jalan, bukan angka)."""
    if isinstance(x, dict):
        return {k: _canon(v) for k, v in sorted(x.items()) if k not in _VOLATILE and not k.endswith("_by")}
    if isinstance(x, (list, tuple)):
        return [_canon(v) for v in x]
    if isinstance(x, str):
        return _UUID.sub("<uuid>", x)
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
        out[f"cycle_{period}"] = await get_payroll(c["id"])
        for eid in ("e-1", "e-2", "e-3"):
            out[f"slip_{period}_{eid}"] = await get_payroll_payslip_data(c["id"], eid)
        je = await db.journal_entries.find_one({"source_type": "payroll", "source_id": c["id"]})
        out[f"je_{period}"] = sorted([(ln.get("coa_code") or ln["coa_id"], ln["dr"], ln["cr"]) for ln in je["lines"]],
                                     key=str)
        out[f"ebupot21_csv_{period}"] = (await ebupot21.export(period, "csv"))["content"]
        out[f"ebupot21_summary_{period}"] = await ebupot21.summary(period)
    out["bpmp_xml_2026-11"] = (await ebupot21.export("2026-11", "bpmp_xml"))["content"]
    out["bpa1_xml_2026-12"] = (await ebupot21.export("2026-12", "bpa1_xml"))["content"]
    out["salary_masters"] = await list_salary_masters()
    out["salary_master_e1"] = await get_salary_master("e-1")
    out["dashboard"] = await hr_dashboard()
    out["sc"] = await sc.get_service_charge(w["sc_id"])
    out["incentive"] = await inc.get_run(w["inc_id"])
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
    "cycle_2026-11": "3a147a334f547c7f7896",
    "cycle_2026-12": "b60ad55acb1237a8eefc",
    "dashboard": "71ad1550d6c5bf0ed362",
    "ebupot21_csv_2026-11": "596defeca1bac90c66d0",
    "ebupot21_csv_2026-12": "e3b0aa391cd58770956b",
    "ebupot21_summary_2026-11": "18acd1475cf6451120a2",
    "ebupot21_summary_2026-12": "533846c9737027b21916",
    "ebupot_csv": "234e6acf73a4c34e0be6",
    "ebupot_job": "da03005a57ebc8dd5e13",
    "ebupot_preview": "53954ae4b020f22f5024",
    "efaktur_csv_legacy": "9b2d18a5f6c8a13b4146",
    "efaktur_job": "6a580d95166a7946d1ff",
    "efaktur_preview": "4f66f776165289f9d3b3",
    "efaktur_xml": "8cbe4f2fae75cc759eb6",
    "incentive": "1e94e07606f89063dc73",
    "incentive_totals": "070eb7913f7deafd63d2",
    "je_2026-11": "71d55893f22fd920d944",
    "je_2026-12": "4687df3d9a1e594d360b",
    "je_employee_advance": "354b4d59488edb25386c",
    "je_incentive": "3a143f8dd24cc3f360d9",
    "je_service_charge": "4d798b390eb2944686df",
    "salary_master_e1": "ac90abdde88b3df62b71",
    "salary_masters": "7c665387ee6508d4ab3a",
    "sc": "39a19643ff341e91dcf8",
    "slip_2026-11_e-1": "9cae14fdb9343b652647",
    "slip_2026-11_e-2": "7fff5992f81a813f8f4b",
    "slip_2026-11_e-3": "4c6fc4f2e55ea73ad979",
    "slip_2026-12_e-1": "67e3f3153afb68e05525",
    "slip_2026-12_e-2": "7b28460cb1229540ba5d",
    "slip_2026-12_e-3": "70a57a641363430530fb",
    "tax_invoices": "53cc4484d200fcb22d9a",
    "withholding_list": "342e178a07049e3eadc1",
    "withholding_summary": "27323b613cf175e0b5f8",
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
