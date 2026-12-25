"""UAT paket Q — temuan penguji layar laporan, pemilik, outlet, dan loyalty (uji_GKM.md) — tanpa jaringan, data lewat
produsen asli.

- Profit Walk & Period Compare pemilik memakai angka dan jendela pembanding yang sama dengan Laba Rugi.
- HPP dicatat saat stok opname: laba kotor/bersih tidak dibandingkan dengan rentang yang belum memuat HPP.
- AP Exposure = sisa hutang resmi (AP Aging), bukan nilai penerimaan barang bulan itu.
"""
from datetime import date, timedelta

import pytest

from core import clock
from tests.inprocess_api import client, make_user
from tests.test_p2_finance_controls import A, _base
from tests.test_uat_g import _journal, _sale, _second_outlet, _two_months, at, db, run  # noqa: F401 — db, at = fixture


# ───────────────────────────── 1: Profit Walk & Period Compare = Laba Rugi ─────────────────────────────
def _walk(d: dict) -> dict:
    return {s["label"]: s for s in d["stages"]}


async def _same_as_pl(scope=None) -> tuple[dict, dict]:
    """Bandingkan ketiga layar untuk cakupan yang sama; kembalikan (P&L, Profit Walk)."""
    from services import profit_walk_service as pw
    from services._finance.reports import profit_loss
    pl = await profit_loss(period="2026-12", scope=scope)
    walk = await pw.compute_profit_walk.__wrapped__("mtd", "lmtd", scope)
    cmp = await pw.compute_period_compare.__wrapped__(["revenue", "cogs", "gross_profit", "opex", "net_profit"],
                                                      ["mtd", "lmtd"], scope)
    stages, rows, c = _walk(walk), {m["metric"]: m for m in cmp["metrics"]}, pl["compare"]
    total = {"revenue": pl["revenue"]["total"], "cogs": pl["cogs"]["total"], "expense": pl["expense"]["total"],
             "gross_profit": pl["revenue"]["total"] - pl["cogs"]["total"], "net_income": pl["net_income"]}
    for field, stage, metric, sign in (("revenue", "Revenue", "revenue", 1), ("cogs", "COGS", "cogs", -1),
                                       ("gross_profit", "Gross Profit", "gross_profit", 1),
                                       ("expense", "OPEX", "opex", -1), ("net_income", "Net Profit", "net_profit", 1)):
        assert (stages[stage]["value"], stages[stage]["compare"]) == (sign * total[field], sign * c["previous"][field]), stage
        assert rows[metric]["values"] == {"mtd": total[field], "lmtd": c["previous"][field]}, metric
        usable = c["comparable"] and (c["cogs_comparable"] or field in ("revenue", "expense"))
        delta = c["current"][field] - c["previous"][field] if usable else None
        assert rows[metric]["delta"] == delta and stages[stage]["delta"] == (sign * delta if usable else None), field
        pct = round(delta * 100 / abs(c["previous"][field]), 1) if usable and c["previous"][field] else None
        assert rows[metric]["delta_pct"] == stages[stage]["delta_pct"] == pct, field
    assert walk["compare"]["range_label"] == cmp["compare"]["range_label"] == c["label"]
    assert (walk["compare"]["note"], walk["compare"]["cogs_note"]) == (c["note"], c["cogs_note"])
    return pl, walk


def test_profit_walk_and_period_compare_equal_profit_loss(db, at):  # noqa: F811
    """Dulu 1–24 Des (penjualan 24 Des belum dilaporkan) dibandingkan dengan 1–24 Nov: turun, padahal P&L naik."""
    from services._finance.scope import LedgerScope
    at("2026-12-24")

    async def go():
        ctx = await _two_months(db)
        await _sale(db, "2026-11-24", 3_000_000)               # hari yang bulan ini belum dilaporkan
        await _journal(ctx, "2026-12-24", "5301", 500_000)     # sesudah hari pembanding: di total, tidak di Δ
        pl, walk = await _same_as_pl()
        s = _walk(walk)
        assert (s["Revenue"]["delta_pct"], s["OPEX"]["delta_pct"]) == (10.0, 200.0)
        assert s["Revenue"]["delta"] == 400_000 and s["OPEX"]["delta"] == -2_000_000      # beban naik = laba turun
        assert walk["compare"]["range_label"] == "1–23 Des vs 1–23 Nov"
        assert walk["summary"]["net_delta_pct"] == -53.3 and pl["compare"]["cogs_comparable"]
        # rincian akun tahap = nilai tahapnya
        assert sum(b["period"] for b in s["OPEX"]["breakdown"]) == 3_500_000 == -s["OPEX"]["value"]
        assert [d["label"] for d in walk["top_drivers"]] == ["OPEX", "Revenue", "COGS"]
        for scope in (LedgerScope(outlet_ids=["o-1"], unallocated=False), LedgerScope(outlet_ids=["o-2"], unallocated=False),
                      LedgerScope(outlet_ids=[], unallocated=True)):
            await _same_as_pl(scope)
    run(go())


def test_profit_walk_follows_the_store_in_context(db, at):  # noqa: F811
    """Jendela pembanding mengikuti toko yang dipilih: toko yang sudah melapor 24 Des memakai 1–24 Des."""
    from services._finance.scope import LedgerScope
    at("2026-12-24")

    async def go():
        await _second_outlet(db)
        for day in ("2026-11-10", "2026-11-24", "2026-12-10", "2026-12-24"):
            await _sale(db, day, 1_000_000)
        for day, amount in (("2026-11-10", 500_000), ("2026-11-24", 700_000), ("2026-12-10", 600_000)):
            await _sale(db, day, amount, outlet="o-2")
        _, one = await _same_as_pl(LedgerScope(outlet_ids=["o-1"], unallocated=False))
        _, two = await _same_as_pl(LedgerScope(outlet_ids=["o-2"], unallocated=False))
        assert (one["compare"]["range_label"], _walk(one)["Revenue"]["delta_pct"]) == ("1–24 Des vs 1–24 Nov", 0.0)
        assert _walk(two)["Revenue"]["delta_pct"] == 20.0      # s.d. 10 Des: 600 rb vs 500 rb
        await _same_as_pl()
    run(go())


def test_period_compare_other_pairs(db, at):  # noqa: F811
    from core.exceptions import ValidationError
    from services import profit_walk_service as pw
    at("2026-12-24")

    async def go():
        await _two_months(db)

        async def compare(*kinds):
            return await pw.compute_period_compare.__wrapped__(["revenue"], list(kinds))
        r = await compare("mtd", "last_month")                 # bulan berjalan vs bulan penuh: tidak sebanding
        assert r["metrics"][0]["values"] == {"mtd": 4_400_000, "last_month": 10_000_000}
        assert r["metrics"][0]["delta"] is None and "tidak sama panjang" in r["compare"]["note"]
        r = await compare("lmtd", "yoy", "qtd", "ytd")
        assert r["compare"]["comparable"] and r["metrics"][0]["values"]["qtd"] == 14_400_000
        assert [p["label"] for p in r["periods"]] == ["1–23 Nov 2026", "1–23 Des 2025", "Q4 2026", "2026 (YTD)"]
        assert (await compare("mtd"))["compare"] is None
        with pytest.raises(ValidationError):
            await compare("minggu")
        assert (await pw.compute_profit_walk.__wrapped__("mtd", None))["compare"] is None
    run(go())


# ───────────────────────────── 7: HPP di luar rentang pembanding ─────────────────────────────
def test_cogs_after_the_window_is_not_compared(db, at):  # noqa: F811
    """HPP Desember dijurnal 24 Des (stok opname), penjualan lengkap s.d. 23 Des. Dulu kartu COGS Rp 0 dan laba kotor =
    penjualan, sedangkan Laba Rugi memuat HPP-nya; persen laba kotor/bersih di Laba Rugi juga dihitung tanpa HPP."""
    from services._reports_analytics.comparatives import comparatives
    at("2026-12-24")

    async def go():
        ctx = await _two_months(db)
        await _journal(ctx, "2026-12-24", "5001", 900_000)
        pl, walk = await _same_as_pl()
        assert pl["compare"]["cogs_comparable"] is False and "sesudah rentang 1–23 Des 2026" in pl["compare"]["cogs_note"]
        assert _walk(walk)["Revenue"]["delta_pct"] == 10.0 and walk["summary"]["net_delta_pct"] is None
        cogs = await comparatives(metric="cogs", period="2026-12")
        gross = await comparatives(metric="gross_profit", period="2026-12")
        assert cogs["current"] == pl["cogs"]["total"] == 900_000 == cogs["rolling_12m"][-1]["value"]
        assert gross["current"] == 3_500_000 and gross["delta_pct"] is None and gross["delta"] is None
        assert (cogs["label"], cogs["comparable"], cogs["note"]) == ("Des 2026 vs Nov 2026", False, pl["compare"]["cogs_note"])
        # HPP kedua bulan ada di rentangnya → dibandingkan seperti biasa
        await _journal(ctx, "2026-12-20", "5001", 1_000_000)
        await _journal(ctx, "2026-11-20", "5001", 800_000)
        pl, walk = await _same_as_pl()
        assert pl["compare"]["cogs_comparable"] and _walk(walk)["COGS"]["delta_pct"] == 25.0
        cogs = await comparatives(metric="cogs", period="2026-12")
        assert (cogs["current"], cogs["previous"], cogs["label"]) == (1_000_000, 800_000, "1–23 Des vs 1–23 Nov")
    run(go())


def test_cogs_not_recorded_yet_this_month(db, at):  # noqa: F811
    """HPP bulan lalu dicatat di akhir bulan, bulan ini belum: laba kotor bulan ini belum lengkap."""
    at("2026-12-24")

    async def go():
        ctx = await _two_months(db)
        await _journal(ctx, "2026-11-30", "5001", 900_000)
        pl, _ = await _same_as_pl()
        assert pl["compare"]["cogs_note"].startswith("HPP Des 2026 belum dicatat")
        assert pl["compare"]["comparable"] is True             # penjualan & beban tetap dibandingkan
    run(go())


# ───────────────────────────── 12: AP Exposure = sisa hutang resmi ─────────────────────────────
def test_ap_exposure_is_the_official_open_balance(db, at):  # noqa: F811
    """Dulu nilai penerimaan barang bulan itu; sisa hutang bulan sebelumnya tidak ikut."""
    from services import procurement_service as ps
    from services._finance.ap import ap_aging
    from services._finance.ap_settlement import apply_gr_payment
    from services._reports_analytics.comparatives import comparatives
    from services._reports_analytics.report_builder import report_builder

    async def receive(day: str, outlet: str, inv: str, cost: int):
        await ps.post_gr({"vendor_id": "v-1", "outlet_id": outlet, "invoice_no": inv, "receive_date": day, "lines": [
            {"item_id": "i-1", "item_name": "Tepung Terigu", "unit": "kg", "qty_received": 1, "unit_cost": cost}]}, user=A)

    async def go():
        await _second_outlet(db)
        at("2026-11-20")
        await receive("2026-11-20", "o-1", "INV-1", 300_000)
        at("2026-12-24")
        await receive("2026-12-05", "o-1", "INV-2", 100_000)
        await receive("2026-12-06", "o-2", "INV-3", 50_000)
        nov = await db.ap_ledgers.find_one({"invoice_no": "INV-1"})
        await apply_gr_payment(db, gr_id=nov["gr_id"], amount=120_000, payment_id="p-1", payment_ref="PAY-1",
                               payment_date="2026-12-10")
        r = await comparatives(metric="ap_exposure", period="2026-12")
        assert r["current"] == (await ap_aging())["grand_total"] == 330_000
        assert r["previous"] == 300_000                       # posisi 24 Nov: pembayaran Desember belum terjadi
        assert r["label"] == "per 24 Des 2026 vs per 24 Nov 2026"
        assert [x["value"] for x in r["rolling_12m"]][-3:] == [0, 300_000, 330_000]
        two = await comparatives(metric="ap_exposure", period="2026-12", brand_ids=["b-2"])
        assert (two["current"], two["previous"]) == (50_000, 0)
        for dims in (["vendor"], ["outlet"], ["category"], ["month"]):
            assert (await report_builder(dimensions=dims, metrics=["ap_exposure"]))["totals"]["ap_exposure"] == 330_000, dims
        month = {x["dim_month"]: x["ap_exposure"] for x in
                 (await report_builder(dimensions=["month"], metrics=["ap_exposure"]))["rows"]}
        assert month == {"2026-11": 180_000, "2026-12": 150_000}
    run(go())


# ───────────────────────────── 4: jam voucher ─────────────────────────────
def test_voucher_times_are_sent_with_a_zone(db, at):  # noqa: F811
    """MongoDB mengembalikan datetime tanpa zona; tanpa offset, browser membacanya sebagai jam setempat (7 jam lebih awal)."""
    from models.reward import RewardCreate
    from services import customer_service, loyalty_service, reward_service

    async def go():
        cust = await customer_service.create_customer_from_phone(db, "081234567890")
        await loyalty_service.create_transaction(db, cust.id, "earn", 1_000, description="uji")
        rw = await reward_service.create_reward(db, RewardCreate(
            name="Kopi", description="Satu gelas", points_required=100, category="voucher", discount_type="fixed",
            discount_value=20_000))
        red = await reward_service.redeem_reward(db, cust.id, rw.id)
        hdr = await make_user(db, ["*"])
        async with client() as c:
            async def get(path):
                r = await c.get(path, headers=hdr)
                assert r.status_code == 200, r.text
                return r.json()
            listed = (await get("/api/admin/loyalty/redemptions"))["items"][0]
            r = await c.post("/api/outlet/vouchers/claim", headers=hdr, json={"code": red.voucher_code, "outlet_id": "o-1"})
            assert r.json()["data"]["success"], r.text
            today = (await get("/api/outlet/vouchers/today"))["data"][0]
            member = (await get("/api/admin/loyalty/customers"))["items"][0]
        saved = await db.redemptions.find_one({"id": red.id})
        assert clock.parse_instant(listed["expires_at"]) == clock.as_utc(saved["expires_at"])
        return [listed["created_at"], listed["expires_at"], today["claimed_at"], member["created_at"]]

    for stamp in run(go()):
        assert stamp.endswith("+00:00"), stamp


# ───────────────────────────── 5: jumlah temuan berat ─────────────────────────────
def test_finished_findings_are_not_counted_as_severe(db, at):  # noqa: F811
    """Overview menulis 20 berat, daftar temuan 19: ringkasan ikut menghitung yang sudah selesai."""
    from services._anomaly.queries import list_events, open_summary, summary, triage_event
    from services._anomaly.storage_notif import upsert_event

    async def go():
        await _second_outlet(db)
        ids = [(await upsert_event({"type": "sales_deviation", "severity": sev, "source_type": "daily_sales",
                                    "source_id": f"ds-{i}", "outlet_id": outlet, "title": f"Temuan {i}", "message": "uji"}))["id"]
               for i, (sev, outlet) in enumerate([("severe", "o-1"), ("severe", "o-1"), ("severe", "o-2"), ("mild", "o-2")])]
        await triage_event(ids[0], new_status="resolved", note="sudah dicek", user=A)
        old = ids[2]            # terdeteksi lama, tetapi belum selesai
        await db.anomaly_events.update_one({"id": old}, {"$set": {"created_at": "2026-11-01T00:00:00+00:00"}})
        s = await summary.__wrapped__(days=7)
        assert s["counts"] == {"severe": 1, "mild": 1, "open": 2, "total": 3, "resolved": 1}
        assert (sum(t["severe"] for t in s["by_type"]), sum(o["total"] for o in s["by_outlet"])) == (1, 2)
        assert ids[0] not in [e["id"] for e in s["recent"]]
        meta = (await list_events(status="unresolved"))[1]
        official = await open_summary(limit=0)
        assert s["open_all"] == {"count": meta["total"], "severe": meta["severity_counts"]["severe"]} == {
            "count": official["count"], "severe": official["severe"]} == {"count": 3, "severe": 2}
        assert (await summary.__wrapped__(days=7, outlet_ids=["o-2"]))["open_all"] == {"count": 2, "severe": 1}
    run(go())


# ───────────────────────────── 6: kemarin belum dilaporkan ─────────────────────────────
def test_yesterday_without_reports_is_not_zero(db, at):  # noqa: F811
    from services import daily_briefing_service, owner_digest_service as od, report_schedule_service
    at("2026-12-24")

    async def texts() -> list:
        p = await od.build_digest_payload.__wrapped__(None)
        brief = await daily_briefing_service._aggregate_briefing_data(None)
        return [p, brief, od.render_telegram_text(p), od.render_whatsapp_text(p), od.render_inapp(p)["body"],
                od.render_email_html(p)[1], (await report_schedule_service._build_owner_daily_digest())["text"],
                daily_briefing_service._build_briefing_prompt(brief, "Pemilik", "pagi", "Selamat pagi")]

    async def go():
        await _second_outlet(db)
        for o in ("o-1", "o-2"):
            await _sale(db, "2026-12-16", 1_000_000, o)
        p, brief, *messages = await texts()
        assert p["yesterday_report"] == {"reported": 0, "expected": 2, "missing": ["Toko Dua", "Toko Satu"],
                                         "awaiting_validation": 0}
        assert brief["yesterday_delta_pct"] is None                         # dulu "turun 100%"
        for text in messages:
            assert "belum ada laporan (0 dari 2 toko)" in text, text

        await _sale(db, "2026-12-23", 1_500_000, "o-1")
        p, brief, *messages = await texts()
        assert (p["yesterday_total"], p["yesterday_report"]["missing"], brief["yesterday_delta_pct"]) == (1_500_000, ["Toko Dua"], None)
        for text in messages:
            assert "(1 dari 2 toko sudah melapor; belum: Toko Dua)" in text, text

        await _sale(db, "2026-12-23", 1_500_000, "o-2")
        p, brief, *messages = await texts()
        assert p["yesterday_report"]["missing"] == [] and brief["yesterday_delta_pct"] == 50.0
        assert all("belum:" not in text and "belum ada laporan" not in text for text in messages)
    run(go())


# ───────────────────────────── 23: laporan sudah diajukan dari perangkat lain ─────────────────────────────
def test_saving_after_submit_says_why(db, at):  # noqa: F811
    from core.exceptions import ValidationError
    from services import outlet_service
    at("2026-12-24")

    async def go():
        await _second_outlet(db)
        await _sale(db, "2026-12-23", 1_000_000)
        with pytest.raises(ValidationError) as e:
            await outlet_service.upsert_daily_sales_draft({"outlet_id": "o-1", "sales_date": "2026-12-23"}, user=A)
        assert e.value.code == "DAILY_SALES_SUBMITTED"
        assert "Penjualan 23 Des 2026 toko ini sudah diajukan" in e.value.message
    run(go())


# ───────────────────────────── 9: rincian brand memakai jendela yang sama ─────────────────────────────
def test_drilldown_trend_equals_the_overview_trend(db, at):  # noqa: F811
    """Rincian berakhir "kemarin", tren brand di hari lengkap terakhir: jumlah per toko tidak sama dengan total brand."""
    from services._exec_drilldown.brand_drilldown import brand_drilldown
    from services._exec_drilldown.outlet_drilldown import outlet_drilldown
    from services.executive_service import sales_trend
    at("2026-12-25")

    async def go():
        await _second_outlet(db)
        await db.outlets.update_one({"id": "o-2"}, {"$set": {"brand_id": "b-1"}})
        for i, day in enumerate(("2026-11-23", "2026-11-24", "2026-12-16", "2026-12-17", "2026-12-23")):
            for o in ("o-1", "o-2"):
                await _sale(db, day, 100_000 * (i + 1), o)
        await _sale(db, "2026-12-24", 9_000_000)                 # Toko Dua belum melapor
        trend = await sales_trend.__wrapped__(days=30, brand_ids=["b-1"])
        assert (trend["start"], trend["end"]) == ("2026-11-24", "2026-12-23")
        series = (await brand_drilldown(brand_id="b-1"))["trends"]
        assert (series["dates"][0], series["dates"][-1], len(series["dates"])) == ("2026-11-24", "2026-12-23", 30)
        assert sum(s["total"] for s in series["series"]) == trend["total"] == 2_800_000
        one = await sales_trend.__wrapped__(days=30, outlet_ids=["o-1"])
        shown = (await outlet_drilldown(outlet_id="o-1", period="2026-12"))["trend"]
        assert shown[-1]["date"] == one["end"] and sum(x["total"] or 0 for x in shown) == one["total"]
    run(go())


# ───────────────────────────── 10: batas tier member ─────────────────────────────
def test_member_app_reads_the_tier_rule_that_promotes(db, at):  # noqa: F811
    """Layar menjanjikan Silver di 5.000 poin sisa; server menaikkan di 1.000 poin seumur hidup."""
    from routers.loyalty import get_customer_stats
    from services import customer_service, loyalty_service

    async def go():
        c = await customer_service.create_customer_from_phone(db, "081234567890")

        async def stats():
            return await get_customer_stats(customer=await customer_service.get_customer_by_id(db, c.id), db=db)
        await loyalty_service.create_transaction(db, c.id, "earn", 725, description="uji")
        await loyalty_service.create_transaction(db, c.id, "redeem", -700, description="uji")
        s = await stats()
        assert (s["total_points"], s["next_tier"], s["next_tier_threshold"], s["points_to_next_tier"]) == (25, "silver", 1000, 275)
        await loyalty_service.create_transaction(db, c.id, "earn", s["points_to_next_tier"], description="uji")
        s = await stats()                                                    # tepat sejumlah yang dijanjikan → naik
        assert (s["loyalty_tier"], s["next_tier"], s["points_to_next_tier"]) == ("silver", "gold", 4000)
        await loyalty_service.create_transaction(db, c.id, "earn", 4000, description="uji")
        s = await stats()
        assert (s["loyalty_tier"], s["next_tier"], s["points_to_next_tier"]) == ("gold", None, 0)
    run(go())


# ───────────────────────────── 11: ramalan ─────────────────────────────
def test_forecast_shows_one_total_for_one_horizon(db, at):  # noqa: F811
    """Kartu "Forecast 3 bulan" (93 hari) dan perbandingan metode (3 bulan kalender pertama) memberi dua total berbeda."""
    from services.forecast_guard_service import _forecast_for_period
    from services.forecasting_service import forecast_series
    at("2026-12-25")

    async def go():
        await _second_outlet(db)
        day = date(2026, 11, 1)
        while day <= date(2026, 12, 23):
            for o in ("o-1", "o-2"):
                await _sale(db, day.isoformat(), 1_000_000, o)
            day += timedelta(days=1)
        await _sale(db, "2026-12-24", 100_000)                   # baru satu dari dua toko yang melapor
        r = await forecast_series(target="sales", months=3)
        assert (r["forecast_daily"][0]["date"], r["forecast_daily"][-1]["date"]) == ("2026-12-25", "2027-03-24")
        assert [(m["period"], m["days"]) for m in r["monthly_forecast"]] == [
            ("2026-12", 7), ("2027-01", 31), ("2027-02", 28), ("2027-03", 24)]
        total = r["totals"]["forecast_total"]
        assert total == pytest.approx(180_000_000)               # laporan 24 Des yang belum lengkap tidak menurunkan ramalan
        assert r["totals"]["growth_pct"] == 0 and r["data_quality"]["last_date"] == "2026-12-23"
        for rows in (r["monthly_forecast"], *r["comparison_methods"].values()):
            assert sum(m["value"] for m in rows) == pytest.approx(total)
        # penjaga ramalan: Desember penuh = 23 hari aktual + 24 Des (rata-rata) + 7 hari ramalan; Maret belum penuh
        assert round((await _forecast_for_period("revenue", None, None, "2026-12"))["forecast_value"]) == 62_000_000
        assert (await _forecast_for_period("revenue", None, None, "2027-02"))["found_in_period"] is True
        assert (await _forecast_for_period("revenue", None, None, "2027-03"))["found_in_period"] is False
    run(go())


def test_expense_forecast_is_not_one_big_entry_every_day(db, at):  # noqa: F811
    """Beban mingguan + HPP bulanan dibukukan sehari sebelum ramalan: dulu +237%, kesalahan 1.583%."""
    from services.forecasting_service import forecast_series
    at("2026-12-25")

    async def go():
        ctx = await _base(db)
        day = date(2026, 10, 27)
        while day <= date(2026, 12, 24):                         # gaji tiap Selasa
            await _journal(ctx, day.isoformat(), "5301", 7_000_000)
            day += timedelta(days=7)
        for d in ("2026-10-28", "2026-11-25", "2026-12-24"):     # HPP sebulan sekali
            await _journal(ctx, d, "5101", 14_000_000)
        for method in ("hybrid", "linear", "ewma"):
            r = await forecast_series(target="expense", months=3, method=method)
            assert abs(r["totals"]["growth_pct"]) < 25, (method, r["totals"])
            assert r["accuracy_mape"] < 50, (method, r["accuracy_mape"])
    run(go())


# ───────────────────────────── 15 & A12: akun kategori ─────────────────────────────
def test_category_account_must_fit_and_accounts_are_listed_by_code(db, at):  # noqa: F811
    at("2026-12-25")

    async def go():
        await _base(db)
        hdr = await make_user(db, ["*"])
        async with client() as c:
            coa = (await c.get("/api/master/chart-of-accounts", params={"per_page": 500}, headers=hdr)).json()["data"]
            codes = [a["code"] for a in coa]
            assert codes == sorted(codes) and len(codes) > 5      # dulu urut nama
            acc = {a["code"]: a["id"] for a in coa}
            body = {"code": "ALAT", "name": "Alat", "type": "item"}
            for code, word in (("4001", "Pendapatan"), ("2101", "Kewajiban")):
                r = await c.post("/api/master/categories", json={**body, "gl_account_id": acc[code]}, headers=hdr)
                assert r.status_code == 400 and word in r.text and code in r.text, r.text
            r = await c.post("/api/master/categories", json={**body, "gl_account_id": acc["5301"]}, headers=hdr)
            assert r.status_code == 200, r.text
            cat = r.json()["data"]["id"]
            # tipe diganti sementara akunnya tetap akun beban → ditolak; nama saja → boleh
            assert (await c.patch(f"/api/master/categories/{cat}", json={"type": "revenue"}, headers=hdr)).status_code == 400
            assert (await c.patch(f"/api/master/categories/{cat}", json={"name": "Alat Dapur"}, headers=hdr)).status_code == 200
    run(go())


# ───────────────────────────── A6: tanggal di Pusat Persetujuan ─────────────────────────────
def test_approval_cards_write_dates_in_indonesian():
    from services._approval.queue import ENTITY_QUERY_PROFILES as prof
    text = {k: prof[k]["describe"](d) for k, d in {
        "urgent_purchase": {"items": [{"name": "Es Batu"}], "purchase_date": "2026-12-25"},
        "petty_cash": {"type": "replenish", "txn_date": "2026-12-24"},
        "overtime": {"doc_no": "OT-1", "employee_name": "Staf", "date": "2026-12-23"},
    }.items()}
    assert text == {"urgent_purchase": "Es Batu · 25 Des 2026", "petty_cash": "Isi ulang · 24 Des 2026",
                    "overtime": "OT-1 · Lembur Staf 23 Des 2026"}
    assert prof["urgent_purchase"]["describe"]({}) == "Pembelian mendadak"
