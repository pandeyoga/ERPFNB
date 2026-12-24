"""UAT 2026-12 paket E — kas & bank. Data lewat produsen asli (tanpa jaringan, mongomock):

- M-001 ramalan kas memotong hutang yang sudah lewat jatuh tempo di hari pertama; beban harian = N hari, bukan N + 1.
"""
import pytest

from tests import test_p3_money_f2 as f2
from tests.test_p3_money_f2 import A, B, run
from tests.test_p2_finance_controls import _je, _stmt
from tests.test_p3_money_f3 import FROZEN, _d, db, frozen  # noqa: F401 — fixture dipakai bersama (dunia F2/F3)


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

    async def go():
        ctx = await _world(db)
        await _gr("v-1", days_ago=40, terms=10, price=1_550_000.5, inv="INV-TELAT")      # jatuh tempo 30 hari lalu
        await _gr("v-1", days_ago=2, terms=7, price=400_000, inv="INV-NANTI")            # jatuh tempo 5 hari lagi
        await cps.create_account({"code": "KAS-PUSAT", "name": "Kas Pusat", "type": "bank", "outlet_id": None,
                                  "current_balance": 10_000_000, "opening_balance": 10_000_000}, user=A)
        v = await cb.create_voucher({"direction": "out", "account_id": ctx["bank"]["id"], "date": _d(3),
                                     "description": "Listrik", "outlet_id": "o-1",
                                     "lines": [{"coa_id": ctx["coa"]["5304"], "amount": 300_000}]}, user=A)
        await cb.approve_voucher(v["id"], user=B)
        return await cps.project_position(days=30)

    p = run(go())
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
        ok = (await master.create_entity("bank-accounts", {**body, "gl_account_id": ctx["coa"]["1110"]},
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
        on = await master.update_entity("bank-accounts", "ba-lama", {"active": True, "gl_account_id": ctx["coa"]["1110"]},
                                        user=MASTER_USER)
        assert on["data"]["gl_account_id"] == ctx["coa"]["1110"]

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
