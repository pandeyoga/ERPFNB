"""P3 / F1 (ADR-0012, docs/money/RENCANA_INTEGER_SEN.md §3–§6): jurnal & aset tetap → integer sen.

- Golden: data dibuat lewat produsen asli (`_post_journal`, `post_manual_journal`, pembalik, jurnal berulang,
  `fixed_asset_service`), lalu semua pembaca `$sum` F1 (TB, P&L, rincian P&L, neraca, arus kas, profit walk, posisi
  kas, rekonsiliasi stok vs GL, pratinjau settlement PPN, register aset, kontrol GL) dibandingkan dengan sidik angka yang
  diambil dari kode SEBELUM konversi (commit A) — respons rupiah identik (angka dibulatkan ke sen untuk membuang derau
  float lama). Field `_sen`/`_money_v` tidak bocor ke respons API.
- Mesin migrasi `services/_money/migrate.py`: backfill idempoten + CAS, nilai tak terbaca → gagal (startup berhenti),
  cek Σ & JE seimbang, mode repair; cek invarian `money_mirror`.
Tanpa jaringan.
"""
import asyncio
import hashlib
import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import mongomock_motor
import pytest

from core import db as core_db

OWNER = {"id": "u-f1-owner", "email": "f1-owner@contoh.com", "full_name": "Pemilik F1", "outlet_ids": ["*"],
         "role_ids": ["r-f1-owner"], "permissions": ["*", "finance.sod.override"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_money_f1"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


# jam dibekukan: pembaca bertumpu pada hari ini (mtd/lmtd, jendela burn 30 hari) → sidik angka stabil di CI
FROZEN = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("Asia/Jakarta"))


@pytest.fixture()
def frozen(monkeypatch):
    from core import clock
    from services import cash_position_service

    class _Dt(datetime):
        @classmethod
        def now(cls, tz=None):
            return FROZEN.astimezone(tz) if tz else FROZEN.replace(tzinfo=None)

    monkeypatch.setattr(clock, "now_local", lambda: FROZEN.astimezone(clock.TZ))
    monkeypatch.setattr(cash_position_service, "datetime", _Dt)
    return FROZEN


def _dates() -> dict:
    from core.clock import today_local
    t = today_local()
    first = t.replace(day=1)
    prev_first = (first - timedelta(days=1)).replace(day=1)
    prev2_first = (prev_first - timedelta(days=1)).replace(day=1)
    return {"cur": first.isoformat(), "prev": prev_first.isoformat(), "prev2": prev2_first.isoformat(),
            "P": first.strftime("%Y-%m"), "Pp": prev_first.strftime("%Y-%m"), "Pp2": prev2_first.strftime("%Y-%m")}


async def _build(db) -> dict:
    """Buku kecil lewat produsen asli: penjualan ber-sen, jurnal manual + pembalik, jurnal berulang, aset tetap."""
    from seed import seed_production as sp
    from services import fixed_asset_service as fa, gl_mapping, recurring_journal_service as rj
    from services._finance.journals import post_manual_journal, reverse_journal
    from services._journal._common import _post_journal
    d = _dates()
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_one({"id": "r-f1-owner", "code": "F1_OWNER", "permissions": OWNER["permissions"],
                               "deleted_at": None})
    await db.users.insert_one({**OWNER, "status": "active", "is_active": True, "deleted_at": None})
    await db.brands.insert_one({"id": "b-1", "code": "BR1", "name": "Brand Satu", "deleted_at": None})
    await db.outlets.insert_many([{"id": f"o-{i}", "code": f"T{i}", "name": f"Toko {i}", "brand_id": "b-1",
                                   "active": True, "deleted_at": None} for i in (1, 2)])
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}

    sales = [("o-1", d["prev2"], 1_234_567.89, 0.11), ("o-2", d["prev"], 987_654.35, 0.11),
             ("o-1", d["cur"], 2_500_000.10, 0.11), ("o-2", d["cur"], 333_333.33, 0.0)]
    for i, (o, day, gross, vat) in enumerate(sales):
        net = round(gross / (1 + vat), 2)
        ppn = round(gross - net, 2)
        await _post_journal(entry_date=day, description=f"Penjualan {i}", source_type="sales", source_id=f"s-{i}",
                            user_id="sys", dim_outlet=o, dim_brand="b-1", lines=[
                                {"coa_id": coa["1101"], "dr": gross, "cr": 0},
                                {"coa_id": coa["4001"], "dr": 0, "cr": round(net * 0.6, 2)},
                                {"coa_id": coa["4002"], "dr": 0, "cr": round(net - round(net * 0.6, 2), 2)},
                                {"coa_id": coa["2110"], "dr": 0, "cr": ppn}])
        await _post_journal(entry_date=day, description=f"HPP {i}", source_type="cogs", source_id=f"c-{i}",
                            user_id="sys", dim_outlet=o, lines=[{"coa_id": coa["5001"], "dr": round(gross * 0.37, 2)},
                                                                {"coa_id": coa["1110"], "cr": round(gross * 0.37, 2)}])
    # baris float dengan residu ≤ ½ sen per baris (diserap baris terbesar sisi ringan)
    await _post_journal(entry_date=d["prev"], description="Residu", source_type="opex", source_id="r-1",
                        user_id="sys", dim_outlet="o-1", lines=[{"coa_id": coa["5302"], "dr": 100.004},
                                                               {"coa_id": coa["5303"], "dr": 50.004},
                                                               {"coa_id": coa["1110"], "cr": 150.01}])
    man = await post_manual_journal({"entry_date": d["prev"], "description": "Akrual listrik", "outlet_id": "o-2",
                                     "lines": [{"coa_id": coa["5302"], "dr": 1_750_000.55, "cr": 0, "dim_outlet": "o-2"},
                                               {"coa_id": coa["2150"], "dr": 0, "cr": 1_750_000.55}]},
                                    user=OWNER)
    await reverse_journal(man["id"], user=OWNER, reason="koreksi", entry_date=d["cur"])
    await post_manual_journal({"entry_date": d["cur"], "description": "Biaya perbaikan",
                               "lines": [{"coa_id": coa["5304"], "dr": 425_000.25, "cr": 0, "dim_outlet": "o-1"},
                                         {"coa_id": coa["1110"], "dr": 0, "cr": 425_000.25}]}, user=OWNER)
    tmpl = await rj.save_template({"name": "Sewa", "frequency": "monthly", "day": 1, "start_date": d["prev"],
                                   "lines": [{"coa_id": coa["5301"], "dr": 3_000_000.5, "cr": 0, "memo": "sewa"},
                                             {"coa_id": coa["1110"], "dr": 0, "cr": 3_000_000.5, "memo": ""}]},
                                  user=OWNER)
    await rj.run_due(today=d["cur"])
    a1 = await fa.create_asset({"name": "Oven", "category": "MACH", "purchase_date": d["prev2"],
                                "purchase_cost": 12_000_000, "useful_life_years": 5, "outlet_id": "o-1",
                                "acquisition_credit_id": coa["1110"]}, user_id=OWNER["id"])
    a2 = await fa.create_asset({"name": "Meja", "category": "FURN", "purchase_date": d["prev2"],
                                "purchase_cost": 6_000_000, "useful_life_years": 5, "outlet_id": "o-2",
                                "acquisition_credit_id": coa["1110"]}, user_id=OWNER["id"])
    for p in (d["Pp"], d["P"]):
        await fa.post_all_depreciation(p, user_id=OWNER["id"])
    await fa.dispose_asset(a2["id"], {"disposal_date": d["cur"], "disposal_proceeds": 5_500_000.75},
                           user_id=OWNER["id"])
    await fa.revalue_asset(a1["id"], {"revaluation_date": d["cur"], "new_fair_value": 13_000_000.4},
                           user_id=OWNER["id"])
    return {"coa": coa, "d": d, "a1": a1, "a2": a2, "tmpl": tmpl, "man": man}


_SKIP_KEYS = {"ms", "duration_ms", "generated_at", "as_of", "ran_at"}


def _numbers(x, out: list) -> list:
    if isinstance(x, bool) or x is None:
        return out
    if isinstance(x, (int, float)):
        out.append(round(float(x), 2) + 0.0)
    elif isinstance(x, dict):
        for k, v in x.items():
            if k not in _SKIP_KEYS:
                _numbers(v, out)
    elif isinstance(x, (list, tuple)):
        for v in x:
            _numbers(v, out)
    return out


def _fingerprint(x) -> str:
    nums = sorted(_numbers(x, []))
    return f"{len(nums)}:{round(sum(nums), 2)}:" + hashlib.sha256(json.dumps(nums).encode()).hexdigest()[:16]


async def _readers(ctx) -> dict:
    from services import balance_sheet_service, cash_position_service, cashflow_service, finance_service
    from services import fixed_asset_service as fa, profit_walk_service
    from services._finance.balances import gl_net, journal_total_by_source, unbalanced_journals
    from services._finance.reports import profit_loss_breakdown
    from services._period.tax_settlement import preview_tax_settlement
    from services.ai_finance import reconcile
    coa, d = ctx["coa"], ctx["d"]
    cash_ids = {coa["1101"], coa["1110"]}
    out = {
        "tb": await finance_service.trial_balance(period=d["P"]),
        "tb_prev": await finance_service.trial_balance(period=d["Pp"]),
        "pl": await finance_service.profit_loss(period=d["P"]),
        "pl_brand": await profit_loss_breakdown(period=d["Pp"], by="brand"),
        "pl_outlet": await profit_loss_breakdown(period=d["P"], by="outlet"),
        "bs": await balance_sheet_service.balance_sheet(),
        "cf": await cashflow_service.cashflow(period=d["P"]),
        "walk": await profit_walk_service.compute_profit_walk("mtd", "lmtd"),
        "cash_pos": await cash_position_service.compute_position(),
        "gl_src": await reconcile._gl_sources(cash_ids, "9999-12-31"),
        "gl_outlet": await reconcile._gl_by_outlet(cash_ids, "9999-12-31"),
        "vat": await preview_tax_settlement(d["Pp"]),
        "register": await fa.get_asset_register(),
        "dep_summary": await fa.depreciation_register_summary(),
        "gl_net": await gl_net(sorted(cash_ids)),
        "dep_total": await journal_total_by_source("fixed_asset_dep"),
        "unbalanced": await unbalanced_journals(),
    }
    return out


GOLDEN = {   # diambil dari kode SEBELUM konversi (commit A, jam beku) dengan P3_GOLDEN_PRINT=1
    "bs": "12:-18308868.63:64f7b59f6757d54b",
    "cash_pos": "17:4159166.67:d1d9445da8b50042",
    # M-032 (sengaja): kelompok menurut akun lawan (jurnal manual & perolehan aset keluar dari "Lainnya"), pindah dana
    # internal dikeluarkan; jumlah seluruh angka tetap. Dulu "60:15586222.06:b43ffef80555e559".
    "cf": "59:15586222.06:ecb05c5da524ff6a",
    "dep_summary": "4:600004.0:3f2ca19ca08ea085",
    "dep_total": "2:600004.0:398dcebfdf105b7c",
    # M-498 (sengaja): jurnal penyusutan/revaluasi/pelepasan membawa toko aset (dulu Pusat) → hanya pembagian per toko/
    # brand yang berubah (gl_outlet, pl_brand, pl_outlet); jumlah & totalnya tetap, pl/bs/tb tidak berubah.
    "gl_net": "1:-15740150.44:b1e3a685934059fd",
    "gl_outlet": "3:-15740150.44:ff2f78af9dde1f6c",
    "gl_src": "9:-15740150.44:e6ec45acc80b8813",
    "pl": "68:55411406.75:4f36f3a802d85e19",
    "pl_brand": "36:17218531.64:18e93a0d12805591",
    "pl_outlet": "52:25234684.26:3a77b12f26a4f1cc",
    "register": "8:31200002.4:9da67aa62fa913a5",
    "tb": "127:410090119.1:37f87e64cdd00721",
    "tb_prev": "106:239921266.22:51282b347145c0c1",
    "unbalanced": "3:22.0:1c1c149e4c31ab3c",
    "vat": "4:195751.44:b16397b26628addc",
    # Uji GKM-1 (sengaja): Profit Walk membaca fungsi Laba Rugi (tahap yang selalu 0 dibuang, pembanding rentang hari yang
    # sama, `delta` dari server); kesamaannya dengan P&L diuji di test_uat_q.py. Dulu "77:18560092.11:ca80a808fcf271b5".
    "walk": "66:24324900.54:061d348c9c13bca1",
}
# Perubahan SAH (M-023, dinyatakan, bukan drift): bulan berjalan dibandingkan dengan rentang hari yang sama, jadi kolom
# `prev_*` = 1–13 Nov (dulu November penuh, termasuk penyusutan akhir bulan) dan ada blok `compare`. Total periode ini
# tidak berubah (sidik `tb` & `pl_outlet` periode yang sama tetap).
_SESUDAH = {"pl": "78:64423734.35:9de59b3b13bd35b7",
            # M-030: toko yang punya jurnal HPP lain tetapi belum opname → dua margin dikosongkan (−31,0)
            "walk": "64:24324869.54:782d5f97c284a11d",
            # Keputusan pemilik 2026-12-25 (paket F): saldo kas = pembukuan, bukan angka ketikan, + ringkasan bank (M-005)
            "cash_pos": "34:-59374905.82:9bfeb64ff55730ba"}


async def _f1_consistent(db) -> None:
    """Semua dokumen F1 bertanda & sen = cermin (invarian `money_mirror`), tiap JE Σ dr_sen = Σ cr_sen = total_*_sen."""
    from services._money.migrate import mirror_report
    assert not any((await mirror_report()).values()), await mirror_report()
    async for je in db.journal_entries.find({}):
        dr, cr = (sum(ln[f"{s}_sen"] for ln in je["lines"]) for s in ("dr", "cr"))
        assert je["total_dr_sen"] == je["total_cr_sen"] == dr == cr and je["_money_v"] == 1, je.get("doc_no")


def test_f1_golden_readers_identical_after_conversion(db, frozen):
    """§6 F1: semua pembaca `$sum` kini atas `lines.*_sen` / `*_sen` aset → angka rupiah identik dengan kode lama."""
    async def go():
        ctx = await _build(db)
        got = {k: _fingerprint(v) for k, v in (await _readers(ctx)).items()}
        await _f1_consistent(db)
        residu = await db.journal_entries.find_one({"source_id": "r-1"})   # residu ½ sen/baris diserap baris terbesar
        assert [(ln["dr_sen"], ln["cr_sen"]) for ln in residu["lines"]] == [(10_001, 0), (5_000, 0), (0, 15_001)]
        return got

    got = run(go())
    if os.environ.get("P3_GOLDEN_PRINT"):
        print("GOLDEN = " + json.dumps(got, indent=1, sort_keys=True))
    assert got == {**GOLDEN, **_SESUDAH}


async def _coa(db) -> dict:
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    return {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}


def test_f1_post_journal_accepts_sen_lines_without_residue(db):
    """`_post_journal` menerima baris `dr_sen`/`cr_sen` (integer) — disimpan persis + cermin rupiah; semua baris sen →
    residu harus 0 (tidak diserap); float/teks di `_sen` ditolak. Respons tanpa field `_sen`."""
    from core.exceptions import ValidationError
    from services._journal._common import _post_journal

    async def go():
        coa = await _coa(db)
        kw = {"entry_date": _dates()["cur"], "description": "sen", "source_type": "opex", "user_id": "sys"}
        je = await _post_journal(**kw, source_id="sen-1", lines=[{"coa_id": coa["5302"], "dr_sen": 1_000_001},
                                                                {"coa_id": coa["1110"], "cr_sen": 1_000_001}])
        raw = await db.journal_entries.find_one({"id": je["id"]})
        assert [(ln["dr_sen"], ln["cr_sen"], ln["dr"]) for ln in raw["lines"]] == [(1_000_001, 0, 10_000.01),
                                                                                    (0, 1_000_001, 0.0)]
        assert raw["total_dr_sen"] == raw["total_cr_sen"] == 1_000_001 and raw["_money_v"] == 1
        assert je["total_dr"] == 10_000.01 and not any(k.endswith("_sen") for k in (*je, *je["lines"][0]))
        for bad in ([{"coa_id": coa["5302"], "dr_sen": 100}, {"coa_id": coa["1110"], "cr_sen": 99}],
                    [{"coa_id": coa["5302"], "dr_sen": 1.5}, {"coa_id": coa["1110"], "cr_sen": 1.5}]):
            with pytest.raises(ValidationError):
                await _post_journal(**kw, source_id=f"sen-bad-{len(str(bad))}", lines=bad)

    run(go())


def test_f1_straight_line_depreciation_total_is_exact(db):
    """Garis lurus lewat `split_even`: Rp 100 / 12 bulan → Σ 12 bulan = Rp 100,00 persis, nilai buku 0, jadwal = posting
    (dulu 12 × 8,33 = 99,96 lalu bulan ke-13 Rp 0,04)."""
    from services import fixed_asset_service as fa
    from services._finance.balances import journal_total_by_source

    async def go():
        await _coa(db)
        a = await fa.create_asset({"name": "Blender", "category": "MACH", "purchase_date": "2025-01-15",
                                   "purchase_cost": 100, "useful_life_years": 1}, user_id=OWNER["id"])
        sched = fa.build_depreciation_schedule(await fa.get_asset(a["id"]))
        assert len(sched) == 12 and sched[-1]["book_value"] == 0 and round(sum(r["dep_amount"] for r in sched), 2) == 100
        posted = [(await fa.post_depreciation(a["id"], f"2025-{m:02d}", user_id=OWNER["id"]))["dep_amount"]
                  for m in range(1, 13)]
        assert posted == [r["dep_amount"] for r in sched]
        doc = await db.fixed_assets.find_one({"id": a["id"]})
        assert (doc["accumulated_dep_sen"], doc["book_value_sen"], doc["status"]) == (10_000, 0, "fully_depreciated")
        assert await fa.post_depreciation(a["id"], "2026-01", user_id=OWNER["id"]) is None
        assert (await journal_total_by_source("fixed_asset_dep"))["amount"] == 100.0

    run(go())


def test_f1_gate_fixes_dual_writes_and_exact_messages(db):
    """Tindak lanjut gerbang G17/G18 (integrasi U2): `create_asset` menulis ganda SEMUA nilai uang (salvage ber-sen, tanpa
    `float()`), `_finish` hanya `$push` id entri penyusutan/event, `update_asset` mengabaikan field uang, dan pesan jurnal
    tidak seimbang + `rounding_adjustment` memakai konversi `core.money` (bukan `/ 100` manual)."""
    from core.exceptions import ValidationError
    from services import fixed_asset_service as fa
    from services._finance.journals import validate_manual_lines
    from services._journal._common import _post_journal
    from services._money.spec import MARK, MONEY_SPEC

    async def go():
        coa = await _coa(db)
        a = await fa.create_asset({"name": "Oven", "category": "MACH", "purchase_date": "2025-01-15",
                                   "purchase_cost": 1_200_000.25, "salvage_value": "100000.10", "useful_life_years": 1},
                                  user_id=OWNER["id"])
        raw = await db.fixed_assets.find_one({"id": a["id"]})
        sen = {f: raw[f + "_sen"] for f in MONEY_SPEC["fixed_assets"].scalars}
        assert sen == {"purchase_cost": 120_000_025, "current_cost": 120_000_025, "book_value": 120_000_025,
                       "salvage_value": 10_000_010, "accumulated_dep": 0}
        assert (raw["salvage_value"], raw["book_value"], raw[MARK]) == (100_000.10, 1_200_000.25,
                                                                         MONEY_SPEC["fixed_assets"].version)

        dep = await fa.post_depreciation(a["id"], "2025-01", user_id=OWNER["id"])
        await fa.revalue_asset(a["id"], {"revaluation_date": "2025-02-10", "new_fair_value": 1_000_000},
                               user_id=OWNER["id"])
        raw = await db.fixed_assets.find_one({"id": a["id"]})
        ev = await db.asset_events.find_one({"asset_id": a["id"], "event_type": "revaluation"})
        assert raw["dep_entries"] == [dep["id"]] and raw["events"] == [ev["id"]]
        assert (raw["book_value_sen"], raw["book_value"], raw["status"]) == (100_000_000, 1_000_000.0, "revalued")

        before = raw["updated_at"]
        await fa.update_asset(a["id"], {"name": "Oven Besar", "book_value": 1, "book_value_sen": 1}, user_id=OWNER["id"])
        raw = await db.fixed_assets.find_one({"id": a["id"]})
        assert (raw["name"], raw["book_value_sen"], raw["book_value"]) == ("Oven Besar", 100_000_000, 1_000_000.0)
        assert raw["updated_at"] >= before

        with pytest.raises(ValidationError) as e:
            await validate_manual_lines([{"coa_id": coa["5302"], "dr": 1_000.5}, {"coa_id": coa["1110"], "cr": 1_000.49}],
                                        user=OWNER)
        assert e.value.message == "Jurnal tidak seimbang: debit Rp 1.000,50, kredit Rp 1.000,49."
        kw = {"entry_date": _dates()["cur"], "description": "residu", "source_type": "opex", "user_id": "sys"}
        with pytest.raises(ValidationError) as e:
            await _post_journal(**kw, source_id="c-bad", lines=[{"coa_id": coa["5302"], "dr": 100},
                                                               {"coa_id": coa["1110"], "cr": 99}])
        assert e.value.message == "Journal tidak balance: Dr=100.00, Cr=99.00 (diff=1.00)"
        je = await _post_journal(**kw, source_id="c-res", lines=[{"coa_id": coa["5302"], "dr": 0.005},
                                                                {"coa_id": coa["5302"], "dr": 0.005},
                                                                {"coa_id": coa["1110"], "cr": 0.01}])
        cr = (await db.journal_entries.find_one({"id": je["id"]}))["lines"][-1]
        assert (cr["cr_sen"], cr["cr"], cr["rounding_adjustment"]) == (2, 0.02, 0.01)

    run(go())


async def call(app, method: str, path: str, body=None):
    from core.security import create_access_token
    h = {"Authorization": f"Bearer {create_access_token(OWNER['id'], {'email': OWNER['email'], 'tv': 0})}",
         "Idempotency-Key": f"f1-{path}-{len(str(body))}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        return await c.request(method, path, headers=h, json=body)


def test_f1_api_responses_stay_rupiah_without_sen_fields(db, app, frozen):
    """API tetap rupiah (bentuk sama), `*_sen`/`_money_v` tidak bocor (core/db.serialize) — jurnal, jurnal berulang,
    aset, jadwal, register; posting manual lewat HTTP."""
    async def go():
        ctx = await _build(db)
        res = await db.journal_entries.find_one({"source_id": "r-1"})
        aid = ctx["a1"]["id"]
        for path in ("/api/finance/journals", f"/api/finance/journals/{res['id']}", f"/api/finance/journals/{ctx['man']['id']}",
                     "/api/finance/recurring-journals", f"/api/finance/recurring-journals/{ctx['tmpl']['id']}",
                     "/api/assets", f"/api/assets/{aid}", f"/api/assets/{aid}/schedule", "/api/assets/register"):
            r = await call(app, "GET", path)
            assert r.status_code == 200, (path, r.text[:300])
            assert "_sen" not in r.text and "_money_v" not in r.text, path
        d = (await call(app, "GET", f"/api/finance/journals/{res['id']}")).json()["data"]
        assert [ln["dr"] for ln in d["lines"]] == [100.01, 50.0, 0.0] and d["total_dr"] == d["total_cr"] == 150.01
        r = await call(app, "POST", "/api/finance/journals/manual", {
            "entry_date": ctx["d"]["cur"], "description": "Lewat API",
            "lines": [{"coa_id": ctx["coa"]["5304"], "dr": 12_345.67, "cr": 0}, {"coa_id": ctx["coa"]["1110"], "dr": 0, "cr": 12_345.67}]})
        assert r.status_code == 200 and "_sen" not in r.text and r.json()["data"]["total_dr"] == 12_345.67, r.text[:300]
        raw = await db.journal_entries.find_one({"id": r.json()["data"]["id"]})
        assert raw["total_dr_sen"] == 1_234_567 and [ln["dr_sen"] for ln in raw["lines"]] == [1_234_567, 0]

    run(go())


def _legacy(x):
    """Bentuk dokumen sebelum F1: tanpa `*_sen` & tanda versi (rekursif)."""
    if isinstance(x, dict):
        return {k: _legacy(v) for k, v in x.items() if not (k.endswith("_sen") or k == "_money_v")}
    return [_legacy(v) for v in x] if isinstance(x, list) else x


def test_f1_migration_backfills_legacy_docs_exactly_and_idempotently(db, frozen):
    """§3: dokumen produsen yang dibuang `*_sen`-nya → `migrate_all()` (dipanggil server.lifespan) mengisi ulang PERSIS
    nilai yang ditulis produsen, cermin tidak diubah, float bergeser lama dibulatkan HALF_UP, pembaca = golden; jalan
    kedua tidak mengubah apa pun (ONCE + `_money_v`)."""
    from services._money.migrate import backfill, migrate_all
    from services._money.spec import MONEY_SPEC

    async def go():
        ctx = await _build(db)
        before = {}
        for coll in MONEY_SPEC:
            async for d in db[coll].find({}):
                before[(coll, d["_id"])] = d
                await db[coll].replace_one({"_id": d["_id"]}, _legacy(d))
        await db.journal_entries.insert_one({"id": "je-drift", "status": "posted", "deleted_at": "2020-02-01",
                                             "period": "2020-01", "total_dr": 0.1 + 0.2, "total_cr": 0.3, "lines": [
                                                 {"coa_id": ctx["coa"]["5302"], "dr": 0.1 + 0.2, "cr": 0},
                                                 {"coa_id": ctx["coa"]["1110"], "dr": 0, "cr": 0.3}]})
        out = await migrate_all()
        assert set(out) == set(MONEY_SPEC) and out["journal_entries"]["changed"] == 1 + sum(
            1 for c, _ in before if c == "journal_entries")
        for (coll, _id), d in before.items():
            assert await db[coll].find_one({"_id": _id}) == d, (coll, d.get("id"))
        drift = await db.journal_entries.find_one({"id": "je-drift"})
        assert [ln["dr_sen"] for ln in drift["lines"]] == [30, 0] and drift["lines"][0]["dr"] == 0.1 + 0.2
        await _f1_consistent(db)
        assert {k: _fingerprint(v) for k, v in (await _readers(ctx)).items()} == {**GOLDEN, **_SESUDAH}
        assert all(v is None for v in (await migrate_all()).values())          # ONCE: sudah diterapkan
        assert (await backfill("journal_entries", MONEY_SPEC["journal_entries"]))["changed"] == 0

    run(go())


def test_f1_migration_fails_closed_on_unreadable_or_unbalanced(db, monkeypatch):
    """Nilai tak terbaca TIDAK menjadi 0: migrasi gagal (startup berhenti), buku `schema_migrations` = failed, pesan tanpa
    nilai; JE lama tak seimbang dalam sen gagal kecuali dikecualikan eksplisit (`MONEY_SEN_ACCEPT_UNBALANCED_JE`)."""
    from services._money.migrate import MARK, MoneyMigrationError, backfill, migrate_all, preview
    from services._money.spec import MONEY_SPEC

    def je(i, dr, cr):
        return {"id": i, "status": "posted", "deleted_at": None, "total_dr": 100, "total_cr": 100,
                "lines": [{"coa_id": "a", "dr": dr, "cr": 0}, {"coa_id": "b", "dr": 0, "cr": cr}]}

    async def go():
        await db.journal_entries.insert_one(je("je-teks", "seratus ribu", 100))
        pre = (await preview())["journal_entries"]           # uji kering sebelum rilis: baca-saja
        assert (pre["unreadable"], pre["ids"]) == (1, ["je-teks (lines.dr)"]) and MARK not in await db.journal_entries.find_one({})
        with pytest.raises(MoneyMigrationError) as e:
            await migrate_all()
        assert "je-teks" in str(e.value) and "seratus" not in str(e.value) and "unreadable=1" in str(e.value)
        doc = await db.journal_entries.find_one({"id": "je-teks"})
        assert MARK not in doc and "cr_sen" not in doc["lines"][1]
        led = await db.schema_migrations.find_one({"_id": "money_sen.journal_entries"})
        assert led["status"] == "failed" and "je-teks" in led["last_error"]
        await db.journal_entries.update_one({"id": "je-teks"}, {"$set": {"lines.0.dr": 100}})
        await migrate_all()                                                  # data diperbaiki → jalan ulang berhasil
        assert (await db.schema_migrations.find_one({"_id": "money_sen.journal_entries"}))["status"] == "applied"

        await db.journal_entries.insert_one(je("je-miring", 100, 99.99))
        with pytest.raises(MoneyMigrationError, match="unbalanced=1"):
            await backfill("journal_entries", MONEY_SPEC["journal_entries"])
        monkeypatch.setenv("MONEY_SEN_ACCEPT_UNBALANCED_JE", "je-lain, je-miring")
        r = await backfill("journal_entries", MONEY_SPEC["journal_entries"])
        assert r["unbalanced_accepted"] == ["je-miring"] and not r["unbalanced"]

    run(go())


def test_f1_migration_cas_retries_changed_docs_and_repair_mode(db, monkeypatch):
    """CAS `_money_v`: dokumen yang berubah sejak dibaca dilewati lalu dicoba ulang (nilai baru dipakai); migrasi ∥
    penyusutan aset tetap konsisten; mode repair memperbaiki `*_sen` ≠ cermin (setelah rollback) — terdeteksi invarian
    `money_mirror`."""
    from services import data_invariants, fixed_asset_service as fa
    from services._money import migrate
    from services._money.spec import MONEY_SPEC
    from tests.race import race, yield_db_ops

    async def go():
        await _coa(db)
        a = await fa.create_asset({"name": "Kompor", "category": "MACH", "purchase_date": "2025-01-01",
                                   "purchase_cost": 1_200, "useful_life_years": 1}, user_id=OWNER["id"])
        await db.fixed_assets.replace_one({"id": a["id"]}, _legacy(await db.fixed_assets.find_one({"id": a["id"]})))
        real, calls = migrate.converted, []

        def flaky(doc, spec):          # baca pertama: dokumen "berubah" sebelum update bersyarat → CAS tidak cocok
            out = real(doc, spec)
            calls.append(doc.get("id"))
            if len(calls) == 1:
                doc["book_value"] = -1
            return out
        monkeypatch.setattr(migrate, "converted", flaky)
        r = await migrate.backfill("fixed_assets", MONEY_SPEC["fixed_assets"])
        assert calls.count(a["id"]) >= 2 and r["changed"] == 1
        monkeypatch.setattr(migrate, "converted", real)

        await db.fixed_assets.replace_one({"id": a["id"]}, _legacy(await db.fixed_assets.find_one({"id": a["id"]})))
        yield_db_ops(monkeypatch)
        ok, errs = await race(migrate.backfill("fixed_assets", MONEY_SPEC["fixed_assets"]),
                              fa.post_depreciation(a["id"], "2025-01", user_id=OWNER["id"]))
        assert not errs, errs
        doc = await db.fixed_assets.find_one({"id": a["id"]})
        assert (doc["accumulated_dep_sen"], doc["accumulated_dep"], doc["book_value_sen"]) == (10_000, 100.0, 110_000)
        assert not (await migrate.mirror_report())["fixed_assets"]

        # rollback ke kode lama menulis cermin saja → invarian gagal → repair menghitung ulang dari cermin
        await db.fixed_assets.update_one({"id": a["id"]}, {"$set": {"book_value": 1_000.0}})
        inv = {c["id"]: c for c in (await data_invariants.run_invariants(trigger="manual", alert=False))["checks"]}
        assert inv["money_mirror"]["status"] == "fail" and a["id"] in inv["money_mirror"]["detail"]
        r = await migrate.backfill("fixed_assets", MONEY_SPEC["fixed_assets"], repair=True)
        assert r["changed"] == 1 and (await db.fixed_assets.find_one({"id": a["id"]}))["book_value_sen"] == 100_000
        inv = {c["id"]: c for c in (await data_invariants.run_invariants(trigger="manual", alert=False))["checks"]}
        assert inv["money_mirror"]["status"] == "ok", inv["money_mirror"]

    run(go())


def test_f1_repair_env_and_cli_after_rollback_fail_closed(db, monkeypatch, capsys):
    """RENCANA §5 tanpa ubah kode: rollback → kode lama menulis JE tanpa `*_sen`/`_money_v` dan mengubah cermin JE/aset
    tanpa `_sen` → boot ulang tanpa env: `money_sen.*` (ONCE) sudah applied → pembaca `$sum lines.dr_sen` salah dan
    `money_mirror` gagal. Env `MONEY_SEN_REPAIR=1` → boot memperbaiki semua sebelum melayani (dicatat
    `money_sen.repair.<koleksi>`); CLI `--repair` sama; nilai tak terbaca → tetap gagal-tertutup."""
    from core import db as cdb
    from services import data_invariants, fixed_asset_service as fa
    from services._finance.balances import journal_total_by_source
    from services._journal._common import _post_journal
    from services._money import migrate
    from services._money.spec import MARK

    async def mirror():
        return {c["id"]: c for c in (await data_invariants.run_invariants(trigger="manual", alert=False))["checks"]
                }["money_mirror"]

    async def _noop():
        return None
    monkeypatch.setattr(cdb, "init_db", _noop)          # CLI memakai DB tes (mongomock), bukan koneksi baru
    monkeypatch.setattr(cdb, "close_db", _noop)
    monkeypatch.delenv(migrate.REPAIR_ENV, raising=False)

    async def go():
        coa = await _coa(db)
        kw = {"entry_date": _dates()["cur"], "description": "rollback", "source_type": "opex", "user_id": "sys"}
        j1, j2 = [await _post_journal(**kw, source_id=f"rb-{n}", lines=[{"coa_id": coa["5302"], "dr": n * 1_000},
                                                                       {"coa_id": coa["1110"], "cr": n * 1_000}])
                  for n in (1, 2)]
        a = await fa.create_asset({"name": "Freezer", "category": "MACH", "purchase_date": "2025-01-01",
                                   "purchase_cost": 1_200, "useful_life_years": 1}, user_id=OWNER["id"])
        assert "repair" not in await migrate.migrate_all()                       # rilis F1: ONCE applied
        assert (await journal_total_by_source("opex"))["amount"] == 3_000.0
        # tulisan versi lama: JE tanpa *_sen/_money_v; JE & aset bertanda: cermin diubah, *_sen basi
        await db.journal_entries.replace_one({"id": j1["id"]}, _legacy(await db.journal_entries.find_one({"id": j1["id"]})))
        await db.journal_entries.update_one({"id": j2["id"]}, {"$set": {"lines.0.dr": 2_500.0, "lines.1.cr": 2_500.0,
                                                                       "total_dr": 2_500.0, "total_cr": 2_500.0}})
        await db.fixed_assets.update_one({"id": a["id"]}, {"$set": {"book_value": 1_000.0}})

        out = await migrate.migrate_all()                                         # boot tanpa env: tidak berubah
        assert "repair" not in out and all(v is None for v in out.values())
        assert (await journal_total_by_source("opex"))["amount"] == 2_000.0     # seharusnya 3.500
        inv = await mirror()
        assert inv["status"] == "fail" and j1["id"] in inv["detail"] and a["id"] in inv["detail"]
        rep = await migrate.mirror_report()
        assert ({k: rep["journal_entries"][k] for k in ("unmarked", "mismatch")}, rep["fixed_assets"]["mismatch"]) == (
            {"unmarked": 1, "mismatch": 1}, 1)
        assert "MONEY_SEN_REPAIR=1" in inv["detail"] and "--repair" in inv["detail"]

        monkeypatch.setenv(migrate.REPAIR_ENV, "1")                               # boot dengan env
        out = await migrate.migrate_all()
        assert (out["repair"]["journal_entries"]["changed"], out["repair"]["fixed_assets"]["changed"]) == (2, 1)
        assert (await journal_total_by_source("opex"))["amount"] == 3_500.0
        d1 = await db.journal_entries.find_one({"id": j1["id"]})
        assert ([ln["dr_sen"] for ln in d1["lines"]], d1["total_dr_sen"], d1[MARK]) == ([100_000, 0], 100_000, 1)
        assert (await db.fixed_assets.find_one({"id": a["id"]}))["book_value_sen"] == 100_000
        assert (await mirror())["status"] == "ok"
        led = await db.schema_migrations.find_one({"_id": "money_sen.repair.journal_entries"})
        assert (led["status"], led["mode"], led["last_changed"], led["history"][-1]["changed"]) == (
            "applied", "every_boot", 2, 2)
        assert (await migrate.migrate_all())["repair"]["journal_entries"]["changed"] == 0     # idempoten

        monkeypatch.delenv(migrate.REPAIR_ENV)                                    # CLI saat backend berhenti
        await db.fixed_assets.update_one({"id": a["id"]}, {"$set": {"book_value": 900.0}})
        return a

    a = run(go())
    capsys.readouterr()
    assert migrate.cli(["--repair"]) == 0
    assert '"changed": 1' in capsys.readouterr().out
    assert run(db.fixed_assets.find_one({"id": a["id"]}))["book_value_sen"] == 90_000
    assert migrate.cli(["--check"]) == 0 and migrate.cli(["--perbaiki"]) == 2

    run(db.fixed_assets.update_one({"id": a["id"]}, {"$set": {"book_value": "rusak"}}))   # tak terbaca → gagal
    assert migrate.cli(["--repair"]) == 1
    err = capsys.readouterr().err
    assert a["id"] in err and "rusak" not in err
    monkeypatch.setenv(migrate.REPAIR_ENV, "1")
    with pytest.raises(migrate.MoneyMigrationError, match="mismatch=1"):
        run(migrate.migrate_all())
    assert run(db.schema_migrations.find_one({"_id": "money_sen.repair.fixed_assets"}))["status"] == "failed"


def test_f1_migration_runs_at_boot_before_serving_without_try():
    """server.lifespan memanggil `migrate_all` sebelum melayani dan TIDAK membungkusnya try/except: gagal → server tidak
    start (ADR-0012 §3)."""
    import ast
    import inspect

    import server
    tree = ast.parse(inspect.getsource(server))
    life = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "lifespan")
    parents = {c: p for p in ast.walk(life) for c in ast.iter_child_nodes(p)}
    call = next(n for n in ast.walk(life) if isinstance(n, ast.Await) and isinstance(n.value, ast.Call)
                and getattr(n.value.func, "id", "") == "_money_sen")
    node = call
    while node in parents:
        node = parents[node]
        assert not isinstance(node, ast.Try), "migrasi uang tidak boleh dibungkus try/except"
    first_yield = min(n.lineno for n in ast.walk(life) if isinstance(n, ast.Yield))
    assert call.lineno < first_yield


def test_single_boot_upgrades_pre_sen_data_through_every_earlier_migration(db, monkeypatch):
    """Upgrade langsung / pulih backup pra-sen: `server.lifespan` ASLI (dihentikan tepat sesudah `migrate_all`) atas data
    lama tanpa `*_sen` yang mengenai setiap migrasi boot penulis koleksi MONEY_SPEC SEBELUM backfill. Dulu
    `withholding_rate_units` menulis ulang larik `items` tanpa `amount_sen` → MoneyMirrorError ditelan lifespan: tarif
    template 0,02 tetap (terbaca 0,02 %) dan PAY Rp 1.000.000 tetap dipotong 500.000 sampai boot kedua."""
    import logging

    import server
    from services._money import migrate

    class _Stop(Exception):
        pass

    errors: list = []

    class _Errors(logging.Handler):            # logger "aurora" tidak diteruskan ke root (caplog tidak melihatnya)
        def emit(self, r):
            errors.append((r.getMessage(), str(r.exc_info and r.exc_info[1])))

    handler = _Errors(level=logging.ERROR)
    real = migrate.migrate_all

    async def migrate_then_stop():
        await real()
        raise _Stop

    async def fake_init_db():
        await core_db.ensure_indexes()

    monkeypatch.setattr(server, "init_db", fake_init_db)
    monkeypatch.setattr(server, "get_db_sink", lambda: None)
    monkeypatch.setattr(migrate, "migrate_all", migrate_then_stop)

    async def boot():
        with pytest.raises(_Stop):
            async with server.lifespan(server.app):
                raise AssertionError("tidak boleh sampai melayani")

    async def go():
        live = {"deleted_at": None}
        await db.chart_of_accounts.insert_many([
            {"id": "c1", "code": "5304", "name": "Sewa", "type": "expense", "normal_balance": "Dr", "is_postable": True, **live},
            {"id": "c2", "code": "1110", "name": "Kas", "type": "asset", "normal_balance": "Dr", "is_postable": True, **live}])
        await db.payment_run_templates.insert_one({"id": "t1", "name": "Sewa", "total_amount": 3_500_000.0, **live, "items": [
            {"payee_type": "vendor", "payee_id": "v", "amount": 1_000_000.0, "wh_type": "pph23", "wh_rate": 0.02},
            {"payee_type": "vendor", "payee_id": "v", "amount": 2_000_000.5, "wh_type": "pph42", "wh_rate": 0.5},
            {"payee_type": "other", "payee_name": "PLN", "amount": 499_999.5, "wh_type": None, "wh_rate": 0}]})
        await db.payment_requests.insert_many([
            {"id": "p1", "doc_no": "PAY-1", "status": "draft", **live, "template_id": "t1", "wh_type": "pph23",
             "gl_debit_id": "c1", "amount": 1_000_000.0, "wh_rate": 0.5, "wh_amount": 500_000.0,
             "created_at": "2026-11-01 08:00:00", "request_date": "2026-11-01T08:00:00"},
            {"id": "p2", "doc_no": "PAY-2", "status": "draft", **live, "gl_debit_id": "c1", "amount": 75_000.25},
            {"id": "p3", "doc_no": "PR-W1", "status": "submitted", **live, "period_week": "2026-W01", "items": []}])
        await db.employees.insert_one({"id": "e1", "full_name": "Ani", "email": "Ani@Contoh.com",
                                       "basic_salary": 4_250_000.75, **live})
        await db.reservations.insert_many([
            {"id": "r1", "guest_name": "Budi", "date": "2026-11-02", "time": "19:00", "status": "pending", **live},
            {"id": "r2", "customer_name": "Cici", "deposit_amount": 250_000.0, "deposit_status": "paid",
             "status": "confirmed", **live}])
        await db.customers.insert_one({"id": "m1", "name": "Dedi", "phone": "081200000001", "total_spend": 88_000.5,
                                       "created_at": "2026-11-01T00:00:00"})
        await db.inventory_movements.insert_many([
            {"id": "mv1", "outlet_id": "o-1", "item_id": "i-1", "movement_type": "purchase_receive", "qty": 10,
             "unit_cost": 1_000.5, "total_value": 10_005.0, "movement_date": "2026-11-01", **live},
            {"id": "mv2", "outlet_id": "o-1", "item_id": "i-1", "movement_type": "wastage", "qty": -2,
             "unit_cost": 1_000.5, "movement_date": "2026-11-02", **live}])
        await db.inventory_cost_balances.insert_one({"id": "o-9:i-9", "outlet_id": "o-9", "item_id": "i-9", "qty": 1,
                                                     "value": 5_000.0, "avg_cost": 5_000.0, "version": 1})
        await db.transfers.insert_one({"id": "tr1", "doc_no": "TRF-1", "status": "sent", "total_value": 1_234.5,
                                       "lines": [{"item_id": "i-1", "qty": 1, "total_cost": 1_234.5}], **live})
        await db.journal_entries.insert_one({"id": "je1", "je_number": "JE-1", "status": "posted", **live,
            "entry_date": "2026-11-03", "period": "2026-11", "total_dr": 10.5, "total_cr": 10.5,
            "created_at": "2026-11-03 01:00:00", "lines": [
                {"coa_id": "c1", "dr": 10.5, "cr": 0, "dim_outlet": "o-1"}, {"coa_id": "c2", "dr": 0, "cr": 10.5}]})
        for coll, dfield in (("daily_sales", "sales_date"), ("petty_cash_transactions", "txn_date")):
            await db[coll].insert_one({"id": f"{coll}-1", "outlet_id": "o-1", "status": "submitted", dfield: "2026-11-04T10:00:00",
                                       "grand_total": 9_999.5, "amount": 9_999.5, "created_at": "2026-11-04 03:00:00", **live})
        await db.goods_receipts.insert_one({"id": "g1", "vendor_id": "v", "invoice_no": "INV 001", "status": "posted",
                                            "grand_total": 1_500.5, "lines": [], **live})
        await db.ap_ledgers.insert_one({"id": "ap1", "vendor_id": "v", "invoice_no": "INV 001", "status": "open",
                                        "amount": 1_500.5, "balance": 1_500.5, **live})
        await db.ar_invoices.insert_one({"id": "ar1", "invoice_no": "AR 001", "status": "sent", "total_amount": 700.5,
                                         "outstanding": 700.5, "invoice_date": "2026-11-05T00:00:00", "lines": [], **live})

        logging.getLogger("aurora").addHandler(handler)
        try:
            await boot()
        finally:
            logging.getLogger("aurora").removeHandler(handler)
        bad = [e for e in errors if "migration_failed" in e[0] or "MONEY_MIRROR" in e[0]]
        assert not bad, bad                   # galat migrasi ditelan lifespan: hanya terlihat di log

        t = await db.payment_run_templates.find_one({"id": "t1"})
        assert [(i["wh_rate"], i["wh_rate_unit"], i["amount"], i["amount_sen"]) for i in t["items"]] == [
            (2.0, "percent", 1_000_000.0, 100_000_000), (0.5, "percent", 2_000_000.5, 200_000_050),
            (0, "percent", 499_999.5, 49_999_950)]
        p1 = await db.payment_requests.find_one({"id": "p1"})
        assert (p1["wh_rate"], p1["wh_amount"], p1["wh_amount_sen"], p1["wh_amount_legacy"]) == (0.005, 5_000.0, 500_000, 500_000.0)
        p2, p3 = [await db.payment_requests.find_one({"id": i}) for i in ("p2", "p3")]
        assert (p2["kind"], p2["wh_amount_sen"], p2["amount_sen"]) == ("payment", 0, 7_500_025)
        assert p3["kind"] == "legacy_weekly_pr"
        sm = await db.salary_masters.find_one({"employee_id": "e1"})
        assert sm["basic_salary_sen"] == 425_000_075 and "basic_salary" not in await db.employees.find_one({"id": "e1"})
        r1, r2 = [await db.reservations.find_one({"id": i}) for i in ("r1", "r2")]
        assert (r1["customer_name"], r1["deposit_amount_sen"], r2["deposit_amount_sen"]) == ("Budi", 0, 25_000_000)
        mv = {m["id"]: m async for m in db.inventory_movements.find({})}
        assert (mv["mv1"]["total_cost_sen"], mv["mv2"]["total_cost_sen"], mv["mv2"]["movement_type"]) == (
            1_000_500, -200_100, "adjustment")
        assert (await db.transfers.find_one({"id": "tr1"}))["status"] == "in_transit"
        je = await db.journal_entries.find_one({"id": "je1"})
        assert [ln.get("coa_code") for ln in je["lines"]] == ["5304", "1110"] and je["lines"][0]["dr_sen"] == 1_050
        assert (await db.daily_sales.find_one({}))["sales_date"] == "2026-11-04"
        assert not any((await migrate.mirror_report()).values())

        # boot kedua: tidak ada yang tersisa untuk diperbaiki
        snap = {c: await db[c].find({}).to_list(None) for c in ("payment_run_templates", "payment_requests",
                                                                "reservations", "inventory_movements", "salary_masters")}
        await boot()
        for c, docs in snap.items():
            assert await db[c].find({}).to_list(None) == docs, c

    run(go())
