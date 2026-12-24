"""Uji terima pengguna, paket F: piutang, hutang, aset tetap, tutup buku, anggaran, arus kas.

Tiap tes memakai fungsi produsen asli (installer produksi, invoice AR, jurnal, aset, periode) di atas mongomock, lalu
memeriksa apa yang dilihat pembaca/layar. Tanpa jaringan.
"""
import secrets

import pytest

from tests.inprocess_api import client, fresh_db, make_user, run

DAY = "2026-12-05"
PERIOD = DAY[:7]
A = {"id": "u-f-a", "email": "f-a@contoh.com", "full_name": "Pengguna A", "outlet_ids": ["*"], "role_ids": ["r-f"],
     "permissions": ["*"]}
B = {**A, "id": "u-f-b", "email": "f-b@contoh.com", "full_name": "Pengguna B"}
GHOST = "o-situs-publik"   # id toko situs publik yang tidak ada di Master Data (T3-77)


@pytest.fixture()
def db(monkeypatch):
    mdb = fresh_db(monkeypatch, "uat_f")
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    yield mdb
    gl_mapping.invalidate_cache()


async def _base(db) -> dict:
    """COA + pemetaan akun dari installer produksi, dua toko, dua rekening bank."""
    from core import db as core_db
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_one({"id": "r-f", "code": "UJI_F", "permissions": ["*"], "deleted_at": None})
    for u in (A, B):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.brands.insert_one({"id": "b-1", "code": "BR1", "name": "Brand Satu", "active": True, "deleted_at": None})
    await db.outlets.insert_many([{"id": f"o-{i}", "code": f"T{i}", "name": f"Toko {i}", "brand_id": "b-1",
                                   "active": True, "deleted_at": None} for i in (1, 2)])
    await db.vendors.insert_one({"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True,
                                 "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    bca = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                 "account_number": "123", "gl_account_id": coa["1110"]}, user=A)
    mdr = await cb.save_account({"code": "MDR-1", "name": "Mandiri Katering", "type": "bank", "bank": "Mandiri",
                                 "account_number": "456", "gl_account_id": coa["1111"]}, user=A)
    return {"coa": coa, "bca": bca, "mdr": mdr}


async def _invoice(amount=1_000_000, *, outlet_id=None, customer_id=None, sent=True, **kw) -> dict:
    from services._ar import invoice as inv
    d = await inv.create_invoice({"customer_id": customer_id, "customer_name": "PT Pemesan", "invoice_date": DAY,
                                  "due_date": "2027-01-04", "outlet_id": outlet_id,
                                  "lines": [{"description": "Katering", "qty": 1, "unit_price": amount}], **kw},
                                 user_id=A["id"])
    return await inv.mark_sent(d["id"], user_id=B["id"], user=B) if sent else d


async def _je(db, source_type: str, source_id: str) -> dict:
    je = await db.journal_entries.find_one({"source_type": source_type, "source_id": source_id, "status": "posted"})
    assert je, f"jurnal {source_type} tidak dibuat"
    return je


def _outlets_of(je: dict) -> set:
    return {ln.get("dim_outlet") for ln in je["lines"]}


# ── M-465 / N1-06 — rincian AP Aging ──────────────────────────────────────────────────────────────────────

async def _gr(db) -> dict:
    """PO terkirim → GR diposting (hutang vendor dibuat oleh GR, seperti di layar)."""
    from services import procurement_service as ps
    await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung Terigu", "unit_default": "kg",
                               "active": True, "deleted_at": None})
    po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
        {"item_id": "i-1", "item_name": "Tepung Terigu", "unit": "kg", "qty": 10, "unit_cost": 12_000}]}, user=A)
    await ps.send_po(po["id"], user=A)
    return await ps.post_gr({"po_id": po["id"], "vendor_id": "v-1", "outlet_id": "o-1", "invoice_no": "INV-SS-77",
                             "lines": [{"po_line_index": 0, "item_id": "i-1", "qty_received": 10}]}, user=A)


def test_m465_rincian_ap_aging_punya_kunci_dan_gr_untuk_tombol_bayar(db):
    from services._finance.ap import ap_aging

    async def go():
        await _base(db)
        gr = await _gr(db)
        it = (await ap_aging())["rows"][0]["items"][0]
        # bentuk yang dibaca layar APAging.jsx: tanpa gr_id/doc_no/receive_date/amount yang dulu dibaca lalu crash
        assert it["ap_id"] and it["invoice_no"] == "INV-SS-77" and it["outstanding"] == gr["grand_total"]
        assert it["invoice_date"] and it["due_date"] > it["invoice_date"]
        assert it["gr_id"] == gr["id"]          # tombol Bayar membuka form Payment dengan GR ini terpilih
    run(go())


def test_m465_excel_rincian_ap_aging_berisi_nominal(db):
    """N1-06: bagian "DETAIL BY INVOICE" dulu bertanggal kosong & nominal 0 (membaca field yang tidak dikirim)."""
    from services._reports_excel_finance.ap_aging import generate_ap_aging_excel

    async def go():
        await _base(db)
        gr = await _gr(db)
        rows = [list(r) for r in (await generate_ap_aging_excel()).active.iter_rows(values_only=True)]
        head = next(i for i, r in enumerate(rows) if r[0] == "Vendor" and "Due Date" in r)
        line = rows[head + 1]
        assert line[0] == "PT Sayur Segar" and "INV-SS-77" in line
        cell = dict(zip(rows[head], line))
        assert cell["Amount"] == gr["grand_total"] == 120_000
        assert cell["Invoice Date"] and cell["Due Date"]
        assert rows[head + 2][-1] == 120_000         # total rincian = total ringkasan
    run(go())


# ── M-012 — Outstanding per customer ──────────────────────────────────────────────────────────────────────

def test_m012_outstanding_customer_sama_dengan_aging(db):
    from services._ar.aging import aging_report
    from services._ar.customer import create_customer, list_customers
    from services._ar.receipt import record_receipt

    async def go():
        await _base(db)
        c1 = await create_customer({"name": "PT Pemesan"}, user_id=A["id"])
        c2 = await create_customer({"name": "PT Lunas"}, user_id=A["id"])
        i1 = await _invoice(1_000_000.5, customer_id=c1["id"])
        await _invoice(250_000, customer_id=c1["id"])
        await _invoice(9_000_000, customer_id=c1["id"], sent=False)     # draft belum jadi piutang
        await record_receipt(i1["id"], DAY, 400_000, "cash", user_id=B["id"])
        i3 = await _invoice(70_000, customer_id=c2["id"])
        await record_receipt(i3["id"], DAY, i3["outstanding"], "cash", user_id=B["id"])
        aging = {r["customer_id"]: r["total_outstanding"] for r in (await aging_report())["by_customer"]}
        got = {c["id"]: c["total_outstanding"] for c in await list_customers()}
        assert got[c1["id"]] == aging[c1["id"]] == 850_000.5
        assert got[c2["id"]] == 0 and c2["id"] not in aging
    run(go())


# ── M-474 — rekening penerima pembayaran AR ───────────────────────────────────────────────────────────────

def test_m474_daftar_rekening_penerima_dan_uang_masuk_rekening_yang_dipilih(db):
    async def go():
        ctx = await _base(db)
        hdr = await make_user(db, ["finance.ar.read", "finance.ar.receive"])
        inv = await _invoice(1_000_000)
        async with client() as c:
            accs = (await c.get("/api/ar/receipt-accounts", headers=hdr)).json()["data"]
            assert {a["id"] for a in accs} == {ctx["bca"]["id"], ctx["mdr"]["id"]}
            assert all("balance" not in a for a in accs)       # saldo rekening bukan urusan pencatat pembayaran
            body = {"amount": 400_000, "payment_method": "bank_transfer", "receipt_date": DAY}
            r = await c.post(f"/api/ar/invoices/{inv['id']}/receipt", json=body, headers=hdr)
            assert r.status_code == 400                       # dua rekening: tidak ditebak
            err = r.json()["errors"][0]
            assert err["field"] == "bank_account_id" and "rekening" in err["message"].lower()
            r = await c.post(f"/api/ar/invoices/{inv['id']}/receipt",
                             json={**body, "bank_account_id": ctx["mdr"]["id"]}, headers=hdr)
            assert r.status_code == 200, r.text
            je = await _je(db, "ar_receipt", r.json()["data"]["id"])
            assert next(ln for ln in je["lines"] if ln["dr_sen"])["coa_id"] == ctx["coa"]["1111"]
            tunai = await c.post(f"/api/ar/invoices/{inv['id']}/receipt",
                                 json={"amount": 100_000, "payment_method": "cash", "receipt_date": DAY}, headers=hdr)
            assert tunai.status_code == 200, tunai.text        # tunai tetap ke Kas di Tangan tanpa memilih rekening
    run(go())


def test_m474_satu_rekening_bank_tidak_perlu_dipilih(db):
    async def go():
        ctx = await _base(db)
        await db.bank_accounts.update_one({"id": ctx["bca"]["id"]}, {"$set": {"active": False}})
        hdr = await make_user(db, ["finance.ar.read", "finance.ar.receive"])
        inv = await _invoice(1_000_000)
        async with client() as c:
            r = await c.post(f"/api/ar/invoices/{inv['id']}/receipt", headers=hdr,
                             json={"amount": 5, "payment_method": "bank_transfer", "receipt_date": DAY})
        assert r.status_code == 200, r.text
        je = await _je(db, "ar_receipt", r.json()["data"]["id"])
        assert next(ln for ln in je["lines"] if ln["dr_sen"])["coa_id"] == ctx["coa"]["1111"]
    run(go())


# ── M-475 — toko di invoice, pembayaran, write-off, credit note, anggaran, P&L ────────────────────────────

def test_m475_jurnal_invoice_membawa_toko_dan_jurnal_lanjutannya_ikut(db):
    from services import credit_note_service as cn
    from services._ar.receipt import record_receipt
    from services._ar.write_off import write_off_invoice

    async def go():
        ctx = await _base(db)
        inv = await _invoice(1_000_000, outlet_id="o-1")
        assert _outlets_of(await _je(db, "ar_invoice", inv["id"])) == {"o-1"}
        rc = await record_receipt(inv["id"], DAY, 300_000, "transfer", None, ctx["bca"]["id"], user_id=B["id"])
        assert _outlets_of(await _je(db, "ar_receipt", rc["id"])) == {"o-1"}
        n = await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "reason": "Kurang kirim",
                                  "date": DAY, "amount": 100_000}, user=A)
        assert n["outlet_id"] == "o-1"
        await cn.approve_note(n["id"], user=B)
        assert _outlets_of(await _je(db, "credit_note", n["id"])) == {"o-1"}
        await write_off_invoice(inv["id"], reason="Tidak tertagih", user_id=B["id"], write_off_date=DAY)
        assert _outlets_of(await _je(db, "ar_write_off", inv["id"])) == {"o-1"}
    run(go())


def test_m475_toko_tidak_dikenal_ditolak_saat_menulis_tapi_draft_lama_tetap_bisa_terbit(db):
    from core.exceptions import ValidationError
    from services import credit_note_service as cn
    from services._ar import invoice as ar

    async def go():
        await _base(db)
        with pytest.raises(ValidationError, match="Toko tidak ditemukan"):
            await _invoice(outlet_id=GHOST, sent=False)
        draft = await _invoice(outlet_id="o-1", sent=False)
        with pytest.raises(ValidationError, match="Toko tidak ditemukan"):
            await ar.update_invoice(draft["id"], {"outlet_id": GHOST}, user_id=A["id"])
        await db.ar_invoices.update_one({"id": draft["id"]}, {"$set": {"outlet_id": GHOST}})    # data lama (T3-77)
        await ar.update_invoice(draft["id"], {"outlet_id": GHOST, "notes": "ubah catatan"}, user_id=A["id"])
        inv = await ar.mark_sent(draft["id"], user_id=B["id"], user=B)
        assert _outlets_of(await _je(db, "ar_invoice", inv["id"])) == {None}                    # Pusat, bukan toko hantu
        n = await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "reason": "Salah harga",
                                  "date": DAY, "amount": 100_000}, user=A)
        assert n["outlet_id"] is None
        await cn.approve_note(n["id"], user=B)
        assert _outlets_of(await _je(db, "credit_note", n["id"])) == {None}
    run(go())


def test_m475_nota_lama_bertoko_tidak_dikenal_diposting_ke_pusat(db):
    from services import credit_note_service as cn

    async def go():
        await _base(db)
        inv = await _invoice()
        n = await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "reason": "Salah harga",
                                  "date": DAY, "amount": 100_000}, user=A)
        await db.credit_notes.update_one({"id": n["id"]}, {"$set": {"outlet_id": GHOST}})       # nota sebelum perbaikan
        await cn.approve_note(n["id"], user=B)
        assert _outlets_of(await _je(db, "credit_note", n["id"])) == {None}
    run(go())


@pytest.mark.parametrize("by", ["outlet", "brand"])
def test_m475_laba_rugi_per_toko_tidak_membuang_jurnal_bertoko_tidak_dikenal(db, by):
    """T3-60: jumlah kolom = total P&L; jurnal bertoko tak dikenal tampil di kolom sendiri + peringatan."""
    from services._finance.reports import profit_loss, profit_loss_breakdown
    from services._journal._common import _post_journal

    async def go():
        ctx = await _base(db)
        for i, (outlet, rp) in enumerate((("o-1", 1_000_000), (GHOST, 100_000.5), (None, 50_000))):
            await _post_journal(entry_date=DAY, description=f"Jual {i}", source_type="sales", source_id=f"s-{i}",
                                user_id="sys", dim_outlet=outlet, lines=[
                                    {"coa_id": ctx["coa"]["1101"], "dr": rp, "cr": 0},
                                    {"coa_id": ctx["coa"]["4001"], "dr": 0, "cr": rp}])
        d = await profit_loss_breakdown(period=PERIOD, by=by)
        rev = next(s for s in d["sections"] if s["key"] == "revenue")["totals"]
        assert rev["total"] == 1_150_000.5 == (await profit_loss(period=PERIOD))["revenue"]["total"]
        labels = {c["label"]: rev[c["key"]] for c in d["columns"]}
        assert labels["Toko tidak dikenal"] == 100_000.5 and labels["Pusat"] == 50_000
        assert "tidak dikenal" in d["warning"]
        await db.journal_entries.delete_one({"source_id": "s-1"})
        bersih = await profit_loss_breakdown(period=PERIOD, by=by)
        assert bersih["warning"] is None and "Toko tidak dikenal" not in {c["label"] for c in bersih["columns"]}
    run(go())


def test_m475_anggaran_menolak_toko_tidak_dikenal(db):
    async def go():
        ctx = await _base(db)
        hdr = await make_user(db, ["finance.budget.read", "finance.budget.create"])
        body = {"name": "Anggaran Jan", "period": "2027-01", "scope": "outlet",
                "lines": [{"coa_id": ctx["coa"]["5304"], "amount": 1_000_000}]}
        async with client() as c:
            for outlet in (GHOST, None):      # tanpa toko dulu diam-diam menjadi anggaran Group
                r = await c.post("/api/budget/budgets", headers=hdr, json={**body, "outlet_id": outlet})
                assert r.status_code == 400 and r.json()["errors"][0]["field"] == "outlet_id", r.text
            r = await c.post("/api/budget/budgets", headers=hdr, json={**body, "outlet_id": "o-1"})
            assert r.status_code == 200 and r.json()["data"]["scope"] == "outlet", r.text
    run(go())


# ── M-024 — total anggaran: pendapatan, biaya, laba terpisah ──────────────────────────────────────────────

def test_m024_ringkasan_anggaran_memisahkan_pendapatan_biaya_laba(db):
    from services._budget.crud import create_budget
    from services._budget.vs_actual import vs_actual, vs_actual_multi_outlet
    from services._journal._common import _post_journal

    async def go():
        ctx = await _base(db)
        coa = ctx["coa"]
        b = await create_budget({"name": "Des", "period": PERIOD, "scope": "outlet", "outlet_id": "o-1", "lines": [
            {"coa_id": coa["4001"], "amount": 300_000_000}, {"coa_id": coa["5410"], "amount": 60_000_000},
            {"coa_id": coa["5302"], "amount": 5_500_000}]}, user_id=A["id"])
        assert [ln["category"] for ln in b["lines"]] == ["REV", "PAYROLL", "OPEX"]     # jenis akun, bukan awalan kode
        await db.budgets.update_one({"id": b["id"]}, {"$set": {"approval_status": "approved"}})
        for src, dr, cr, rp in (("sales", "1101", "4001", 280_000_000), ("payroll", "5410", "1110", 60_000_000),
                                ("manual", "5302", "1110", 6_500_000.25)):
            await _post_journal(entry_date=DAY, description=src, source_type=src, source_id=src, user_id="sys",
                                dim_outlet="o-1", lines=[{"coa_id": coa[dr], "dr": rp, "cr": 0},
                                                         {"coa_id": coa[cr], "dr": 0, "cr": rp}])
        s = (await vs_actual(PERIOD, outlet_id="o-1"))["summary"]
        assert (s["revenue"]["budget"], s["revenue"]["actual"], s["revenue"]["variance"]) == \
            (300_000_000, 280_000_000, -20_000_000)
        assert (s["expense"]["budget"], s["expense"]["actual"], s["expense"]["variance"]) == \
            (65_500_000, 66_500_000.25, 1_000_000.25)
        assert (s["net"]["budget"], s["net"]["actual"], s["net"]["variance"]) == \
            (234_500_000, 213_499_999.75, -21_000_000.25)
        assert s["revenue"]["flag"] == s["expense"]["flag"] == s["net"]["flag"] == "warn"
        toko = {o["outlet_id"]: o for o in (await vs_actual_multi_outlet(PERIOD))["outlets"]}
        assert toko["o-1"]["summary"] == s and toko["o-2"]["summary"]["net"]["budget"] == 0
        assert toko["o-1"]["total_actual"] == 213_499_999.75        # laba, bukan pendapatan + biaya (dulu 346,5 juta)
    run(go())


# ── M-032 / T3-66 — arus kas menurut akun lawan; pindah dana antar rekening sendiri bukan arus kas ───────

async def _jurnal(desc: str, lines: list, *, outlet=None, day=DAY) -> dict:
    from services._finance.journals import post_manual_journal
    return await post_manual_journal({"entry_date": day, "description": desc, "lines": lines, "outlet_id": outlet},
                                     user={**A, "permissions": ["*", "finance.sod.override"]}, sod=True)


def _angka(cf: dict) -> dict:
    return {k: (v["inflow"], v["outflow"]) for k, v in cf["by_category"].items() if v["inflow"] or v["outflow"]}


def test_m032_jurnal_manual_dikelompokkan_menurut_akun_lawan(db):
    from services.cashflow_service import cashflow

    async def go():
        coa = (await _base(db))["coa"]
        bank = coa["1110"]
        await db.chart_of_accounts.insert_one({"id": "utang-bank", "code": "2201", "name": "Pinjaman Bank", "active": True,
                                               "type": "liability", "normal_balance": "Cr", "is_postable": True,
                                               "deleted_at": None})
        for desc, akun, rp in (("Gaji November", "5410", 60_000_000), ("Listrik", "5302", 5_500_000.25),
                               ("Sewa", "5301", 20_000_000)):
            await _jurnal(desc, [{"coa_id": coa[akun], "dr": rp, "cr": 0}, {"coa_id": bank, "dr": 0, "cr": rp}])
        assert _angka(await cashflow(period=PERIOD)) == {"operating": (0, 85_500_000.25)}     # dulu semua "other"
        await _jurnal("Beli oven", [{"coa_id": coa["1513"], "dr": 12_000_000}, {"coa_id": bank, "cr": 12_000_000}])
        await _jurnal("Setoran modal", [{"coa_id": bank, "dr": 100_000_000}, {"coa_id": coa["3001"], "cr": 100_000_000}])
        # cicilan: pokok = pendanaan, bunga = operasi
        await _jurnal("Cicilan", [{"coa_id": "utang-bank", "dr": 8_000_000}, {"coa_id": coa["5440"], "dr": 2_000_000.5},
                                  {"coa_id": bank, "cr": 10_000_000.5}])
        cf = await cashflow(period=PERIOD)
        assert _angka(cf) == {"operating": (0, 87_500_000.75), "investing": (0, 12_000_000),
                              "financing": (100_000_000, 8_000_000)}
        assert cf["net_flow"] == cf["closing_balance"] == -7_500_000.75
        ids = [t["row_id"] for t in cf["transactions"]]
        assert len(ids) == len(set(ids)) == 7                       # cicilan = dua baris berkunci berbeda
    run(go())


def test_m032_pindah_dana_antar_rekening_bukan_masuk_keluar(db):
    from services import cash_bank_service as cb
    from services._finance.scope import LedgerScope
    from services.cashflow_service import cashflow

    async def go():
        ctx = await _base(db)
        coa = ctx["coa"]
        t = await cb.create_transfer({"date": DAY, "from_account_id": ctx["bca"]["id"], "fee": 6_500,
                                      "to_account_id": ctx["mdr"]["id"], "amount": 25_000_000}, user=A)
        await cb.approve_transfer(t["id"], user=B)
        cf = await cashflow(period=PERIOD)
        assert _angka(cf) == {"operating": (0, 6_500)}              # hanya biaya transfer yang keluar dari perusahaan
        assert cf["internal_transfers"] == {"count": 1, "total": 25_000_000}
        assert [(d["inflow"], d["outflow"], d["balance"]) for d in cf["daily"]] == [(0, 6_500, -6_500)]
        # Setoran kas toko ke rekening Pusat: konsolidasi = nol; dilihat dari toko saja uangnya memang keluar dari toko
        await _jurnal("Setor kas", [{"coa_id": coa["1110"], "dr": 3_000_000, "cr": 0},
                                    {"coa_id": coa["1101"], "dr": 0, "cr": 3_000_000, "dim_outlet": "o-1"}])
        assert _angka(await cashflow(period=PERIOD)) == {"operating": (0, 6_500)}
        toko = await cashflow(period=PERIOD, scope=LedgerScope(outlet_ids=["o-1"], unallocated=False, label="outlet"))
        assert _angka(toko) == {"transfer": (0, 3_000_000)} and toko["net_flow"] == -3_000_000
    run(go())


# ── M-504 — melihat/mengetik tahun tidak membuat periode; periode palsu lama tidak mengunci tutup buku ───

GAJI = lambda coa, rp=1_000_000: [{"coa_id": coa["5410"], "dr": rp, "cr": 0}, {"coa_id": coa["1110"], "dr": 0, "cr": rp}]  # noqa: E731


def test_m504_melihat_periode_tidak_menulis_dan_tahun_dibatasi(db):
    from core.clock import today_local

    async def go():
        await _base(db)
        h = await make_user(db, ["finance.period.close_step", "finance.journal_entry.read"])
        async with client() as c:
            for y in (2, 20, 202, 1998, today_local().year + 2, 9999):
                r = await c.get("/api/finance/periods", params={"year": y}, headers=h)
                assert r.status_code == 400 and "Tahun" in r.json()["errors"][0]["message"], (y, r.text)
            r = await c.get("/api/finance/periods", params={"year": 2025}, headers=h)
            assert r.status_code == 200 and [p["period"] for p in r.json()["data"]][::11] == ["2025-12", "2025-01"]
            assert {p["status"] for p in r.json()["data"]} == {"open"}
            assert (await c.get("/api/finance/periods/2025-03", headers=h)).json()["data"]["status"] == "open"
            assert (await c.get("/api/finance/periods/0202-03", headers=h)).status_code == 400
            assert (await c.get("/api/finance/periods/2025-03/closing-checks", headers=h)).status_code == 200
            assert (await c.post("/api/finance/periods/0202-03/close", json={}, headers=h)).status_code == 400
        assert await db.accounting_periods.count_documents({}) == 0          # dulu 12 baris per angka yang diketik
    run(go())


def test_m504_periode_palsu_lama_tidak_mengunci_tutup_buku(db):
    from core.exceptions import AuroraException, ValidationError
    from services._period import close_period, lock_period
    from services._period._common import new_period_doc

    async def go():
        coa = (await _base(db))["coa"]
        # sisa versi lama: tahun ketikan 0002/0202 + 2025, semuanya kosong & `open`; satu sudah telanjur ditutup
        palsu = [f"{y:04d}-{m:02d}" for y in (2, 202, 2025) for m in range(1, 13)]
        await db.accounting_periods.insert_many([new_period_doc(p, "open") for p in palsu])
        await db.accounting_periods.update_one({"period": "0002-01"}, {"$set": {"status": "closed"}})
        await _jurnal("Gaji Oktober", GAJI(coa), day="2026-10-31")
        await _jurnal("Gaji Desember", GAJI(coa), day=DAY)
        with pytest.raises(ValidationError) as ei:                 # urutan tetap wajib sejak bulan pertama berjurnal
            await close_period(PERIOD, user=B, reason="uji")
        assert ei.value.code == "CLOSING_ORDER" and "2026-10" in ei.value.message
        assert (await close_period("2026-10", user=B, reason="uji"))["status"] == "closed"
        with pytest.raises(ValidationError) as ei:
            await close_period(PERIOD, user=B, reason="uji")
        assert "2026-11" in ei.value.message                       # November tanpa jurnal pun tidak boleh dilompati
        assert (await lock_period("2026-11", user=B, reason="uji"))["status"] == "locked"
        # tidak ada yang dihapus; bulan kosong sebelum pembukuan dimulai ikut tertutup (kunci tanpa celah, L-31)
        assert await db.accounting_periods.count_documents({"period": {"$in": palsu}}) == len(palsu)
        assert await db.accounting_periods.count_documents({"period": {"$lt": "2026-11"}, "status": "open"}) == 0
        with pytest.raises(AuroraException):
            await _jurnal("Susulan", GAJI(coa), day="2025-03-05")
    run(go())


def test_m504_jurnal_bertahun_tidak_wajar_ditolak(db):
    from core.exceptions import ValidationError

    async def go():
        coa = (await _base(db))["coa"]
        with pytest.raises(ValidationError):
            await _jurnal("Salah ketik", GAJI(coa), day="0202-12-05")
        assert await db.accounting_periods.count_documents({}) == 0
    run(go())


# ── M-044 — satu daftar kesiapan tutup buku untuk wizard & kartu Kesiapan ─────────────────────────────────

_PILL = {"ok": "beres", "info": "info", "warn": "warning", "fail": "kritis"}


def _by_id(res: dict) -> dict:
    return {c["id"]: c for c in res["checks"]}


def test_m044_dua_layar_memakai_daftar_cek_yang_sama(db):
    from services._period import closing_checks
    from services.ai_finance.close import checklist

    async def go():
        coa = (await _base(db))["coa"]
        await _jurnal("Gaji", GAJI(coa))
        res, kartu = await closing_checks(PERIOD), await checklist(PERIOD, A)
        assert [(c["label"], _PILL[c["status"]], c["fix_link"]) for c in res["checks"]] == \
            [(i["judul"], i["status"], i["halaman"]) for i in kartu["checklist"]]
        cek, s = _by_id(res), res["summary"]
        # dulu wizard: "9/9 OK, siap dikunci" padahal rekonsiliasi & payroll belum ada
        assert cek["bank_recon"]["status"] == cek["payroll"]["status"] == "warn"
        assert s["warnings"] >= 2 and s["ready_to_lock"] is s["ready_to_close"] is kartu["siap_tutup"] is False
        assert s["open_items"] == s["blockers"] + s["warnings"] == kartu["belum_beres"]
        assert s["infos"] == sum(c["status"] == "info" for c in res["checks"]) > 0     # info bukan OK, dihitung sendiri
        assert s["ok"] == sum(c["status"] == "ok" for c in res["checks"])
        # yang tidak memblokir tetap boleh ditutup (dengan peringatan), seperti sebelumnya
        assert s["blockers"] == 0 and s["can_close"] is s["can_lock"] is True
    run(go())


def test_m044_siap_dikunci_hanya_bila_semua_beres_dan_bulan_sudah_berakhir(db, monkeypatch):
    from core import clock
    from datetime import datetime
    from services._period import closing_checks, close_period
    from services import fixed_asset_service as fa

    def _hari(y, m, d):
        monkeypatch.setattr(clock, "now_local", lambda: datetime(y, m, d, 9, tzinfo=clock.TZ))

    async def go():
        coa = (await _base(db))["coa"]
        await _jurnal("Gaji", GAJI(coa), day="2026-11-20")
        aset = await fa.create_asset({"name": "Oven", "category": "MACH", "purchase_date": "2026-10-01",
                                      "purchase_cost": 12_000_000, "useful_life_years": 5, "outlet_id": "o-1",
                                      "acquisition_credit_id": coa["1110"]}, user_id=A["id"])
        assert _by_id(await closing_checks("2026-11"))["depreciation"]["status"] == "warn"
        await fa.post_all_depreciation("2026-10", user_id=A["id"])
        await fa.post_all_depreciation("2026-11", user_id=A["id"])
        # rekonsiliasi & payroll selesai (hanya statusnya yang dipakai cek ini)
        await db.bank_recon_sessions.insert_one({"id": "s1", "status": "committed", "start_date": "2026-11-01",
                                                 "end_date": "2026-11-30", "rows": [], "deleted_at": None})
        await db.payroll_cycles.insert_one({"id": "p1", "period": "2026-11", "status": "paid", "deleted_at": None})
        _hari(2026, 11, 24)
        res = await closing_checks("2026-11")
        assert _by_id(res)["period_ended"]["status"] == "warn" and not res["summary"]["ready_to_lock"]
        _hari(2026, 12, 2)
        res = await closing_checks("2026-11")
        cek = _by_id(res)
        assert cek["payroll"]["status"] == "ok"                    # "paid" = sudah dibukukan
        # Oktober (bulan pertama berjurnal) belum ditutup → server akan menolak, jadi jangan tulis siap
        assert cek["previous_periods"]["status"] == "fail" and "2026-10" in cek["previous_periods"]["detail"]
        assert not res["summary"]["ready_to_close"] and not res["summary"]["can_close"]
        await close_period("2026-10", user=B, reason="uji")
        res = await closing_checks("2026-11")
        assert [c["id"] for c in res["checks"] if c["status"] in ("warn", "fail")] == [], res["checks"]
        assert res["summary"]["ready_to_close"] and res["summary"]["ready_to_lock"] and res["summary"]["open_items"] == 0
        assert aset["status"] == "active"
    run(go())


# ── M-497 / M-498 — aset: cara perolehan (jurnal) & toko ──────────────────────────────────────────────────

def _aset(**kw) -> dict:
    return {"name": "Mesin Espresso", "category": "MACH", "purchase_date": "2026-11-10", "purchase_cost": 24_000_000,
            "useful_life_years": 5, **kw}


def test_m498_penyusutan_dan_pelepasan_aset_masuk_toko_aset(db):
    from services import fixed_asset_service as fa
    from services._finance.reports import profit_loss_breakdown

    async def go():
        coa = (await _base(db))["coa"]
        a = await fa.create_asset(_aset(outlet_id="o-1", acquisition_credit_id=coa["1110"]), user_id=A["id"])
        await fa.post_all_depreciation("2026-12", user_id=A["id"])
        assert _outlets_of(await _je(db, fa.SOURCE_DEP, f"{a['id']}:2026-12")) == {"o-1"}     # dulu tanpa toko (Pusat)
        pl = await profit_loss_breakdown(period="2026-12", by="outlet")
        assert {k: v for k, v in pl["net_income"].items() if v and k != "total"} == {"o-1": -400_000}
        # toko salah diubah di layar detail → penyusutan berikutnya & pelepasan mengikuti toko baru
        await fa.update_asset(a["id"], {"outlet_id": "o-2"}, user_id=A["id"])
        await fa.revalue_asset(a["id"], {"revaluation_date": DAY, "new_fair_value": 20_000_000}, user_id=A["id"])
        await fa.dispose_asset(a["id"], {"disposal_date": DAY, "disposal_proceeds": 15_000_000}, user_id=A["id"])
        for src in (fa.SOURCE_REVALUATION, fa.SOURCE_DISPOSAL):
            je = await db.journal_entries.find_one({"source_type": src})
            assert _outlets_of(je) == {"o-2"}, src
    run(go())


def test_m497_aset_menyebut_cara_perolehan_dan_membuat_jurnalnya(db):
    from core.exceptions import ConflictError, ValidationError
    from services import fixed_asset_service as fa

    async def go():
        coa = (await _base(db))["coa"]
        a = await fa.create_asset(_aset(outlet_id="o-1", acquisition_method="paid", acquisition_credit_id=coa["1111"]),
                                  user_id=A["id"])
        je = await _je(db, fa.SOURCE_ACQUISITION, a["id"])
        assert a["acquisition_je_id"] == je["id"] and _outlets_of(je) == {"o-1"}
        assert {ln["coa_id"]: (ln["dr"], ln["cr"]) for ln in je["lines"]} == \
            {coa["1513"]: (24_000_000, 0), coa["1111"]: (0, 24_000_000)}
        for bad, field in ((_aset(acquisition_method="paid"), "acquisition_credit_id"),          # akun lawan wajib
                           (_aset(acquisition_method="recorded", acquisition_credit_id=coa["1110"]), "acquisition_credit_id"),
                           (_aset(acquisition_method="payable", acquisition_credit_id=coa["2101"]), "acquisition_credit_id"),
                           (_aset(acquisition_method="paid", acquisition_credit_id=coa["3001"]), "acquisition_credit_id"),
                           (_aset(outlet_id=GHOST), "outlet_id")):
            with pytest.raises(ValidationError) as ei:
                await fa.create_asset(bad, user_id=A["id"])
            assert ei.value.field == field, bad
        # akun kontrol Hutang Usaha: jurnalnya akan membuat GL ≠ daftar hutang
        with pytest.raises(ValidationError, match="akun hutang lain"):
            await fa.create_asset(_aset(acquisition_credit_id=coa["2101"]), user_id=A["id"])
        assert await db.fixed_assets.count_documents({}) == 1
        with pytest.raises(ConflictError, match="Pelepasan"):       # dihapus = saldo perolehan tertinggal di GL
            await fa.delete_asset(a["id"])
        rec = await fa.create_asset(_aset(acquisition_method="recorded", invoice_no="GR-1"), user_id=A["id"])
        assert rec["acquisition_method"] == "recorded" and not rec.get("acquisition_je_id")
        assert await db.journal_entries.count_documents({"source_type": fa.SOURCE_ACQUISITION}) == 1
    run(go())


def test_m497_aset_lama_tanpa_jurnal_bisa_dicatat_sekali(db, monkeypatch):
    """Aset yang dulu disimpan tanpa jurnal: POST /api/assets/{asset_id}/acquisition — bersamaan pun hanya satu jurnal."""
    from core.exceptions import ConflictError
    from services import fixed_asset_service as fa
    from tests.race import race, yield_db_ops

    async def go():
        coa = (await _base(db))["coa"]
        a = await fa.create_asset(_aset(outlet_id="o-1"), user_id=A["id"])                    # cara lama: tanpa jurnal
        assert not a.get("acquisition_je_id") and a["acquisition_method"] is None
        h = await make_user(db, ["finance.asset.create", "finance.asset.read"])
        url = f"/api/assets/{a['id']}/acquisition"
        async with client() as c:
            assert (await c.post(url, json={}, headers=h)).status_code == 422
            r = await c.post(url, json={"acquisition_method": "opening"}, headers=h)
            assert r.status_code == 400 and r.json()["errors"][0]["field"] == "acquisition_credit_id"
            r = await c.post(url, json={"acquisition_method": "opening", "acquisition_credit_id": coa["3001"],
                                        "entry_date": "2026-11-01"}, headers=h)
            assert r.status_code == 400 and r.json()["errors"][0]["field"] == "entry_date"      # sebelum tanggal beli
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(fa.record_acquisition(
            a["id"], {"acquisition_method": "paid", "acquisition_credit_id": coa[k], "entry_date": DAY}, user_id=A["id"])
            for k in ("1110", "1111")))
        assert len(ok) == 1 and len(errs) == 1 and isinstance(errs[0], ConflictError), (ok, errs)
        jes = await db.journal_entries.find({"source_type": fa.SOURCE_ACQUISITION}).to_list(None)
        saved = await db.fixed_assets.find_one({"id": a["id"]})
        assert len(jes) == 1 and saved["acquisition_je_id"] == jes[0]["id"] and jes[0]["entry_date"] == DAY
        assert saved["acquisition_credit_id"] in {ln["coa_id"] for ln in jes[0]["lines"] if ln["cr"]}
        assert _outlets_of(jes[0]) == {"o-1"}
        with pytest.raises(ConflictError):
            await fa.record_acquisition(a["id"], {"acquisition_method": "recorded"}, user_id=A["id"])
        # aset yang jurnalnya sudah ada di tempat lain cukup ditandai
        b = await fa.create_asset(_aset(name="Kulkas"), user_id=A["id"])
        b = await fa.record_acquisition(b["id"], {"acquisition_method": "recorded"}, user_id=A["id"])
        assert b["acquisition_method"] == "recorded" and not b.get("acquisition_je_id")
    run(go())


def test_m498_layar_ubah_aset_dan_pilihan_akun_lawan(db):
    from services import fixed_asset_service as fa

    async def go():
        ctx = await _base(db)
        coa = ctx["coa"]
        a = await fa.create_asset(_aset(outlet_id="o-1"), user_id=A["id"])
        perms = ["finance.asset.read", "finance.asset.create", "finance.asset.update"]
        grup = await make_user(db, perms, uid="u-grup")
        toko = await make_user(db, perms, uid="u-toko", outlet_ids=["o-1"])
        async with client() as c:
            acc = (await c.get("/api/assets/acquisition-accounts", headers=grup)).json()["data"]
            assert {x["id"] for x in acc["paid"]} >= {coa["1110"], coa["1111"]}
            assert {x["bank_account_id"] for x in acc["paid"]} >= {ctx["bca"]["id"], ctx["mdr"]["id"]}
            assert coa["2150"] in {x["id"] for x in acc["payable"]} and coa["2101"] not in {x["id"] for x in acc["payable"]}
            assert coa["3001"] in {x["id"] for x in acc["opening"]}
            url = f"/api/assets/{a['id']}"
            assert (await c.put(url, json={"outlet_id": ""}, headers=toko)).status_code == 403     # Pusat = tingkat Group
            assert (await c.put(url, json={"outlet_id": GHOST}, headers=grup)).status_code == 400
            await db.outlets.update_one({"id": "o-1"}, {"$set": {"active": False}})     # toko tutup: info lain tetap bisa diubah
            assert (await c.put(url, json={"outlet_id": "o-1", "notes": "x"}, headers=grup)).status_code == 200
            r = await c.put(url, json={"outlet_id": "", "name": "Mesin Espresso 2", "location": ""}, headers=grup)
            assert r.status_code == 200 and r.json()["data"]["outlet_id"] is None and r.json()["data"]["location"] == ""
            assert r.json()["data"]["name"] == "Mesin Espresso 2"
    run(go())
