"""Kontrak fungsi baca modul pemilik ("satu angka, satu fungsi", audit skema AK1–AK3) + regresi bug yang ikut lunas
saat query lintas domain dipindah ke pemiliknya. Tanpa jaringan (mongomock).

Data dibuat lewat produsen asli (Daily Sales draft → submit → validasi, kas kecil, AR invoice, anomali + triase, tutup
periode), lalu konsumen lintas domain dibandingkan dengan angka fungsi pemilik. Tes regresi gagal di kode lama:
- laporan terjadwal "Validation Reminder": status `pending_validation` tidak pernah ditulis → antrean selalu 0;
- checklist tutup buku AI & briefing toko AI: kas kecil menunggu dicari dengan status `pending/submitted/draft` yang
  tidak pernah ditulis (kas kecil menulis `pending_approval`/`approving`) → selalu 0;
- digest pemilik: MTD tanpa filter `deleted_at` → penjualan terhapus ikut;
- Finance Home: piutang terbuka ikut menghitung invoice DRAFT (belum dijurnal ke piutang) ≠ buku pembantu AR;
- briefing toko AI: anomali `acknowledged` tidak dihitung terbuka (definisi modul anomali: open/acknowledged/
  investigating);
- status periode di checklist tutup buku: periode belum terdaftar yang lebih lama dari periode tertutup terakhir
  tampil "open" padahal penjaga posting memperlakukannya tertutup (L-31).
"""
import asyncio
from datetime import datetime, timedelta, timezone

import mongomock_motor
import pytest

from core import db as core_db
from tests.test_p2_finance_controls import A, B, _base
from tests.test_p3_money_f3 import _sales


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p4_owner_reads"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


def _days_ago(n: int) -> str:
    from core.clock import today_local
    return (today_local() - timedelta(days=n)).isoformat()


async def _two_outlets(db):
    ctx = await _base(db)
    await db.outlets.insert_one({"id": "o-2", "code": "T2", "name": "Toko Dua", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    return ctx


def test_outlet_reads_match_producer_documents(db):
    """find/count/sales_totals/total_sales_sen = dokumen yang ditulis outlet_service (bukan bentuk asumsi konsumen)."""
    from core.money import read_cents
    from services import outlet_reads, outlet_service

    async def go():
        await _two_outlets(db)
        d1 = _days_ago(1)
        v1 = await _sales(db, "o-1", d1, (100_000.55, 20_000, 0), [("CASH", 125_000.55)], sc=5_000)
        v2 = await _sales(db, "o-2", d1, (50_000, 0, 0), [("CASH", 50_000)])
        draft = await _sales(db, "o-2", _days_ago(0), (10_000, 0, 0), [("CASH", 10_000)], validate=False)
        await outlet_service.submit_daily_sales(draft["id"], user=A)

        validated = [await outlet_service.get_daily_sales(x["id"]) for x in (v1, v2)]
        sen = {d["outlet_id"]: read_cents(d, "grand_total") for d in validated}
        assert await outlet_reads.count_awaiting_validation() == 1
        assert await outlet_reads.count_sales(status=outlet_reads.SALES_VALIDATED, on=d1) == 2
        rows = await outlet_reads.sales_totals(group_by="outlet_id", order="total_desc", status="validated", on=d1)
        # M-042: penjualan = total diterima − service charge (Toko Satu 5.000) − pajak
        assert [(r["_id"], r["total"], r["received"], r["days"]) for r in rows] == [
            ("o-1", sen["o-1"] - 500_000, sen["o-1"], 1), ("o-2", sen["o-2"], sen["o-2"], 1)]
        assert await outlet_reads.total_sales_sen(status="validated", date_from=d1, date_to=d1) == sum(sen.values()) - 500_000
        assert await outlet_reads.sum_service_charge_sen(status="validated", outlet="o-1", on=d1) == 500_000
        got = await outlet_reads.get_sales(outlet="o-1", on=d1)
        assert got["id"] == v1["id"]
        assert await outlet_reads.find_sales(outlet=[], on=d1) == []      # lingkup kosong = tidak ada (fail-closed)
        assert await outlet_reads.has_any_sales()

    run(go())


def test_validation_reminder_counts_submitted_sales_regression(db):
    from services import report_schedule_service as rs

    async def go():
        await _base(db)
        ds = await _sales(db, "o-1", _days_ago(1), (75_000, 0, 0), [("CASH", 75_000)], validate=False)
        from services import outlet_service
        await outlet_service.submit_daily_sales(ds["id"], user=A)
        out = await rs._build_finance_daily_validation()
        assert out["stats"]["pending_sales"] == 1, out["stats"]      # kode lama: 0 ("pending_validation")

    run(go())


def test_pending_petty_cash_counted_in_close_checklist_and_briefing_regression(db):
    from core.clock import period_now
    from services import outlet_reads, outlet_service
    from services.ai_domain.outlet_hr import outlet_briefing
    from services.ai_finance.close import checklist

    async def go():
        await _base(db)
        pc = await outlet_service.add_petty_cash({"outlet_id": "o-1", "type": "replenish", "amount": 300_000,
                                                  "txn_date": _days_ago(0), "description": "Isi ulang"}, user=A)
        assert pc["status"] in outlet_service.PETTY_CASH_PENDING_STATUSES
        assert await outlet_reads.count_petty_cash(pending=True) == 1
        res = await checklist(period_now(), A)
        item = next(i for i in res["checklist"] if i["key"] == "petty_cash")
        assert item["jumlah"] == 1, item                              # kode lama: 0
        brief = await outlet_briefing(A, outlet_id="o-1", on=_days_ago(1))
        assert any("1 kas kecil menunggu persetujuan" in n for n in brief["rows"][0]["perhatian"]), brief["rows"]

    run(go())


def test_owner_digest_mtd_is_profit_loss_and_deleted_sales_are_not_read_regression(db):
    from core.clock import period_now, today_local
    from services import outlet_reads
    from services._finance.reports import profit_loss
    from services.owner_digest_service import build_digest_payload

    async def go():
        await _two_outlets(db)
        day = today_local().replace(day=1).isoformat()
        await _sales(db, "o-1", day, (200_000, 0, 0), [("CASH", 200_000)])
        gone = await _sales(db, "o-2", day, (999_000, 0, 0), [("CASH", 999_000)])
        # hapus lunak (Data Management / arsip menulis `deleted_at` pada dokumen produsen)
        await db.daily_sales.update_one({"id": gone["id"]}, {"$set": {"deleted_at": datetime.now(timezone.utc).isoformat()}})
        payload = await build_digest_payload(A)
        # M-042: penjualan bulan ini = pendapatan Laba Rugi (jurnal yang sudah terposting), bukan jumlah laporan harian
        pl = await profit_loss(period=period_now())
        assert payload["mtd_revenue"] == next(s["total"] for s in pl["sections"] if s["key"] == "revenue")
        assert await outlet_reads.total_sales_sen(status="validated", on=day) == 20_000_000      # laporan terhapus tidak dibaca

    run(go())


def test_finance_home_ar_outstanding_is_subledger_regression(db):
    from services._ar.aging import ar_subledger_balance
    from services._ar.invoice import create_invoice
    from services._finance.home import finance_home

    async def go():
        await _base(db)
        await create_invoice({"customer_name": "PT Katering", "invoice_date": _days_ago(1), "outlet_id": "o-1",
                              "lines": [{"description": "Draft", "qty": 1, "unit_price": 99.99}]}, user_id=A["id"])
        home = await finance_home()
        sub = await ar_subledger_balance()
        assert home["ar_outstanding"] == sub["balance"] == 0.0, (home["ar_outstanding"], sub)   # kode lama: 99.99

    run(go())


def test_briefing_counts_acknowledged_anomaly_as_open_regression(db):
    from services._anomaly.queries import OPEN_STATUSES, triage_event
    from services._anomaly.storage_notif import upsert_event
    from services.ai_domain.outlet_hr import outlet_briefing

    async def go():
        await _base(db)
        ev = await upsert_event({"type": "sales_deviation", "source_type": "daily_sales", "source_id": "x-1",
                                 "outlet_id": "o-1", "severity": "mild", "title": "Penjualan turun",
                                 "scan_date": _days_ago(1)})
        await triage_event(ev["id"], new_status="acknowledged", user=B)
        assert "acknowledged" in OPEN_STATUSES
        brief = await outlet_briefing(A, outlet_id="o-1", on=_days_ago(1))
        assert any("1 anomali terbuka" in n for n in brief["rows"][0]["perhatian"]), brief["rows"]   # lama: tidak ada

    run(go())


def test_close_checklist_period_status_follows_posting_guard_regression(db):
    from services._period.guards import is_period_locked
    from services._period.transitions import close_period
    from services.ai_finance.close import checklist

    async def go():
        await _base(db)
        await close_period("2026-10", user=B)
        assert (await is_period_locked("2026-08"))["status"] == "closed"   # L-31: belum terdaftar & lebih lama
        res = await checklist("2026-08", A)
        assert res["status_periode"] == "closed", res["status_periode"]    # kode lama: "open"
        assert (await checklist("2026-10", A))["status_periode"] == "closed"

    run(go())


def test_procurement_and_finance_reads_match_domain_reports(db):
    """GR/PO/AP lewat produsen asli (dunia F2: GR + AP lama dimigrasi, debit note, payment ber-GR, payment run) →
    fungsi baca pemilik = angka laporan domain (AP aging, daftar GR pengadaan)."""
    from core.money import read_cents, sum_cents, to_cents, HALF_UP
    from services import procurement_reads, procurement_service
    from services._finance import reads as finance_reads
    from services._finance.ap import ap_aging
    from tests import test_p3_money_f2 as f2

    async def go():
        await f2._build(db)
        grs = await procurement_reads.find_grs()
        listed, _ = await procurement_service.list_grs(per_page=500)
        assert sorted(g["id"] for g in grs) == sorted(g["id"] for g in listed)
        assert await procurement_reads.get_gr(gr_id="gr-1") is not None
        open_ap = await finance_reads.find_ap(open_balance=True, status_not="paid")
        aging = await ap_aging()
        assert sum_cents(read_cents(a, "balance") for a in open_ap) == to_cents(aging["grand_total"], rounding=HALF_UP)
        assert await finance_reads.ap_open_balance_sen() == sum_cents(
            read_cents(a, "balance") for a in await finance_reads.find_ap(open_balance=True))
        posted = await finance_reads.find_posted_journals()
        assert posted and all(j["status"] == "posted" and j.get("deleted_at") is None for j in posted)
        po_ids = [g["po_id"] for g in grs if g.get("po_id")]
        assert set(await procurement_reads.po_map(po_ids)) <= set(po_ids)

    run(go())
