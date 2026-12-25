"""Keputusan pemilik 2026-12-25, paket U, M-467: Payment yang sudah dibayar diajukan batal, disahkan orang kedua.

Tanpa jaringan; peran bawaan instalasi produksi, dokumen lewat fungsi produsen asli (GR, Payment, payment run, rekonsiliasi).
"""
import pytest

from core.clock import today_str
from tests.race import race, yield_db_ops
from tests.test_keputusan_u import SOD, _queue, app, bank, coa, db, msg, notes_for, run, setup  # noqa: F401 — fixture
from tests.test_p3_journal_asset_controls import _code, call

ET = "payment_cancellation"
WHT = {"wh_type": "pph23", "wh_subtype": "jasa", "wh_rate": 2}


async def world(db):
    """Orang keuangan + rekening + GR beras Rp 2.000.000 yang belum dibayar."""
    from services import procurement_service as ps
    u = await setup(db)
    acc = await bank(db, u, 50_000_000)
    await db.items.insert_one({"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True, "deleted_at": None})
    gr = await ps.post_gr({"vendor_id": "v-1", "outlet_id": "o-1", "receive_date": today_str(), "invoice_no": "INV-9",
                           "lines": [{"item_id": "beras", "item_name": "Beras", "unit": "kg", "qty_received": 100,
                                      "unit_cost": 20_000}]}, user=u["owner"])
    return u, acc, gr


async def approved(db, u, acc, amount, **extra) -> dict:
    from services import approval_service, payment_service as ps
    p = await ps.create_payment({"payee_type": "vendor", "payee_id": "v-1", "amount": amount, "description": "Beras",
                                 "gl_debit_id": await coa(db, "2101"), "bank_account_id": acc["id"], **extra}, user=u["staff"])
    await ps.submit_payment(p["id"], user=u["staff"])
    await approval_service.approve("payment_request", p["id"], user=u["fm"])
    return p


async def paid(db, u, acc, amount, **extra) -> dict:
    from services import payment_service as ps
    p = await approved(db, u, acc, amount, **extra)
    return await ps.mark_paid(p["id"], {"payment_ref": "TRF-1"}, user=u["staff"])


async def ask(app, u, pay_id, *, by="staff", reason="Transfer gagal"):
    return await call(app, "POST", f"/api/finance/payments/{pay_id}/cancellation", {"reason": reason}, user=u[by])


async def confirm(app, u, pay_id, *, by="fm", action="approve", **body):
    return await call(app, "POST", f"/api/finance/payments/{pay_id}/cancellation/{action}", body, user=u[by])


async def pay_doc(db, pay_id) -> dict:
    return await db.payment_requests.find_one({"id": pay_id})


async def gl(db, code: str) -> float:
    from services.cash_bank_service import gl_balances
    c = await coa(db, code)
    return (await gl_balances([c]))[c]


async def debt(db, gr) -> tuple:
    ap = await db.ap_ledgers.find_one({"gr_id": gr["id"]})
    g = await db.goods_receipts.find_one({"id": gr["id"]})
    return ap["balance"], ap["status"], len(ap["payments"]), g.get("paid_amount") or 0, g.get("payment_status") or "unpaid"


def test_m467_right_path_reopens_debt_and_cancels_withholding(app, db):
    """Staf mengajukan, manajer melihatnya di antrean lalu mengesahkan: kas, hutang, GR, PPh kembali seperti belum dibayar."""
    async def go():
        from services import payment_service as ps, tax_service
        u, acc, gr = await world(db)
        before = await gl(db, "1110"), await gl(db, "2101"), await debt(db, gr)
        p = await paid(db, u, acc, 2_000_000, gr_id=gr["id"], **WHT)
        assert await gl(db, "1110") == before[0] - 1_960_000 and (await debt(db, gr))[1] == "paid"
        r = await ask(app, u, p["id"])
        assert r.status_code == 200 and r.json()["data"]["status"] == "paid", r.text     # belum berubah sampai disahkan
        assert await notes_for(db, u["fm"], "menunggu Anda sahkan") and not await notes_for(db, u["staff"], "menunggu Anda")
        assert await _queue(app, u["staff"], ET) == []
        [row] = await _queue(app, u["fm"], ET)
        assert (row["entity_id"], row["amount"], row["requested_by_name"], row["reject_label"]) == (p["id"], 2_000_000, "Orang staff", None)
        assert "Transfer gagal" in row["summary"] and row["party"] == "Pemasok Uji"

        r = await call(app, "POST", "/api/approvals/quick-action", {"entity_type": ET, "entity_id": p["id"], "action": "approve"},
                       user=u["fm"])
        assert r.status_code == 200, r.text
        assert (await gl(db, "1110"), await gl(db, "2101"), await debt(db, gr)) == before
        doc = await pay_doc(db, p["id"])
        assert (doc["status"], doc["cancellation_status"], doc["cancelled_reason"]) == ("cancelled", "approved", "Transfer gagal")
        rev = await db.journal_entries.find_one({"id": doc["cancellation_je_id"]})
        assert rev["reversal_of"] == p["journal_entry_id"] and rev["entry_date"] == today_str()
        assert await tax_service.list_withholding_for_bupot(today_str()[:7], ("pph23",)) == []
        assert (await tax_service.list_withholding())[1]["total"] == 0
        assert await notes_for(db, u["staff"], "disahkan") and await _queue(app, u["fm"], ET) == []
        logs = {a["action"]: a["user_id"] async for a in db.audit_log.find({"entity_id": p["id"]})}
        assert (logs["cancellation_request"], logs["cancellation_approve"]) == ("u-staff", "u-fm")
        # tidak kembali siap bayar: dibayar ulang lewat Payment baru
        assert (await call(app, "POST", f"/api/finance/payments/{p['id']}/mark-paid", {}, user=u["staff"])).status_code == 409
        assert [g["outstanding"] for g in await ps.list_unpaid_grs()] == [2_000_000]
        assert (await paid(db, u, acc, 2_000_000, gr_id=gr["id"], **WHT))["status"] == "paid"
    run(go())


def test_m467_wrong_people_are_refused(app, db):
    """Pengaju tidak mengesahkan sendiri (manajer sekalipun), staf lain tidak berwenang, alasan wajib, hanya yang dibayar."""
    async def go():
        u, acc, _ = await world(db)
        p = await approved(db, u, acc, 100_000)
        assert (await ask(app, u, p["id"])).status_code == 409                                # belum dibayar: batal biasa
        p = await paid(db, u, acc, 100_000)
        r = await call(app, "POST", f"/api/finance/payments/{p['id']}/cancel", {"reason": "x"}, user=u["staff"])
        assert r.status_code == 409 and "Ajukan pembatalan" in msg(r)
        assert (await ask(app, u, p["id"], reason="  ")).status_code == 400
        assert (await confirm(app, u, p["id"])).status_code == 409                            # belum ada pengajuan
        assert (await ask(app, u, p["id"], by="fm")).status_code == 200
        assert (await ask(app, u, p["id"])).status_code == 409                                # tidak diajukan dua kali
        assert await _queue(app, u["fm"], ET) == []
        quick = {"entity_type": ET, "entity_id": p["id"], "action": "approve"}
        for r in (await confirm(app, u, p["id"]), await call(app, "POST", "/api/approvals/quick-action", quick, user=u["fm"])):
            assert r.status_code == 403 and _code(r) == SOD, r.text
        assert (await confirm(app, u, p["id"], by="staff2")).status_code == 403
        assert (await confirm(app, u, p["id"], by="staff2", action="withdraw")).status_code == 403
        assert (await pay_doc(db, p["id"]))["status"] == "paid"
        r = await call(app, "GET", f"/api/finance/payments/{p['id']}", user=u["fm2"])
        assert r.json()["data"]["cancellation_viewer"]["can_approve"] and r.json()["data"]["cancellation_requested_by_name"] == "Orang fm"
        assert (await confirm(app, u, p["id"], by="owner")).status_code == 200                # penyetuju Payment lain: Owner
        assert (await pay_doc(db, p["id"]))["status"] == "cancelled"
    run(go())


def test_m467_reject_withdraw_then_ask_again(app, db):
    async def go():
        u, acc, _ = await world(db)
        p = await paid(db, u, acc, 100_000)
        bal = await gl(db, "1110")
        await ask(app, u, p["id"])
        assert (await confirm(app, u, p["id"], action="reject")).status_code == 400           # alasan menolak wajib
        r = await confirm(app, u, p["id"], action="reject", reason="Uang sudah diterima vendor")
        assert r.status_code == 200, r.text
        doc = await pay_doc(db, p["id"])
        assert (doc["status"], doc["cancellation_status"], doc["cancellation_note"]) == ("paid", "rejected", "Uang sudah diterima vendor")
        assert await notes_for(db, u["staff"], "ditolak") and await _queue(app, u["fm"], ET) == []
        assert (await confirm(app, u, p["id"])).status_code == 409
        assert (await ask(app, u, p["id"])).status_code == 200
        assert "cancellation_note" not in await pay_doc(db, p["id"])
        assert (await confirm(app, u, p["id"], by="staff", action="withdraw")).status_code == 200
        assert (await pay_doc(db, p["id"]))["cancellation_status"] == "withdrawn"
        assert (await pay_doc(db, p["id"]))["status"] == "paid" and await gl(db, "1110") == bal
    run(go())


def test_m467_two_people_confirm_at_once(app, db, monkeypatch):
    async def go():
        from services._finance import payment_cancellation as pc
        u, acc, gr = await world(db)
        p = await paid(db, u, acc, 2_000_000, gr_id=gr["id"])
        await ask(app, u, p["id"])
        yield_db_ops(monkeypatch)
        ok, bad = await race(pc.approve_cancellation(p["id"], user=u["fm"]), pc.approve_cancellation(p["id"], user=u["fm2"]),
                             pc.reject_cancellation(p["id"], user=u["owner"], reason="Jangan"))
        assert (len(ok), len(bad)) == (1, 2) and all(e.status_code == 409 for e in bad), bad
        done = (await pay_doc(db, p["id"]))["status"] == "cancelled"
        assert await db.journal_entries.count_documents({"reversal_of": p["journal_entry_id"]}) == int(done)
        assert (await debt(db, gr))[0] == (2_000_000 if done else 0)
    run(go())


def test_m467_own_request_is_withdrawn_not_rejected(app, db):
    """Manajer yang mengajukan sendiri tidak "menolak" pengajuannya (dua jalan API), tetapi menariknya."""
    async def go():
        u, acc, _ = await world(db)
        p = await paid(db, u, acc, 100_000)
        assert (await ask(app, u, p["id"], by="fm")).status_code == 200
        quick = {"entity_type": ET, "entity_id": p["id"], "action": "reject", "reason": "Tidak jadi"}
        for r in (await confirm(app, u, p["id"], action="reject", reason="Tidak jadi"),
                  await call(app, "POST", "/api/approvals/quick-action", quick, user=u["fm"])):
            assert r.status_code == 403 and "Tarik pengajuan" in msg(r), r.text
        assert (await pay_doc(db, p["id"]))["cancellation_status"] == "submitted"
        r = await call(app, "POST", f"/api/finance/payments/{p['id']}/cancellation/withdraw", {}, user=u["fm"])
        assert r.status_code == 200 and r.json()["data"]["cancellation_status"] == "withdrawn", r.text
    run(go())


def test_m467_ask_twice_and_withdraw_while_confirming(app, db, monkeypatch):
    """Klik ganda saat mengajukan → satu pengajuan. Ditarik tepat saat disahkan → satu yang berlaku."""
    async def go():
        from services._finance import payment_cancellation as pc
        u, acc, _ = await world(db)
        p = await paid(db, u, acc, 100_000)
        yield_db_ops(monkeypatch)
        ok, bad = await race(pc.request_cancellation(p["id"], user=u["staff"], reason="a"),
                             pc.request_cancellation(p["id"], user=u["staff2"], reason="b"))
        assert (len(ok), len(bad)) == (1, 1) and bad[0].status_code == 409
        asker = u[(await pay_doc(db, p["id"]))["cancellation_requested_by"].removeprefix("u-")]
        ok, bad = await race(pc.withdraw_cancellation(p["id"], user=asker), pc.approve_cancellation(p["id"], user=u["fm"]))
        assert (len(ok), len(bad)) == (1, 1) and bad[0].status_code == 409, bad
        doc = await pay_doc(db, p["id"])
        assert (doc["status"], doc["cancellation_status"]) in (("paid", "withdrawn"), ("cancelled", "approved"))
        assert bool(doc.get("cancellation_je_id")) == (doc["status"] == "cancelled")
    run(go())


async def posted_run(db, u, acc, pays) -> dict:
    from services import payment_runs_service as runs
    r = await runs.create_payment_run({"payment_date": today_str(), "bank_account_id": acc["id"], "pay_ids": [p["id"] for p in pays]},
                                      user=u["staff"])
    await runs.confirm_payment_run(r["id"], user=u["staff"])
    return await runs.post_payment_run(r["id"], {}, user=u["fm"])


def test_m467_payment_run_member_only_its_own_share(app, db):
    """Satu Payment dari payment run: hanya bagiannya yang dibalik; Payment lain tetap dibayar dan transfer run-nya tetap
    bisa dicocokkan dengan rekening koran."""
    async def go():
        from services._bank_recon.session import commit_session, create_session_from_rows
        u, acc, gr = await world(db)
        a = await approved(db, u, acc, 2_000_000, gr_id=gr["id"])
        b, c = await approved(db, u, acc, 300_000), await approved(db, u, acc, 1_000_000, **WHT)
        start = await gl(db, "1110")
        r = await posted_run(db, u, acc, [a, b, c])
        assert await gl(db, "1110") == start - 3_280_000
        for p in (a, c):                                     # a: jurnal gabungan; c (ber-PPh): jurnalnya sendiri
            await ask(app, u, p["id"])
            res = await confirm(app, u, p["id"])
            assert res.status_code == 200, res.text
        assert await gl(db, "1110") == start - 300_000 and (await debt(db, gr))[:2] == (2_000_000, "open")
        assert [(await pay_doc(db, p["id"]))["status"] for p in (a, b, c)] == ["cancelled", "paid", "cancelled"]
        batch = await db.journal_entries.find_one({"source_type": "payment_run", "source_id": r["id"]})
        assert not batch.get("reversed")
        part = await db.journal_entries.find_one({"source_type": ET, "source_id": a["id"]})
        def dims(je, side, sen):
            return next((ln["coa_id"], ln.get("dim_outlet"), ln.get("dim_vendor")) for ln in je["lines"] if ln.get(side) == sen)
        assert dims(part, "cr", 2_000_000) == dims(batch, "dr", 2_000_000)      # akun, toko & supplier sama dengan aslinya
        assert dims(part, "cr", 2_000_000)[1:] == ("o-1", "v-1")
        assert dims(part, "dr", 2_000_000) == dims(batch, "cr", batch["total_cr"])
        assert part["total_dr"] == 2_000_000 and (await pay_doc(db, a["id"]))["cancellation_je_id"] == part["id"]

        s = await create_session_from_rows(bank_account_id=acc["id"], filename="m.csv", user=u["staff"], rows=[
            {"id": "r1", "date": today_str(), "description": "TRF RUN", "amount": -3_280_000},
            {"id": "r2", "date": today_str(), "description": "RETUR", "amount": 2_000_000}])
        assert [(x["match_target_type"], x["match_target_id"]) for x in s["rows"]] == [
            ("payment_run", r["id"]), ("journal_entry", part["id"])]
        await commit_session(s["id"], user=u["staff"])
        res = await ask(app, u, b["id"])                     # b ikut transfer yang sudah dicocokkan
        assert res.status_code == 409 and _code(res) == "PAYMENT_RECONCILED"
    run(go())


def test_m467_every_store_is_back_where_it_was(app, db):
    """R10: neraca saldo per toko (kas/bank, hutang, PPh, beban) sesudah pembatalan = sebelum dibayar — Payment sendirian,
    anggota run dua toko, dan yang ber-PPh. Toko yang tidak dibatalkan tidak berubah."""
    async def go():
        from services._finance.reports import trial_balance
        u, acc, _ = await world(db)
        await db.outlets.insert_one({"id": "o-2", "code": "TK2", "name": "Toko Dua", "status": "active", "active": True, "deleted_at": None})
        cost = {"gl_debit_id": await coa(db, "5101"), "payee_type": "other", "payee_id": None, "payee_text": "Listrik"}

        async def books(outlet=None) -> dict:
            tb = await trial_balance(period=today_str()[:7], outlet_id=outlet)
            net = {r["code"]: round(r["cumulative_dr"] - r["cumulative_cr"], 2) for r in tb["rows"]}
            return {k: v for k, v in net.items() if v}
        a = await approved(db, u, acc, 2_000_000, outlet_id="o-1", **cost)
        b = await approved(db, u, acc, 300_000, outlet_id="o-2", **cost)
        c = await approved(db, u, acc, 1_000_000, outlet_id="o-1", **WHT)
        alone = await approved(db, u, acc, 450_000, outlet_id="o-1", **cost)
        from services import payment_service as ps
        await ps.mark_paid(alone["id"], {}, user=u["staff"])
        await ask(app, u, alone["id"])
        assert (await confirm(app, u, alone["id"])).status_code == 200
        before = {o: await books(o) for o in (None, "o-1", "o-2")}
        assert "5101" not in before["o-1"], before                                   # `alone` sudah kembali utuh di tokonya

        await posted_run(db, u, acc, [a, b, c])
        after = await books("o-2")
        assert (await books("o-1"))["5101"] == 2_000_000 and after["5101"] == 300_000
        for p in (a, c):
            await ask(app, u, p["id"])
            assert (await confirm(app, u, p["id"])).status_code == 200
        assert await books("o-1") == before["o-1"] and await books("o-2") == after
        await ask(app, u, b["id"])
        assert (await confirm(app, u, b["id"])).status_code == 200
        assert {o: await books(o) for o in (None, "o-1", "o-2")} == before
    run(go())


def test_m467_reconciled_payment_must_be_released_first(app, db):
    """Dipasangkan di sesi terbuka maupun sudah di-commit → ditolak dengan petunjuk; dicocokkan SESUDAH diajukan juga ditolak."""
    async def go():
        from services import payment_service as ps
        from services._bank_recon import session as rec
        from core.exceptions import ConflictError, NotFoundError
        u, acc, _ = await world(db)
        p = await paid(db, u, acc, 750_000)
        assert (await ask(app, u, p["id"])).status_code == 200
        s = await rec.create_session_from_rows(bank_account_id=acc["id"], filename="m.csv", user=u["staff"], rows=[
            {"id": "r1", "date": today_str(), "description": "TRF", "amount": -750_000}])
        assert s["rows"][0]["match_target_id"] == p["id"]
        for step in ("terbuka", "commit"):
            r = await confirm(app, u, p["id"])
            hint = "Lepaskan dulu" if step == "terbuka" else "Batalkan Rekonsiliasi, lepaskan pasangannya"
            assert r.status_code == 409 and _code(r) == "PAYMENT_RECONCILED" and hint in msg(r), (step, r.text)
            if step == "terbuka":
                await rec.commit_session(s["id"], user=u["staff"])
        await rec.reverse_commit(s["id"], user=u["staff"])
        await rec.unmatch_row(s["id"], "r1", user=u["staff"])
        assert (await confirm(app, u, p["id"])).status_code == 200
        never = await approved(db, u, acc, 750_000)                                       # batal sebelum dibayar: tidak pernah keluar
        await ps.cancel_payment(never["id"], user=u["staff"], reason="Salah input")
        with pytest.raises((NotFoundError, ConflictError), match="dibatalkan"):
            await rec.set_manual_match(s["id"], "r1", "payment_request", never["id"], user=u["staff"])
    run(go())


def test_m467_both_sides_of_a_cancelled_payment_are_matched(app, db):
    """S5: mutasi bank memuat transfer keluar DAN dana yang kembali → keduanya punya pasangan (Payment dan jurnal pembaliknya),
    sesi bisa selesai. Payment pengganti senilai sama didahulukan dari yang dibatalkan."""
    async def go():
        from services._bank_recon import session as rec
        u, acc, _ = await world(db)
        p = await paid(db, u, acc, 1_000_000)
        await ask(app, u, p["id"])
        assert (await confirm(app, u, p["id"])).status_code == 200
        back = (await pay_doc(db, p["id"]))["cancellation_je_id"]
        rows = [{"id": "keluar", "date": today_str(), "description": "TRF", "amount": -1_000_000},
                {"id": "kembali", "date": today_str(), "description": "RETUR", "amount": 1_000_000}]
        s = await rec.create_session_from_rows(bank_account_id=acc["id"], filename="m.csv", user=u["staff"], rows=rows)
        assert {r["id"]: r["match_target_id"] for r in s["rows"]} == {"keluar": p["id"], "kembali": back}
        await rec.unmatch_row(s["id"], "keluar", user=u["staff"])
        [cand] = [c for c in await rec.get_match_candidates(s["id"], "keluar") if c["target_id"] == p["id"]]
        assert cand["amount"] == -1_000_000 and cand["description"].startswith("Dibatalkan")
        await rec.set_manual_match(s["id"], "keluar", "payment_request", p["id"], user=u["staff"], check_amount=True)
        await rec.commit_session(s["id"], user=u["staff"])
        assert (await pay_doc(db, p["id"]))["reconciled_session_id"] == s["id"]
        await rec.reverse_commit(s["id"], user=u["staff"])

        again = await paid(db, u, acc, 1_000_000)
        s = await rec.create_session_from_rows(bank_account_id=acc["id"], filename="n.csv", user=u["staff"], rows=[
            {"id": "k2", "date": today_str(), "description": "TRF lagi", "amount": -1_000_000}])
        assert s["rows"][0]["match_target_id"] == again["id"]
    run(go())


def test_m467_closed_month_and_supplier_refund(app, db):
    """Bulan jurnal lama tertutup → dibalik hari ini. Bulan ini terkunci → ditolak, tidak ada yang berubah. Uang yang sudah
    dikembalikan supplier lewat nota debit → nota itu dibatalkan dulu."""
    async def go():
        from core.clock import period_now, shift_period
        from services import credit_note_service as cns, payment_service as ps
        u, acc, gr = await world(db)
        old = await approved(db, u, acc, 400_000)
        last = shift_period(period_now(), -1)
        await ps.mark_paid(old["id"], {"payment_date": f"{last}-15"}, user=u["staff"])
        this = await paid(db, u, acc, 2_000_000, gr_id=gr["id"])
        await ask(app, u, old["id"])
        await ask(app, u, this["id"])
        await db.accounting_periods.update_one({"period": last}, {"$set": {"status": "closed"}}, upsert=True)
        assert (await confirm(app, u, old["id"])).status_code == 200
        rev = await db.journal_entries.find_one({"id": (await pay_doc(db, old["id"]))["cancellation_je_id"]})
        assert rev["entry_date"] == today_str()

        await db.accounting_periods.update_one({"period": period_now()}, {"$set": {"status": "locked"}}, upsert=True)
        state = await gl(db, "1110"), await debt(db, gr)
        r = await confirm(app, u, this["id"])
        assert r.status_code in (400, 409, 423), r.text
        doc = await pay_doc(db, this["id"])
        assert (doc["status"], doc["cancellation_status"]) == ("paid", "submitted") and "claimed_at" not in doc
        assert (await gl(db, "1110"), await debt(db, gr)) == state
        await db.accounting_periods.update_one({"period": period_now()}, {"$set": {"status": "open"}})

        ap = await db.ap_ledgers.find_one({"gr_id": gr["id"]})
        note = await cns.create_note({"kind": "ap_debit_note", "ap_id": ap["id"], "reason": "Beras rusak", "amount": 500_000,
                                      "settlement": "refund", "refund_account_id": acc["id"]}, user=u["staff"])
        await cns.approve_note(note["id"], user=u["fm"])
        r = await confirm(app, u, this["id"])
        assert r.status_code == 409 and "Rp 500.000" in msg(r), r.text
    run(go())


@pytest.mark.parametrize("replica_set", [True, False])
def test_m467_error_midway_never_leaves_half_a_cancellation(app, monkeypatch, replica_set):
    """Galat sesudah jurnal & hutang ditulis: replica set → semuanya batal dan bisa diulang; tanpa transaksi → klaimnya
    dibiarkan (jurnal sudah terbalik) supaya penyapu memberi alarm, bukan kembali "dibayar"."""
    from tests.test_tx_money_flows import _db
    fake = _db(monkeypatch, replica_set)

    async def go():
        from services import tax_service
        from services.claim_sweeper import _resolve_payment_cancel
        u, acc, gr = await world(fake)
        p = await paid(fake, u, acc, 2_000_000, gr_id=gr["id"])
        state = await gl(fake, "1110"), await debt(fake, gr)
        await ask(app, u, p["id"])
        with monkeypatch.context() as m:
            async def boom(*_a, **_k):
                raise RuntimeError("putus")
            m.setattr(tax_service, "cancel_withholding", boom)
            try:
                assert (await confirm(app, u, p["id"])).status_code == 500
            except RuntimeError:                                # ASGITransport meneruskan galat server
                pass
        doc = await pay_doc(fake, p["id"])
        if not replica_set:
            assert doc["status"] == "cancelling" and (await _resolve_payment_cancel(doc)).action == "alert"
            return
        assert doc["status"] == "paid" and (await gl(fake, "1110"), await debt(fake, gr)) == state
        assert not await notes_for(fake, u["staff"], "disahkan")
        assert (await confirm(app, u, p["id"])).status_code == 200
        assert (await debt(fake, gr))[0] == 2_000_000 and await notes_for(fake, u["staff"], "disahkan")
    run(go())


def test_m467_stuck_confirmation_is_released_by_the_sweeper(app, db, monkeypatch):
    """Proses mati sesudah klaim: tanpa jurnal balik → kembali ke dibayar dan pengajuannya masih menunggu."""
    async def go():
        from services import claim_sweeper
        from services._finance import payment_cancellation as pc
        u, acc, _ = await world(db)
        p = await paid(db, u, acc, 100_000)
        await ask(app, u, p["id"])

        async def crash(*_a, **_k):
            raise RuntimeError("mati")
        monkeypatch.setattr(pc, "run_in_transaction", crash)
        monkeypatch.setattr(pc, "release_claim", crash)
        with pytest.raises(RuntimeError):
            await pc.approve_cancellation(p["id"], user=u["fm"])
        assert (await pay_doc(db, p["id"]))["status"] == "cancelling"
        await db.payment_requests.update_one({"id": p["id"]}, {"$set": {"claimed_at": "2026-01-01T00:00:00+00:00"}})
        await claim_sweeper.sweep()
        doc = await pay_doc(db, p["id"])
        assert (doc["status"], doc["cancellation_status"]) == ("paid", "submitted")
    run(go())
