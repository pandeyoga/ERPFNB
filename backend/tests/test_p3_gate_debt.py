"""P3 / U2 — pelunasan utang gerbang audit G2, G5, G6 (audit data 2026-12-12; R1-08, L-36/R1-07, L-24/R1-03).

- G2 (R1-08): `services/ai_finance/recon.apply` dulu MENELAN galat posting jurnal (`except Exception` tanpa raise/log):
  bug/galat DB hanya menjadi teks "failed", jurnal yang gagal dibalik hanya tercatat di log, dan galat menyimpan aturan
  pembelajaran membuat baris yang SUDAH terposting dilaporkan gagal. Data dibuat lewat produsen asli (seed produksi,
  sesi rekonsiliasi dari baris mutasi, analisis rekon AI).
- G5 (L-36 / R1-07): index unik kunci bisnis koleksi legal hold menolak duplikat; data lama kembar dilaporkan
  (INDEX_FAILURES), tidak menggagalkan startup.
- G6 (L-24 / R1-03): nama koleksi `claim_transition` dinamis kini terselesaikan statis (peta konstanta) dan diperiksa
  terhadap pemilik / delegasi status di registri.
Offline (mongomock), tanpa jaringan.
"""
import asyncio
import importlib.util
import os
import uuid

import mongomock_motor
import pytest
from pymongo.errors import DuplicateKeyError

from core import collections as reg
from core import db as core_db
from tests.test_p1_status_claims import A, _base, _session


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()[f"p3gatedebt_{uuid.uuid4().hex[:6]}"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


# ───────────────────────────── G2: rekon AI tidak menelan galat posting jurnal ─────────────────────────────

async def _usulan(db, *, learned_rule: bool = False) -> dict:
    """Seed + sesi rekon 1 baris "BIAYA ADM BULANAN" → analisis deterministik menghasilkan usulan jurnal (opsional lewat
    aturan yang dipelajari `recon.save_rule`, sehingga `apply` memperbarui hitungan aturan itu)."""
    from services.ai_finance import recon
    ctx = await _base(db)
    if learned_rule:
        await recon.save_rule({"pattern": "biaya adm", "kind": "bank_fee"}, A)
    s = await _session(ctx, amount=-6_500)
    await db.bank_recon_sessions.update_one({"id": s["id"]}, {"$set": {"rows.0.description": "BIAYA ADM BULANAN"}})
    res = await recon.analyze(s["id"], A, use_ai=False)
    assert {r["row_id"]: r["status"] for r in res["rows"]}["r1"] == "usulan"
    return s


async def _live_recon_jes(db) -> list[dict]:
    jes = [j async for j in db.journal_entries.find({"description": {"$regex": "^Rekonsiliasi bank"},
                                                      "deleted_at": None})]
    return [j for j in jes if not j.get("reversed") and not j.get("reversal_of")]


def test_g2_galat_tak_terduga_diteruskan_dan_jurnal_dibalik(db, monkeypatch):
    """Bug/galat DB saat mencocokkan baris SETELAH jurnal terposting: dulu ditelan menjadi `failed` (tanpa log, 200).
    Sekarang galat diteruskan, jurnal penyesuaian dibalik (tidak yatim), klaim baris dilepas."""
    from services._bank_recon import session as recon_session
    from services.ai_finance import recon

    async def boom(*_a, **_k):
        raise RuntimeError("koneksi DB putus")

    async def go():
        s = await _usulan(db)
        monkeypatch.setattr(recon_session, "set_manual_match", boom)
        with pytest.raises(RuntimeError, match="koneksi DB putus"):
            await recon.apply(s["id"], A, row_ids=["r1"])
        return await _live_recon_jes(db), (await db.bank_recon_sessions.find_one({"id": s["id"]}))["rows"][0]

    live, row = run(go())
    assert live == [], "jurnal yang barisnya tidak tercocokkan harus dibalik"
    assert not row.get("matched") and not row.get("ai_apply_claim")


def test_g2_galat_domain_per_baris_dan_jurnal_yatim_dilaporkan(db, monkeypatch):
    """Galat domain (409/validasi) tetap gagal per baris (baris lain lanjut); bila pembalikan jurnal juga gagal, jurnal
    yatim dilaporkan di respons (`jurnal_yatim`), bukan hanya di log."""
    from core.exceptions import ConflictError
    from services._bank_recon import session as recon_session
    from services._finance import journals
    from services.ai_finance import recon

    async def conflict(*_a, **_k):
        raise ConflictError("baris sudah dicocokkan di sesi lain")

    async def cannot_reverse(*_a, **_k):
        raise RuntimeError("periode terkunci")

    async def go():
        s = await _usulan(db)
        monkeypatch.setattr(recon_session, "set_manual_match", conflict)
        monkeypatch.setattr(journals, "reverse_journal", cannot_reverse)
        out = await recon.apply(s["id"], A, row_ids=["r1"])
        return out, await _live_recon_jes(db)

    out, live = run(go())
    assert out["posted"] == [] and len(out["failed"]) == 1, out
    f = out["failed"][0]
    assert "sesi lain" in f["error"] and len(live) == 1 and f["jurnal_yatim"] in (live[0]["doc_no"], live[0]["id"])


def test_g2_gagal_simpan_aturan_tidak_menggagalkan_baris_terposting(db, monkeypatch):
    """Dulu galat menyimpan aturan pembelajaran (setelah jurnal & pencocokan sukses) membuat baris tercatat di `posted`
    DAN `failed`. Sekarang hanya di-log; baris tetap terposting & cocok."""
    from services.ai_finance import recon

    class _BrokenRules:
        async def update_one(self, *_a, **_k):
            raise RuntimeError("recon_rules tidak bisa ditulis")

    class _Db:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return _BrokenRules() if name == "recon_rules" else getattr(self._inner, name)

    async def go():
        s = await _usulan(db, learned_rule=True)
        an = await db.recon_analyses.find_one({"session_id": s["id"]})
        assert an["rows"][0]["rule"] == "biaya adm"
        real = recon.get_db
        monkeypatch.setattr(recon, "get_db", lambda: _Db(real()))
        out = await recon.apply(s["id"], A, row_ids=["r1"])
        return out, (await db.bank_recon_sessions.find_one({"id": s["id"]}))["rows"][0], await _live_recon_jes(db)

    out, row, live = run(go())
    assert len(out["posted"]) == 1 and out["failed"] == [], out
    assert row["matched"] and row["match_target_id"] == live[0]["id"]


def test_g2_gerbang_nol():
    gates = _gates()
    assert gates.g2() == []


# ───────────────────────────── G5: index unik kunci bisnis legal hold ─────────────────────────────

G5_INDEX = {  # koleksi → (kunci, contoh dokumen hidup)
    "inventory_cost_balances": (("outlet_id", "item_id"), {"outlet_id": "o-1", "item_id": "i-1"}),
    "petty_cash_balances": (("outlet_id",), {"outlet_id": "o-1"}),
    "withholding_transactions": (("source_type", "source_id"),
                                 {"source_type": "payment_request", "source_id": "pay-1", "deleted_at": None}),
    "asset_events": (("je_id",), {"je_id": "je-1"}),
    "ar_receipts": (("je_id",), {"je_id": "je-2"}),
    "fixed_assets": (("asset_code",), {"asset_code": "EQUI-0001", "deleted_at": None}),
}


def test_g5_index_unik_menolak_duplikat(db):
    async def go():
        await core_db.ensure_indexes()
        out = {}
        for coll, (_keys, doc) in G5_INDEX.items():
            await db[coll].insert_one({"id": str(uuid.uuid4()), **doc})
            try:
                await db[coll].insert_one({"id": str(uuid.uuid4()), **doc})
                out[coll] = "diterima"
            except DuplicateKeyError:
                out[coll] = "ditolak"
        return out, list(core_db.INDEX_FAILURES)

    out, failures = run(go())
    assert out == {c: "ditolak" for c in G5_INDEX}, out
    assert failures == []


def test_g5_parsial_hanya_dokumen_hidup(db):
    """Pemotongan sementara (provisional: `deleted_at` terisi) & aset yang dihapus tidak menghalangi dokumen hidup;
    dokumen lama tanpa kunci (je_id/asset_code kosong) tidak terkena."""
    async def go():
        await core_db.ensure_indexes()
        wh = {"source_type": "payment_request", "source_id": "pay-9"}
        await db.withholding_transactions.insert_one({"id": "w1", **wh, "deleted_at": "pending", "provisional": True})
        await db.withholding_transactions.insert_one({"id": "w2", **wh, "deleted_at": None})
        await db.fixed_assets.insert_one({"id": "a1", "asset_code": "X-1", "deleted_at": "2026-01-01"})
        await db.fixed_assets.insert_one({"id": "a2", "asset_code": "X-1", "deleted_at": None})
        for i in range(2):
            await db.asset_events.insert_one({"id": f"e{i}", "je_id": None})
            await db.ar_receipts.insert_one({"id": f"r{i}"})
        return await db.withholding_transactions.count_documents({}), await db.fixed_assets.count_documents({})

    assert run(go()) == (2, 2)


def test_g5_data_lama_kembar_dilaporkan_tidak_fatal(db):
    async def go():
        for i in range(2):
            await db.petty_cash_balances.insert_one({"_id": f"pcb:lama{i}", "id": f"pcb:lama{i}", "outlet_id": "o-lama"})
            await db.fixed_assets.insert_one({"id": f"fa{i}", "asset_code": "DUP-1", "deleted_at": None})
        await core_db.ensure_indexes()           # tidak raise
        return {(f["collection"], f["index"]) for f in core_db.INDEX_FAILURES}

    failed = run(go())
    assert ("petty_cash_balances", "pcb_outlet_unique") in failed
    assert ("fixed_assets", "fa_asset_code_unique") in failed


def test_g5_kunci_selalu_ditulis_produsen(db):
    """Index tidak dekoratif: produsen asli menulis kuncinya (saldo biaya & saldo kas kecil dibuat malas)."""
    from services import outlet_service
    from services._inventory import valuation

    async def go():
        await core_db.ensure_indexes()
        await valuation._ensure_balance(db, "o-1", "i-1")
        await outlet_service._ensure_pc_balance("o-1")
        return (await db.inventory_cost_balances.find_one({"id": valuation.balance_id("o-1", "i-1")}),
                await db.petty_cash_balances.find_one({"outlet_id": "o-1"}))

    bal, pcb = run(go())
    assert (bal["outlet_id"], bal["item_id"]) == ("o-1", "i-1") and pcb["outlet_id"] == "o-1"


def test_g5_gerbang_nol_dan_pengecualian_beralasan():
    gates = _gates()
    assert gates.g5() == []
    hold = set(getattr(reg, "LEGAL_HOLD", {}))
    for coll, why in gates.G5_TANPA_KUNCI_BISNIS.items():
        assert coll in hold, f"pengecualian G5 untuk koleksi bukan legal hold: {coll}"
        assert len(why) >= 40, f"alasan pengecualian G5 {coll} terlalu singkat"
    assert not set(G5_INDEX) & set(gates.G5_TANPA_KUNCI_BISNIS), "koleksi ber-index tidak boleh dikecualikan"


# ───────────────────────────── G6: nama koleksi dinamis terselesaikan ─────────────────────────────

def _gates():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts", "audit_data", "gates.py")
    spec = importlib.util.spec_from_file_location("audit_gates_p3_debt", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_g6_tanpa_klaim_dinamis_dan_delegasi_terdaftar():
    gates = _gates()
    out = gates.g6()
    assert not [x for x in out if "<dinamis>" in x], out
    for path, colls in reg.STATUS_DELEGATES.items():
        assert os.path.exists(os.path.join(os.path.dirname(core_db.__file__), "..", path)), path
        assert colls and all(reg.is_registered(c) for c in colls), (path, colls)


def test_g6_peta_konstanta_cocok_dengan_delegasi():
    """Delegasi registri = peta konstanta yang dipakai kode (tidak lebih luas)."""
    from routers._cms_advanced._common import CONTENT_COLLECTION_MAP
    from services import claim_sweeper
    from services._approval.constants import ENTITY_COLLECTIONS
    d = reg.STATUS_DELEGATES
    assert set(d["services/_approval/runtime.py"]) == set(ENTITY_COLLECTIONS.values())
    assert set(d["routers/_cms_advanced/workflow.py"]) == set(CONTENT_COLLECTION_MAP.values())
    assert set(d["services/claim_sweeper.py"]) == {s.coll for s in claim_sweeper.SPECS}


def test_g6_self_service_cancel_koleksi_tak_dikenal_ditolak(db):
    from core.exceptions import ValidationError
    from services import self_service as ss

    with pytest.raises(ValidationError):
        run(ss.cancel_my("journal_entries", "x", user=A))
