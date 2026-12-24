"""Paket K uji pemakaian 2026-12-24 — layar pemilik/eksekutif: hari yang belum dilaporkan (M-059, M-061), pembanding yang
sama panjang (M-060), konteks Brand/Toko & lingkup (M-062, M-063).

Tanpa jaringan (mongomock + app FastAPI in-process). Penjualan dibuat lewat produsen asli (draft → submit → validasi),
jurnal lewat posting validasinya, rekening kas lewat `cash_position_service`. Jam dibekukan Kamis 24 Des 2026 10:00 WIB:
toko baru melapor sampai kemarin, seperti setiap pagi di produksi.
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import mongomock_motor
import pytest

from core import db as core_db
from tests.test_p2_finance_controls import A, _base
from tests.test_p3_money_f3 import _get, _sales, run

NOW = datetime(2026, 12, 24, 10, 0, tzinfo=ZoneInfo("Asia/Jakarta"))
O1, O2, O3 = "o-1", "o-2", "o-3"          # o-1/o-2 = brand b-1, o-3 = brand b-2


@pytest.fixture()
def db(monkeypatch):
    from core import clock, runtime_config
    from services import gl_mapping
    mdb = mongomock_motor.AsyncMongoMockClient()["uat_k"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.setattr(clock, "now_local", lambda: NOW.astimezone(clock.TZ))
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


def _day(iso: str) -> date:
    return date.fromisoformat(iso)


def _range(first: str, last: str) -> list[str]:
    a, b = _day(first), _day(last)
    return [(a + timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]


async def _shops(db) -> dict:
    """Tiga toko di dua brand + pengguna eksekutif (Group, satu toko, satu brand)."""
    ctx = await _base(db)
    await db.brands.insert_many([{"id": "b-1", "code": "B1", "name": "Brand Satu", "deleted_at": None},
                                 {"id": "b-2", "code": "B2", "name": "Brand Dua", "deleted_at": None}])
    await db.outlets.insert_many([
        {"id": O2, "code": "T2", "name": "Toko Dua", "brand_id": "b-1", "active": True, "deleted_at": None},
        {"id": O3, "code": "T3", "name": "Toko Tiga", "brand_id": "b-2", "active": True, "deleted_at": None}])
    await db.roles.insert_one({"id": "r-eks", "code": "UJI_EKSEKUTIF", "deleted_at": None, "permissions": [
        "executive.dashboard.read", "ai.chat.use", "anomaly.feed.read", "finance.cash.read", "finance.report.profit_loss",
        "forecast.read", "finance.dashboard.read", "owner.cockpit.access"]})
    for uid, outlets in (("eks", [O1, O2, O3]), ("satu", [O1]), ("tiga", [O3]), ("kosong", [])):
        await db.users.insert_one({"id": uid, "email": f"{uid}@uji.test", "full_name": uid, "status": "active",
                                   "is_active": True, "deleted_at": None, "role_ids": ["r-eks"], "outlet_ids": outlets})
    return ctx


def _u(uid: str) -> dict:
    return {"id": uid, "email": f"{uid}@uji.test"}


async def _sell(db, outlet: str, day: str, amount: int, **kw) -> dict:
    return await _sales(db, outlet, day, (amount, 0, 0), [("CASH", amount)], **kw)


# ── M-059 / M-060: tren hanya membandingkan hari yang sudah dilaporkan ───────────────────────────────────────────
def test_trend_leaves_unreported_days_empty_and_compares_full_weeks(db):
    """M-059: 7 hari terakhir = 17–23 Des (hari ini belum ada laporan → kosong, bukan Rp 0), dibanding 10–16 Des.
    Dulu 18–24 Des dengan hari ini = 0 dibanding 11–17 Des → "turun" padahal naik."""
    from services import executive_service

    async def go():
        await _shops(db)
        for d in _range("2026-12-08", "2026-12-16"):
            await _sell(db, O1, d, 100_000)
        for d in _range("2026-12-17", "2026-12-23"):
            await _sell(db, O1, d, 110_000)
        return await executive_service.sales_trend(days=7)

    t = run(go())
    assert (t["start"], t["end"], t["last_complete_date"]) == ("2026-12-17", "2026-12-23", "2026-12-23")
    assert t["total"] == 770_000 and t["avg_daily"] == 110_000 and t["reported_days"] == 7
    today = t["series"][-1]
    assert today["date"] == "2026-12-24" and today["total"] is None and today["complete"] is False
    assert today["reported_outlets"] == 0 and today["expected_outlets"] == 1
    assert [s["total"] for s in t["series"][:-1]] == [110_000] * 7
    c = t["comparison"]
    assert (c["start"], c["end"], c["total"], c["delta_pct"]) == ("2026-12-10", "2026-12-16", 700_000, 10.0)


def test_day_with_missing_store_is_not_complete(db):
    """M-059: 23 Des baru 1 dari 2 toko yang melapor → tren berhenti di 22 Des; 23 Des tetap tampil sebagai "belum
    lengkap" (1 dari 2 toko), tidak ikut persen. Toko yang memang tutup setiap Rabu tidak ditunggu."""
    from services import executive_service

    async def go():
        await _shops(db)
        for d in _range("2026-12-08", "2026-12-23"):
            await _sell(db, O1, d, 100_000)
        for d in _range("2026-12-08", "2026-12-22"):
            if _day(d).weekday() != 2:
                await _sell(db, O2, d, 50_000)
        first = await executive_service.sales_trend(days=7)
        return first

    t = run(go())
    # 23 Des = Rabu: Toko Dua tidak pernah melapor pada Rabu → hari itu lengkap dengan 1 toko
    assert t["last_complete_date"] == "2026-12-23"
    by = {s["date"]: s for s in t["series"]}
    assert by["2026-12-23"]["complete"] is True and by["2026-12-23"]["expected_outlets"] == 1
    assert by["2026-12-22"]["expected_outlets"] == 2 and by["2026-12-22"]["reported_outlets"] == 2


def test_trend_stops_at_last_complete_day(db):
    from services import executive_service

    async def go():
        await _shops(db)
        for d in _range("2026-12-08", "2026-12-23"):
            await _sell(db, O1, d, 100_000)
        for d in _range("2026-12-08", "2026-12-22"):
            await _sell(db, O2, d, 50_000)
        return await executive_service.sales_trend(days=7)

    t = run(go())
    assert (t["start"], t["end"], t["last_complete_date"]) == ("2026-12-16", "2026-12-22", "2026-12-22")
    assert t["total"] == 7 * 150_000
    tail = [(s["date"], s["total"], s["complete"], s["reported_outlets"], s["expected_outlets"]) for s in t["series"][-2:]]
    assert tail == [("2026-12-23", 100_000, False, 1, 2), ("2026-12-24", None, False, 0, 2)]
    assert t["comparison"]["delta_pct"] == 0.0


def test_comparison_is_empty_when_previous_window_has_no_reports(db):
    """M-060: tanpa data yang sebanding tidak ada persen (bukan +100% atau 0%)."""
    from services import executive_service

    async def go():
        await _shops(db)
        for d in _range("2026-12-15", "2026-12-23"):
            await _sell(db, O1, d, 100_000)
        return await executive_service.sales_trend(days=7), await executive_service.sales_trend(days=30)

    week, month = run(go())
    assert week["comparison"]["delta_pct"] is None and week["comparison"]["reported_days"] == 2
    assert month["comparison"]["delta_pct"] is None and month["comparison"]["reported_days"] == 0
    assert month["reported_days"] == 9 and month["avg_daily"] == 100_000      # rata-rata per hari yang dilaporkan
    assert month["series"][0]["total"] is None                                  # sebelum toko mulai melapor: kosong


def test_insights_do_not_raise_a_false_alarm(db, monkeypatch):
    """M-059: "Penjualan 7 hari turun 16.2%" muncul tiap pagi karena hari ini dihitung nol. Kini s.d. 23 Des, stabil;
    anomali harian juga hanya memakai hari yang dilaporkan."""
    from services import ai_insights_service

    async def go():
        await _shops(db)
        for d in _range("2026-12-08", "2026-12-23"):
            await _sell(db, O1, d, 100_000)
        return await ai_insights_service.insights_pack()

    p = run(go())
    assert p["trend"]["delta_pct"] == 0.0 and p["trend"]["last_7_total"] == 700_000
    text = " ".join(p["trend"]["bullets"])
    assert "turun" not in text and "23 Des" in text
    assert p["anomalies"]["mean"] == 100_000 and p["anomalies"]["anomalies"] == []


def test_insights_with_anomaly_does_not_fail(db):
    """Saudara M-059: ada hari yang menyimpang → `_llm_chat` dipanggil tanpa `user_id` wajib → 500 di kartu AI Insights."""
    from services import ai_insights_service

    async def go():
        await _shops(db)
        for d in _range("2026-12-08", "2026-12-23"):
            await _sell(db, O1, d, 900_000 if d == "2026-12-15" else 100_000)
        return await ai_insights_service.detect_anomalies(days=14, user_id=A["id"])

    r = run(go())
    assert [a["date"] for a in r["anomalies"]] == ["2026-12-15"] and r["summary"]


# ── M-061: "belum ada laporan" ≠ Rp 0 ────────────────────────────────────────────────────────────────────────────
def test_kpis_tell_not_reported_from_zero(db):
    from services import executive_service

    async def go():
        await _shops(db)
        for o, amount in ((O1, 100_000), (O2, 50_000), (O3, 25_000)):
            await _sell(db, o, "2026-12-23", amount)
        before = await executive_service.kpis()
        await db["_cache_kv"].delete_many({})
        await _sell(db, O1, "2026-12-24", 80_000)
        await _sell(db, O2, "2026-12-24", 40_000, validate=False)
        from services import outlet_service
        draft = await db.daily_sales.find_one({"outlet_id": O2, "sales_date": "2026-12-24"})
        await outlet_service.submit_daily_sales(draft["id"], user=A)
        return before, await executive_service.kpis()

    before, after = run(go())
    assert before["sales_today"] is None and before["today_reported_outlets"] == 0 and before["outlets_expected"] == 3
    assert before["sales_yesterday"] == 175_000 and before["yesterday_reported_outlets"] == 3
    assert after["sales_today"] == 80_000 and after["today_reported_outlets"] == 1
    assert after["today_awaiting_validation"] == 1


def test_heatmap_marks_days_without_report(db):
    from services import executive_service

    async def go():
        await _shops(db)
        await _sell(db, O1, "2026-12-23", 100_000)
        return await executive_service.sales_heatmap()

    cells = {c["date"]: c for row in run(go())["matrix"] for c in row["values"] if c}
    assert cells["2026-12-23"]["value"] == 100_000
    assert cells["2026-12-24"]["value"] is None and cells["2026-12-24"]["revenue"] is None


# ── M-062: konteks brand di Sales Trend, dan lingkup fail-closed ─────────────────────────────────────────────────
async def _three_store_sales(db) -> None:
    for d in _range("2026-12-08", "2026-12-23"):
        for o, amount in ((O1, 100_000), (O2, 50_000), (O3, 25_000)):
            await _sell(db, o, d, amount)


def test_exec_endpoints_follow_context_and_stay_in_scope(db, app):
    """M-062/M-063: brand/toko terpilih dipakai (dulu diabaikan bila `outlet_ids` pengguna terisi); toko di luar lingkup
    = kosong, bukan "semua toko saya"; `outlet_id` di Sales Trend & seluruh /insights dulu membuka toko lain."""
    async def go():
        await _shops(db)
        await _three_store_sales(db)

        async def total(path, uid):
            r = await _get(app, f"/api/executive/{path}", _u(uid))
            assert r.status_code == 200, (path, uid, r.text)
            return r.json()["data"]

        async def trend(q, uid):
            return (await total(f"sales-trend?days=7{q}", uid))["total"]

        assert await trend("", "eks") == 7 * 175_000
        assert await trend("&brand_id=b-1&brand_ids=b-1", "eks") == 7 * 150_000
        assert await trend("&brand_ids=b-2", "eks") == 7 * 25_000
        assert await trend("&outlet_id=o-2&outlet_ids=o-2", "eks") == 7 * 50_000
        assert await trend("&brand_ids=b-2&outlet_ids=o-1", "eks") == 0          # irisan kosong ≠ semua toko
        assert await trend("", "satu") == 7 * 100_000
        for q in ("&outlet_id=o-3", "&outlet_ids=o-3", "&brand_ids=b-2", "&brand_id=b-2"):
            assert await trend(q, "satu") == 0, q
        assert await trend("&brand_ids=b-1", "satu") == 7 * 100_000
        assert await trend("", "kosong") == 0

        for path in ("kpis", "kpi-summary"):
            assert (await total(path, "satu"))["sales_mtd"] == 16 * 100_000
            assert (await total(f"{path}?outlet_ids=o-3", "satu"))["sales_mtd"] == 0
            assert (await total(f"{path}?brand_ids=b-2", "eks"))["sales_mtd"] == 16 * 25_000
            assert (await total(path, "kosong"))["sales_mtd"] == 0
        assert (await total("insights", "satu"))["trend"]["last_7_total"] == 7 * 100_000
        assert (await total("insights?brand_ids=b-2", "eks"))["trend"]["last_7_total"] == 7 * 25_000
        assert (await total("insights?outlet_ids=o-3", "satu"))["trend"]["last_7_total"] == 0
        assert (await total("brand-mix", "satu"))["grand_total"] == 16 * 100_000
        assert (await total("brand-mix?brand_ids=b-2", "satu"))["grand_total"] == 0
        assert (await total("brand-mix?brand_ids=b-2", "eks"))["grand_total"] == 16 * 25_000
        heat = await total("sales-heatmap?outlet_ids=o-3", "satu")
        assert heat["max"] == 0
        assert (await total("sales-heatmap?brand_ids=b-1", "eks"))["max"] == 150_000
    run(go())


# ── M-063: beranda, Profit Walk, Period Compare, proyeksi kas, anomali ──────────────────────────────────────────
def test_home_profit_walk_and_compare_follow_context(db, app):
    """Beranda pemilik, Profit Walk, dan Period Compare dulu selalu Group. Kini mengikuti brand/toko; akun terbatas
    hanya boleh konteks yang seluruhnya di dalam lingkupnya (selain itu tetap 403)."""
    async def go():
        await _shops(db)
        await _three_store_sales(db)

        async def data(path, uid="eks"):
            r = await _get(app, f"/api/executive/{path}", _u(uid))
            assert r.status_code == 200, (path, uid, r.text)
            return r.json()["data"]

        async def denied(path, uid):
            r = await _get(app, f"/api/executive/{path}", _u(uid))
            assert r.status_code == 403, (path, uid, r.text)

        def revenue(d):
            return d["summary"]["revenue"]

        def compare(d):
            return next(m for m in d["metrics"] if m["metric"] == "revenue")["values"]["mtd"]

        assert (await data("home"))["summary"]["sales_mtd"] == 16 * 175_000
        assert (await data("home?brand_id=b-2"))["summary"]["sales_mtd"] == 16 * 25_000
        assert (await data("home?outlet_id=o-2"))["summary"]["sales_mtd"] == 16 * 50_000
        for path, value in (("profit-walk", revenue), ("period-compare", compare)):
            assert value(await data(path)) == 16 * 175_000
            assert value(await data(f"{path}?brand_id=b-1")) == 16 * 150_000
            assert value(await data(f"{path}?outlet_id=o-3")) == 16 * 25_000
            assert value(await data(f"{path}?outlet_id=o-1", "satu")) == 16 * 100_000
        for path in ("home", "profit-walk", "period-compare"):
            for q in ("", "?brand_id=b-1", "?brand_id=b-2", "?outlet_id=o-3"):
                await denied(path + q, "satu")
        await denied("ap-aging-summary", "satu")
        assert (await data("home?brand_id=b-2", "tiga"))["summary"]["sales_mtd"] == 16 * 25_000
    run(go())


def test_cash_projection_starts_from_the_filtered_balance(db, app):
    """M-063: saldo awal proyeksi 728 jt (Group) padahal kartu di atasnya 715 jt (konteks brand)."""
    from services import cash_position_service as cps

    async def go():
        await _shops(db)
        for code, outlet, bal in (("K1", O1, 1_000_000), ("K3", O3, 400_000)):
            acc = await cps.create_account({"code": code, "name": code, "type": "petty_cash", "outlet_id": outlet}, user=A)
            await cps.update_balance(acc["id"], bal, user=A)

        async def both(q):
            pos = await _get(app, f"/api/finance/cash/position{q}", _u("eks"))
            proj = await _get(app, f"/api/finance/cash/position/projection{q}", _u("eks"))
            assert pos.status_code == proj.status_code == 200, (pos.text, proj.text)
            return pos.json()["data"]["net_liquid_cash"], proj.json()["data"]["start_balance"]

        assert await both("") == (1_400_000, 1_400_000)
        assert await both("?brand_id=b-2") == (400_000, 400_000)
        assert await both("?outlet_id=o-1") == (1_000_000, 1_000_000)
        r = await _get(app, "/api/finance/cash/position/projection", _u("satu"))
        assert r.status_code == 403, r.text
    run(go())


def test_ai_answers_stay_in_the_askers_scope(db):
    """Saudara M-063: Tanya Jawab eksekutif memakai angka semua toko untuk penanya satu toko."""
    from services import ai_executive_qa_service as qa
    from tests.test_scope_authz import _as

    async def go():
        await _shops(db)
        await _three_store_sales(db)
        satu, eks = await _as(db, "satu"), await _as(db, "eks")
        tools = {k: v["fn"] for k, v in qa.TOOL_REGISTRY.items()}
        assert (await tools["get_kpis"]({}, user=satu))["sales_mtd"] == 16 * 100_000
        assert (await tools["get_kpis"]({}, user=eks))["sales_mtd"] == 16 * 175_000
        assert (await tools["get_sales_trend"]({"days": 7}, user=satu))["total"] == 7 * 100_000
        assert (await tools["get_brand_mix"]({}, user=satu))["grand_total"] == 16 * 100_000
        assert (await tools["get_pl_summary"]({}, user=satu))["revenue"] == 16 * 100_000
        assert (await tools["get_anomalies"]({}, user=satu))["mean"] == 100_000
        assert "error" in await tools["get_ap_aging"]({}, user=satu)
        assert "error" in await tools["get_outlet_drilldown"]({"outlet_id": O3}, user=satu)
        assert "error" not in await tools["get_outlet_drilldown"]({"outlet_id": O1}, user=satu)
    run(go())


def test_anomaly_and_guard_widgets_follow_context(db, app):
    from services._anomaly.storage_notif import upsert_event

    async def go():
        await _shops(db)
        for o in (O1, O2, O3):
            await upsert_event({"type": "price_spike", "source_type": "goods_receipt", "source_id": f"s-{o}",
                                "severity": "severe", "outlet_id": o, "title": f"Harga {o}"})

        async def count(q, uid):
            r = await _get(app, f"/api/anomalies/summary{q}", _u(uid))
            assert r.status_code == 200, r.text
            d = r.json()["data"]
            return (d.get("counts") or d)["total"]

        assert await count("", "eks") == 3
        assert await count("?brand_id=b-1", "eks") == 2
        assert await count("?outlet_id=o-3", "eks") == 1
        assert await count("?outlet_ids=o-1,o-3", "eks") == 2          # filter lokal Sales Analytics
        assert await count("?brand_ids=b-2", "eks") == 1
        assert await count("?outlet_ids=o-1,o-3", "satu") == 1
        assert await count("", "satu") == 1
        assert await count("?outlet_id=o-3", "satu") == 0
        assert await count("?brand_id=b-2", "satu") == 0
        for q in ("", "?brand_id=b-1", "?outlet_id=o-3"):
            assert (await _get(app, f"/api/forecasting/guard/activity{q}", _u("satu"))).status_code == 200
    run(go())


def test_pivot_follows_context_and_scope(db, app):
    """M-063: Pivot dulu menjumlahkan semua toko untuk siapa pun. Bergantung pada `pivot_matrix(outlet_ids=)` (paket G)."""
    async def go():
        await _shops(db)
        await _three_store_sales(db)

        async def grand(q, uid):
            r = await _get(app, "/api/reports/pivot?dim_x=month&dim_y=outlet&metric=sales&period_from=2026-12-01"
                                f"&period_to=2026-12-31{q}", _u(uid))
            assert r.status_code == 200, r.text
            return r.json()["data"]["grand_total"]

        assert await grand("", "eks") == 16 * 175_000
        assert await grand("&brand_id=b-1", "eks") == 16 * 150_000
        assert await grand("&outlet_id=o-3", "eks") == 16 * 25_000
        assert await grand("", "satu") == 16 * 100_000
        assert await grand("&outlet_id=o-3", "satu") == 0
    run(go())


async def _post(app, path: str, body: dict, user: dict):
    import httpx

    from core.security import create_access_token
    h = {"Authorization": f"Bearer {create_access_token(user['id'], {'email': user['email'], 'tv': 0})}"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        return await c.post(path, headers=h, json=body)


def test_reports_without_outlet_show_nothing(db, app):
    """`/api/reports`: `[]` (pengguna tanpa toko) dulu dibaca report builder sebagai "tanpa filter" = semua toko; toko/brand
    di luar lingkup diganti diam-diam; ekspor Excel builder tidak dibatasi sama sekali. Kini None = Group, selain itu kosong."""
    from io import BytesIO

    from openpyxl import load_workbook

    async def go():
        await _shops(db)
        await _three_store_sales(db)
        await db.users.insert_one({"id": "bintang", "email": "bintang@uji.test", "full_name": "bintang", "status": "active",
                                   "is_active": True, "deleted_at": None, "role_ids": ["r-eks"], "outlet_ids": ["*"]})
        base = {"dimensions": ["outlet"], "metrics": ["sales"], "period_from": "2026-12-01", "period_to": "2026-12-31"}
        month = 16

        async def builder(uid, **kw):
            r = await _post(app, "/api/reports/builder/run", {**base, **kw}, _u(uid))
            assert r.status_code == 200, r.text
            return sum(x["sales"] for x in r.json()["data"]["rows"])

        async def excel(uid, **kw):
            r = await _post(app, "/api/reports/builder/run.xlsx", {**base, **kw}, _u(uid))
            assert r.status_code == 200, r.text
            cells = [c for ws in load_workbook(BytesIO(r.content)) for row in ws.iter_rows(values_only=True) for c in row]
            return {o for o in ("Toko Dua", "Toko Tiga") if o in cells}

        async def compare(uid, q=""):
            r = await _get(app, f"/api/reports/comparatives?metric=sales&period=2026-12{q}", _u(uid))
            assert r.status_code == 200, r.text
            return r.json()["data"]["current"]

        async def daily(uid, q=""):
            r = await _get(app, f"/api/reports/sales/daily-sales?date_from=2026-12-01&date_to=2026-12-31{q}", _u(uid))
            assert r.status_code == 200, r.text
            return r.json()["meta"]["grand_total"]

        for get in (builder, compare, daily):
            assert await get("eks") == month * 175_000, get.__name__
            assert await get("bintang") == month * 175_000, get.__name__          # hibah "*" = Group
            assert await get("satu") == month * 100_000, get.__name__
            assert await get("kosong") == 0, get.__name__                         # dulu: semua toko
        assert await builder("eks", brand_ids=["b-2"]) == month * 25_000          # dulu diabaikan bila tanpa `brand_ids`
        assert await builder("eks", outlet_ids=["o-3"]) == month * 25_000
        assert await builder("satu", outlet_ids=["o-3"]) == 0                     # dulu diganti "semua toko saya"
        assert await builder("satu", brand_ids=["b-2"]) == 0
        for get in (compare, daily):
            assert await get("satu", "&outlet_id=o-3&outlet_ids=o-3") == 0, get.__name__
            assert await get("eks", "&brand_id=b-2&brand_ids=b-2") == month * 25_000, get.__name__
        assert await excel("eks") == {"Toko Dua", "Toko Tiga"}
        assert await excel("kosong") == set()
        assert await excel("satu") == set()
        assert await excel("satu", outlet_ids=["o-3"]) == set()
    run(go())


def test_period_compare_and_trend_end_on_the_same_day(db):
    """Satu definisi "hari lengkap" (`sales_days`): 23 Des baru 2 dari 3 toko → tren dan pembanding bulan sama-sama berhenti
    di 22 Des; begitu toko ketiga divalidasi keduanya pindah ke 23 Des."""
    from services import executive_service as ex
    from services.period_compare import compare_window

    async def go():
        await _shops(db)
        for d in _range("2026-11-01", "2026-12-23"):
            for o, amount in ((O1, 100_000), (O2, 50_000), (O3, 25_000)):
                if (d, o) != ("2026-12-23", O3):
                    await _sell(db, o, d, amount)
        for last, late in (("2026-12-22", False), ("2026-12-23", True)):
            if late:
                await _sell(db, O3, "2026-12-23", 25_000)
            w = await compare_window("2026-12")
            assert (w.date_to, w.prev_to) == (last, last.replace("-12-", "-11-"))
            assert (await ex.sales_trend.__wrapped__(days=7))["end"] == last
        assert (await compare_window("2026-12", brand=["b-2"])).date_to == "2026-12-23"
    run(go())
