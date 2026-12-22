"""PPh potong PPh 23 / PPh 4(2): satu sumber data berlaku-tanggal (docs/tax/VERIFIKASI_PAJAK_2026-12.md butir 19).

Dulu: `models/tax.py` + salinan di `PaymentForm.jsx` menawarkan tarif konstruksi PP 51/2008 (2/3/4/4/6 %, label
"Besar"/"Kecil" keliru) untuk pembayaran baru, dan "Dividen ke WP Badan" 15 % padahal sejak UU HPP dividen dalam negeri ke
WP badan dalam negeri bukan objek PPh; kalkulator PPh 21 lama metode disetahunkan tertinggal tanpa pemanggil.
Kini: `services/tax_rules_id.WITHHOLDING_OBJECTS` (tarif, KOP, dasar hukum, berlaku menurut tanggal pembayaran) dipakai
Tax Center, form Pembayaran, kalkulator dan e-Bupot. Angka = naskah resmi (PP 9/2022 Pasal 3 ayat (1), PP 51/2008
Pasal 3 ayat (1), UU PPh Pasal 23, PP 34/2017 Pasal 4) + sheet REF/DATA converter BPPU resmi DJP. PERLU KONSULTAN PAJAK.
"""
import json
import re
from decimal import Decimal
from pathlib import Path

import pytest

from tests.inprocess_api import client, fresh_db, make_user, run
from tests.test_p1_output_tax import NPWP_ENTITAS, _paid_withholding, _setup, db  # noqa: F401 (fixture db)

ROOT = Path(__file__).resolve().parents[2]

# PP 9/2022 Pasal I angka 3 → PP 51/2008 Pasal 3 ayat (1) huruf a–g; KOP = sheet REF converter BPPU resmi DJP
PP9 = {
    "konstruksi_sbu_kecil": ("a", "1.75", "28-409-22"),
    "konstruksi_tanpa_sertifikat": ("b", "4", "28-409-23"),
    "konstruksi_sbu_lain": ("c", "2.65", "28-409-24"),
    "konstruksi_terintegrasi_sbu": ("d", "2.65", "28-409-25"),
    "konstruksi_terintegrasi_tanpa_sbu": ("e", "4", "28-409-26"),
    "konsultansi_konstruksi_sbu": ("f", "3.5", "28-409-27"),
    "konsultansi_konstruksi_tanpa_sertifikat": ("g", "6", "28-409-28"),
}
# PP 51/2008 (naskah asli) Pasal 3 ayat (1) huruf a–e — kode lama (label lama "Besar"/"Kecil" dikoreksi)
PP51 = {"konstruksi_kecil": ("a", "2"), "konstruksi_besar": ("b", "4"), "konstruksi_menengah": ("c", "3"),
        "konstruksi_perencanaan": ("d", "4"), "konstruksi_perencanaan_besar": ("e", "6")}


def _offered(wh_type, d):
    from services import tax_service
    return {o["code"]: o for o in tax_service.service_types(wh_type, d)}


# ── PP 9/2022 vs PP 51/2008 menurut tanggal pembayaran (PP 9/2022 Pasal II angka 1 & 3) ─────────────────────────
@pytest.mark.parametrize("d", ["2022-02-21", "2026-12-22"])
def test_pp9_2022_tarif_dan_kop_per_kategori(d):
    offered = _offered("pph42", d)
    for code, (huruf, tarif, kop) in PP9.items():
        o = offered[code]
        assert o["rate_pct"] == float(Decimal(tarif)) and o["rate"] == float(Decimal(tarif) / 100), code
        assert o["kop"] == kop and o["dasar"].endswith(f"huruf {huruf} (PP 9/2022)")
        assert {"PP_9_2022", "KOP_BPPU_REF"} <= set(o["sumber"])
    # siaran pers DJP 25 Feb 2022: "bertambah dari yang sebelumnya 5 tarif menjadi 7 tarif"
    assert len([c for c in offered if c in PP9]) == 7
    assert not set(PP51) & set(offered)                       # tarif PP 51/2008 tidak ditawarkan lagi


def test_pp51_2008_hanya_untuk_pembayaran_sebelum_21_feb_2022():
    from services import tax_rules_id as rules
    before = _offered("pph42", "2022-02-20")
    for code, (huruf, tarif) in PP51.items():
        assert before[code]["rate_pct"] == float(Decimal(tarif)) and before[code]["kop"] is None
        assert before[code]["dasar"] == f"PP 51/2008 Pasal 3 ayat (1) huruf {huruf}"
        assert rules.withholding_object("pph42", code, "2022-02-21") is None
    assert not set(PP9) & set(before)
    assert rules.withholding_object("pph42", "konstruksi_sbu_kecil", "2022-02-20") is None
    # label lama keliru dikoreksi: 4% PP 51/2008 = TANPA kualifikasi usaha (dulu "Konstruksi (Besar)")
    assert "tanpa kualifikasi" in before["konstruksi_besar"]["label"]
    assert "Besar" not in before["konstruksi_besar"]["label"]


def test_kalkulator_memakai_tarif_berlaku_pada_tanggal_pembayaran(monkeypatch):
    mdb = fresh_db(monkeypatch, "tax_wh_calc")
    hdr = run(make_user(mdb, ["*"]))

    async def go():
        async with client() as c:
            r = await c.put("/api/tax/config", json={"TAX_PPH23_ENABLED": "true", "TAX_PPH42_ENABLED": "true"},
                            headers=hdr)
            assert r.status_code == 200, r.text

            async def calc(tax_type, gross, service_type, date=None):
                body = {"tax_type": tax_type, "gross_amount": gross, "service_type": service_type}
                if date:
                    body["date"] = date
                return await c.post("/api/tax/calculate", json=body, headers=hdr)
            out = {
                "pp9": await calc("pph42", 100_000_000, "konstruksi_sbu_kecil", "2026-12-10"),
                "pp51_lama": await calc("pph42", 100_000_000, "konstruksi_kecil", "2022-02-20"),
                "pp51_baru": await calc("pph42", 100_000_000, "konstruksi_kecil", "2026-12-10"),
                "pp9_lama": await calc("pph42", 100_000_000, "konstruksi_sbu_kecil", "2022-02-20"),
                "terintegrasi": await calc("pph42", 10_000_000, "konstruksi_terintegrasi_sbu"),
                # converter BPPU resmi DJP, sheet DATA: 28-403-02, DPP 10.000, tarif 10 → PPh 1.000
                "sewa": await calc("pph42", 10_000, "sewa_bangunan", "2025-01-01"),
                "hadiah": await calc("pph23", 1_000_000, "hadiah"),
            }
        return out

    o = run(go())
    pp9 = o["pp9"].json()["data"]
    assert (pp9["wh_amount"], pp9["net_amount"], pp9["rate_pct"], pp9["kop"]) == (1_750_000, 98_250_000, 1.75,
                                                                                   "28-409-22")
    assert o["pp51_lama"].json()["data"]["wh_amount"] == 2_000_000
    for k in ("pp51_baru", "pp9_lama"):
        r = o[k]
        assert r.status_code == 400 and [e.get("field") for e in r.json().get("errors") or []] == ["service_type"]
    assert "PP 51/2008" in o["pp51_baru"].text
    assert o["terintegrasi"].json()["data"]["wh_amount"] == 265_000
    assert o["sewa"].json()["data"]["wh_amount"] == 1_000
    h = o["hadiah"].json()["data"]
    assert (h["wh_amount"], h["kop"]) == (150_000, "24-100-01")


# ── Dividen (UU HPP) & butir PPh 23 lain ────────────────────────────────────────────────────────────────────────
def test_label_dividen_mengikuti_uu_hpp():
    from services import tax_rules_id as rules, tax_service
    offered = _offered("pph23", "2026-12-22")
    assert "dividen" not in offered                            # "Dividen ke WP Badan" tidak ditawarkan lagi
    assert not any("ke WP Badan" in o["label"] for o in offered.values())
    d = offered["dividen_objek"]
    assert (d["rate_pct"], d["kop"]) == (15.0, "24-101-01") and "bukan WP badan" in d["label"]
    assert "Pasal 4 ayat (3) huruf f" in d["catatan"] and "UU_HPP_DIVIDEN" in d["sumber"]
    assert rules.withholding_object("pph23", "dividen_objek", "2021-12-31") is None   # UU HPP: Tahun Pajak 2022
    lama = rules.withholding_object("pph23", "dividen")
    assert lama["ditawarkan"] is False and lama["kop"] is None and "Pasal 4 ayat (3) huruf f" in lama["catatan"]
    # jenis sah tidak dihapus: kode lama tetap terbaca untuk dokumen lama
    semua = {o["code"] for o in tax_service.service_types("pph23", "2026-12-22", include_inactive=True)}
    assert {"dividen", "bunga"} <= semua
    op = rules.withholding_object("pph42", "dividen_op", "2026-12-22")
    assert (op["tarif_pct"], op["kop"]) == (Decimal("10"), "28-419-01") and "final" in op["label"]


def test_tarif_pph23_sesuai_pasal_23_ayat_1():
    """UU PPh Pasal 23 ayat (1): huruf a 15% (dividen, bunga, royalti, hadiah); huruf c 2% (sewa harta, jasa)."""
    from services import tax_rules_id as rules
    offered = _offered("pph23", "2026-12-22")
    huruf_a = {"royalti": "24-103-01", "bunga_nonfinal": "24-102-01", "hadiah": "24-100-01",
               "dividen_objek": "24-101-01"}
    huruf_c = {"jasa": None, "teknik": "24-104-01", "manajemen": "24-104-02", "konsultan": "24-104-03",
               "sewa": "24-100-02"}
    for code, kop in huruf_a.items():
        assert (offered[code]["rate_pct"], offered[code]["kop"]) == (15.0, kop)
        assert "huruf a" in offered[code]["dasar"]
    for code, kop in huruf_c.items():
        assert (offered[code]["rate_pct"], offered[code]["kop"]) == (2.0, kop)
        assert "huruf c" in offered[code]["dasar"]
    assert set(offered) == set(huruf_a) | set(huruf_c)
    # label lama "Bunga / Hadiah" (dua KOP berbeda) → dipisah; kode lama tidak ditawarkan, KOP tidak ditebak
    assert rules.withholding_object("pph23", "bunga")["ditawarkan"] is False
    assert rules.kop_for("pph23", "bunga") is None
    # sewa tanah/bangunan PP 34/2017 Pasal 4 ayat (1) 10% berlaku 2 Jan 2018; hak tanah disetor sendiri penjual
    assert rules.withholding_object("pph42", "sewa_bangunan", "2018-01-01") is None
    assert "hak_tanah" not in _offered("pph42", "2026-12-22")
    assert "Pasal 3 ayat (1)" in rules.withholding_object("pph42", "hak_tanah")["catatan"]


# ── Satu sumber: Tax Center, form Pembayaran, kalkulator, e-Bupot ─────────────────────────────────────────────
def test_satu_sumber_tax_center_form_pembayaran_dan_kalkulator(monkeypatch):
    from core.clock import today_str
    from services import tax_rules_id as rules, tax_service
    mdb = fresh_db(monkeypatch, "tax_wh_types")
    hdr = run(make_user(mdb, ["*"]))

    async def go():
        async with client() as c:
            return (await c.get("/api/tax/types?date=2026-12-10", headers=hdr),
                    await c.get("/api/tax/types?date=2021-06-01&include_inactive=true", headers=hdr),
                    await c.get("/api/tax/config", headers=hdr),
                    await c.get("/api/tax/types?date=2026-13-01", headers=hdr))
    types, old, cfg, bad = run(go())
    data = types.json()["data"]
    for t in ("pph23", "pph42"):
        assert data[f"{t}_service_types"] == json.loads(json.dumps(tax_service.service_types(t, "2026-12-10")))
        assert cfg.json()["data"][t]["service_types"] == json.loads(json.dumps(tax_service.service_types(t, today_str())))
    assert len(old.json()["data"]["pph42_service_types"]) == len([o for o in rules.WITHHOLDING_OBJECTS
                                                                   if o["wh_type"] == "pph42"])
    assert bad.status_code == 400
    # KOP e-Bupot diturunkan dari objek yang sama (bukan daftar kedua)
    for o in rules.WITHHOLDING_OBJECTS:
        key = f"{o['wh_type']}:{o['code']}"
        if o["kop"]:
            assert (rules.KOP_DEFAULTS[key]["kode"], rules.KOP_DEFAULTS[key]["tarif_pct"]) == (o["kop"], o["tarif_pct"])
        else:
            assert key not in rules.KOP_DEFAULTS
    # tidak ada salinan daftar tarif lain: form Pembayaran membaca /tax/types, models/tax.py tanpa daftar
    form = (ROOT / "frontend/src/portals/finance/PaymentForm.jsx").read_text(encoding="utf-8")
    assert "/tax/types" in form and "PPH23_TYPES" not in form and not re.search(r"\brate:\s*\d", form)
    import models.tax as mt
    for name in ("PPH23_SERVICE_TYPES", "PPH42_SERVICE_TYPES", "PPH21_BRACKETS", "PTKP_BY_STATUS"):
        assert not hasattr(mt, name), name
    stray = [p for p in (ROOT / "backend").rglob("*.py")
             if "tests" not in p.parts and p.name != "tax_rules_id.py"
             and re.search(r"[\"']konstruksi_(kecil|menengah|besar|perencanaan)", p.read_text(encoding="utf-8"))]
    assert stray == []


def test_sumber_resmi_dan_tanggal_berlaku_lengkap():
    from services import tax_rules_id as rules
    official = ("https://www.pajak.go.id/", "https://pajak.go.id/", "https://jdih.kemenkeu.go.id/")
    keys = [(o["wh_type"], o["code"]) for o in rules.WITHHOLDING_OBJECTS]
    assert len(keys) == len(set(keys))                         # kode tidak pernah dipakai ulang
    for o in rules.WITHHOLDING_OBJECTS:
        assert o["sumber"] and re.fullmatch(r"\d{4}-\d{2}-\d{2}", o["berlaku_mulai"]), o["code"]
        assert o["berlaku_sampai"] is None or o["berlaku_sampai"] > o["berlaku_mulai"]
        assert o["kop"] is None or rules.KOP_PATTERN.match(o["kop"])
        assert o["dasar"]
        for s in o["sumber"]:
            src = rules.SOURCES[s]
            assert src.get("terverifikasi") is True and src["url"][0].startswith(official), (o["code"], s)
    # berlakunya PP 9/2022 = sehari setelah batas PP 51/2008 (tanpa celah/tumpang tindih)
    assert rules.withholding_object("pph42", "konstruksi_kecil")["berlaku_sampai"] == "2022-02-20"
    assert rules.withholding_object("pph42", "konstruksi_sbu_kecil")["berlaku_mulai"] == "2022-02-21"


# ── PPh 21: satu sumber (_pph21/rules) & kode mati dihapus ──────────────────────────────────────────────────────
def test_pph21_satu_sumber_dan_kalkulator_lama_dihapus(monkeypatch):
    from services import hr_constants, tax_service
    from services._pph21 import engine, rules
    br = tax_service.pph21_brackets()
    assert [(lo, None if up == float("inf") else up, Decimal(str(r))) for lo, up, r in br] == [
        (0, 60_000_000, Decimal("0.05")), (60_000_000, 250_000_000, Decimal("0.15")),
        (250_000_000, 500_000_000, Decimal("0.25")), (500_000_000, 5_000_000_000, Decimal("0.3")),
        (5_000_000_000, None, Decimal("0.35"))]
    assert [(up, r) for _lo, up, r in br][-1][0] == float("inf")
    for s in ("TK/0", "TK/3", "K/0", "K/1", "K/3"):
        assert hr_constants.PTKP_BY_STATUS[s] == engine.ptkp_amount(s)
    assert hr_constants.PTKP_BY_STATUS["K/I/2"] == engine.ptkp_amount("K/2") + rules.PTKP_ISTRI_DIGABUNG
    assert list(hr_constants.PTKP_BY_STATUS)[:2] == ["TK/0", "TK/1"] and len(hr_constants.PTKP_BY_STATUS) == 12
    for name in ("calc_pph21_annual", "calc_pph21_monthly"):
        assert not hasattr(tax_service, name)
    for name in ("_calc_pph21", "_compute_progressive_tax", "PPH21_BRACKETS", "PTKP_DEFAULT"):
        assert not hasattr(hr_constants, name)

    mdb = fresh_db(monkeypatch, "tax_wh_pph21")
    hdr = run(make_user(mdb, ["*"]))

    async def go():
        async with client() as c:
            return await c.get("/api/tax/pph21/brackets", headers=hdr)
    data = run(go()).json()["data"]
    assert [b["rate"] for b in data["brackets"]] == [0.05, 0.15, 0.25, 0.3, 0.35]
    assert data["brackets"][-1]["upper"] is None and data["ptkp_table"] == hr_constants.PTKP_BY_STATUS


# ── e-Bupot: KOP menurut objek yang berlaku pada tanggal pemotongan (produsen asli: payment → mark-paid) ─────────
def test_ebupot_kop_konstruksi_menurut_tanggal_pemotongan(db):  # noqa: F811
    from services import ebupot_service as eb

    async def go():
        coa, bank = await _setup(db, profile={"is_pkp": False})
        await db.vendors.insert_many([
            {"id": "v-kontraktor", "name": "CV Bangun Kecil", "npwp": "01.111.222.3-444.000", "deleted_at": None},
            {"id": "v-lama", "name": "CV Kode Lama", "npwp": "02.111.222.3-444.000", "deleted_at": None}])
        paid = await _paid_withholding(db, coa, bank, vendor_id="v-kontraktor", wh_type="pph42",
                                       wh_subtype="konstruksi_sbu_kecil", rate=1.75)
        await _paid_withholding(db, coa, bank, vendor_id="v-lama", wh_type="pph42", wh_subtype="konstruksi_kecil",
                                rate=2)
        return paid, await eb.preview_ebupot("2026-12", "pph42")

    paid, prev = run(go())
    assert paid["wh_amount"] == 175_000                         # 1,75% × 10.000.000
    rows = {r["wh_subtype"]: r for r in prev["rows"]}
    baru = rows["konstruksi_sbu_kecil"]
    assert baru["kode_objek"] == "28-409-22" and baru["tarif"] == pytest.approx(1.75)
    assert not baru["validation_issues"] and not baru["warnings"]
    lama = rows["konstruksi_kecil"]
    assert lama["kode_objek"] == "" and any("tidak berlaku pada tanggal pemotongan 2026-12-10" in i
                                            for i in lama["validation_issues"])
    assert prev["row_count"] == 1 and prev["skipped_count"] == 1
