"""P3/F5 (C) — sisa P2 "PPN struk ai_finance" (audit data 2026-12-12 L-48 / L-13).

Dulu struk → jurnal (`services/ai_finance/receipts.analyze`) selalu membukukan PPN struk ber-NPWP sebagai PPN Masukan
(aset `input_vat`), juga untuk entitas non-PKP yang tidak boleh mengkreditkannya. Kini PPN hanya dikreditkan bila
Profil Pajak entitas PKP pada tanggal struk (`tax_profile_service.input_vat_creditable`, sama dengan GR
`input_vat_capitalized`); non-PKP → seluruh total masuk beban. Profil belum diatur → perilaku lama.

Tanpa jaringan (mongomock; OCR & tebakan akun di-mock seperti `test_ai_finance.py`).
"""
import pytest

from tests.test_ai_finance import USER, cid, db, run  # noqa: F401 — fixture `db` (COA, gl_mapping, outlet) dipakai ulang

NPWP_ENTITAS = "0012345678901000"          # 16 digit (format PMK 112/2022), bukan NPWP nyata
NPWP_VENDOR = "0098765432109000"


def _receipts(monkeypatch, by_att: dict):
    from services import ai_service
    from services.ai_finance import receipts

    async def fake_ocr(att, user):
        return by_att[att], f"hash-{att}"

    async def fake_cat(desc, amount=0, outlet_id=None, **_kw):
        return {"gl_id": cid("5303"), "source": "llm", "reason": "uji"}
    monkeypatch.setattr(receipts, "_ocr", fake_ocr)
    monkeypatch.setattr(ai_service, "categorize_expense", fake_cat)
    return receipts


async def _profile(db):
    """Non-PKP sejak 1 Jan 2026, PKP mulai 1 Des 2026 — lewat fungsi produsen Profil Pajak."""
    from services import tax_profile_service as tps
    await db.groups.insert_one({"id": "g1", "name": "PT Contoh Rasa", "deleted_at": None, "created_at": "2025-01-01"})
    await tps.save_version({"effective_from": "2026-01-01", "is_pkp": False, "npwp": NPWP_ENTITAS}, user=USER)
    await tps.save_version({"effective_from": "2026-12-01", "is_pkp": True, "npwp": NPWP_ENTITAS}, user=USER)


def _ocr(date, no):
    return {"vendor_name": f"CV Sumber Plastik {no}", "vendor_npwp": NPWP_VENDOR, "receipt_no": f"F-{no}",
            "receipt_date": date, "total": 111_000, "tax": 11_000, "items": [{"name": "Kantong plastik"}],
            "confidence_overall": 0.95}


def test_c_ppn_struk_non_pkp_masuk_beban_pkp_dikreditkan(db, monkeypatch):
    """L-48/L-13: tanggal struk saat entitas non-PKP → tanpa baris PPN Masukan, total ke beban; saat PKP → PPN Masukan."""
    receipts = _receipts(monkeypatch, {"a-nonpkp": _ocr("24/11/2026", 1), "a-pkp": _ocr("05/12/2026", 2)})

    async def go():
        await _profile(db)
        return await receipts.analyze(USER, ["a-nonpkp", "a-pkp"], payment="cash", outlet_id="o1")

    non_pkp, pkp = run(go())["items"]
    rows = lambda it: [(ln["coa_id"], ln["dr"], ln["cr"]) for ln in it["journal"]["lines"]]   # noqa: E731
    assert rows(non_pkp) == [(cid("5303"), 111_000.0, 0), (cid("1101"), 0, 111_000.0)]
    assert non_pkp["ppn_dikreditkan"] == 0 and non_pkp["ppn_ke_beban"] == 11_000
    assert non_pkp["status"] == "siap" and non_pkp["peringatan"] == []
    assert rows(pkp) == [(cid("5303"), 100_000.0, 0), (cid("1401"), 11_000.0, 0), (cid("1101"), 0, 111_000.0)]
    assert pkp["ppn_dikreditkan"] == 11_000 and pkp["ppn_ke_beban"] == 0


def test_c_non_pkp_kredit_paksa_diberi_peringatan_dan_jurnal_seimbang(db, monkeypatch):
    """L-48: `creditable_vat=True` dari pengguna pada entitas non-PKP tidak membuat PPN Masukan; diberi peringatan.
    Jurnal hasilnya terposting seimbang tanpa akun `input_vat`."""
    from services import finance_service
    receipts = _receipts(monkeypatch, {"a-1": _ocr("20/11/2026", 3)})

    async def go():
        await _profile(db)
        r = await receipts.analyze(USER, ["a-1"], payment="cash", outlet_id="o1", creditable_vat=True)
        await db.attachments.insert_one({"id": "a-1", "uploaded_by": USER["id"], "deleted_at": None, "filename": "s.jpg"})
        je = await finance_service.post_manual_journal(r["items"][0]["journal"], user=USER, sod_exempt="data uji")
        return r["items"][0], je

    item, je = run(go())
    assert item["status"] == "perlu_cek" and any("non-PKP" in w for w in item["peringatan"])
    assert cid("1401") not in [ln["coa_id"] for ln in je["lines"]]
    assert sum(ln.get("dr", 0) for ln in je["lines"]) == sum(ln.get("cr", 0) for ln in je["lines"]) == 111_000


def test_c_profil_belum_diatur_perilaku_lama(db, monkeypatch):
    """Profil Pajak belum diatur → perilaku lama: PPN struk ber-NPWP tetap PPN Masukan."""
    receipts = _receipts(monkeypatch, {"a-2": _ocr("20/11/2026", 4)})
    item = run(receipts.analyze(USER, ["a-2"], payment="cash", outlet_id="o1"))["items"][0]
    assert [ln["coa_id"] for ln in item["journal"]["lines"]] == [cid("5303"), cid("1401"), cid("1101")]
    assert item["ppn_dikreditkan"] == 11_000 and item["ppn_ke_beban"] == 0
