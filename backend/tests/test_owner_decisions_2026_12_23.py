"""Keputusan pemilik 2026-12-23 + temuan saat menerapkannya — tanpa jaringan.

- Kas kecil: tutup harian ditahan oleh transaksi yang MENUNGGU persetujuan (dulu memeriksa status "draft" yang tidak pernah
  ditulis). Karena menahan, harus ada jalan keluar: route tolak (`POST /petty-cash/{id}/reject`), dulu tidak ada.
- Lingkup toko: menyetujui kas kecil / urgent purchase toko di luar lingkup pengguna dulu berhasil → kini 404.
- KPI Revenue drilldown brand = revenue neto buku besar (sama dengan GP%/Net & drilldown toko); kotor di `gross_sales`.
- Bulan & hari pemakaian AI = WIB (dulu UTC: 00:00–06:59 WIB tanggal 1 masuk anggaran bulan lalu, sedangkan layar sudah
  meminta bulan baru).
"""
import pytest

from tests.inprocess_api import client, fresh_db, make_user, run

DAY = "2026-12-14"
KEPUTUSAN = ["finance.payment.approve", "outlet.daily_sales.validate"]


@pytest.fixture()
def db(monkeypatch):
    from services import gl_mapping
    mdb = fresh_db(monkeypatch, "keputusan_1223")
    gl_mapping.invalidate_cache()

    async def seed():
        from seed import seed_production as sp
        await sp.init_production(email="pemilik@contoh.com", password="Uji#Acak-2026x")
        for oid, brand in (("o-1", "b-1"), ("o-2", "b-1")):
            await mdb.outlets.insert_one({"id": oid, "code": oid.upper(), "name": f"Toko {oid}", "brand_id": brand,
                                          "status": "active", "deleted_at": None})
        await mdb.brands.insert_one({"id": "b-1", "code": "B1", "name": "Brand 1", "deleted_at": None})
    run(seed())
    return mdb


async def _isi_ulang(c, h, outlet="o-1", amount=500_000):
    r = await c.post("/api/outlet/petty-cash", headers=h, json={
        "outlet_id": outlet, "txn_date": DAY, "type": "replenish", "amount": amount, "description": "Isi ulang"})
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _butir_kas(c, h, outlet="o-1"):
    r = await c.get("/api/outlet/daily-close/status", headers=h, params={"outlet_id": outlet, "date": DAY})
    assert r.status_code == 200, r.text
    return next(i for i in r.json()["data"]["items"] if i["key"] == "petty_cash")


def test_kas_kecil_menunggu_menahan_tutup_harian_lalu_tolak_membebaskan(db):
    async def go():
        kasir = await make_user(db, ["outlet.petty_cash.create", "outlet.petty_cash.read", "outlet.daily_close.execute",
                                     "outlet.daily_close.read"], outlet_ids=["o-1"])
        fin = await make_user(db, KEPUTUSAN, outlet_ids=["*"])
        async with client() as c:
            out = {"awal": await _butir_kas(c, kasir)}
            t = await _isi_ulang(c, kasir)
            out["menunggu"] = await _butir_kas(c, kasir)
            url = f"/api/outlet/petty-cash/{t['id']}/reject"
            out["tanpa_alasan"] = (await c.post(url, headers=fin, json={"reason": "  "})).status_code
            out["tanpa_izin"] = (await c.post(url, headers=kasir, json={"reason": "x"})).status_code
            r = await c.post(url, headers=fin, json={"reason": "Nominal salah input"})
            out["tolak"] = (r.status_code, r.json()["data"]["status"], r.json()["data"]["rejected_reason"])
            out["sesudah"] = await _butir_kas(c, kasir)
            out["tolak_lagi"] = (await c.post(url, headers=fin, json={"reason": "lagi"})).status_code
            out["setujui_yang_ditolak"] = (await c.post(url.replace("reject", "approve"), headers=fin)).status_code
        out["je"] = await db.journal_entries.count_documents({})
        out["audit"] = await db.audit_log.count_documents({"entity_type": "petty_cash", "action": "reject"})
        from services import outlet_service
        out["saldo"] = await outlet_service.petty_cash_balance("o-1")
        return out
    o = run(go())
    assert o["awal"]["ok"] and o["awal"]["pending_count"] == 0
    assert not o["menunggu"]["ok"] and o["menunggu"]["pending_count"] == 1 and "menunggu persetujuan" in o["menunggu"]["label"]
    assert o["tanpa_alasan"] == 400 and o["tanpa_izin"] == 403
    assert o["tolak"] == (200, "rejected", "Nominal salah input")
    assert o["sesudah"]["ok"] and o["sesudah"]["txn_count"] == 0
    assert o["tolak_lagi"] == 409 and o["setujui_yang_ditolak"] in (400, 409)
    assert (o["je"], o["audit"], o["saldo"]) == (0, 1, 0)


def test_kas_kecil_disetujui_juga_membebaskan(db):
    async def go():
        kasir = await make_user(db, ["outlet.petty_cash.create", "outlet.petty_cash.read", "outlet.daily_close.execute",
                                     "outlet.daily_close.read"], outlet_ids=["o-1"])
        fin = await make_user(db, KEPUTUSAN, outlet_ids=["*"])
        async with client() as c:
            t = await _isi_ulang(c, kasir)
            r = await c.post(f"/api/outlet/petty-cash/{t['id']}/approve", headers=fin)
            return r.status_code, r.text[:200], await _butir_kas(c, kasir)
    code, text, item = run(go())
    assert code == 200, text
    assert item["ok"] and item["txn_count"] == 1 and item["balance"] == 500_000


def test_kas_kecil_masuk_pusat_persetujuan_untuk_penyetujunya(db):
    """Yang menahan tutup harian harus terlihat penyetujunya. Dulu tidak ada di antrean, dan Finance Manager (satu-satunya
    peran bawaan yang berwenang) tidak bisa membuka daftar kas kecil sama sekali."""
    async def go():
        roles = {r["code"]: r["permissions"] async for r in db.roles.find({})}
        kasir = await make_user(db, ["outlet.petty_cash.create"], outlet_ids=["o-1"])
        fm = await make_user(db, roles["FINANCE_MANAGER"], outlet_ids=["*"])
        fm_lain = await make_user(db, roles["FINANCE_MANAGER"], outlet_ids=["o-2"])
        owner = await make_user(db, roles["OWNER"], outlet_ids=["*"])           # hanya salah satu dari dua izin
        async with client() as c:
            t1, t2 = await _isi_ulang(c, kasir), await _isi_ulang(c, kasir, amount=75_000)

            async def antrean(h):
                r = await c.get("/api/approvals/queue", headers=h, params={"entity_type": "petty_cash"})
                assert r.status_code == 200, r.text
                return r.json()["data"]

            async def putuskan(h, t, action, **x):
                return await c.post("/api/approvals/quick-action", headers=h,
                                    json={"entity_type": "petty_cash", "entity_id": t["id"], "action": action, **x})
            q = await antrean(fm)
            lain, own = await antrean(fm_lain), await antrean(owner)
            daftar = (await c.get("/api/outlet/petty-cash", headers=fm)).status_code
            tolak = [(await putuskan(h, t1, "approve")).status_code for h in (owner, fm_lain)]
            ok = [(await putuskan(fm, t1, "approve")).status_code,
                  (await putuskan(fm, t2, "reject", reason="Ganda")).status_code]
            sisa = await antrean(fm)
        st = {d["id"]: d["status"] async for d in db.petty_cash_transactions.find({})}
        return q, lain, own, daftar, tolak, ok, sisa, st[t1["id"]], st[t2["id"]]
    q, lain, own, daftar, tolak, ok, sisa, s1, s2 = run(go())
    assert sorted(x["amount"] for x in q) == [75_000, 500_000]
    assert {(x["outlet_name"], x["label"], x["link"]) for x in q} == {("Toko o-1", "Kas Kecil", "/outlet/petty-cash")}
    assert lain == [] and own == [] and daftar == 200
    assert tolak == [403, 404] and ok == [200, 200] and sisa == [] and (s1, s2) == ("posted", "rejected")


def test_pembuat_kas_kecil_tidak_menyetujui_sendiri_kecuali_override_eksplisit(db):
    async def go():
        semua = [*KEPUTUSAN, "outlet.petty_cash.create"]
        a = await make_user(db, semua, outlet_ids=["*"])
        b = await make_user(db, [*semua, "finance.sod.override"], outlet_ids=["*"])
        async with client() as c:
            out = []
            for h in (a, b):
                t = await _isi_ulang(c, h)
                q = (await c.get("/api/approvals/queue", headers=h, params={"entity_type": "petty_cash"})).json()["data"]
                r = await c.post(f"/api/outlet/petty-cash/{t['id']}/approve", headers=h)
                out.append((t["id"] in {x["entity_id"] for x in q}, r.status_code))
        return out, await db.audit_log.count_documents({"action": "sod_override", "entity_type": "petty_cash"})
    assert run(go()) == ([(False, 403), (True, 200)], 1)


def test_setujui_tolak_bersamaan_hanya_satu_keputusan(db, monkeypatch):
    from tests.race import race, yield_db_ops

    async def go():
        kasir = await make_user(db, ["outlet.petty_cash.create"], outlet_ids=["o-1"])
        fin = await make_user(db, KEPUTUSAN, outlet_ids=["*"])
        async with client() as c:
            t = await _isi_ulang(c, kasir)
        yield_db_ops(monkeypatch)

        async def kirim(url, body=None):
            async with client() as c:
                return await c.post(url, headers=fin, json=body)
        rs, galat = await race(
            kirim(f"/api/outlet/petty-cash/{t['id']}/approve"), kirim(f"/api/outlet/petty-cash/{t['id']}/reject", {"reason": "a"}),
            kirim(f"/api/outlet/petty-cash/{t['id']}/approve"), kirim(f"/api/outlet/petty-cash/{t['id']}/reject", {"reason": "b"}))
        assert not galat
        doc = await db.petty_cash_transactions.find_one({"id": t["id"]})
        return [r.status_code for r in rs], doc["status"], await db.journal_entries.count_documents({})
    codes, status, je = run(go())
    assert codes.count(200) == 1, codes
    assert (status, je) in {("posted", 1), ("rejected", 0)}


async def _urgent(c, h, akun, total=120_000):
    r = await c.post("/api/outlet/urgent-purchases", headers=h, json={
        "outlet_id": "o-1", "purchase_date": DAY, "vendor_text": "Warung Bu Sri",
        "items": [{"name": "Gas 3 kg", "qty": 1, "unit": "tabung", "cost": total, "total": total, "gl_account_id": akun}]})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_urgent_purchase_terlihat_dan_bisa_diputuskan_penyetujunya(db):
    """Dulu GM/Finance Manager/Owner berwenang menyetujui tetapi daftar & antreannya tertutup bagi mereka, dan tidak ada
    jalan menolak: hanya Super Admin yang praktis bisa memutuskan."""
    async def go():
        roles = {r["code"]: r["permissions"] async for r in db.roles.find({})}
        akun = (await db.chart_of_accounts.find_one({"type": "expense", "is_postable": True}))["id"]
        toko = await make_user(db, ["outlet.urgent_purchase.create"], outlet_ids=["o-1"])
        lain = await make_user(db, roles["FINANCE_MANAGER"], outlet_ids=["o-2"])
        out = []
        async with client() as c:
            for kode in ("GM", "FINANCE_MANAGER", "OWNER"):
                h = await make_user(db, roles[kode], outlet_ids=["*"])
                a, b = await _urgent(c, toko, akun), await _urgent(c, toko, akun, 45_000)

                async def putuskan(u, d, action, **x):
                    r = await c.post("/api/approvals/quick-action", headers=u,
                                     json={"entity_type": "urgent_purchase", "entity_id": d["id"], "action": action, **x})
                    return r.status_code

                async def antrean(u):
                    r = await c.get("/api/approvals/queue", headers=u, params={"entity_type": "urgent_purchase"})
                    return sorted((x["amount"], x["outlet_name"], x["link"]) for x in r.json()["data"])
                url = f"/api/outlet/urgent-purchases/{b['id']}/reject"
                out.append((await antrean(h), await antrean(lain),
                            (await c.get("/api/outlet/urgent-purchases", headers=h)).status_code,
                            await putuskan(lain, a, "approve"), (await c.post(url, headers=toko, json={"reason": "x"})).status_code,
                            (await c.post(url, headers=h, json={"reason": " "})).status_code,
                            await putuskan(h, a, "approve"), await putuskan(h, b, "reject", reason="Struk tidak sesuai"),
                            (await c.post(url, headers=h, json={"reason": "lagi"})).status_code, await antrean(h)))
        docs = [(d["status"], d.get("rejected_reason")) async for d in db.urgent_purchases.find({})]
        return out, sorted(docs, key=str), await db.journal_entries.count_documents({"source_type": "urgent_purchase"})
    out, docs, je = run(go())
    link = "/outlet/urgent-purchase"
    for baris in out:
        assert baris == ([(45_000, "Toko o-1", link), (120_000, "Toko o-1", link)], [], 200, 404, 403, 400, 200, 200, 409, [])
    assert docs == [("approved", None)] * 3 + [("rejected", "Struk tidak sesuai")] * 3 and je == 3


def test_setujui_tolak_urgent_purchase_bersamaan_hanya_satu_keputusan(db, monkeypatch):
    from tests.race import race, yield_db_ops

    async def go():
        akun = (await db.chart_of_accounts.find_one({"type": "expense", "is_postable": True}))["id"]
        toko = await make_user(db, ["outlet.urgent_purchase.create"], outlet_ids=["o-1"])
        fin = await make_user(db, KEPUTUSAN, outlet_ids=["*"])
        async with client() as c:
            up = await _urgent(c, toko, akun)
        yield_db_ops(monkeypatch)

        async def kirim(url, body=None):
            async with client() as c:
                return await c.post(url, headers=fin, json=body)
        rs, galat = await race(
            kirim(f"/api/outlet/urgent-purchases/{up['id']}/reject", {"reason": "a"}), kirim(f"/api/outlet/urgent-purchases/{up['id']}/approve"),
            kirim(f"/api/outlet/urgent-purchases/{up['id']}/reject", {"reason": "b"}), kirim(f"/api/outlet/urgent-purchases/{up['id']}/approve"))
        assert not galat
        return ([r.status_code for r in rs], (await db.urgent_purchases.find_one({"id": up["id"]}))["status"],
                await db.journal_entries.count_documents({}))
    codes, status, je = run(go())
    assert codes.count(200) == 1, codes
    assert (status, je) in {("approved", 1), ("rejected", 0)}


def test_setujui_di_luar_lingkup_toko_ditolak(db):
    async def go():
        kasir = await make_user(db, ["outlet.petty_cash.create", "outlet.urgent_purchase.create"], outlet_ids=["o-2"])
        fin_a = await make_user(db, KEPUTUSAN, outlet_ids=["o-1"])             # hanya toko o-1
        async with client() as c:
            t = await _isi_ulang(c, kasir, outlet="o-2")
            await db.urgent_purchases.insert_one({"id": "up-1", "outlet_id": "o-2", "status": "submitted", "created_by": "x",
                                                  "deleted_at": None})
            codes = [(await c.post(f"/api/outlet/petty-cash/{t['id']}/approve", headers=fin_a)).status_code,
                     (await c.post(f"/api/outlet/petty-cash/{t['id']}/reject", headers=fin_a, json={"reason": "x"})).status_code,
                     (await c.post("/api/outlet/urgent-purchases/up-1/approve", headers=fin_a)).status_code]
        return codes, (await db.petty_cash_transactions.find_one({"id": t["id"]}))["status"]
    assert run(go()) == ([404, 404, 404], "pending_approval")


def test_revenue_drilldown_brand_dari_buku_besar(db, monkeypatch):
    """Penjualan kotor 1.155.000 (incl. PB1 + service) → revenue neto GL 1.000.000; kartu brand = tab biaya = drilldown toko."""
    from core.money import dual
    from services._exec_drilldown.brand_drilldown import brand_drilldown
    from services._finance import reports

    async def pl(*, period, compare_prev, outlet_id):
        v = 1_000_000 if outlet_id == "o-1" else 0
        return {"revenue": {"total": v}, "cogs": {"total": v * 0.35}, "expense": {"total": v * 0.2}}
    monkeypatch.setattr(reports, "profit_loss", pl)

    async def go():
        await db.daily_sales.insert_one({
            "id": "ds-1", "outlet_id": "o-1", "sales_date": DAY, "status": "validated", "transaction_count": 12,
            **dual("grand_total", 115_500_000), **dual("tax_amount", 10_500_000), **dual("service_charge", 5_000_000),
            "deleted_at": None})
        return (await brand_drilldown(brand_id="b-1", period=DAY[:7]),
                await brand_drilldown(brand_id="b-1", period="2026-01"))
    d, kosong = run(go())
    k = d["kpis"]
    assert k["revenue_mtd"] == 1_000_000 == d["cost_structure"]["revenue"]
    assert k["gross_sales"] == 1_155_000 and k["gp_pct"] == 65.0 and k["net"] == 450_000
    assert d["outlets"][0]["share_pct"] == 100.0
    assert kosong["kpis"]["gross_sales"] == 0


def test_pemakaian_ai_bulan_dan_hari_wib(db, monkeypatch):
    """1 Jan 2027 02:00 WIB = 31 Des 2026 19:00 UTC → bulan 2027-01, hari 2027-01-01."""
    from datetime import datetime, timezone

    from core import clock
    from services.ai import client as ai, stats
    now = datetime(2026, 12, 31, 19, 0, tzinfo=timezone.utc)

    class _Jam(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    monkeypatch.setattr(clock, "datetime", _Jam)

    async def go():
        await ai.record_usage(feature="agent", user_id="u-1", model="claude-opus-5-5",
                              usage={"input_tokens": 1_000_000, "output_tokens": 0})
        row = await db.ai_usage.find_one({"user_id": "u-1"})
        return row, await stats.usage_report(), await ai.user_month_cost("u-1"), await ai.user_month_cost("u-1", "2026-12")
    row, rep, jan, des = run(go())
    assert row["ts"].startswith("2026-12-31T19:00") and row["month"] == "2027-01"
    assert rep["month"] == "2027-01" and [d["date"] for d in rep["daily"]] == ["2027-01-01"]
    assert jan == row["cost_usd"] > 0 and des == 0
