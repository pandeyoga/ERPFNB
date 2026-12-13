"""P3/F5 (B) — G9: body route Pusat Pajak, Profil Pajak, e-Faktur & e-Bupot bermodel (audit data 2026-12-12 S-21/L-38).

Dulu enam route menerima `payload: dict` mentah:
- PUT  /api/tax/config: kunci tak dikenal diabaikan diam-diam; null tersimpan sebagai teks "None".
- POST /api/tax/calculate: `gross_amount` teks → `float()` → 500; `tax_type` tak dikenal → 200 + `error`.
- POST /api/tax/profile, POST /api/efaktur/export, POST /api/efaktur/tax-invoices/{id}/nsfp, POST /api/ebupot/export:
  field asing lolos tanpa jejak.
Kini model `models/tax_in.py` (`BodyIn`, field asing → 422); body halaman frontend & petunjuk agen tetap lolos, dan
validasi bisnis (NPWP, PKP per masa, format NSFP) tetap di service dengan galat yang sama.

Tanpa jaringan (mongomock + aplikasi FastAPI in-process).
"""
import json

import pytest

from tests.inprocess_api import client, fresh_db, make_user, run

NPWP_ENTITAS = "0012345678901000"          # 16 digit (format PMK 112/2022), bukan NPWP nyata

# Body persis bentuk halaman frontend (pemanggil yang dicek di docstring models/tax_in.py)
PROFILE_BODY = {   # TaxProfileCard.jsx
    "effective_from": "2026-01-01", "is_pkp": True, "npwp": NPWP_ENTITAS, "nitku": None, "pkp_name": "PT Contoh Rasa",
    "pkp_address": "Jl. Contoh 1, Jakarta", "dpp_method": None, "ppn_rate": None, "efaktur_format": "coretax_xml",
    "kop_map": {"pph23:jasa": "24-104-01"}, "note": None}
ROUTES = {
    "config": ("PUT", "/api/tax/config", {"TAX_PPN_ENABLED": "true"}),                          # TaxConfig.jsx
    "calculate": ("POST", "/api/tax/calculate",                                                 # WithholdingComponents
                  {"tax_type": "pph23", "gross_amount": 1_000_000, "service_type": "jasa"}),
    "profile": ("POST", "/api/tax/profile", PROFILE_BODY),
    "efaktur_export": ("POST", "/api/efaktur/export", {"period": "2026-12", "job_type": "keluaran"}),  # EFakturExport
    "nsfp": ("POST", "/api/efaktur/tax-invoices/fp-tidak-ada/nsfp", {"nsfp": "1" * 17}),
    "ebupot_export": ("POST", "/api/ebupot/export", {"period": "2026-12", "wh_type": None}),    # EBupotExport.jsx
}
ROUTE_PATHS = {k: (m, p.replace("fp-tidak-ada", "{tax_invoice_id}")) for k, (m, p, _) in ROUTES.items()}


@pytest.fixture()
def api(monkeypatch):
    db = fresh_db(monkeypatch, "p3_tax_bodies")
    from seed import seed_production as sp
    run(sp.init_production(email="owner@contoh.com", password=sp.generate_password()))
    return db, run(make_user(db, ["*"]))


async def _call(hdr, method, path, body):
    async with client() as c:
        return await c.request(method, path, content=json.dumps(body), headers={**hdr, "Content-Type": "application/json"})


def _fields(r):
    return [e.get("field") for e in r.json().get("errors") or []]


def test_g9_enam_route_pajak_bermodel_extra_forbid():
    """G9 (S-21): keenam route tulis pajak punya body model `BodyIn` (extra=forbid), bukan `dict`."""
    import server
    from fastapi.routing import APIRoute
    from pydantic import BaseModel
    found = {}
    for r in server.app.routes:
        if isinstance(r, APIRoute) and r.body_field is not None:
            t = r.body_field.field_info.annotation
            for m in r.methods:
                found[(m, r.path)] = t
    for key, mp in ROUTE_PATHS.items():
        t = found.get(mp)
        assert isinstance(t, type) and issubclass(t, BaseModel), f"{key}: {mp} masih body mentah ({t})"
        assert t.model_config.get("extra") == "forbid", key


@pytest.mark.parametrize("key", sorted(ROUTES))
def test_g9_field_asing_ditolak_422_tanpa_efek(api, key):
    """G9 (S-21): field asing → 422 berfield, dan tidak ada tulisan (dulu diabaikan diam-diam / lolos ke service)."""
    db, hdr = api
    method, path, body = ROUTES[key]
    r = run(_call(hdr, method, path, {**body, "field_asing": 1}))
    assert r.status_code == 422, (r.status_code, r.text)
    assert "field_asing" in _fields(r), r.json()

    async def effects():
        return (await db.system_settings.count_documents({"key": "TAX_PPN_ENABLED"}),
                len((await db.groups.find_one({"deleted_at": None}) or {}).get("tax_profiles") or []),
                await db.efaktur_export_jobs.count_documents({}), await db.ebupot_export_jobs.count_documents({}))
    assert run(effects()) == (0, 0, 0, 0)


def test_g9_body_frontend_sah_tetap_berhasil_lewat_http(api):
    """G9: body halaman frontend lolos model dan hasilnya sama dengan service (validasi bisnis tetap di service)."""
    db, hdr = api
    from services import tax_service
    from services._pph21 import engine as pph21_engine
    from services.system_settings_service import get_value

    async def go():
        out = {}
        for k, body in (("cfg_toggle", {"TAX_PPN_ENABLED": "false"}), ("cfg_rate", {"TAX_PPH23_RATE": "0.02"}),
                        ("cfg_method", {"TAX_PPH21_METHOD": "gross"}), ("cfg_null", {"TAX_PPH42_RATE": None})):
            out[k] = await _call(hdr, "PUT", "/api/tax/config", body)
        out["settings"] = [await get_value(k) for k in ("TAX_PPN_ENABLED", "TAX_PPH23_RATE", "TAX_PPH21_METHOD",
                                                        "TAX_PPH42_RATE")]
        out["pph23"] = await _call(hdr, *ROUTES["calculate"])
        out["pph23_svc"] = await tax_service.calc_pph23(1_000_000.0, "jasa")
        out["pph21"] = await _call(hdr, "POST", "/api/tax/calculate",          # PPh21Calculator.jsx
                                   {"tax_type": "pph21", "gross_amount": 9_000_000, "monthly_gross": 9_000_000,
                                    "ptkp_status": "K/1"})
        out["pph42"] = await _call(hdr, "POST", "/api/tax/calculate",
                                   {"tax_type": "pph42", "gross_amount": 5_000_000, "service_type": None})
        out["pph42_svc"] = await tax_service.calc_pph42(5_000_000.0, "sewa_bangunan")
        out["profile"] = await _call(hdr, *ROUTES["profile"])
        out["profile_missing"] = await _call(hdr, "POST", "/api/tax/profile", {"is_pkp": True})
        async with client() as c:
            out["profile_get"] = await c.get("/api/tax/profile", headers=hdr)
        out["efaktur"] = await _call(hdr, *ROUTES["efaktur_export"])
        out["nsfp"] = await _call(hdr, *ROUTES["nsfp"])
        out["nsfp_angka"] = await _call(hdr, "POST", ROUTES["nsfp"][1], {"nsfp": 11111111111111111})   # agen: angka
        out["ebupot"] = await _call(hdr, *ROUTES["ebupot_export"])
        return out

    o = run(go())
    for k in ("cfg_toggle", "cfg_rate", "cfg_method", "cfg_null", "pph23", "pph21", "pph42", "profile", "profile_get"):
        assert o[k].status_code == 200, (k, o[k].text)
    assert o["cfg_toggle"].json()["data"]["updated"] == ["TAX_PPN_ENABLED"]
    assert o["cfg_null"].json()["data"]["updated"] == []           # perilaku baru: null dilewati (dulu teks "None")
    assert o["settings"] == ["false", "0.02", "gross", None]
    assert o["pph23"].json()["data"] == o["pph23_svc"]
    assert o["pph21"].json()["data"] == json.loads(json.dumps(pph21_engine.preview(9_000_000.0, "K/1")))
    assert o["pph42"].json()["data"] == o["pph42_svc"]               # service_type null → bawaan sewa_bangunan
    # Profil Pajak: field wajib tetap dicek service (400 "Field wajib", perilaku lama), versi tersimpan sesuai body
    assert o["profile_missing"].status_code == 400 and _fields(o["profile_missing"]) == ["effective_from"]
    versions = o["profile_get"].json()["data"]["versions"]
    assert [(v["effective_from"], v["is_pkp"], v["npwp"], v["kop_map"]) for v in versions] == \
        [("2026-01-01", True, NPWP_ENTITAS, {"pph23:jasa": "24-104-01"})]
    # e-Faktur/e-Bupot: model lolos (wh_type null = semua) → sampai ke service: masa kosong → galat bisnis berkode
    for k, code in (("efaktur", "EFAKTUR_EMPTY"), ("ebupot", "EBUPOT_EMPTY")):
        assert o[k].status_code == 400 and o[k].json()["errors"][0]["code"] == code, (k, o[k].text)
    assert o["nsfp"].status_code == 404 and o["nsfp_angka"].status_code == 404, (o["nsfp"].text, o["nsfp_angka"].text)


@pytest.mark.parametrize("method,path,body,field", [
    ("POST", "/api/tax/calculate", {"tax_type": "pph99", "gross_amount": 1}, "tax_type"),     # dulu 200 + `error`
    ("POST", "/api/tax/calculate", {"tax_type": "ppn", "gross_amount": "satu juta"}, "gross_amount"),   # dulu 500
    ("POST", "/api/tax/calculate", {"tax_type": "ppn", "gross_amount": -5}, "gross_amount"),
    ("POST", "/api/tax/calculate", {"tax_type": "ppn", "gross_amount": 1, "date": "2026-13-01"}, "date"),
    ("PUT", "/api/tax/config", {"TAX_PPN_RATE": {"nilai": 0.11}}, "TAX_PPN_RATE"),
    ("POST", "/api/tax/profile", {**PROFILE_BODY, "kop_map": ["24-104-01"]}, "kop_map"),
    ("POST", "/api/tax/profile", {**PROFILE_BODY, "ppn_rate": 12}, "ppn_rate"),
    ("POST", "/api/efaktur/export", {"period": "2026-13"}, "period"),
    ("POST", "/api/efaktur/export", {"job_type": "keluaran"}, "period"),
    ("POST", "/api/efaktur/export", {"period": "2026-12", "job_type": "retur"}, "job_type"),
    ("POST", "/api/efaktur/tax-invoices/fp-1/nsfp", {"approved_date": "2026-12-01"}, "nsfp"),
    ("POST", "/api/ebupot/export", {"period": "2026-12", "wh_type": "pph21"}, "wh_type"),
])
def test_g9_body_buruk_422_berfield(api, method, path, body, field):
    """G9 (L-38): tipe/kosakata salah → 422 dengan `field` tepat (bukan 500 / 200 + error / galat service samar)."""
    _, hdr = api
    r = run(_call(hdr, method, path, body))
    assert r.status_code == 422, (r.status_code, r.text)
    assert field in _fields(r), r.json()


def test_g9_petunjuk_agen_cocok_dengan_model():
    """Petunjuk body agen (`body_hints.py`) untuk route pajak hanya memakai field yang dikenal model."""
    from models.tax_in import NsfpIn, TaxProfileIn
    from services.ai.agent.body_hints import BODY_HINTS
    for key, model in (("POST /api/tax/profile", TaxProfileIn),
                       ("POST /api/efaktur/tax-invoices/{tax_invoice_id}/nsfp", NsfpIn)):
        hint = BODY_HINTS[key]
        example, _ = json.JSONDecoder().raw_decode(hint[hint.index("{"):])
        assert set(example) <= set(model.model_fields), (key, set(example) - set(model.model_fields))
