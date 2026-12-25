"""Keputusan pemilik 2026-12-25, paket F: saldo kas = pembukuan (M-005), perkiraan penjualan di ramalan kas (M-002), Revenue
tanpa service charge & pajak di semua layar (M-042), tanda belum opname (M-030), uang tertahan (M-006).

Tanpa jaringan. Penjualan, setoran, opname, dan mutasi bank dibuat lewat produsen aslinya; jam beku Kamis 24 Des 2026 WIB."""
import pytest

from tests.test_p2_finance_controls import A, B
from tests.test_p3_money_f3 import _get, _sales, run
from tests.test_uat_k import O1, O2, O3, _range, _sell, _shops, _u, app, db  # noqa: F401 — fixture dipakai bersama

DEC = "2026-12"


async def _data(app, path, uid="eks", status=200):  # noqa: F811
    r = await _get(app, path, _u(uid))
    assert r.status_code == status, (path, uid, r.text)
    return r.json().get("data")


async def _sale_with_voucher(outlet: str, day: str, code: str) -> dict:
    """Makanan 1 jt + service charge 50 rb + pajak 105 rb − voucher 100 rb = diterima 1.055.000, penjualan 900.000."""
    from core.db import get_db
    from services import outlet_service as os_
    cash = (await get_db().payment_methods.find_one({"code": "CASH"}))["id"]
    ds = await os_.upsert_daily_sales_draft({
        "outlet_id": outlet, "sales_date": day, "transaction_count": 10, "service_charge": 50_000, "tax_amount": 105_000,
        "voucher_code": code, "channels": [{"channel": "dine_in", "gross": 1_000_000, "discount": 0, "net": 1_000_000}],
        "revenue_buckets": [{"bucket": "food", "amount": 1_000_000}],
        "payment_breakdown": [{"payment_method_id": cash, "amount": 1_055_000}]}, user=A)
    await os_.submit_daily_sales(ds["id"], user=A)
    return await os_.validate_daily_sales(ds["id"], user=B)


async def _voucher(db) -> str:
    from tests.test_uat_j_2 import _member, _redeem, _reward, client, make_user
    adm = await make_user(db, ["*"])
    async with client() as c:
        rw = await _reward(c, adm, discount_type="fixed", discount_value=100_000)
        return (await _redeem(c, await _member(c, adm), rw["id"]))["voucher_code"]


# ───────────────────────────── M-042 ─────────────────────────────

def test_revenue_is_the_profit_and_loss_figure_on_every_screen(db, app):  # noqa: F811
    """Bulan dengan service charge, pajak, dan diskon voucher: semua layar = pendapatan Laba Rugi. Dulu separuh layar memakai
    total yang dibayar tamu, jadi bulan yang sama punya dua angka."""
    from services import owner_digest_service as od, reports_excel_sales_service as rx
    from services._finance.home import finance_home
    from services._finance.reports import profit_loss
    from services._hr import incentive
    from services._reports_analytics.report_builder import report_builder
    from services.daily_briefing_service import _aggregate_briefing_data

    async def go():
        await _shops(db)
        ds = await _sale_with_voucher(O1, "2026-12-23", await _voucher(db))
        assert ds["grand_total"] == 1_055_000
        await _sales(db, O2, "2026-12-23", (500_000, 0, 0), [("CASH", 575_000)], sc=25_000, tax=50_000)
        want = {s["key"]: s for s in (await profit_loss(period=DEC))["sections"]}["revenue"]["total"]
        assert want == 1_400_000                                        # 900.000 + 500.000; diterima 1.630.000

        payload = await od.build_digest_payload(None)
        trend = await _data(app, "/api/executive/sales-trend?days=7")
        rb = await report_builder(dimensions=["outlet"], metrics=["sales", "cogs", "gross_profit"], period_from="2026-12-01",
                                  period_to="2026-12-31")
        brand = await _data(app, f"/api/executive/brand/b-1/drilldown?period={DEC}")
        got = {
            "executive": (await _data(app, "/api/executive/kpis"))["sales_mtd"],
            "beranda pemilik": (await _data(app, "/api/executive/home"))["summary"]["sales_mtd"],
            "brand mix": (await _data(app, "/api/executive/brand-mix"))["grand_total"],
            "brand drilldown": brand["kpis"]["revenue_mtd"],
            "digest": payload["mtd_revenue"], "digest kemarin": payload["yesterday_total"],
            "briefing": (await _aggregate_briefing_data(None))["mtd_revenue"],
            "beranda keuangan": (await finance_home())["revenue_mtd"],
            "tren": trend["total"], "pembuat laporan": rb["totals"]["sales"],
            "profit walk": (await _data(app, "/api/executive/profit-walk"))["summary"]["revenue"],
            "laporan harian": sum(r["net_sales"] for r in await rx.daily_sales_rows(date_from="2026-12-01", date_to="2026-12-31")),
        }
        assert got == dict.fromkeys(got, want)
        assert brand["kpis"]["gross_sales"] == 1_630_000                # "Total diterima" tetap tersedia
        assert {r["dim_outlet"]: r["sales"] for r in rb["rows"]} == {"Toko Satu": 900_000, "Toko Dua": 500_000}
        text = od.render_telegram_text(payload)
        assert "Revenue bulan ini:* Rp 1.400.000" in text and "Revenue Kemarin:* Rp 1.400.000" in text

        await db.employees.insert_one({"id": "e-1", "code": "E-1", "full_name": "Penerima", "outlet_id": O1, "status": "active",
                                       "deleted_at": None})
        sch = await incentive.create_scheme({"code": "INS", "name": "Insentif", "scope_type": "outlet", "scope_id": O1,
                                             "rule_type": "pct_of_sales", "rule_data": {"pct": 0.01}, "employee_ids": ["e-1"]},
                                            user=B)
        assert (await incentive.calculate_incentive({"scheme_id": sch["id"], "period": DEC}, user=B))["base_sales"] == 900_000
    run(go())


def test_sales_reports_explain_revenue_without_a_store(db, app):  # noqa: F811
    """Laporan per toko lebih kecil dari Laba Rugi bila ada pendapatan tanpa toko: selisihnya disebut, bukan dibiarkan."""
    import io

    from openpyxl import load_workbook
    from services._finance.journals import post_manual_journal
    from tests.test_p2_finance_controls import SOLO

    async def income(ctx, amount, outlet=None):
        await post_manual_journal({"entry_date": "2026-12-20", "description": "Pendapatan sewa", "lines": [
            {"coa_id": ctx["coa"]["1110"], "dr": amount, "cr": 0},
            {"coa_id": ctx["coa"]["4001"], "dr": 0, "cr": amount, **({"dim_outlet": outlet} if outlet else {})}]}, user=SOLO)

    async def preview(uid="eks", more=""):
        r = await _get(app, f"/api/reports/sales/daily-sales?date_from=2026-12-01&date_to=2026-12-31{more}", _u(uid))
        assert r.status_code == 200, r.text
        return r.json()["meta"]

    async def last_line(path):
        r = await _get(app, f"/api/reports/{path}?date_from=2026-12-01&date_to=2026-12-31", _u("eks"))
        assert r.status_code == 200, r.text
        ws = load_workbook(io.BytesIO(r.content)).active
        return next(v for v in (ws.cell(row=i, column=1).value for i in range(ws.max_row, 0, -1)) if v)

    async def go():
        ctx = await _shops(db)
        await _sell(db, O1, "2026-12-20", 1_000_000)
        assert (await preview())["outside_note"] is None                # sama dengan Laba Rugi → tidak ada yang perlu dijelaskan
        await income(ctx, 300_000)
        note = "Revenue di Laba Rugi Rp 1.300.000. Tidak termasuk di laporan ini: Rp 300.000 pendapatan tanpa toko (Pusat)."
        assert (await preview())["outside_note"] == note
        assert await last_line("sales/daily-sales.xlsx") == note and await last_line("outlet/performance.xlsx") == note
        await income(ctx, 50_000, O1)
        assert (await preview())["outside_note"].endswith(
            "Rp 300.000 pendapatan tanpa toko (Pusat) dan Rp 50.000 pendapatan toko dari jurnal, bukan penjualan harian.")
        # laporan yang memang disaring atau pembaca satu toko: angka Group tidak ikut bocor
        assert (await preview(more=f"&outlet_ids={O1}"))["outside_note"] is None
        assert (await preview("satu"))["outside_note"] is None
        await db.roles.insert_one({"id": "r-beli", "code": "UJI_BELI", "deleted_at": None, "permissions": ["procurement.vendor.scorecard"]})
        await db.users.insert_one({"id": "beli", "email": "beli@uji.test", "full_name": "beli", "status": "active", "is_active": True,
                                   "deleted_at": None, "role_ids": ["r-beli"], "outlet_ids": [O1, O2, O3]})
        assert (await preview("beli"))["outside_note"] == "Pendapatan yang dicatat tanpa toko (Pusat) tidak termasuk di laporan ini."
    run(go())


def test_ai_sales_metric_is_net_sales(db):  # noqa: F811
    """Asisten AI: "penjualan" = net_sales; total yang dibayar tamu diberi nama total diterima."""
    from services.ai.agent import datasets
    d = datasets.DATASETS["sales_daily"]
    fn, label = d.computed["net_sales"]
    assert fn({"grand_total": 1_055_000, "service_charge": 50_000, "tax_amount": 105_000}) == 900_000
    assert "tanpa service charge" in label and "diterima" in d.fields["grand_total"].label


# ───────────────────────────── M-005 ─────────────────────────────

def test_cash_balance_is_the_books_on_every_screen(db, app):  # noqa: F811
    """Dulu Cash Position = angka ketikan tangan, Kas & Bank = pembukuan. Kini satu: pembukuan; ketikan & mutasi bank hanya
    pembanding, dan akun yang belum dihubungkan disebut, tidak dijumlahkan."""
    from services import cash_bank_service as cb, cash_position_service as cps, daily_briefing_service as brief, owner_digest_service as od
    from services._bank_recon.session import create_session_from_rows

    async def go():
        ctx = await _shops(db)
        await _sell(db, O1, "2026-12-20", 1_000_000)
        await _sell(db, O3, "2026-12-21", 400_000)
        t = await cb.create_transfer({"from_account_id": ctx["kas"]["id"], "to_account_id": ctx["bank"]["id"], "amount": 700_000,
                                      "date": "2026-12-22", "outlet_id": O1}, user=A)
        await cb.approve_transfer(t["id"], user=B)
        await cps.create_account({"code": "LAMA", "name": "Rekening Lama", "type": "bank", "current_balance": 9_999_999}, user=A)

        pos = await _data(app, "/api/finance/cash/position")
        assert pos["net_liquid_cash"] == 1_400_000                                      # bukan 9.999.999
        assert (await od.build_digest_payload(None))["cash_total"] == 1_400_000
        book = {a["code"]: a["balance"] for a in await cb.list_accounts()}
        assert (book["BCA-1"], book["KAS-1"]) == (700_000, 700_000)
        rows = {(a["name"], a["outlet_id"]): a for g in pos["by_type"].values() for a in g["accounts"]}
        assert rows[("BCA Operasional", None)]["balance"] == 700_000
        assert rows[("Kas Toko", O1)]["balance"] == 300_000 and rows[("Kas Toko", O3)]["balance"] == 400_000
        assert [u["name"] for u in pos["unlinked"]] == ["Rekening Lama"]
        assert rows[("BCA Operasional", None)]["bank_compare"] is None
        assert pos["bank_summary"]["text"] == "Belum ada saldo dari bank untuk dibandingkan."

        # mutasi bank (terbaru di atas): saldo akhir 650.000 per 22 Des → selisih 50.000
        await create_session_from_rows(bank_account_id=ctx["bank"]["id"], filename="mutasi.csv", user=A, rows=[
            {"id": "r1", "date": "2026-12-22", "description": "ADMIN", "amount": -50_000, "balance": 650_000},
            {"id": "r2", "date": "2026-12-22", "description": "SETOR TUNAI", "amount": 700_000, "balance": 700_000}])
        pos = await cps.compute_position.__wrapped__()
        bca = next(a for a in pos["by_type"]["bank"]["accounts"] if a["name"] == "BCA Operasional")
        # `bank` = nama bank di layar Rekening; angkanya selalu `bank_compare`, supaya satu nama tidak punya dua arti
        assert "bank" not in bca and bca["bank_compare"] == {"balance": 650_000, "date": "2026-12-22", "source": "statement",
                                                              "gl_balance": 700_000, "difference": 50_000}
        assert pos["net_liquid_cash"] == 1_400_000
        # beranda pemilik, digest, dan briefing menyebut saldo bank & selisihnya, bukan hanya angka pembukuan
        text = "Menurut bank Rp 650.000 per 22 Des 2026. Selisih dengan pembukuan: Rp 50.000 di BCA Operasional."
        assert pos["bank_summary"]["text"] == text and pos["bank_summary"]["differs"] == 1
        await db["_cache_kv"].delete_many({})
        digest = await od.build_digest_payload(None)
        for out in (od.render_telegram_text(digest), od.render_whatsapp_text(digest), od.render_email_html(digest)[1],
                    od.render_inapp(digest)["body"]):
            assert "Menurut bank Rp 650.000 per 22 Des 2026" in out and "Rp 50.000 di BCA Operasional" in out
        assert text in brief._build_briefing_prompt(await brief._aggregate_briefing_data(None), "Uji", "pagi", "Pagi")

        # layar Kas & Bank › Rekening: total sama; akun kas tanpa rekening terdaftar tetap tampak, tidak ditawarkan di pemilih
        await db.bank_accounts.update_one({"id": ctx["kas"]["id"]}, {"$set": {"deleted_at": "2026-12-24"}})
        full = await cb.list_accounts(compare_bank=True)
        assert sum(a["balance"] for a in full) == 1_400_000 and [a.get("unregistered", False) for a in full] == [False, True]
        assert full[0]["bank_compare"]["difference"] == 50_000 and len(await cb.list_accounts()) == 1
        # nama bank rekening tidak ditimpa angka pembanding: layar Ubah menyimpan balik isi baris ini
        assert full[0]["bank"] == ctx["bank"]["bank"] == "BCA"

        await db["_cache_kv"].delete_many({})
        assert (await _data(app, "/api/finance/cash/position", "satu"))["net_liquid_cash"] == 300_000   # tokonya saja
    run(go())


def test_typed_balance_must_be_linked_to_a_cash_account(db):  # noqa: F811
    from core.exceptions import ValidationError
    from services import cash_position_service as cps

    async def go():
        ctx = await _shops(db)
        body = {"code": "X", "name": "X", "type": "bank", "current_balance": 100_000}
        with pytest.raises(ValidationError) as e:
            await cps.create_account({**body, "linked_coa_id": ctx["coa"]["5101"]}, user=A)
        assert "akun kas atau bank" in e.value.message
        acc = await cps.create_account(body, user=A)
        await cps.update_account(acc["id"], {"linked_coa_id": ctx["coa"]["1110"]}, user=A)
        pos = await cps.compute_position.__wrapped__()
        assert pos["unlinked"] == [] and pos["net_liquid_cash"] == 0
        bca = pos["by_type"]["bank"]["accounts"][0]
        other = bca["bank_compare"]
        assert (other["source"], other["balance"], other["difference"]) == ("manual", 100_000, -100_000)
        assert "Selisih dengan pembukuan: -Rp 100.000 di BCA" in pos["bank_summary"]["text"]
    run(go())


# ───────────────────────────── M-002 ─────────────────────────────

@pytest.mark.parametrize("first, available", [("2026-12-18", False), ("2026-12-17", True), ("2026-12-01", True)])
def test_projection_adds_estimated_sales_only_with_enough_days(db, first, available):  # noqa: F811
    """6 hari data → tidak diperkirakan; 7 hari → rata-rata. Tanpa service charge & pajak; garis tanpa penjualan tetap ada."""
    from services import cash_position_service as cps

    async def go():
        await _shops(db)
        for d in _range(first, "2026-12-23"):
            await _sales(db, O1, d, (100_000, 0, 0), [("CASH", 115_000)], sc=5_000, tax=10_000)
        return await cps.project_position.__wrapped__(days=30)
    p = run(go())
    est, last = p["sales_estimate"], p["series"][-1]
    assert est["available"] is available
    assert last["balance_no_sales"] == p["end_balance_no_sales"] == p["start_balance"]
    assert p["series"][0]["sales_in"] == 0                                                     # mulai besok
    assert last["balance"] - last["balance_no_sales"] == (30 * 100_000 if available else 0)
    assert est["daily"] == (100_000 if available else 0)


# ───────────────────────────── M-030 ─────────────────────────────

def test_store_without_opname_is_marked_not_final_everywhere(db, app):  # noqa: F811
    from services import owner_digest_service as od
    from services._finance.reports import profit_loss, profit_loss_breakdown
    from services._finance.scope import LedgerScope
    from services._inventory.opname_approval import approve_opname
    from services._inventory.valuation import record_movements
    from services._period.checks import closing_checks
    from services._reports_analytics.comparatives import comparatives
    from services import inventory_service as inv
    from services._inventory import movement_types as MT

    async def go():
        await _shops(db)
        for o in (O1, O3):
            await _sell(db, o, "2026-12-20", 1_000_000)
        pl = await profit_loss(period=DEC)
        assert pl["opname"]["final"] is False and pl["opname"]["badge"] == "Belum opname: laba belum final"
        assert [o["name"] for o in pl["opname"]["outlets"]] == ["Toko Satu", "Toko Tiga"]        # Toko Dua tidak berjualan
        assert "Toko Satu, Toko Tiga" in pl["opname"]["note"]
        assert (await _data(app, "/api/executive/kpis"))["opname"]["final"] is False
        walk = await _data(app, "/api/executive/profit-walk")
        assert walk["opname"]["final"] is False and walk["summary"]["gp_margin_pct"] is None        # bukan 100%
        shop = await _data(app, f"/api/executive/outlet/{O1}/drilldown?period={DEC}")
        assert shop["pl"]["gp_pct"] is None
        assert "Belum opname" in od.render_telegram_text(await od.build_digest_payload(None))
        cols = {c["key"]: c["opname_pending"] for c in (await profit_loss_breakdown(period=DEC, by="outlet",
                                                                                    scope=LedgerScope()))["columns"]}
        assert (cols[O1], cols[O2] if O2 in cols else False, cols[O3]) == (True, False, True)
        assert (await comparatives(metric="gross_profit", period=DEC))["opname"]["current"]["final"] is False
        check = next(c for c in (await closing_checks(DEC))["checks"] if c["id"] == "opname_booked")
        assert check["status"] == "warn" and check["count"] == 2

        # opname Toko Satu dibukukan (tanpa selisih pun sah) → tinggal Toko Tiga
        await record_movements([{"outlet_id": O1, "item_id": "i-1", "movement_type": MT.OPENING, "qty": 10, "unit_cost": 1_000,
                                 "movement_date": "2026-12-01", "ref_type": "opening", "ref_id": "awal"}])
        s = await inv.start_opname({"outlet_id": O1}, user=A)
        await inv.update_opname_lines(s["id"], [{"item_id": "i-1", "counted_qty": 10}], user=A)
        assert (await profit_loss(period=DEC))["opname"]["outlets"][0]["name"] == "Toko Satu"      # belum dibukukan
        await inv.submit_opname(s["id"], user=A)
        assert [o["name"] for o in (await profit_loss(period=DEC))["opname"]["outlets"]] == ["Toko Tiga"]
        assert (await profit_loss(period=DEC, outlet_id=O1))["opname"]["final"] is True

        # selisih Toko Tiga di atas batas → menunggu disahkan (M-187): HPP belum dibukukan, tandanya tetap ada
        await record_movements([{"outlet_id": O3, "item_id": "i-1", "movement_type": MT.OPENING, "qty": 10, "unit_cost": 1_000_000,
                                 "movement_date": "2026-12-01", "ref_type": "opening", "ref_id": "awal-3"}])
        s = await inv.start_opname({"outlet_id": O3}, user=A)
        await inv.update_opname_lines(s["id"], [{"item_id": "i-1", "counted_qty": 8}], user=A)
        assert (await inv.submit_opname(s["id"], user=A))["status"] == "awaiting_approval"
        assert [o["name"] for o in (await profit_loss(period=DEC))["opname"]["outlets"]] == ["Toko Tiga"]
        await approve_opname(s["id"], user=B)
        assert (await profit_loss(period=DEC))["opname"]["final"] is True
    run(go())


def test_partial_opname_is_not_final_until_every_item_is_counted(db, app):  # noqa: F811
    """1 dari 3 barang dihitung dulu sudah menghapus tanda dan menampilkan laba kotor 100% sebagai final. Yang wajib dihitung:
    barang yang masih ada stoknya atau bergerak bulan itu; dua opname sebagian saling melengkapi; jurnal HPP lain tidak
    menggantikan opname."""
    from services import inventory_service as inv, owner_digest_service as od
    from services._finance.reports import profit_loss
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements
    from services._period.checks import closing_checks
    from tests.test_uat_g import _journal

    async def move(item, kind, qty, day):
        await record_movements([{"outlet_id": O1, "item_id": item, "movement_type": kind, "qty": qty, "unit_cost": 1_000,
                                 "movement_date": day, "ref_type": "uji", "ref_id": f"{item}-{kind}-{day}"}])

    async def count(*items):
        s = await inv.start_opname({"outlet_id": O1}, user=A)
        await inv.update_opname_lines(s["id"], [{"item_id": i, "counted_qty": 10} for i in items], user=A)
        assert (await inv.submit_opname(s["id"], user=A))["status"] == "posted"

    async def note(period=DEC):
        return (await profit_loss(period=period))["opname"]

    async def go():
        ctx = await _shops(db)
        for i in ("i-1", "i-2", "i-3"):
            await move(i, MT.OPENING, 10, "2026-11-20")
        await move("i-habis", MT.OPENING, 5, "2026-11-20")
        await move("i-habis", MT.ISSUE, -5, "2026-11-25")               # habis bulan lalu → tidak perlu dihitung Desember
        await _sell(db, O1, "2026-12-20", 1_000_000)
        await _journal(ctx, "2026-12-20", "5001", 50_000)
        assert (await note())["badge"] == "Belum opname: laba belum final"      # jurnal HPP saja bukan opname

        await count("i-1")
        o = await note()
        assert (o["final"], o["badge"]) == (False, "Opname baru 1 dari 3 barang: laba belum final")
        assert "Toko Satu 1 dari 3 barang" in o["note"]
        shop = await _data(app, f"/api/executive/outlet/{O1}/drilldown?period={DEC}")
        assert shop["pl"]["gp_pct"] is None and shop["pl"]["opname"]["final"] is False
        assert "Opname baru 1 dari 3 barang" in od.render_telegram_text(await od.build_digest_payload(None))
        check = next(c for c in (await closing_checks(DEC))["checks"] if c["id"] == "opname_booked")
        assert check["status"] == "warn" and "1 dari 3 barang" in check["detail"]

        await count("i-2", "i-3")
        assert (await note())["final"] is True
        await move("i-baru", MT.RECEIPT, 10, "2026-12-22")              # barang masuk sesudah opname ikut wajib dihitung
        assert (await note())["badge"] == "Opname baru 3 dari 4 barang: laba belum final"

        await _sell(db, O2, "2026-12-20", 1_000_000)                    # toko lain belum opname sama sekali
        o = await note()
        assert o["badge"] == "Belum opname: laba belum final" and "belum dibukukan untuk Toko Dua" in o["note"]
        assert "Toko Satu 3 dari 4 barang" in o["note"]
    run(go())


def test_partially_counted_batches_do_not_complete_the_opname(db):  # noqa: F811
    """Barang per batch: satu batch terhitung belum berarti barangnya selesai; batch sisanya boleh di opname berikutnya."""
    from services import inventory_service as inv
    from services._finance.reports import profit_loss
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements

    async def go():
        await _shops(db)
        await db.items.insert_one({"id": "susu", "code": "SS", "name": "Susu", "unit_default": "l", "active": True,
                                   "track_batch": True, "track_expiry": True, "deleted_at": None})
        for n in ("A", "B"):
            await record_movements([{"outlet_id": O1, "item_id": "susu", "movement_type": MT.RECEIPT, "qty": 5, "unit_cost": 1_000,
                                     "movement_date": "2026-12-10", "ref_type": "uji", "ref_id": n, "batch_no": n,
                                     "expiry_date": "2027-03-01"}])
        await _sell(db, O1, "2026-12-20", 1_000_000)
        for n, final in ((0, False), (1, True)):
            s = await inv.start_opname({"outlet_id": O1}, user=A)
            batch = sorted(s["lines"][0]["batches"], key=lambda b: b["batch_no"])[n]
            await inv.update_opname_lines(s["id"], [{"item_id": "susu", "batch_id": batch["batch_id"], "counted_qty": 5}], user=A)
            done = await inv.submit_opname(s["id"], user=A, confirmed_item_ids=["susu"])      # batch sisanya sengaja belum dihitung
            assert done["status"] == "posted"
            assert (await profit_loss(period=DEC))["opname"]["final"] is final, n
    run(go())


# ───────────────────────────── M-006 ─────────────────────────────

def _late(res: dict) -> dict:
    return {(r["outlet_id"], r["kind"]): (r["late_amount"], r["days"]) for r in res["rows"] if r["late"]}


def test_held_money_warns_only_past_the_limit_and_settles_oldest_first(db):  # noqa: F811
    """Hari ini 24 Des. Tunai batas 2 hari: 22 Des belum, 21 Des sudah. QRIS batas 3 hari. Setoran melunasi yang tertua."""
    from services import business_rules_service as rules, cash_bank_service as cb
    from services.held_money_service import _held_lots, held_money

    async def now():
        await db["_cache_kv"].delete_many({})
        return await held_money()

    async def go():
        ctx = await _shops(db)
        await _sell(db, O1, "2026-12-22", 100_000)
        await _sales(db, O1, "2026-12-21", (300_000, 0, 0), [("QRIS", 300_000)])
        res = await now()
        assert _late(res) == {} and {r["limit_days"] for r in res["rows"]} == {2, 3}
        await _sell(db, O2, "2026-12-21", 200_000)
        await _sales(db, O2, "2026-12-20", (400_000, 0, 0), [("QRIS", 400_000)])
        await _sell(db, O1, "2026-12-19", 500_000)
        assert _late(await now()) == {(O2, "cash"): (200_000, 3), (O2, "card"): (400_000, 4), (O1, "cash"): (500_000, 5)}
        msg = next(r["message"] for r in (await now())["rows"] if (r["outlet_id"], r["kind"]) == (O1, "cash"))
        assert "Rp 500.000" in msg and "19 Des 2026" in msg and "batasnya 2 hari" in msg

        async def deposit(amount, **kw):
            t = await cb.create_transfer({"from_account_id": ctx["kas"]["id"], "to_account_id": ctx["bank"]["id"],
                                          "amount": amount, "date": "2026-12-24", **kw}, user=A)
            await cb.approve_transfer(t["id"], user=B)
        await deposit(500_000, outlet_id=O1)
        assert _late(await now()) == {(O2, "cash"): (200_000, 3), (O2, "card"): (400_000, 4)}
        await deposit(150_000)                                          # tanpa toko → sisa tertua semua toko (Toko Dua)
        assert _late(await now())[(O2, "cash")] == (50_000, 3)
        assert (await _held_lots())["cash"][O1] == [["2026-12-22", 10_000_000]]

        await rules.create_rule({"rule_type": "control_limits_policy", "scope_type": "outlet", "scope_id": O2, "name": "Toko Dua",
                                 "rule_data": {"cash_deposit_days": 3}, "effective_from": "2026-01-01", "active": True}, user=A)
        assert (O2, "cash") not in _late(await now())                   # batas toko itu diganti jadi 3 hari
    run(go())


def test_warning_disappears_as_soon_as_the_deposit_is_approved(db, app):  # noqa: F811
    """Layar menyimpan hitungan 45–120 detik: dulu peringatan tetap tampil sampai 2 menit sesudah setoran disetujui."""
    import asyncio

    from services import cash_bank_service as cb

    async def late():
        pos = await _data(app, "/api/finance/cash/position")
        await asyncio.sleep(0)                                          # simpanan ditulis di belakang jawaban
        return pos["held_money"]["late_count"], pos["net_liquid_cash"]

    async def go():
        ctx = await _shops(db)
        await _sell(db, O1, "2026-12-19", 500_000)
        assert await late() == (1, 500_000)
        t = await cb.create_transfer({"from_account_id": ctx["kas"]["id"], "to_account_id": ctx["bank"]["id"],
                                      "amount": 500_000, "date": "2026-12-24", "outlet_id": O1}, user=A)
        assert await late() == (1, 500_000)                             # baru diajukan: uangnya belum di bank
        await cb.approve_transfer(t["id"], user=B)
        assert await late() == (0, 500_000)
        assert (await _data(app, f"/api/outlet/home?outlet_id={O1}"))["held_money"] == []
        await cb.void_transfer(t["id"], user=B, reason="Uang belum sampai")
        assert await late() == (1, 500_000)
        v = await cb.create_voucher({"direction": "out", "account_id": ctx["kas"]["id"], "date": "2026-12-24", "amount": 500_000,
                                     "party_name": "Setor", "description": "Setor", "lines": [
                                         {"coa_id": ctx["coa"]["5304"], "amount": 500_000}]}, user=A)
        if v["status"] != "posted":
            await cb.approve_voucher(v["id"], user=B)
        assert await late() == (0, 0)
        await _sell(db, O1, "2026-12-20", 100_000)                      # penjualan disahkan → langsung terhitung
        assert await late() == (1, 100_000)
    run(go())


def test_reopened_sales_do_not_settle_older_cash(db):  # noqa: F811
    """Penjualan yang dibuka kembali (jurnal + pembaliknya) dianggap tidak pernah ada, bukan setoran untuk uang tertua."""
    from services import daily_sales_reopen
    from services.held_money_service import _held_lots

    async def lots():
        await db["_cache_kv"].delete_many({})
        return (await _held_lots())["cash"].get(O1)

    async def go():
        await _shops(db)
        await _sell(db, O1, "2026-12-19", 500_000)
        s = await _sell(db, O1, "2026-12-23", 100_000)
        assert await lots() == [["2026-12-19", 50_000_000], ["2026-12-23", 10_000_000]]
        await daily_sales_reopen.reopen(s["id"], user=B, reason="Salah hitung")
        assert await lots() == [["2026-12-19", 50_000_000]]
    run(go())


def test_held_money_goes_to_the_store_manager_and_finance_once_a_day(db, app):  # noqa: F811
    from services import rbac_sync
    from services.held_money_service import run_held_money_job
    assert "finance.cash.update" in rbac_sync.GRANTS["FINANCE_STAFF"]

    async def go():
        await _shops(db)
        await db.users.delete_many({"id": {"$in": [A["id"], B["id"], "u-solo"]}})      # pemegang '*' uji bukan penerima yang diuji
        await db.roles.insert_many([
            {"id": "r-mgr", "code": "UJI_MGR", "deleted_at": None, "permissions": ["outlet.manager"]},
            {"id": "r-fin", "code": "UJI_FIN", "deleted_at": None, "permissions": ["finance.cash.update"]},
            {"id": "r-staf", "code": "UJI_STAF", "deleted_at": None, "permissions": ["outlet.daily_sales.read"]}])
        for uid, role, outlets in (("mgr1", "r-mgr", [O1]), ("mgr2", "r-mgr", [O2]), ("fin", "r-fin", [O1, O2, O3]),
                                   ("staf1", "r-staf", [O1])):
            await db.users.insert_one({"id": uid, "email": f"{uid}@uji.test", "full_name": uid, "status": "active",
                                       "is_active": True, "deleted_at": None, "role_ids": [role], "outlet_ids": outlets})
        for d in ("2026-12-19", "2026-12-20"):
            await _sales(db, O1, d, (100_000, 50_000, 0), [("CASH", 100_000), ("QRIS", 50_000)])
        res = await run_held_money_job()
        assert res["stores"] == 1
        await run_held_money_job()                                       # diulang di hari yang sama: tidak terkirim lagi
        got: dict = {}
        async for n in db.notifications.find({"source_type": "held_money"}):
            got.setdefault(n["user_id"], []).append(n)
        assert {u: len(v) for u, v in got.items() if u in ("mgr1", "mgr2", "fin", "staf1")} == {"mgr1": 1, "fin": 1}
        assert "tunai" in got["mgr1"][0]["body"] and "QRIS" in got["mgr1"][0]["body"]

        home = await _data(app, f"/api/outlet/home?outlet_id={O1}", "mgr1")
        assert {r["kind"] for r in home["held_money"]} == {"cash", "card"}
        assert (await _data(app, "/api/outlet/home", "mgr2"))["held_money"] == []             # toko lain tidak tampak
        assert (await _data(app, f"/api/outlet/home?outlet_id={O1}", "staf1"))["held_money"] == []   # bukan manajer
        assert (await _data(app, "/api/finance/cash/position"))["held_money"]["late_count"] == 2
        await _get(app, "/api/finance/cash/position", _u("mgr1"))
        r = await _get(app, "/api/finance/cash/position", _u("mgr1"))
        assert r.status_code == 403
    run(go())


def test_m005_kas_kecil_yang_diketik_tidak_disebut_menurut_bank():
    """Uji layar R2: "Menurut bank" hanya dari rekening bank; kas kecil toko angkanya ketikan."""
    from services._finance.cash_balances import bank_summary
    rows = [{"key": "bca", "name": "BCA", "type": "bank"}, {"key": "pc", "name": "Petty Cash", "type": "petty_cash"}]
    banks = {"bca": {"balance": 650_000, "date": "2026-12-22", "difference": 0}, "pc": {"balance": 1_000_000, "date": None, "difference": 900_000}}
    s = bank_summary(rows, banks)
    assert (s["balance"], s["differs"], s["missing"]) == (650_000, 0, 0)
    assert s["text"] == "Menurut bank Rp 650.000 per 22 Des 2026. Sama dengan pembukuan."
