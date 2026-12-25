"""P1-2 PPh 21 metode TER (audit data 2026-12-12: L-03 / E-03 / A3-02) — PERLU VERIFIKASI KONSULTAN PAJAK.

Dulu: PPh 21 payroll memakai metode lama yang disetahunkan tiap bulan (bukan TER PP 58/2023), premi BPJS pemberi kerja
tidak masuk bruto, tanpa perhitungan ulang setahun di masa pajak terakhir, bawaan nonaktif, dan ekspor SPT memuat
draft + NPWP nol (dibekukan di P0-9).

1. Mesin murni `services/_pph21/engine.py` diuji dengan CONTOH RESMI: Penjelasan PP 58/2023 (Tuan R), Lampiran PMK
   168/2023 (Tuan A–H) dan Penjelasan UU HPP Pasal 17 (PKP Rp6 M). Tabel TER diuji integritasnya + titik tarif dari
   contoh resmi.
2. Kontrak payroll lewat produsen asli (Salary Master → create/approve/post payroll 12 bulan): Jan–Nov TER, Desember
   Pasal 17 setahun; karyawan keluar Agustus → masa terakhir Agustus (lebih potong dikembalikan, JE Dr utang PPh 21);
   premi JKK/JKM/BPJS Kesehatan pemberi kerja di bruto (`_calc_bpjs` asli).
3. Ekspor e-Bupot 21 (BPMP/BPA1 XML Coretax) hanya untuk siklus TER posted; siklus lama tetap 409 SPT_PPH21_FROZEN.
"""
import asyncio
import xml.etree.ElementTree as ET
from decimal import Decimal

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import AuroraException, ConflictError, ValidationError
from services._pph21 import engine, rules


def run(c):
    return asyncio.run(c)


def _user(code: str) -> dict:
    return {"id": f"u-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"]}


A, B = _user("a"), _user("b")
NIK_R = "3201010101900001"          # NIK sintetis (bukan orang nyata)
NIK_D = "3201010101900002"
NPWP_ENTITAS = "0012345678901000"   # NPWP sintetis 16 digit


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1_pph21_ter"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


# ── 1. tabel & mesin murni vs contoh resmi ─────────────────────────────────────────────────────────────────────

def test_ter_tables_integrity_and_source():
    """Lampiran PP 58/2023: A 44 baris, B 40, C 41; batas naik ketat, baris terakhir terbuka, tarif tidak turun."""
    assert {k: len(v) for k, v in rules.TER_MONTHLY.items()} == {"A": 44, "B": 40, "C": 41}
    for cat, table in rules.TER_MONTHLY.items():
        bounds = [u for u, _ in table[:-1]]
        assert bounds == sorted(bounds) and len(set(bounds)) == len(bounds), cat
        assert table[-1][0] is None and table[-1][1] == Decimal("34"), cat
        pcts = [p for _, p in table]
        assert pcts == sorted(pcts) and pcts[0] == 0, cat
    assert rules.RULESETS[0]["effective_from"] == "2024-01-01"
    assert "jdih.kemenkeu.go.id" in rules.SOURCES["PP_58_2023"]["url"][0]
    assert rules.ruleset_for("2023-12") is None and rules.ruleset_for("2024-01")["version"] == rules.ENGINE_VERSION


@pytest.mark.parametrize("status,bruto,pct", [
    # PMK 168/2023 Lampiran (contoh resmi) — kategori A
    ("K/0", 30_080_000, "13"), ("K/0", 35_080_000, "14"), ("K/0", 50_080_000, "18"), ("TK/0", 15_500_000, "7"),
    ("TK/0", 17_500_000, "8"), ("TK/0", 22_500_000, "9"), ("K/0", 10_000_000, "2"),
    # kategori B & C (contoh Tuan F/H dll.)
    ("K/2", 6_800_000, "0.5"), ("K/1", 55_000_000, "19"), ("K/2", 6_300_000, "0.25"), ("K/3", 30_000_000, "11"),
    # batas tabel: "sampai dengan" inklusif
    ("TK/0", 5_400_000, "0"), ("TK/0", 5_400_001, "0.25"), ("K/1", 6_200_000, "0"), ("K/3", 6_600_000, "0"),
    ("TK/1", 1_400_000_000, "33"), ("TK/1", 1_400_000_001, "34"),
])
def test_ter_rate_matches_official_examples(status, bruto, pct):
    assert engine.ter_rate(engine.ter_category(status), bruto) == Decimal(pct)


def test_categories_and_ptkp():
    """PP 58/2023 Pasal 2 ayat (4) & UU HPP Pasal 7 ayat (1)."""
    assert {s: engine.ter_category(s) for s in rules.TER_CATEGORY_BY_STATUS} == {
        "TK/0": "A", "TK/1": "A", "K/0": "A", "TK/2": "B", "TK/3": "B", "K/1": "B", "K/2": "B", "K/3": "C"}
    assert engine.ptkp_amount("TK/0") == 54_000_000 and engine.ptkp_amount("K/0") == 58_500_000
    assert engine.ptkp_amount("TK/3") == 67_500_000 and engine.ptkp_amount("K/3") == 72_000_000
    s, notes = engine.withholding_status("k/i/2")
    assert s == "K/2" and notes and "K/I" in notes[0]
    with pytest.raises(ValueError):
        engine.withholding_status("X/9")


def test_monthly_ter_official_amounts_and_surcharge():
    assert engine.monthly_ter(30_080_000, "K/0")["pph21"] == 3_910_400        # Tuan A Januari
    assert engine.monthly_ter(30_000_000, "K/3")["pph21"] == 3_300_000        # Tuan F (C 11%)
    assert engine.monthly_ter(6_800_000, "K/2")["pph21"] == 34_000            # Tuan H (B 0,5%)
    assert engine.monthly_ter(10_000_000, "K/0")["pph21"] == 200_000          # Tuan R Jan–Nov
    # UU PPh Pasal 21 ayat (5a): tanpa NPWP (dan tanpa NIK) 20% lebih tinggi
    assert engine.monthly_ter(10_000_000, "K/0", tax_id=False)["pph21"] == 240_000
    assert engine.has_tax_id(nik=NIK_R) and engine.has_tax_id(npwp="01.234.567.8-901.000")
    assert not engine.has_tax_id(npwp="000000000000000", nik="123")


def test_pasal17_official_example_uu_hpp():
    """Penjelasan UU HPP Pasal 17 ayat (1) huruf a: PKP Rp6.000.000.000 → Rp1.794.000.000."""
    assert engine.pasal17_tax(6_000_000_000) == 1_794_000_000
    assert engine.pasal17_tax(60_000_000) == 3_000_000 and engine.pasal17_tax(0) == 0


def test_tuan_r_pp58_december():
    """Penjelasan PP 58/2023 Pasal 2 ayat (1): K/0, gaji 10 jt, iuran pensiun 100 rb → Desember Rp515.000."""
    r = engine.final_period(bruto_setahun=120_000_000, bulan_bekerja=12, status="K/0", iuran_pensiun=1_200_000,
                            pph21_dipotong_sebelumnya=11 * 200_000)
    assert (r["biaya_jabatan"], r["neto"], r["ptkp"], r["pkp"]) == (6_000_000, 112_800_000, 58_500_000, 54_300_000)
    assert r["pph21_terutang"] == 2_715_000 and r["pph21_masa_terakhir"] == 515_000


def test_tuan_a_pmk168_full_year():
    """PMK 168/2023 Lampiran I.1 Tuan A (K/0): bruto termasuk JKK 0,5% + JKM 0,3%; Jan–Nov TER = 50.120.000;
    Desember (THR) = 64.715.000 − 50.120.000 = 14.595.000."""
    months = [30_080_000, 35_080_000, 30_080_000, 30_080_000, 35_080_000, 30_080_000, 50_080_000,
              30_080_000, 30_080_000, 30_080_000, 30_080_000]
    withheld = sum(engine.monthly_ter(b, "K/0")["pph21"] for b in months)
    assert withheld == 50_120_000
    r = engine.final_period(bruto_setahun=sum(months) + 90_080_000, bulan_bekerja=12, status="K/0",
                            iuran_pensiun=1_200_000, zakat=2_400_000, pph21_dipotong_sebelumnya=withheld)
    assert r["bruto_setahun"] == 450_960_000 and r["pkp"] == 382_860_000 and r["pph21_terutang"] == 64_715_000
    assert r["pph21_masa_terakhir"] == 14_595_000


@pytest.mark.parametrize("kw,expected", [
    # Tuan B TK/0 masuk 1 Sep, 15,5 jt: biaya jabatan maks 4 × 500 rb; lebih potong
    (dict(bruto_setahun=62_000_000, bulan_bekerja=4, status="TK/0", iuran_pensiun=400_000,
          pph21_dipotong_sebelumnya=3_255_000), -2_975_000),
    # Tuan C (WNA datang Sep) — disetahunkan lalu proporsional 4/12
    (dict(bruto_setahun=62_000_000, bulan_bekerja=4, status="TK/0", zakat=3_100_000, disetahunkan=True,
          pph21_dipotong_sebelumnya=3_255_000), 580_000),
    # Tuan D TK/0 berhenti 1 Sep → masa terakhir Agustus; PTKP tidak diproporsionalkan
    (dict(bruto_setahun=140_000_000, bulan_bekerja=8, status="TK/0", iuran_pensiun=800_000,
          pph21_dipotong_sebelumnya=9_800_000), -3_620_000),
    # Tuan E (WNA meninggalkan Indonesia) — disetahunkan 12/8
    (dict(bruto_setahun=140_000_000, bulan_bekerja=8, status="TK/0", disetahunkan=True,
          pph21_dipotong_sebelumnya=9_800_000), 1_200_000),
    # Tuan D di PT AB Sep–Des 22,5 jt (9% × 3 bulan), tanpa bukti potong pemberi kerja lama
    (dict(bruto_setahun=90_000_000, bulan_bekerja=4, status="TK/0", iuran_pensiun=400_000,
          pph21_dipotong_sebelumnya=6_075_000), -4_395_000),
    # Tuan D menyerahkan bukti potong PT W (neto 135,2 jt, PPh 6,18 jt) → Lampiran I.2.2.2: kurang potong 7.065.000
    (dict(bruto_setahun=90_000_000, bulan_bekerja=4, status="TK/0", iuran_pensiun=400_000,
          pph21_dipotong_sebelumnya=6_075_000, neto_tempat_lama=135_200_000, pph21_tempat_lama=6_180_000), 7_065_000),
])
def test_final_period_pmk168_examples(kw, expected):
    assert engine.final_period(**kw)["pph21_masa_terakhir"] == expected


def test_bpjs_employer_premiums_in_bruto():
    """PMK 168/2023 Pasal 5 ayat (3) d–e: JKK, JKM, BPJS Kesehatan pemberi kerja = bruto; JHT/JP pemberi kerja bukan
    (Pasal 7 huruf c). Iuran JHT+JP pegawai = pengurang setahun. Memakai `_calc_bpjs` produsen asli payroll."""
    from services.hr_constants import BPJS_RATES, _calc_bpjs
    b = _calc_bpjs(10_000_000, True)
    d = b["detail"]
    expect = 10_000_000 + round(10_000_000 * BPJS_RATES["jkk_employer"]) + \
        round(10_000_000 * BPJS_RATES["jkm_employer"]) + round(10_000_000 * BPJS_RATES["jkes_employer"])
    assert engine.bruto_with_bpjs(10_000_000, d) == expect == 10_484_000
    assert d["jht_employer"] > 0 and d["jp_employer"] > 0          # ada, tetapi tidak masuk bruto
    # JP dibatasi upah maksimum (hr_constants.jp_base_cap) → 1% × 9.559.600
    assert engine.iuran_pensiun_pegawai(d) == Decimal(str(d["jht_employee"])) + Decimal(str(d["jp_employee"]))
    assert float(engine.iuran_pensiun_pegawai(d)) == 200_000 + round(BPJS_RATES["jp_base_cap"] * 0.01, 2)


def test_calculator_preview_uses_same_engine():
    """A3-02 "dua mesin": kalkulator Pusat Pajak = mesin payroll."""
    p = engine.preview(10_000_000, "K/0")
    assert p["monthly_tax"] == 200_000 and p["ter_category"] == "A" and p["effective_rate"] == 2
    assert p["annual_tax"] == 2_775_000 and p["december_tax"] == 2_775_000 - 11 * 200_000


# ── 2. kontrak payroll lewat produsen asli ──────────────────────────────────────────────────────────────────────

async def _base(db) -> None:
    from seed import seed_production as sp
    from services import gl_mapping, tax_profile_service as tps
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*"], "deleted_at": None})
    for u in (A, B):
        await db.users.insert_one({**u, "status": "active", "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "deleted_at": None})
    await tps.save_version({"effective_from": "2024-01-01", "is_pkp": False, "npwp": NPWP_ENTITAS,
                            "pkp_name": "PT Contoh Rasa"}, user=A)


async def _employee(db, eid: str, basic: float, ptkp: str, *, nik=None, bpjs=False, **extra) -> None:
    from services._hr_payroll.salary_master import set_salary_master
    await db.employees.insert_one({"id": eid, "code": eid.upper(), "full_name": f"Karyawan {eid}", "outlet_id": "o-1",
                                   "status": "active", "nik": nik, "position": "Staf Dapur", "deleted_at": None,
                                   **extra})
    await set_salary_master(eid, {"basic_salary": basic, "bpjs_enrolled": bpjs, "ptkp_status": ptkp, "prior_income": "none"}, user=A)


async def _run_month(period: str) -> dict:
    from services._hr_payroll.cycle import approve_payroll, create_payroll, post_payroll
    p = await create_payroll({"period": period, "outlet_id": "o-1"}, user=A)
    await approve_payroll(p["id"], user=B)
    return await post_payroll(p["id"], user=B)


def _line(cycle: dict, eid: str) -> dict:
    return next(x for x in cycle["employees"] if x["employee_id"] == eid)


def test_payroll_year_ter_then_december_and_leaver_final_period(db):
    """Jan–Nov TER (K/0 10 jt → 2% = 200 rb); Desember = Pasal 17 setahun − dipotong (2.775.000 − 2.200.000 =
    575.000). Karyawan TK/0 17,5 jt keluar 31 Agustus: Jan–Jul 8% = 1,4 jt; Agustus masa terakhir (biaya jabatan maks
    8 × 500 rb, PTKP penuh) → 6.300.000 − 9.800.000 = −3.500.000 dikembalikan (gaji bersih naik, JE Dr utang PPh 21)."""
    from services import gl_mapping

    async def go():
        await _base(db)
        await _employee(db, "e-r", 10_000_000, "K/0", nik=NIK_R)
        await _employee(db, "e-d", 17_500_000, "TK/0", nik=NIK_D, end_date="2025-08-31")
        out = {}
        for m in range(1, 13):
            period = f"2025-{m:02d}"
            out[period] = await _run_month(period)
            if period == "2025-08":   # HR menonaktifkan karyawan yang keluar
                await db.employees.update_one({"id": "e-d"}, {"$set": {"status": "terminated"}})
        jes = [j async for j in db.journal_entries.find({"source_type": "payroll"})]
        return out, jes, await gl_mapping.resolve("withholding_pph21")

    out, jes, pph_acc = run(go())
    for m in range(1, 12):
        c = out[f"2025-{m:02d}"]
        assert c["pph21_method"] == "ter" and c["pph21_engine_version"] == rules.ENGINE_VERSION
        r = _line(c, "e-r")
        assert (r["pph21"], r["pph21_detail"]["kategori"], r["is_final_period"]) == (200_000, "A", False)
    for m in range(1, 8):
        assert _line(out[f"2025-{m:02d}"], "e-d")["pph21"] == 1_400_000
    aug = _line(out["2025-08"], "e-d")
    assert aug["is_final_period"] and aug["pph21_detail"]["bulan_bekerja"] == 8
    assert aug["pph21_detail"]["biaya_jabatan"] == 4_000_000 and aug["pph21_detail"]["pph21_terutang"] == 6_300_000
    assert aug["pph21"] == -3_500_000 and aug["take_home"] == 17_500_000 + 3_500_000
    assert all(x["employee_id"] != "e-d" for x in out["2025-09"]["employees"])
    dec = _line(out["2025-12"], "e-r")
    assert dec["is_final_period"] and dec["pph21_detail"]["pkp"] == 55_500_000
    assert dec["pph21"] == 575_000 and dec["take_home"] == 10_000_000 - 575_000
    # jurnal: satu per siklus, seimbang; Agustus total PPh 21 negatif → Dr utang PPh 21
    assert len(jes) == 12 and all(j["status"] == "posted" for j in jes)
    for j in jes:
        assert round(sum(ln["dr"] for ln in j["lines"]), 2) == round(sum(ln["cr"] for ln in j["lines"]), 2)
    aug_je = next(j for j in jes if j["source_id"] == out["2025-08"]["id"])
    assert any(ln["coa_id"] == pph_acc and ln["dr"] == 3_300_000 for ln in aug_je["lines"])


def test_payroll_bruto_includes_employer_bpjs(db):
    """L-03: bruto TER = gaji + JKK + JKM + BPJS Kesehatan pemberi kerja (10 jt → 10.484.000 → A 2,5%)."""
    async def go():
        await _base(db)
        await _employee(db, "e-1", 10_000_000, "TK/0", nik=NIK_R, bpjs=True)
        from services._hr_payroll.cycle import create_payroll
        return await create_payroll({"period": "2026-03", "outlet_id": "o-1"}, user=A)

    c = run(go())
    ln = _line(c, "e-1")
    assert ln["pph21_bruto"] == 10_484_000 and ln["gross"] == 10_000_000
    assert ln["pph21_detail"]["tarif_persen"] == 2.5 and ln["pph21"] == 262_100
    assert ln["pph21_components"]["premi_bpjs_pemberi_kerja"] == 484_000
    assert ln["pph21_components"]["iuran_pensiun_pegawai"] == 200_000 + 95_596


def test_pph21_default_on_and_explicit_off(db):
    """L-03 "flag bawaan mati": tanpa setting → TER dihitung; dimatikan eksplisit → metode "none" + peringatan."""
    from services.system_settings_service import set_value

    async def go():
        await _base(db)
        await db.system_settings.delete_many({"key": "TAX_PPH21_ENABLED"})
        await _employee(db, "e-1", 10_000_000, "K/0", nik=NIK_R)
        from services._hr_payroll.cycle import cancel_payroll, create_payroll
        on = await create_payroll({"period": "2026-03", "outlet_id": "o-1"}, user=A)
        await cancel_payroll(on["id"], "uji setting dimatikan", user=A)
        await set_value("TAX_PPH21_ENABLED", "false", user=A)
        off = await create_payroll({"period": "2026-03", "outlet_id": "o-1"}, user=A)
        return on, off

    on, off = run(go())
    assert on["pph21_method"] == "ter" and _line(on, "e-1")["pph21"] == 200_000
    assert off["pph21_method"] == "none" and _line(off, "e-1")["pph21"] == 0
    assert any("TAX_PPH21_ENABLED" in w for w in off["warnings"])


def test_missing_nik_surcharge_and_warning(db):
    async def go():
        await _base(db)
        await _employee(db, "e-1", 10_000_000, "K/0")
        from services._hr_payroll.cycle import create_payroll
        return await create_payroll({"period": "2026-03", "outlet_id": "o-1"}, user=A)

    c = run(go())
    assert _line(c, "e-1")["pph21"] == 240_000 and _line(c, "e-1")["tax_id_ok"] is False
    assert any("20% lebih tinggi" in w for w in c["warnings"])


def test_final_period_requires_earlier_cycles_posted(db):
    async def go():
        await _base(db)
        await _employee(db, "e-1", 10_000_000, "K/0", nik=NIK_R)
        from services._hr_payroll.cycle import create_payroll
        await create_payroll({"period": "2026-11", "outlet_id": "o-1"}, user=A)      # draft
        with pytest.raises(ValidationError, match="belum diposting"):
            await create_payroll({"period": "2026-12", "outlet_id": "o-1"}, user=A)
    run(go())


# ── 3. ekspor e-Bupot 21 (Coretax) ───────────────────────────────────────────────────────────────────────────────

def _xml_rows(content: str, item: str) -> list[dict]:
    root = ET.fromstring(content)
    return [{c.tag: (c.text or "") for c in el} for el in root.iter(item)]


def test_ebupot21_export_bpmp_bpa1_from_posted_ter_cycles(db):
    """Unfreeze HANYA untuk siklus TER posted. BPMP (Jan–Nov): Gross = bruto, Rate = TER; BPA1 (Desember): komponen
    setahun, Article21IncomeTax = 0 (petunjuk converter DJP), FullYear 1–12. NIK karyawan dari master, bukan nol."""
    from routers import tax as tax_router
    from services._hr_payroll import ebupot21

    async def go():
        await _base(db)
        await _employee(db, "e-r", 10_000_000, "K/0", nik=NIK_R)
        for m in range(1, 13):
            await _run_month(f"2025-{m:02d}")
        nov = await ebupot21.export("2025-11", "bpmp_xml")
        dec = await ebupot21.export("2025-12", "bpa1_xml")
        csv_ = await ebupot21.export("2025-12", "csv")
        with pytest.raises(ValidationError, match="BPA1"):
            await ebupot21.export("2025-12", "bpmp_xml")
        resp = await tax_router.export_pph21_spt(period="2025-11", user={"id": "u"})
        summ = await ebupot21.summary("2025-11")
        return nov, dec, csv_, resp, summ

    nov, dec, csv_, resp, summ = run(go())
    root = ET.fromstring(nov["content"])
    assert root.tag == "MmPayrollBulk" and root.find("TIN").text == NPWP_ENTITAS
    (row,) = _xml_rows(nov["content"], "MmPayroll")
    assert row["CounterpartTin"] == NIK_R and row["Gross"] == "10000000" and row["Rate"] == "2"
    assert row["StatusTaxExemption"] == "K/0" and row["TaxObjectCode"] == "21-100-01" and row["TaxPeriodMonth"] == "11"
    assert row["IDPlaceOfBusinessActivity"] == NPWP_ENTITAS + "000000" and row["WithholdingDate"] == "2025-11-25"
    (a1,) = _xml_rows(dec["content"], "A1")
    assert (a1["TaxPeriodMonthStart"], a1["TaxPeriodMonthEnd"], a1["StatusOfWithholding"]) == ("1", "12", "FullYear")
    assert a1["SalaryPensionJhtTht"] == "120000000" and a1["Article21IncomeTax"] == "0"
    assert a1["CounterpartTin"] == NIK_R and a1["TaxExemptOpt"] == "K/0"
    assert "575000" in csv_["content"] and "Masa Terakhir" in csv_["content"]
    assert resp.status_code == 200 and b"MmPayrollBulk" in resp.body
    assert summ["exportable"] and summ["total_pph21"] == 200_000 and summ["blocked_reason"] is None


def test_ebupot21_still_frozen_for_legacy_and_blocks_unposted_or_missing_nik(db):
    """Siklus lama (tanpa `pph21_method`) → 409 SPT_PPH21_FROZEN pesan sama P0-9; siklus TER belum posted → 409;
    NIK/NPWP kosong → 409 dengan nama (dulu NPWP '000000000000000')."""
    from routers import tax as tax_router
    from services._hr_payroll import ebupot21
    from services._hr_payroll.cycle import approve_payroll, create_payroll

    async def go():
        await _base(db)
        await db.payroll_cycles.insert_one({"id": "pc-lama", "doc_no": "PAYR-LAMA", "period": "2025-10",
                                            "status": "posted", "deleted_at": None,
                                            "employees": [{"employee_id": "x", "name": "A", "gross": 5_000_000,
                                                           "pph21": 0}]})
        with pytest.raises(AuroraException) as legacy:
            await tax_router.export_pph21_spt(period="2025-10", user={"id": "u"})
        await _employee(db, "e-1", 10_000_000, "K/0")          # tanpa NIK/NPWP
        p = await create_payroll({"period": "2025-11", "outlet_id": "o-1"}, user=A)
        await approve_payroll(p["id"], user=B)
        with pytest.raises(ConflictError) as unposted:
            await ebupot21.export("2025-11", "bpmp_xml")
        from services._hr_payroll.cycle import post_payroll
        await post_payroll(p["id"], user=B)
        with pytest.raises(ConflictError) as no_tin:
            await ebupot21.export("2025-11", "bpmp_xml")
        summ = await ebupot21.summary("2025-10")
        return legacy.value, unposted.value, no_tin.value, summ

    legacy, unposted, no_tin, summ = run(go())
    assert legacy.status_code == 409 and legacy.code == "SPT_PPH21_FROZEN"
    assert "TER" in legacy.message and "PP 58/2023" in legacy.message and "konsultan pajak" in legacy.message
    assert unposted.code == "SPT_PPH21_UNPOSTED"
    assert no_tin.code == "EBUPOT21_TIN_MISSING" and "Karyawan e-1" in no_tin.message
    assert not summ["exportable"] and summ["blocked_code"] == "SPT_PPH21_FROZEN"


# ── 4. verifikasi: kueri audit E-03 = 0 pada data kode baru ───────────────────────────────────────────────────────

def _audit_impact():
    import importlib.util
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "audit_impact.py")
    spec = importlib.util.spec_from_file_location("audit_impact_p1_pph21", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.NUM = lambda p: "$" + p        # mongomock tidak punya $convert; data kode baru sudah numerik
    return mod


def _shim_type(monkeypatch) -> None:
    """mongomock tidak punya ekspresi `$type` (dipakai E-03 untuk menghitung snapshot NPWP kosong) — tiru semantiknya
    seperlunya, hanya selama tes ini (shim lengkap: scripts/audit_data/kueri_produksi/uji_kueri.py)."""
    import mongomock.aggregate as ag
    orig = ag._Parser.parse

    def parse(self, expression):
        if isinstance(expression, dict) and set(expression) == {"$type"}:
            try:
                v = self.parse(expression["$type"])
            except KeyError:
                return "missing"
            return "null" if v is None else "string" if isinstance(v, str) else "other"
        return orig(self, expression)
    monkeypatch.setattr(ag._Parser, "parse", parse)


def _query(mod, qid: str, docs_by_coll: dict):
    import time
    import mongomock
    sync = mongomock.MongoClient()["p1_audit_pph21"]
    for name, docs in docs_by_coll.items():
        if docs:
            sync[name].insert_many([{k: v for k, v in d.items() if k != "_id"} for d in docs])
    ctx = mod.Ctx(mod.ReadOnlyDB(sync), max_time_ms=10_000, heavy_max_time_ms=10_000, skip_heavy=False,
                  examples=False, upload_dir=None, fs=False, deadline=time.monotonic() + 60)
    return mod.QUERIES[qid].fn(ctx)


def test_audit_query_e03_zero_on_ter_cycles_and_still_flags_legacy(db, monkeypatch):
    """E-03 (scripts/audit_impact.py) = 0 pada siklus mesin TER: PPh 21 = 0 karena tarif TER 0 % (TK/0 Rp5 jt) atau
    masa terakhir lebih bayar adalah SAH. Baris siklus lama (tanpa `pph21_method`) ber-PPh 0 & bruto ≥ Rp5 jt tetap
    terhitung."""
    async def go():
        await _base(db)
        await _employee(db, "e-r", 10_000_000, "K/0", nik=NIK_R, join_date="2025-11-01")
        await _employee(db, "e-n", 5_000_000, "TK/0", nik=NIK_D, join_date="2025-11-01")
        for m in (11, 12):
            await _run_month(f"2025-{m:02d}")
        return await db.payroll_cycles.find({}).to_list(None)

    cycles = run(go())
    _shim_type(monkeypatch)
    nol = [x for c in cycles for x in c["employees"] if x["pph21"] <= 0]
    assert nol and all(c["pph21_method"] == "ter" for c in cycles)
    mod = _audit_impact()
    res = _query(mod, "E-03", {"payroll_cycles": cycles})
    assert res.jumlah == 0, res
    assert res.rincian["siklus_aktif_flag_mati"] == 0 and res.rincian["baris_mesin_ter"] == 4
    legacy = {k: v for k, v in cycles[0].items() if k not in ("pph21_method", "pph21_engine_version", "pph21_enabled")}
    res = _query(mod, "E-03", {"payroll_cycles": cycles + [dict(legacy, id="pc-lama")]})
    assert res.jumlah == 1 and res.nominal == 5_000_000 and res.rincian["siklus_aktif_flag_mati"] == 1
