"""UAT paket Q — temuan penguji layar laporan, pemilik, outlet, dan loyalty (uji_GKM.md) — tanpa jaringan, data lewat
produsen asli.

- Profit Walk & Period Compare pemilik memakai angka dan jendela pembanding yang sama dengan Laba Rugi.
- HPP dicatat saat stok opname: laba kotor/bersih tidak dibandingkan dengan rentang yang belum memuat HPP.
- AP Exposure = sisa hutang resmi (AP Aging), bukan nilai penerimaan barang bulan itu.
"""
import pytest

from tests.test_p2_finance_controls import A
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
