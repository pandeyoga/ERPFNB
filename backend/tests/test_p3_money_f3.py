"""P3 / F3 bagian B (ADR-0012, docs/money/RENCANA_INTEGER_SEN.md §6 F3): kas/bank, kas kecil & penjualan harian → sen.

- Golden: data lewat produsen asli (Daily Sales draft → submit → validasi, kas kecil + approve, urgent purchase PETTY,
  voucher & pemindahan dana, rekening posisi kas, sesi rekon bank + commit, tutup harian, insentif & service charge)
  lalu semua pembaca `$sum` F3 (beranda Finance, KPI/tren/heatmap eksekutif, briefing, digest pemilik, laporan
  terjadwal, Excel performa toko, insentif, service charge, saldo kas kecil, posisi kas, drill-down toko) dibandingkan
  dengan sidik angka dari kode SEBELUM konversi (commit F3-A) — rupiah identik. `_sen`/`_money_v` tidak bocor ke API.
- Migrasi: dokumen lama tanpa `_sen` → `migrate_all()` mengisi persis; angka-teks lama B-11 ("250000") terbaca, teks
  bukan angka → migrasi gagal dengan id saja (dilaporkan, tidak dijadikan 0 / dibuang).
- Kas kecil: saldo `$inc` → `money.inc_pipeline` + `sen_ready`, syarat saldo cukup dalam sen (toleransi 0);
  submit Daily Sales: pembayaran harus = grand total persis (dulu toleransi Rp 1).
Tanpa jaringan (mongomock).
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
from tests.test_p2_finance_controls import A, B, _base, _je, _stmt

FROZEN = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("Asia/Jakarta"))


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_money_f3"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


async def _get(app, path: str, user=A):
    from core.security import create_access_token
    h = {"Authorization": f"Bearer {create_access_token(user['id'], {'email': user['email'], 'tv': 0})}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        return await c.get(path, headers=h)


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


def _d(days: int) -> str:
    return (FROZEN.date() - timedelta(days=days)).isoformat()


async def _pm(db, code: str) -> str:
    return (await db.payment_methods.find_one({"code": code}))["id"]


async def _sales(db, outlet: str, day: str, buckets, pays, *, sc=0, tax=0, validate=True, text=False) -> dict:
    """Daily Sales lewat produsen asli; `text=True` = angka-teks seperti form lama (B-11)."""
    from services import outlet_service as os_

    def v(x):
        return str(x) if text else x
    ds = await os_.upsert_daily_sales_draft({
        "outlet_id": outlet, "sales_date": day, "transaction_count": 7, "service_charge": v(sc), "tax_amount": v(tax),
        "channels": [{"channel": "dine_in", "gross": v(sum(buckets) + 1_000), "discount": v(1_000), "net": v(sum(buckets))}],
        "revenue_buckets": [{"bucket": b, "amount": v(a)} for b, a in zip(("food", "beverage", "other"), buckets)],
        "payment_breakdown": [{"payment_method_id": await _pm(db, c), "amount": v(a)} for c, a in pays]}, user=A)
    if validate:
        await os_.submit_daily_sales(ds["id"], user=A)
        ds = await os_.validate_daily_sales(ds["id"], user=B)
    return ds


async def _recipient(db) -> None:
    """Penerima insentif (M-365: skema tanpa penerima ditolak); di toko lain agar service charge o-1 tetap seperti semula."""
    await db.employees.insert_one({"id": "e-ins", "full_name": "Penerima", "outlet_id": "o-2", "status": "active",
                                   "deleted_at": None})


async def _build(db) -> dict:
    from services import cash_bank_service as cb, cash_position_service as cps, outlet_service as os_
    from services import daily_close_service as dcs
    from services._bank_recon.session import commit_session, set_manual_match
    from services._hr import incentive, service_charge
    ctx = await _base(db)
    await db.outlets.insert_one({"id": "o-2", "code": "T2", "name": "Toko Dua", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    await db.brands.insert_one({"id": "b-1", "code": "B1", "name": "Brand Satu", "deleted_at": None})
    exp = ctx["coa"]["5101"]
    # penjualan harian: kemarin (2 toko), minggu lalu, awal bulan, bulan lalu, hari ini (draft), satu angka-teks lama
    await _sales(db, "o-1", _d(1), (1_234_567.89, 345_678.11, 0.5), [("CASH", 1_000_000), ("QRIS", 655_246.5)],
                 sc=75_000)
    await _sales(db, "o-2", _d(1), (999_999.99, 0.01, 0), [("CASH", 1_100_000)], sc=50_000, tax=50_000)
    await _sales(db, "o-1", _d(8), (2_000_000.33, 0, 0), [("CARD", 2_000_000.33)])
    await _sales(db, "o-1", _d(12), (777_777.77, 22_222.23, 0), [("CASH", 800_000)], text=True)
    await _sales(db, "o-1", _d(31), (1_500_000.05, 0, 0), [("CASH", 1_500_000.05)])
    await _sales(db, "o-2", _d(0), (123_456.78, 0, 0), [("CASH", 123_456.78)], validate=False)
    # kas kecil: isi ulang (approve), belanja, urgent purchase dibayar kas kecil
    top = await os_.add_petty_cash({"outlet_id": "o-1", "type": "replenish", "amount": 2_000_000.1,
                                    "txn_date": _d(2), "description": "Isi ulang"}, user=A)
    await os_.approve_petty_cash(top["id"], user=B)
    await os_.add_petty_cash({"outlet_id": "o-1", "type": "purchase", "amount": 125_000.55, "txn_date": _d(2),
                              "description": "Gas", "category_id": "bahan"}, user=A)
    adj = await os_.add_petty_cash({"outlet_id": "o-1", "type": "adjustment", "direction": "out", "amount": 10_000.02,
                                    "txn_date": _d(2), "description": "Selisih"}, user=A)
    await os_.approve_petty_cash(adj["id"], user=B)
    up = await os_.create_urgent_purchase({"outlet_id": "o-1", "purchase_date": _d(2), "payment_method_id":
                                           await _pm(db, "PETTY"), "items": [
                                               {"name": "Es batu", "qty": 3, "price": 15_000.15, "total": 45_000.45,
                                                "gl_account_id": exp}]}, user=A)
    await os_.approve_urgent_purchase(up["id"], user=B)
    # voucher & pemindahan dana
    v = await cb.create_voucher({"direction": "out", "account_id": ctx["kas"]["id"], "date": _d(3), "description": "ATK",
                                 "lines": [{"coa_id": exp, "amount": 150_000.25}, {"coa_id": exp, "amount": 0.5}]},
                                user=A)
    await cb.approve_voucher(v["id"], user=B)
    t = await cb.create_transfer({"from_account_id": ctx["bank"]["id"], "to_account_id": ctx["kas"]["id"],
                                  "amount": 5_000_000.5, "fee": 6_500, "date": _d(3)}, user=A)
    await cb.approve_transfer(t["id"], user=B)
    # posisi kas
    acc = await cps.create_account({"code": "KAS-PUSAT", "name": "Kas Pusat", "type": "petty_cash", "outlet_id": "o-1",
                                    "current_balance": 10_000_000.25, "opening_balance": 9_000_000.75}, user=A)
    await cps.update_balance(acc["id"], 12_345_678.91, user=A)
    # rekon bank + commit
    je = await _je(ctx, 250_000.4)
    s = await _stmt(ctx, [("TRF KELUAR SERVIS", -250_000.4), ("SETOR TUNAI", 1_000_000.6)])
    await set_manual_match(s["id"], "r1", "journal_entry", je["id"], user=A)
    await commit_session(s["id"], user=A, reason="Setoran tunai menunggu slip")   # M-486: sisa baris wajib beralasan
    # tutup harian kemarin (slip setoran = lampiran yang diunggah hari ini)
    await db.attachments.insert_one({"id": "att-1", "filename": "slip.jpg", "created_at": FROZEN.isoformat(),
                                     "deleted_at": None})
    from services import cash_count_service                                        # M-228: laci dihitung sebelum hari ditutup
    await cash_count_service.save("o-1", _d(1), [{"counted_cash": 950_000.5, "opening_float": 0.25}], reason="Kembalian", user=A)
    close = await dcs.submit(outlet_id="o-1", date_str=_d(1), deposit_slip_attachment_id="att-1", notes=None, user=A)
    # insentif & service charge (pembaca $sum)
    await _recipient(db)
    sch = await incentive.create_scheme({"code": "INS1", "name": "Insentif", "scope_type": "outlet", "scope_id": "o-1",
                                         "rule_type": "pct_of_sales", "rule_data": {"pct": 0.015}, "employee_ids": ["e-ins"]},
                                        user=B)
    period = FROZEN.strftime("%Y-%m")
    ins = await incentive.calculate_incentive({"scheme_id": sch["id"], "period": period}, user=B)
    # golden dibuat tanpa karyawan & penerima: run ini tidak ikut menunggu persetujuan (M-365)
    await db.employees.delete_one({"id": "e-ins"})
    await db.incentive_runs.update_one({"id": ins["id"]}, {"$set": {"allocations": []}})
    svc = await service_charge.calculate_service_charge({"outlet_id": "o-1", "period": period, "lb_pct": 0.05,
                                                         "ld_pct": 0.05}, user=B)
    return {"ctx": ctx, "acc": acc, "session": s, "close": close, "ins": ins, "svc": svc, "period": period}


_SKIP_KEYS = {"ms", "duration_ms", "generated_at", "as_of", "ran_at", "rev", "schema_version"}


def _numbers(x, out: list) -> list:
    if isinstance(x, bool) or x is None:
        return out
    if isinstance(x, (int, float)):
        out.append(round(float(x), 2) + 0.0)
    elif isinstance(x, dict):
        for k, v in x.items():
            if k not in _SKIP_KEYS and not str(k).endswith("_sen") and k != "_money_v":
                _numbers(v, out)
    elif isinstance(x, (list, tuple)):
        for v in x:
            _numbers(v, out)
    return out


def _fingerprint(x) -> str:
    nums = sorted(_numbers(x, []))
    return f"{len(nums)}:{round(sum(nums), 2)}:" + hashlib.sha256(json.dumps(nums).encode()).hexdigest()[:16]


# Uji pemakaian 2026-12-24 (M-059/M-061): "belum ada laporan" kini None + jumlah toko yang melapor, dan tren berhenti di
# hari lengkap terakhir. Dikembalikan ke bentuk lama supaya sidik emas tetap membuktikan SEMUA angka penjualan tak berubah.
_KPI_BARU = ("today_reported_outlets", "today_awaiting_validation", "sales_yesterday", "yesterday_reported_outlets",
             "outlets_expected", "wtd_reported_days")


def kpis_lama(k: dict) -> dict:
    return {**{f: v for f, v in k.items() if f not in _KPI_BARU}, "sales_today": k["sales_today"] or 0.0}


def tanpa_status_lapor(d: dict) -> dict:
    """Digest & briefing kini menyebut berapa toko yang sudah melapor kemarin (GKM-6): hitungan toko, bukan nominal."""
    return {k: v for k, v in d.items() if k != "yesterday_report"}


def tanpa_laci(d: dict) -> dict:
    """Hitungan uang laci (M-228) menambah field `cash_*`; angka lain di dokumen yang sama tidak berubah."""
    return {k: v for k, v in d.items() if not k.startswith("cash_")}


def trend_lama(t: dict, days: int) -> dict:
    from core.money import cents_to_float, prorate, to_cents
    series = [{"date": s["date"], "total": s["total"] or 0.0, "trx": s["trx"]} for s in t["series"][-days:]]
    total = sum(to_cents(s["total"]) for s in series)
    return {"days": days, "series": series, "total": cents_to_float(total),
            "avg_daily": cents_to_float(prorate(total, 1, days))}


def heatmap_lama(h: dict) -> dict:
    return {**h, "matrix": [{**row, "values": [c and {**c, **{f: c[f] or 0 for f in ("value", "revenue", "trx")}}
                                               for c in row["values"]]} for row in h["matrix"]]}


def _xlsx_numbers(wb) -> list:
    return [c.value for ws in wb.worksheets for row in ws.iter_rows() for c in row
            if isinstance(c.value, (int, float)) and not isinstance(c.value, bool)]


def _drill_lama(d: dict) -> dict:
    """Uji pemilik 2026-12 (M-040, M-083, K2-22): baris beban per akun, jumlah stok menipis = Low Stock Alert, dan hari tanpa
    laporan = None. Dikembalikan ke bentuk lama supaya golden tetap membuktikan SEMUA angka lain tidak berubah."""
    pl = dict(d["pl"])
    assert round(sum(x["amount"] for x in pl.pop("opex_lines")), 2) == pl["opex"]
    return {**d, "pl": pl, "inventory": {**d["inventory"], "low_stock_count": 0},
            "trend": [{"date": t["date"], "total": t["total"] or 0.0} for t in d["trend"]]}


async def _readers(db, ctx) -> dict:
    from services import cash_position_service as cps, daily_briefing_service, executive_service, outlet_service as os_
    from services import daily_close_service as dcs, owner_digest_service, report_schedule_service as rs
    from services import reports_excel_sales_service as rx
    from services._exec_drilldown.outlet_drilldown import outlet_drilldown
    from services._finance.home import finance_home
    from services._hr import incentive, service_charge
    period = ctx["period"]
    sales, _ = await os_.list_daily_sales(outlet_ids=None, page=1, per_page=50)
    pc, _ = await os_.list_petty_cash(outlet_ids=None, page=1, per_page=50)
    ups, _ = await os_.list_urgent_purchases(outlet_ids=None, page=1, per_page=50)
    return {
        "home": await finance_home(),
        "kpis": kpis_lama(await executive_service.kpis()),
        "trend": trend_lama(await executive_service.sales_trend(days=45), 45),
        "heatmap": heatmap_lama(await executive_service.sales_heatmap()),
        "briefing": tanpa_status_lapor(await daily_briefing_service._aggregate_briefing_data(None)),
        "digest": tanpa_status_lapor(await owner_digest_service.build_digest_payload(None)),
        "sched_daily": await rs._build_owner_daily_digest(),
        "sched_weekly": await rs._build_exec_weekly_performance(),
        "excel": _xlsx_numbers(await rx.generate_outlet_performance_excel(date_from=_d(40), date_to=_d(0))),
        "incentive": await incentive.get_run(ctx["ins"]["id"]),
        "service_charge": await service_charge.get_service_charge(ctx["svc"]["id"]),
        "pc_balance": [await os_.petty_cash_balance("o-1"), await os_.petty_cash_balance_by_outlet({})],
        "pc_list": pc, "urgent": ups, "sales": [tanpa_laci(s) for s in sales],
        "cash_pos": await cps.compute_position(),
        "cash_acc": await cps.get_account(ctx["acc"]["id"]),
        "drill": _drill_lama(await outlet_drilldown(outlet_id="o-1", period=period)),
        "close": tanpa_laci(await dcs.get_record(ctx["close"]["id"])),
        "recon": await db.bank_recon_sessions.find_one({"id": ctx["session"]["id"]}, {"_id": 0, "rows": 0}),
        "vouchers": [await db.cash_vouchers.find_one({}, {"_id": 0}), await db.fund_transfers.find_one({}, {"_id": 0})],
    }


GOLDEN = {   # diambil dari kode SEBELUM konversi (commit F3-A, jam beku) dengan P3_GOLDEN_PRINT=1
 "briefing": "27:36222197.5:4d54c1d02bdee1ab",   # + low_stock_critical_count (M-172), nominal tidak berubah
 "cash_acc": "2:21345679.66:e041c5dbf3cdbe2b",
 "cash_pos": "20:74670437.75:89edcf3f757feee8",
 "close": "8:6950491.16:14850cdc7bac6e42",
 "digest": "12:23411432.74:9fb3df55883886f9",
 "drill": "56:21266160.54:b0a8f05b20ffbbfa",
 "excel": "12:18110434.86:b6cb60d5520f588e",
 "heatmap": "95:14665768.16:1ae24fef0cc2dabc",
 "home": "9:5555269.83:22dd46c5be91a604",
 "incentive": "2:4445950.53:c50c48098e6d3e77",
 "kpis": "14:13865772.16:692e4704315bed99",
 "pc_balance": "2:3639998.16:e8267fc781ee5379",
 "pc_list": "8:9739999.38:8fff59fa5d8707ca",
 "recon": "6:1251007.0:fb8918e4d423406c",
 "sales": "73:35555560.3:39c46436cbbfbc95",
 "sched_daily": "5:2755248.5:71b45b2ec74810d5",
 "sched_weekly": "3:5555245.23:fcc0105c5d7f4f91",
 "service_charge": "6:150000.1:6916cf6621cf73c1",
 "trend": "93:14267357.02:058ec7ec66048a5d",
 "urgent": "4:105004.05:9601a17811f74dbf",
 "vouchers": "5:5306502.0:8f63e6702075fcf0"
}
# Keputusan pemilik 2026-12-25 (paket F): revenue tanpa service charge & pajak = Laba Rugi (M-042), saldo kas = pembukuan (M-005),
# margin toko yang belum opname kosong (M-030). `bank_summary` menambah dua angka: 0 berselisih, 1 tanpa saldo bank. Nilainya dihitung tangan di tests/test_keputusan_f.py.
GOLDEN.update({
    "briefing": "29:27004985.12:d6f8418bf04a7a4f",
    "cash_pos": "41:49584394.99:5a52865c7d425b0c",
    "digest": "14:14344252.69:eb0e01b01ebd36b7",
    "drill": "55:21190964.43:b7c65211fba08372",
    "excel": "12:17606684.86:2af6f398c3049ec9",
    "heatmap": "95:14140768.16:cf2cfbdbb4be8b62",
    "home": "9:5370269.81:b44046aa915378d9",
    "kpis": "14:13320772.12:2b45113b92b81ff9",
    "sched_daily": "5:2580248.5:012487ff447a127c",
    "sched_weekly": "3:5380238.98:eb37631cfebadf5f",
    "trend": "93:13913468.14:c28ec5340dfe66c1",
})


def test_f3_golden_readers_identical_after_conversion(db, frozen):
    """§6 F3: pembaca `$sum`/saldo kini atas `*_sen` → angka rupiah identik dengan kode lama."""
    async def go():
        ctx = await _build(db)
        return {k: _fingerprint(v) for k, v in (await _readers(db, ctx)).items()}

    got = run(go())
    if os.environ.get("P3_GOLDEN_PRINT"):
        print("GOLDEN = " + json.dumps(got, indent=1, sort_keys=True))
    assert got == GOLDEN


F3_COLLS = ("daily_sales", "sales_transactions", "sales_lines", "cash_accounts", "cash_vouchers", "fund_transfers",
            "petty_cash_balances", "petty_cash_transactions", "bank_recon_sessions", "bank_recon_row_claims",
            "daily_close_records", "urgent_purchases")


def test_f3_spec_covers_phase_collections():
    """§6 F3: semua koleksi fase F3 (inventaris `money_fields.py --phase F3`) punya `MONEY_SPEC` (migrasi mesin F1)."""
    from services._money.spec import MONEY_SPEC
    assert set(F3_COLLS) <= set(MONEY_SPEC)


def test_f3_producers_write_sen_and_mark(db, frozen):
    """Semua produsen F3 menulis `*_sen` (integer) = cermin rupiah + tanda versi: cek akhir mesin migrasi (`verify`)
    langsung bersih tanpa backfill. Kode lama: dokumen tanpa tanda/`_sen` → unmarked > 0."""
    from services._money.migrate import verify
    from services._money.spec import MONEY_SPEC

    async def go():
        await _build(db)
        out = {}
        for coll in F3_COLLS:
            r = await verify(coll, MONEY_SPEC[coll])
            out[coll] = (r["scanned"] > 0, r["unmarked"], r["mismatch"])
        return out

    got = run(go())
    imported = ("sales_transactions", "sales_lines")      # produsen Impor Cerdas: tes berikut
    assert got == {c: (c not in imported, 0, 0) for c in F3_COLLS}, got


def test_f3_smart_import_sales_rows_dual_written(db):
    """Impor Cerdas: detail transaksi/baris POS ditulis-ganda sen (kolom kosong di berkas tetap None, bukan 0)."""
    from services._money.migrate import verify
    from services._money.spec import MONEY_SPEC
    from services.smart_import.service import _money_opt
    assert _money_opt({"gross": 10_000.555, "tax": None, "net": ""}, ("gross", "tax", "net")) == {
        "gross": 10_000.56, "gross_sen": 1_000_056, "tax": None, "tax_sen": None, "net": None, "net_sen": None}

    async def go():
        for coll, doc in (("sales_transactions", {"id": "t1", **_money_opt({"total": "12500.5", "refund": 0},
                                                                          ("total", "refund", "payout"))}),
                          ("sales_lines", {"id": "l1", **_money_opt({"price": 2.5, "amount": 7.5}, ("price", "amount"))})):
            await db[coll].insert_one({**doc, "_money_v": MONEY_SPEC[coll].version})
            r = await verify(coll, MONEY_SPEC[coll])
            assert (r["unmarked"], r["mismatch"]) == (0, 0), (coll, r)

    run(go())


def test_f3_api_responses_rupiah_without_sen(app, db, frozen):
    """API tetap rupiah: `*_sen`/`_money_v` tidak bocor di respons daftar/detail F3."""
    async def go():
        ctx = await _build(db)
        ds = await db.daily_sales.find_one({"status": "validated"})
        v = await db.cash_vouchers.find_one({})
        paths = ["/api/outlet/daily-sales", f"/api/outlet/daily-sales/{ds['id']}", "/api/outlet/petty-cash",
                 "/api/outlet/petty-cash/balance?outlet_id=o-1", "/api/outlet/urgent-purchases",
                 "/api/finance/cash-bank/vouchers", f"/api/finance/cash-bank/vouchers/{v['id']}",
                 "/api/finance/cash-bank/transfers", "/api/finance/cash/accounts",
                 f"/api/finance/cash/accounts/{ctx['acc']['id']}", "/api/finance/cash/position",
                 "/api/finance/bank-recon/sessions", f"/api/finance/bank-recon/sessions/{ctx['session']['id']}",
                 "/api/outlet/daily-close", f"/api/outlet/daily-close/{ctx['close']['id']}"]
        out = {}
        for p in paths:
            r = await _get(app, p)
            out[p] = (r.status_code, "_sen" in r.text or "_money_v" in r.text)
        body = (await _get(app, f"/api/outlet/daily-sales/{ds['id']}")).json()["data"]
        return out, body

    out, body = run(go())
    assert out == {p: (200, False) for p in out}, out
    assert isinstance(body["grand_total"], float) and body["revenue_buckets"][0]["amount"] == 1_234_567.89


def _legacy(x):
    """Bentuk dokumen sebelum F3: tanpa `*_sen` & tanda versi (rekursif)."""
    if isinstance(x, dict):
        return {k: _legacy(v) for k, v in x.items() if not (k.endswith("_sen") or k == "_money_v")}
    return [_legacy(v) for v in x] if isinstance(x, list) else x


def _no_null_sen(x):
    """`f_sen: None` (cermin None yang ditulis produsen) ≡ field sen tidak ada."""
    if isinstance(x, dict):
        return {k: _no_null_sen(v) for k, v in x.items() if not (k.endswith("_sen") and v is None)}
    return [_no_null_sen(v) for v in x] if isinstance(x, list) else x


def test_f3_migration_backfills_legacy_docs_exactly_and_idempotently(db, frozen):
    """§3 lewat mesin F1: dokumen F3 lama (tanpa `_sen`) → `migrate_all()` mengisi PERSIS nilai produsen (termasuk
    checklist tutup harian yang barisnya berlainan jenis), pembaca = golden; jalan kedua tidak mengubah apa pun."""
    from services._money.migrate import backfill, migrate_all
    from services._money.spec import MONEY_SPEC

    async def go():
        ctx = await _build(db)
        before = {}
        for coll in MONEY_SPEC:
            async for d in db[coll].find({}):
                before[(coll, d["_id"])] = d
                await db[coll].replace_one({"_id": d["_id"]}, _legacy(d))
        out = await migrate_all()
        assert all(out[c]["changed"] == sum(1 for k, _ in before if k == c) for c in F3_COLLS), out
        for (coll, _id), d in before.items():
            assert _no_null_sen(await db[coll].find_one({"_id": _id})) == _no_null_sen(d), (coll, d.get("id"))
        assert {k: _fingerprint(v) for k, v in (await _readers(db, ctx)).items()} == GOLDEN
        assert all(v is None for v in (await migrate_all()).values())          # ONCE: sudah diterapkan
        assert (await backfill("daily_close_records", MONEY_SPEC["daily_close_records"]))["changed"] == 0

    run(go())


def test_f3_b11_legacy_text_bucket_counted_and_unreadable_text_reported(db, frozen):
    """B-11: angka-teks lama di `revenue_buckets[].amount` ("250000") terbaca migrasi → terbaca `amount_sen` (dulu `$sum`
    melewatkan teks). Teks bukan angka ("Rp 250.000") tidak dijadikan 0 / dibuang: uji kering &
    migrasi melaporkan id-nya saja, startup berhenti sampai data diperbaiki."""
    from services._hr import incentive
    from services._money.migrate import MARK, MoneyMigrationError, migrate_all, preview

    async def go():
        await _base(db)
        ds = await _sales(db, "o-1", _d(1), (100_000, 0, 0), [("CASH", 100_000)])
        await db.daily_sales.replace_one({"id": ds["id"]}, _legacy({
            **await db.daily_sales.find_one({"id": ds["id"]}, {"_id": 0}),
            "revenue_buckets": [{"bucket": "food", "amount": 100_000}, {"bucket": "beverage", "amount": "250000"}]}))
        bad = await _sales(db, "o-1", _d(2), (50_000, 0, 0), [("CASH", 50_000)])
        await db.daily_sales.replace_one({"id": bad["id"]}, _legacy({
            **await db.daily_sales.find_one({"id": bad["id"]}, {"_id": 0}),
            "revenue_buckets": [{"bucket": "food", "amount": "Rp 250.000"}]}))
        pre = (await preview())["daily_sales"]
        assert (pre["unreadable"], pre["ids"]) == (1, [f"{bad['id']} (revenue_buckets.amount)"])
        with pytest.raises(MoneyMigrationError) as e:
            await migrate_all()
        assert bad["id"] in str(e.value) and "250" not in str(e.value)
        assert MARK not in await db.daily_sales.find_one({"id": bad["id"]})
        led = await db.schema_migrations.find_one({"_id": "money_sen.daily_sales"})
        assert led["status"] == "failed"
        await db.daily_sales.update_one({"id": bad["id"]}, {"$set": {"revenue_buckets.0.amount": 50_000}})
        await migrate_all()                                                  # data diperbaiki → jalan ulang berhasil
        doc = await db.daily_sales.find_one({"id": ds["id"]})
        assert [b["amount_sen"] for b in doc["revenue_buckets"]] == [10_000_000, 25_000_000]
        assert doc["revenue_buckets"][1]["amount"] == "250000"               # cermin lama tidak dibuang/diubah
        await _recipient(db)
        sch = await incentive.create_scheme({"code": "INS9", "name": "Insentif", "scope_type": "outlet",
                                             "scope_id": "o-1", "rule_type": "pct_of_sales", "rule_data": {"pct": 0.05},
                                             "employee_ids": ["e-ins"]}, user=B)
        run_ = await incentive.calculate_incentive({"scheme_id": sch["id"], "period": FROZEN.strftime("%Y-%m")}, user=B)
        return run_["base_sales"]

    assert run(go()) == 150_000.0      # M-042: basis insentif = penjualan toko (100.000 + 50.000), bukan rincian per kategori


def test_f3_petty_cash_balance_exact_sen(db, frozen):
    """Saldo kas kecil = `balance_sen` lewat `money.inc_pipeline` (dulu `$inc` float + toleransi 0,005): 0,1 + 0,2 − 0,3
    = 0 persis; kurang 1 sen pun ditolak; dokumen saldo lama yang belum dimigrasi gagal tertutup (409)."""
    from core.exceptions import ConflictError, ValidationError
    from services import outlet_service as os_

    async def go():
        await _base(db)
        for amt in (0.1, 0.2):
            r = await os_.add_petty_cash({"outlet_id": "o-1", "type": "replenish", "amount": amt, "txn_date": _d(1),
                                          "description": "Isi"}, user=A)
            await os_.approve_petty_cash(r["id"], user=B)
        p = await os_.add_petty_cash({"outlet_id": "o-1", "type": "purchase", "amount": 0.3, "txn_date": _d(1),
                                      "description": "Beli", "category_id": "bahan"}, user=A)
        bal = await db.petty_cash_balances.find_one({"outlet_id": "o-1"})
        assert (bal["balance"], bal["balance_sen"], p["balance_after"]) == (0.0, 0, 0.0)
        with pytest.raises(ValidationError, match="tidak cukup"):
            await os_.add_petty_cash({"outlet_id": "o-1", "type": "purchase", "amount": 0.01, "txn_date": _d(1),
                                      "description": "Beli", "category_id": "bahan"}, user=A)
        await db.petty_cash_balances.update_one({"outlet_id": "o-1"}, {"$unset": {"balance_sen": ""},
                                                                       "$set": {"balance": 5.0}})
        with pytest.raises(ConflictError, match="belum dimigrasi"):
            await os_.add_petty_cash({"outlet_id": "o-1", "type": "purchase", "amount": 1, "txn_date": _d(1),
                                      "description": "Beli", "category_id": "bahan"}, user=A)
        assert (await db.petty_cash_balances.find_one({"outlet_id": "o-1"}))["balance"] == 5.0

    run(go())


def test_f3_submit_and_reimburse_voucher_require_exact_sen(db, frozen):
    """Toleransi kas harian Rp 1 → 0: Daily Sales dengan pembayaran kurang Rp 0,50 dari grand total ditolak (dulu lolos);
    voucher pembayaran reimburse harus = nominal reimburse persis (dulu toleransi Rp 0,5)."""
    from core.exceptions import ValidationError
    from services import cash_bank_service as cb, outlet_service as os_

    async def go():
        ctx = await _base(db)
        ds = await _sales(db, "o-1", _d(1), (100_000.5, 0, 0), [("CASH", 100_000)], validate=False)
        with pytest.raises(ValidationError, match="tidak cocok"):
            await os_.submit_daily_sales(ds["id"], user=A)
        ok = await _sales(db, "o-1", _d(2), (100_000.5, 0, 0), [("CASH", 100_000.5)])
        assert ok["status"] == "validated"
        await db.reimbursements.insert_one({"id": "rb1", "doc_no": "RB-2612-0001", "status": "approved",
                                            "amount": 75_000, "deleted_at": None})
        body = {"direction": "out", "account_id": ctx["kas"]["id"], "date": _d(1), "source": {"type": "reimbursement",
                                                                                              "id": "rb1"}}
        with pytest.raises(ValidationError, match="reimburse"):
            await cb.create_voucher({**body, "lines": [{"coa_id": ctx["coa"]["5101"], "amount": 74_999.6}]}, user=A)
        v = await cb.create_voucher({**body, "lines": [{"coa_id": ctx["coa"]["5101"], "amount": 75_000}]}, user=A)
        assert (v["total"], "total_sen" in v) == (75_000.0, False)

    run(go())
