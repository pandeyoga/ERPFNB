"""UAT 2026-12 paket E — kas & bank. Data lewat produsen asli (tanpa jaringan, mongomock):

- M-001 ramalan kas memotong hutang yang sudah lewat jatuh tempo di hari pertama; beban harian = N hari, bukan N + 1.
- M-264 DP reservasi "Lunas" wajib cara bayar. M-390 rekening bank/kas aktif wajib Akun GL.
- M-018 toko pada Payment, payment run, template, dan voucher sampai ke jurnal.
- M-389 rekening vendor terbaca saat membayar.
- M-486 sesi rekonsiliasi dengan sisa baris wajib alasan. M-489 settlement QRIS/kartu per toko, jenis, dan hari.
"""
import pytest

from tests import test_p3_money_f2 as f2
from tests.test_p3_money_f2 import A, B, run
from tests.test_p2_finance_controls import _je, _stmt
from tests.test_p3_money_f3 import FROZEN, _d, _sales, db, frozen  # noqa: F401 — fixture dipakai bersama (dunia F2/F3)


async def _gr(vendor: str, *, days_ago: int, terms: int, price: float, inv: str) -> dict:
    """Hutang lewat penerimaan barang asli: jatuh tempo = tanggal terima + termin."""
    from services import procurement_service as ps
    return await ps.post_gr({"vendor_id": vendor, "outlet_id": "o-1", "receive_date": _d(days_ago), "invoice_no": inv,
                             "payment_terms_days": terms, "lines": [
                                 {"item_id": "beras", "item_name": "Beras", "unit": "kg", "qty_received": 1,
                                  "unit_cost": price}]}, user=A)


async def _world(db) -> dict:
    ctx = await f2._base(db)
    await db.items.insert_one({"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True,
                               "deleted_at": None})
    return ctx


# ───────────────────────────── M-001 ─────────────────────────────

def test_m001_projection_deducts_overdue_ap_on_day_one(db, frozen):
    """Dulu hutang telat ikut "Total AP" tetapi tidak pernah memotong garis; beban harian dipotong N + 1 kali."""
    from services import cash_bank_service as cb, cash_position_service as cps
    from services._finance.journals import post_manual_journal

    async def go():
        ctx = await _world(db)
        await _gr("v-1", days_ago=40, terms=10, price=1_550_000.5, inv="INV-TELAT")      # jatuh tempo 30 hari lalu
        await _gr("v-1", days_ago=2, terms=7, price=400_000, inv="INV-NANTI")            # jatuh tempo 5 hari lagi
        await post_manual_journal({"entry_date": _d(5), "description": "Setoran modal", "lines": [      # M-005: saldo = pembukuan
            {"coa_id": ctx["coa"]["1110"], "dr": 10_300_000},
            {"coa_id": ctx["coa"]["3001"], "cr": 10_300_000}]}, user=A, sod_exempt="data uji")
        v = await cb.create_voucher({"direction": "out", "account_id": ctx["bank"]["id"], "date": _d(3),
                                     "description": "Listrik", "outlet_id": "o-1",
                                     "lines": [{"coa_id": ctx["coa"]["5304"], "amount": 300_000}]}, user=A)
        await cb.approve_voucher(v["id"], user=B)
        return await cps.project_position(days=30)

    p = run(go())
    assert p["start_balance"] == 10_000_000                                    # modal 10.300.000 − voucher 300.000
    assert p["ap_total"] == 1_950_000.5 and p["ap_overdue"] == 1_550_000.5 and p["ap_overdue_count"] == 1
    assert p["daily_burn"] == 10_000 and len(p["series"]) == 31
    first, due, last = p["series"][0], p["series"][5], p["series"][-1]
    assert first["date"] == FROZEN.date().isoformat() and first["ap_outflow"] == 1_550_000.5
    assert first["balance"] == 10_000_000 - 1_550_000.5                       # hari ini: hutang telat, belum ada beban
    assert due["ap_outflow"] == 400_000
    assert sum(s["ap_outflow"] for s in p["series"]) == p["ap_total"]          # yang tertulis = yang dipotong
    assert last["balance"] == p["end_balance"] == 10_000_000 - 1_950_000.5 - 300_000   # 30 hari × 10.000


def test_m001_projection_does_not_drop_ap_without_due_date(db, frozen):
    """Hutang tanpa tanggal jatuh tempo (data impor lama) dulu hilang dari total maupun garis."""
    from services import cash_position_service as cps

    async def go():
        await _world(db)
        await _gr("v-1", days_ago=1, terms=7, price=250_000, inv="INV-1")
        await db.ap_ledgers.update_one({"invoice_no": "INV-1"}, {"$set": {"due_date": None}})
        return await cps.project_position(days=30)

    p = run(go())
    assert p["ap_total"] == 250_000 and p["series"][0]["ap_outflow"] == 250_000


# ───────────────────────────── M-264 ─────────────────────────────

RSV = {"outlet_id": "o-1", "reservation_date": "2027-01-10", "pax": 4, "customer_name": "Sari", "source": "phone"}


def test_m264_paid_deposit_requires_method_before_saving(db, frozen):
    """DP "Lunas" tanpa cara bayar dulu tersimpan dan dijurnal Dr Kas di Tangan. Kini ditolak SEBELUM reservasi
    tersimpan (tidak meninggalkan reservasi setengah jadi), dan sesudah metode dipilih akunnya benar."""
    from core.exceptions import ValidationError
    from services import _reservation as rs

    async def go():
        ctx = await _world(db)
        body = {**RSV, "reservation_time": "19:00", "customer_phone": "081200000001", "deposit_amount": 300_000,
                "deposit_status": "paid"}
        for method in (None, "", "other"):
            with pytest.raises(ValidationError) as e:
                await rs.create_reservation({**body, "dp_payment_method": method}, created_by=A["id"])
            assert e.value.field == "dp_payment_method" and "metode" in str(e.value).lower()
        assert await db.reservations.count_documents({}) == 0 and await db.journal_entries.count_documents({}) == 0
        r = await rs.create_reservation({**body, "dp_payment_method": "transfer_bank"}, created_by=A["id"])
        je = await db.journal_entries.find_one({"id": r["dp_journal_entry_id"]})
        assert next(ln for ln in je["lines"] if ln["dr"])["coa_id"] == ctx["coa"]["1110"]

    run(go())


def test_m264_mark_paid_uses_stored_method_or_rejects(db, frozen):
    """Panel DP: metode yang sudah dicatat saat DP diminta dipakai; tidak ada metode sama sekali → ditolak, bukan kas."""
    from core.exceptions import ValidationError
    from services import _reservation as rs

    async def go():
        ctx = await _world(db)
        body = {**RSV, "deposit_amount": 100_000, "deposit_status": "pending"}
        a = await rs.create_reservation({**body, "reservation_time": "18:00", "customer_phone": "081200000002"},
                                        created_by=A["id"])
        with pytest.raises(ValidationError) as e:
            await rs.update_deposit(a["id"], user_id=A["id"], deposit_status="paid")
        assert e.value.field == "dp_payment_method"
        assert (await db.reservations.find_one({"id": a["id"]}))["deposit_status"] == "pending"
        b = await rs.create_reservation({**body, "reservation_time": "20:00", "customer_phone": "081200000003",
                                         "dp_payment_method": "transfer_bank"}, created_by=A["id"])
        out = await rs.update_deposit(b["id"], user_id=A["id"], deposit_status="paid")
        je = await db.journal_entries.find_one({"id": out["dp_journal_entry_id"]})
        assert next(ln for ln in je["lines"] if ln["dr"])["coa_id"] == ctx["coa"]["1110"]

    run(go())


# ───────────────────────────── M-390 ─────────────────────────────

MASTER_USER = {**A, "permissions": ["*"]}


def test_m390_master_data_requires_gl_account_for_bank_accounts(db, frozen):
    """Rekening dari Master Data wajib berakun buku besar, sama dengan pintu Kas & Bank; rekening lama tanpa akun masih
    bisa dinonaktifkan atau dilengkapi."""
    from core.exceptions import ValidationError
    from routers import master

    async def go():
        ctx = await _world(db)
        body = {"code": "B2BNK", "name": "Bank Kedua", "bank": "MANDIRI", "account_number": "777"}
        for gl in ({}, {"gl_account_id": ""}, {"gl_account_id": None}):
            with pytest.raises(ValidationError) as e:
                await master.create_entity("bank-accounts", {**body, **gl}, user=MASTER_USER)
            assert e.value.field == "gl_account_id" and "Akun GL" in str(e.value)
        ok = (await master.create_entity("bank-accounts", {**body, "gl_account_id": ctx["coa"]["1111"]},
                                         user=MASTER_USER))["data"]
        with pytest.raises(ValidationError):
            await master.update_entity("bank-accounts", ok["id"], {"gl_account_id": ""}, user=MASTER_USER)
        await db.bank_accounts.insert_one({"id": "ba-lama", "code": "OLD", "name": "Lama", "active": True,
                                           "deleted_at": None})                 # bentuk rekening lama di produksi
        with pytest.raises(ValidationError) as e:
            await master.update_entity("bank-accounts", "ba-lama", {"name": "Lama 2"}, user=MASTER_USER)
        assert e.value.field == "gl_account_id"
        off = await master.update_entity("bank-accounts", "ba-lama", {"active": False}, user=MASTER_USER)
        assert off["data"]["active"] is False
        on = await master.update_entity("bank-accounts", "ba-lama", {"active": True, "gl_account_id": ctx["coa"]["1120"]},
                                        user=MASTER_USER)
        assert on["data"]["gl_account_id"] == ctx["coa"]["1120"]

    run(go())


def test_m390_payment_never_falls_back_to_main_bank(db, frozen):
    """Payment / payment run / template dari rekening tanpa akun ditolak dengan nama rekening & cara memperbaiki — dulu
    lolos dan dikredit ke bank utama."""
    from core.exceptions import AuroraException
    from services import payment_service as ps
    from services._finance import payment_run_templates as prt, payment_runs as pr

    async def go():
        ctx = await _world(db)
        await db.bank_accounts.insert_one({"id": "ba-x", "code": "B2BNK", "name": "Bank Kedua", "active": True,
                                           "deleted_at": None})
        good = await f2._approved_pay(ctx, 75_000)
        base = {"payee_type": "vendor", "payee_id": "v-1", "amount": 75_000, "description": "Air",
                "gl_debit_id": ctx["coa"]["5304"]}

        async def rejected(coro):
            with pytest.raises(AuroraException) as e:
                await coro
            assert e.value.code == "ACCOUNT_GL_MISSING"
            assert "Bank Kedua" in str(e.value) and "Rekening" in str(e.value)

        await rejected(ps.create_payment({**base, "bank_account_id": "ba-x"}, user=A))
        # Payment lama yang sudah disetujui: ditolak SEBELUM klaim, bisa diulang dengan rekening yang benar
        await db.payment_requests.update_one({"id": good["id"]}, {"$set": {"bank_account_id": "ba-x"}})
        await rejected(ps.mark_paid(good["id"], {"payment_date": "2026-12-10"}, user=B))
        assert (await ps.get_payment(good["id"]))["status"] == "approved"
        assert await db.journal_entries.count_documents({"source_type": "payment_request"}) == 0

        await rejected(pr.create_payment_run({"payment_date": "2026-12-10", "bank_account_id": "ba-x",
                                              "pay_ids": [good["id"]]}, user=A))
        r = await pr.create_payment_run({"payment_date": "2026-12-10", "bank_account_id": ctx["bank"]["id"],
                                         "pay_ids": [good["id"]]}, user=A)
        await rejected(pr.update_payment_run(r["id"], {"bank_account_id": "ba-x"}, user=A))
        await pr.confirm_payment_run(r["id"], user=A)
        await db.payment_runs.update_one({"id": r["id"]}, {"$set": {"bank_account_id": "ba-x"}})   # run lama
        await rejected(pr.post_payment_run(r["id"], {}, user=B))
        await rejected(prt.create_template({"name": "Bulanan", "bank_account_id": "ba-x", "schedule_day": 1,
                                            "items": [base]}, user=A))
        paid = await ps.mark_paid(good["id"], {"payment_date": "2026-12-10", "bank_account_id": ctx["bank"]["id"]},
                                  user=B) if (await ps.get_payment(good["id"]))["status"] == "approved" else None
        return paid

    assert run(go())["status"] == "paid"


def test_m390_payment_method_with_unlinked_account_is_rejected(db, frozen):
    """Metode bayar transfer yang menunjuk rekening tanpa akun: master menolak, dan data lama tidak jatuh ke bank utama."""
    from core.exceptions import AuroraException
    from routers import master
    from services._journal._common import resolve_payment_target, resolve_receipt_target

    async def go():
        ctx = await _world(db)
        await db.bank_accounts.insert_one({"id": "ba-x", "code": "B2BNK", "name": "Bank Kedua", "active": True,
                                           "deleted_at": None})
        pm = {"code": "TRF2", "name": "Transfer Bank Kedua", "type": "transfer", "bank_account_id": "ba-x"}
        with pytest.raises(AuroraException) as e:
            await master.create_entity("payment-methods", pm, user=MASTER_USER)
        assert "Bank Kedua" in str(e.value)
        for resolver in (resolve_payment_target, resolve_receipt_target):
            with pytest.raises(AuroraException) as e:
                await resolver(pm, "o-1")
            assert "Bank Kedua" in str(e.value)
        # tanpa rekening sama sekali → bank utama (sesuai Pemetaan Akun), tidak berubah
        assert await resolve_payment_target({"name": "TRF", "type": "transfer"}, "o-1") == ctx["coa"]["1110"]

    run(go())


# ───────────────────────────── M-486 ─────────────────────────────

def test_m486_commit_needs_every_row_matched_or_explained(db, frozen):
    """Dulu satu baris cocok cukup untuk "Reconciled". Kini sisa baris wajib beralasan (per baris atau umum), alasannya
    tercatat, dan checklist tutup buku tidak menganggap sesi lama bersisa tanpa alasan sebagai beres."""
    from core.exceptions import AuroraException
    from services._bank_recon.session import commit_session, reverse_commit, set_manual_match
    from services._bank_recon.session_extras import mark_exception
    from services.ai_finance import close

    async def go():
        ctx = await _world(db)
        je = await _je(ctx, 250_000)
        s = await _stmt(ctx, [("TRF KELUAR SERVIS", -250_000), ("SETOR TUNAI", 15_000_000), ("TRF MASUK", 167_815)])
        await set_manual_match(s["id"], "r1", "journal_entry", je["id"], user=A)
        period = s["start_date"][:7]

        async def item():
            return next(i for i in (await close.checklist(period, A))["checklist"] if i["key"] == "bank_recon")

        for reason in (None, "", "   "):
            with pytest.raises(AuroraException) as e:
                await commit_session(s["id"], user=A, reason=reason)
            assert e.value.code == "RECON_ROWS_UNMATCHED" and "2 dari 3" in str(e.value) and "15.167.815" in str(e.value)
        assert (await db.bank_recon_sessions.find_one({"id": s["id"]}))["status"] == "pending"

        # alasan per baris wajib berisi
        with pytest.raises(AuroraException) as e:
            await mark_exception(s["id"], "r2", "  ", user=A)
        assert e.value.field == "note"
        await mark_exception(s["id"], "r2", "Setoran modal pemilik, dijurnal bulan depan", user=A)
        with pytest.raises(AuroraException) as e:
            await commit_session(s["id"], user=A)
        assert "1 dari 3" in str(e.value)
        done = await commit_session(s["id"], user=A, reason="Menunggu rincian transfer dari bank")
        assert done["status"] == "committed" and done["leftover_reason"] == "Menunggu rincian transfer dari bank"
        assert done["leftover_by"] == A["id"]
        log = await db.audit_log.find_one({"entity_id": s["id"], "action": "commit"})
        assert log["after"]["leftover_reason"] == done["leftover_reason"] and log["after"]["leftover_count"] == 1
        ok = await item()
        assert ok["status"] == "beres" and "2 mutasi" in ok["rincian"] and "alasan" in ok["rincian"]

        # sesi lama (sebelum perbaikan): committed, sisa tanpa alasan → belum beres di checklist tutup buku
        await db.bank_recon_sessions.update_one({"id": s["id"]}, {"$unset": {"leftover_reason": ""}})
        old = await item()
        assert old["jumlah"] == 1 and old["status"] != "beres" and "alasan" in old["rincian"]

        # batal commit membersihkan alasan umum; commit ulang harus beralasan lagi
        back = await reverse_commit(s["id"], user=A)
        assert back["status"] == "pending" and not back.get("leftover_reason") and not back.get("leftover_by")
        with pytest.raises(AuroraException):
            await commit_session(s["id"], user=A)
        await mark_exception(s["id"], "r3", "Refund pelanggan", user=A)
        full = await commit_session(s["id"], user=A)                  # semua baris cocok / beralasan → tanpa alasan umum
        assert full["status"] == "committed" and not full.get("leftover_reason")

    run(go())


def test_m486_commit_route_accepts_reason(db, frozen):
    """Route commit menerima `{reason}` (opsional) dan menolak tanpa alasan dengan pesan yang bisa ditindaklanjuti."""
    from routers import bank_recon as rt
    from core.exceptions import AuroraException
    from models.cash_in import ReconCommitIn
    from services._bank_recon.session import set_manual_match

    async def go():
        ctx = await _world(db)
        je = await _je(ctx, 250_000)
        s = await _stmt(ctx, [("TRF KELUAR SERVIS", -250_000), ("SETOR TUNAI", 1_000)])
        await set_manual_match(s["id"], "r1", "journal_entry", je["id"], user=A)
        with pytest.raises(AuroraException):
            await rt.commit_session(s["id"], None, user=A)
        out = await rt.commit_session(s["id"], ReconCommitIn(reason=" Setoran menunggu slip "), user=A)
        assert out["data"]["leftover_reason"] == "Setoran menunggu slip"

    run(go())


# ───────────────────────────── M-489 ─────────────────────────────

async def _settle_world(db) -> dict:
    """Dua toko + mesin EDC debit/kredit terpisah (lewat Master Data) di atas dunia F2."""
    from services import master_service as ms
    ctx = await _world(db)
    o2 = await ms.insert_record("outlets", {"code": "KMG", "name": "Toko Kemang", "brand_id": "b-1", "active": True},
                                user_id=A["id"], uniq="code")
    ctx["o2"] = o2["id"]
    for code, name in (("DEBIT", "EDC Debit"), ("KREDIT", "EDC Kredit")):
        await ms.insert_record("payment_methods", {"code": code, "name": name, "type": "card", "active": True},
                               user_id=A["id"], uniq="code")
    return ctx


async def _recon(ctx, *rows) -> dict:
    """Mutasi bank → sesi rekonsiliasi asli → analisis tanpa AI. rows: (hari lalu, keterangan, nominal)."""
    from services._bank_recon.session import create_session_from_rows
    from services.ai_finance import recon
    s = await create_session_from_rows(bank_account_id=ctx["bank"]["id"], filename="mutasi.csv", user=A, rows=[
        {"id": f"r{i}", "date": _d(ago), "description": d, "amount": a} for i, (ago, d, a) in enumerate(rows, 1)])
    return await recon.analyze(s["id"], A, use_ai=False)


async def _post_submitted(applied: dict) -> None:
    """Orang kedua memposting jurnal rekonsiliasi yang diajukan (> Rp 100.000, SEC-2)."""
    from services._finance import journal_requests
    for x in applied["submitted"]:
        await journal_requests.post_request(x["request_id"], user=B)


def _credit(row: dict) -> dict:
    out: dict = {}
    for ln in row["lines"]:
        if ln["cr"]:
            out[ln["dim_outlet"]] = out.get(ln["dim_outlet"], 0) + ln["cr"]
    return out


async def _two_store_sales(db, o2: str) -> None:
    """Penjualan kemarin (2 hari sebelum FROZEN): dua toko, QRIS + debit + kredit, semua nominal berbeda."""
    await _sales(db, "o-1", _d(1), (3_500_000, 0, 0), [("CASH", 300_000), ("QRIS", 1_200_000), ("DEBIT", 850_000), ("KREDIT", 1_150_000)])
    await _sales(db, o2, _d(1), (5_000_000, 0, 0), [("QRIS", 2_300_000), ("DEBIT", 600_000), ("KREDIT", 2_100_000)])


def test_m489_settlement_per_store_and_per_type(db, frozen):
    """Bank mentransfer per toko dan per jenis. Dulu hanya cocok bila satu angka = semua toko + semua jenis, dan layar
    berkata "tidak ada penjualan" padahal penjualannya ada."""
    from services.ai_finance import recon

    async def go():
        ctx = await _settle_world(db)
        await _two_store_sales(db, ctx["o2"])
        an = await _recon(ctx,
                          (0, "SETTLEMENT QRIS TOKO SATU", 1_191_600),       # 1.200.000 − 0,7%
                          (0, "SETTLEMENT QRIS KEMANG", 2_283_900),          # 2.300.000 − 0,7%
                          (0, "SETTLEMENT KARTU DEBIT", 1_442_750),          # debit dua toko 1.450.000 − 0,5%
                          (0, "SETTLEMENT KARTU KREDIT KMG", 2_058_000))     # kredit Kemang 2.100.000 − 2%
        applied = await recon.apply(an["session_id"], A, row_ids=["r1", "r3"], analysis_id=an["analysis_id"])
        await _post_submitted(applied)
        jes = [j async for j in db.journal_entries.find({"reference.source": "bank_recon"})]
        return ctx["o2"], an, applied, jes, {c["id"]: c["code"] async for c in db.chart_of_accounts.find({})}

    o2, an, applied, jes, code = run(go())
    rows = {r["row_id"]: r for r in an["rows"]}
    assert {k: r["status"] for k, r in rows.items()} == dict.fromkeys(("r1", "r2", "r3", "r4"), "usulan"), rows
    assert _credit(rows["r1"]) == {"o-1": 1_200_000} and rows["r1"]["outlet_id"] == "o-1"
    assert _credit(rows["r2"]) == {o2: 2_300_000}
    assert _credit(rows["r3"]) == {"o-1": 850_000, o2: 600_000} and rows["r3"]["outlet_id"] is None
    assert _credit(rows["r4"]) == {o2: 2_100_000}
    assert an["ringkasan"]["persen_tertangani"] == 100 and an["ringkasan"]["pilihan"] == 0
    assert len(applied["submitted"]) == 2 and not applied["failed"] and len(jes) == 2     # > Rp 100.000 → orang kedua (SEC-2)
    mdr = {ln.get("dim_outlet"): ln["dr"] for j in jes for ln in j["lines"]
           if code[ln["coa_id"]] == "5430" and j["reference"]["receipt_no"] == "r3"}
    assert sum(mdr.values()) == 7_250 and set(mdr) == {"o-1", o2}             # beban MDR ikut toko masing-masing


def test_m489_weekend_is_grouped(db, frozen):
    """Penjualan Jumat–Minggu ditransfer sekaligus hari Senin."""
    async def go():
        ctx = await _settle_world(db)
        for ago, amt in ((9, 700_000), (8, 1_300_000), (7, 1_650_000)):            # Jumat, Sabtu, Minggu
            await _sales(db, "o-1", _d(ago), (amt, 0, 0), [("QRIS", amt)])
        return await _recon(ctx, (6, "SETTLEMENT QRIS", 3_624_450))                 # Senin: 3.650.000 − 0,7%

    row = run(go())["rows"][0]
    assert row["status"] == "usulan" and len(row["window"]) == 3 and _credit(row) == {"o-1": 3_650_000}


def test_m489_more_than_one_possibility_is_asked_not_guessed(db, frozen):
    """Dua toko berpenjualan sama: usulan tidak boleh menebak toko. Setelah dipilih, jurnalnya ke toko itu, dan penjualan
    yang sudah dilunasi tidak ditawarkan lagi untuk mutasi berikutnya."""
    from core.exceptions import ConflictError
    from services.ai_finance import recon, settlement

    async def go():
        ctx = await _settle_world(db)
        for o in ("o-1", ctx["o2"]):
            await _sales(db, o, _d(1), (1_000_000, 0, 0), [("QRIS", 1_000_000)])
        an = await _recon(ctx, (0, "SETTLEMENT QRIS", 993_000), (0, "SETTLEMENT QRIS", 993_000.5))
        first = next(r for r in an["rows"] if r["row_id"] == "r1")
        early = await recon.apply(an["session_id"], A, row_ids=["r1"], analysis_id=an["analysis_id"])
        kemang = next(o for o in first["options"] if o["outlet_id"] == ctx["o2"])
        pick = dict(analysis_id=an["analysis_id"], option_id=kemang["id"])
        got = await settlement.choose(an["session_id"], row_id="r1", **pick)
        with pytest.raises(ConflictError) as clash:
            await settlement.choose(an["session_id"], row_id="r2", **pick)
        applied = await recon.apply(an["session_id"], A, row_ids=["r1"], analysis_id=an["analysis_id"])
        with pytest.raises(ConflictError, match="menunggu diposting orang lain"):
            await settlement.choose(an["session_id"], row_id="r1", **pick)
        waiting = await recon.analyze(an["session_id"], A, use_ai=False)      # jurnalnya belum diposting: sudah terpakai
        await _post_submitted(applied)
        with pytest.raises(ConflictError, match="sudah dicocokkan"):
            await settlement.choose(an["session_id"], row_id="r1", **pick)
        again = await recon.analyze(an["session_id"], A, use_ai=False)
        return ctx["o2"], an, first, early, got, clash.value, applied, waiting, next(r for r in again["rows"] if r["row_id"] == "r2")

    o2, an, first, early, got, clash, applied, waiting, second = run(go())
    assert first["status"] == "pilihan" and not first.get("lines") and an["ringkasan"]["pilihan"] == 2
    assert {o["outlet_id"] for o in first["options"]} == {"o-1", o2} and "2 kemungkinan" in first["explanation"]
    assert not early["posted"] and early["failed"]                                   # belum dipilih = tidak bisa dibukukan
    assert got["status"] == "usulan" and _credit(got) == {o2: 1_000_000}
    assert clash.code == "SETTLEMENT_USED"
    assert len(applied["submitted"]) == 1
    pending = {r["row_id"]: r for r in waiting["rows"]}
    assert pending["r1"]["status"] == "diajukan"
    assert pending["r2"]["status"] == "usulan" and _credit(pending["r2"]) == {"o-1": 1_000_000}
    assert second["status"] == "usulan" and _credit(second) == {"o-1": 1_000_000}     # tinggal satu yang belum dilunasi


def test_m489_message_is_honest(db, frozen):
    """"Tidak ada penjualan" hanya bila memang tidak ada; bila ada tetapi nominalnya beda, layar menyebut yang terdekat."""
    async def go():
        ctx = await _settle_world(db)
        await _sales(db, "o-1", _d(1), (1_500_000, 0, 0), [("QRIS", 1_500_000)])
        return await _recon(ctx, (0, "SETTLEMENT QRIS", 1_250_000), (20, "SETTLEMENT EDC", 400_000))

    rows = {r["row_id"]: r for r in run(go())["rows"]}
    assert rows["r1"]["status"] == rows["r2"]["status"] == "belum"
    assert "Belum ada penjualan" not in rows["r1"]["explanation"]
    assert "Toko Satu" in rows["r1"]["explanation"] and "Rp 1.500.000" in rows["r1"]["explanation"]
    assert "Rp 250.000" in rows["r1"]["explanation"]                                  # selisihnya
    assert "Belum ada penjualan QRIS/kartu/e-wallet di Daily Sales" in rows["r2"]["explanation"]


# ───────────────────────────── M-018 ─────────────────────────────

async def _je_outlets(db, source_id: str) -> tuple:
    """(toko jurnal, {kode akun: toko baris}) jurnal posted dari satu sumber."""
    j = await db.journal_entries.find_one({"source_id": source_id, "status": "posted", "deleted_at": None})
    return j.get("outlet_id"), {(ln["coa_code"], ln["dr"] or ln["cr"]): ln.get("dim_outlet") for ln in j["lines"]}


def test_m018_payment_carries_store_into_journal(db, frozen):
    """Biaya toko yang dibayar lewat Payment dulu masuk kolom "Pusat". Kini toko tersimpan di Payment & jurnalnya (juga
    yang ber-PPh); hutang memakai toko dokumennya, walau pengguna memilih toko lain."""
    from core.exceptions import ValidationError
    from services import gl_mapping, payment_service as ps
    from services._finance.reports import profit_loss_breakdown

    async def go():
        ctx = await _settle_world(db)
        rent = await f2._approved_pay(ctx, 12_000_000, outlet_id=ctx["o2"])
        await ps.mark_paid(rent["id"], {"payment_date": _d(0), "payment_ref": "TF-1"}, user=B)
        service = await f2._approved_pay(ctx, 1_000_000, outlet_id="o-1", wh_type="pph23", wh_subtype="jasa", wh_rate=2)
        await ps.mark_paid(service["id"], {"payment_date": _d(0), "payment_ref": "TF-2"}, user=B)
        gr = await _gr("v-1", days_ago=5, terms=7, price=400_000, inv="INV-9")                 # barang Toko Satu
        debt = await f2._approved_pay(ctx, 400_000, gr_id=gr["id"], outlet_id=ctx["o2"],
                                      gl_debit_id=await gl_mapping.resolve("accounts_payable"))
        # Payment lama (sebelum ada isian toko): toko tetap diambil dari penerimaan barangnya saat dibayar
        await db.payment_requests.update_one({"id": debt["id"]}, {"$unset": {"outlet_id": ""}})
        await ps.mark_paid(debt["id"], {"payment_date": _d(0), "payment_ref": "TF-3"}, user=B)
        with pytest.raises(ValidationError, match="Toko"):
            await f2._approved_pay(ctx, 1_000, outlet_id="tidak-ada")
        cand = await _gr("v-1", days_ago=2, terms=7, price=90_000, inv="INV-10")
        unpaid = next(g for g in await ps.list_unpaid_grs() if g["gr_id"] == cand["id"])
        return (ctx["o2"], rent, debt, unpaid, [await _je_outlets(db, p["id"]) for p in (rent, service, debt)],
                await profit_loss_breakdown(period=_d(0)[:7], by="outlet"))

    o2, rent, debt, unpaid, (je_rent, je_service, je_debt), pnl = run(go())
    assert rent["outlet_id"] == o2 and rent["outlet_name"] == "Toko Kemang"
    assert je_rent[0] == o2 and set(je_rent[1].values()) == {o2}
    assert je_service[0] == "o-1" and set(je_service[1].values()) == {"o-1"} and len(je_service[1]) == 3
    assert debt["outlet_id"] == "o-1" and je_debt[0] == "o-1"                                   # ikut dokumen
    assert unpaid["outlet_id"] == "o-1" and unpaid["outlet_name"] == "Toko Satu"
    assert "12000000" in str(pnl).replace(".0", "")


def test_m018_payment_run_and_template_keep_each_store(db, frozen):
    """Jurnal gabungan payment run: tiap baris biaya ke tokonya; baris bank tanpa toko bila tokonya campuran."""
    from services import approval_service, payment_service as ps
    from services._finance import payment_run_templates as prt, payment_runs as pr

    async def go():
        ctx = await _settle_world(db)
        tmpl = await prt.create_template({"name": "Sewa", "bank_account_id": ctx["bank"]["id"], "schedule_day": 5, "items": [
            {"payee_type": "vendor", "payee_id": "v-1", "amount": 300_000, "description": "Sewa Kemang",
             "gl_debit_id": ctx["coa"]["5304"], "outlet_id": ctx["o2"]}]}, user=A)
        made = await prt.apply_template(tmpl["id"], {"payment_date": _d(0)}, user=A)
        await approval_service.approve("payment_request", made["pr_ids"][0], user=B)
        one = await f2._approved_pay(ctx, 200_000, outlet_id="o-1")
        hq = await f2._approved_pay(ctx, 100_000)                                                # Pusat
        r = await pr.create_payment_run({"payment_date": _d(0), "bank_account_id": ctx["bank"]["id"],
                                         "pay_ids": [one["id"], hq["id"], made["pr_ids"][0]]}, user=A)
        await pr.confirm_payment_run(r["id"], user=A)
        await pr.post_payment_run(r["id"], {}, user=B)
        return ctx["o2"], tmpl, hq, await _je_outlets(db, r["id"])

    o2, tmpl, hq, (head, lines) = run(go())
    assert tmpl["items"][0]["outlet_id"] == o2 and hq["outlet_id"] is None
    by_amount = {amt: o for (_code, amt), o in lines.items()}
    assert by_amount == {200_000: "o-1", 100_000: None, 300_000: o2, 600_000: None} and head is None


def test_m018_template_store_must_be_in_scope(db, frozen):
    """Pengguna berlingkup satu toko tidak bisa membebankan biaya ke toko lain lewat template (sama dengan Payment)."""
    from core.exceptions import ForbiddenError
    from models.money_in import PaymentRunTemplateCreateIn, PaymentRunTemplateUpdateIn
    from routers import payment_run_templates as rt

    async def go():
        ctx = await _settle_world(db)
        limited = {**A, "permissions": ["finance.payment.create"], "outlet_ids": ["o-1"]}

        def body(model, outlet):
            return model(name="Sewa", bank_account_id=ctx["bank"]["id"], schedule_day=5, items=[
                {"payee_type": "vendor", "payee_id": "v-1", "amount": 300_000, "description": "Sewa",
                 "gl_debit_id": ctx["coa"]["5304"], "outlet_id": outlet}])
        with pytest.raises(ForbiddenError):
            await rt.create_template(body(PaymentRunTemplateCreateIn, ctx["o2"]), user=limited)
        made = (await rt.create_template(body(PaymentRunTemplateCreateIn, "o-1"), user=limited))["data"]
        with pytest.raises(ForbiddenError):
            await rt.update_template(made["id"], body(PaymentRunTemplateUpdateIn, ctx["o2"]), user=limited)
        return made

    assert run(go())["items"][0]["outlet_id"] == "o-1"


def test_m018_closed_store_debt_can_still_be_paid(db, frozen):
    """Hutang toko yang sudah tutup tetap bisa dibayar: toko diambil dari dokumennya, bukan ditolak karena nonaktif."""
    from services import gl_mapping

    async def go():
        ctx = await _settle_world(db)
        gr = await _gr("v-1", days_ago=5, terms=7, price=100_000, inv="INV-T")
        await db.outlets.update_one({"id": "o-1"}, {"$set": {"active": False}})
        return await f2._approved_pay(ctx, 100_000, gr_id=gr["id"], gl_debit_id=await gl_mapping.resolve("accounts_payable"))

    assert run(go())["outlet_id"] == "o-1"


def test_m018_voucher_store_is_a_conscious_choice(db, frozen):
    """"Pusat" yang dipilih sadar tidak boleh berubah menjadi toko pemilik rekening; tanpa pilihan (klien lama) tetap
    toko rekening, dan reimburse memakai toko karyawannya."""
    from models.money_in import CashVoucherIn
    from services import cash_bank_service as cb, self_service as ss

    async def go():
        ctx = await _settle_world(db)
        kas = await cb.save_account({"code": "KAS-T1", "name": "Kas Toko Satu", "type": "cash", "outlet_id": "o-1",
                                     "gl_account_id": ctx["coa"]["1101"]}, user=A)
        await db.employees.insert_one({"id": "e-1", "code": "E1", "full_name": "Sari", "user_id": "u-emp", "outlet_id": ctx["o2"],
                                       "email": "sari@contoh.com", "status": "active", "active": True, "deleted_at": None})
        rb = await ss.request_reimbursement({"id": "u-emp", "email": "sari@contoh.com"}, date=_d(1), category="transport",
                                            amount=75_000, description="Ojek")
        await ss.decide_reimbursement(rb["id"], user=B, approve=True)

        async def voucher(amount, **kw):
            body = CashVoucherIn(direction="out", account_id=kas["id"], date=_d(0), description="Perbaikan AC",
                                 lines=[{"coa_id": ctx["coa"]["5304"], "amount": amount}], **kw).to_payload()
            v = await cb.create_voucher(body, user=A)
            await cb.approve_voucher(v["id"], user=B)
            return await _je_outlets(db, v["id"])
        return (ctx["o2"], await voucher(1_000, outlet_id=ctx["o2"]), await voucher(2_000, outlet_id=None), await voucher(3_000),
                await voucher(75_000, source={"type": "reimbursement", "id": rb["id"]}))

    o2, chosen, hq, legacy, reimburse = run(go())
    assert chosen[0] == o2 and set(chosen[1].values()) == {o2}
    assert hq[0] is None and set(hq[1].values()) == {None}
    assert legacy[0] == "o-1"
    assert reimburse[0] == o2


def test_m018_group_approver_is_still_notified(db, frozen):
    """Payment kini membawa toko; penyetuju tingkat Group ("*") tidak boleh berhenti menerima pemberitahuan hanya karena
    ada penyetuju khusus toko itu."""
    from services._approval.notifications import _resolve_eligible_approvers

    async def go():
        await db.users.insert_many([{"id": f"u-{n}", "full_name": n, "outlet_ids": ids, "status": "active", "deleted_at": None}
                                    for n, ids in (("grup", ["*"]), ("satu", ["o-1"]), ("dua", ["o-2"]))])
        step = {"match_mode": "user", "any_of_user_ids": ["u-grup", "u-satu", "u-dua"]}
        return {u["id"] for u in await _resolve_eligible_approvers(step, outlet_id="o-1")}

    assert run(go()) == {"u-grup", "u-satu"}


# ───────────────────────────── M-389 ─────────────────────────────

def test_m389_vendor_bank_is_visible_when_paying(db, frozen):
    """Rekening vendor (dari form Master Data maupun impor, yang memakai nama field berbeda) terbaca di Master Data dan di
    Payment — dulu tersimpan tetapi tidak tampil di layar mana pun."""
    from routers import master
    from services import payment_service as ps
    from services.ai_steward import duplicates

    async def go():
        ctx = await _world(db)
        admin = {**A, "permissions": ["*"]}
        await master.update_entity("vendors", "v-1", {"bank_name": "BCA", "bank_account_no": "5270012345",
                                                      "bank_account_name": "CV Tani"}, user=admin)
        form = (await master.get_entity("vendors", "v-1", user=admin))["data"]
        pay = await f2._approved_pay(ctx, 50_000)
        await db.vendors.insert_one({"id": "v-imp", "code": "V9", "name": "Impor Lama", "bank_name": "BRI",
                                     "bank_account_number": "998877665544", "active": True, "deleted_at": None})   # bentuk impor cerdas lama
        old = (await master.get_entity("vendors", "v-imp", user=admin))["data"]
        await db.vendors.insert_one({"id": "v-kembar", "code": "V10", "name": "Beda Nama Sekali", "bank_account_no": "5270012345",
                                     "active": True, "deleted_at": None})
        dup = await duplicates.find_duplicates("vendors")
        incomplete = {r["id"]: r["kurang"] for r in (await duplicates.completeness("vendors"))["rows"]}
        return form, old, await ps.get_payment(pay["id"]), dup, incomplete

    form, old, pay, dup, incomplete = run(go())
    assert (form["bank_name"], form["bank_account_no"], form["bank_account_name"]) == ("BCA", "5270012345", "CV Tani")
    assert old["bank_account_no"] == "998877665544"
    assert pay["payee_bank"] == "BCA 5270012345 a.n. CV Tani"
    assert pay["bank_account_name"].startswith("BCA")                     # rekening sumber tetap terpisah
    assert "rekening sama" in str(dup)
    assert "rekening" not in incomplete.get("v-1", []) and "rekening" not in incomplete.get("v-imp", [])
