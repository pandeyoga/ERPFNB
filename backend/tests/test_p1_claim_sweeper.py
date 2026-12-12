"""Penyapu klaim macet (audit data 2026-12-12: L-33 / R2-08 / R1-10; P1-13 sisa).

Dulu: proses yang mati di antara klaim status antara (`paying`, `posting`, …) dan status akhir meninggalkan dokumen
di status antara selamanya — tidak bisa dibayar/diposting ulang (klaim menolak, 409) dan tidak ada alarm. Job
`claim_sweeper` memutuskan dari bukti efek uang (jurnal sumber, pelunasan AP, PPh potong final):
efek lengkap → selesaikan; tanpa efek → lepas ke status asal; sebagian → biarkan + alarm Finance Manager (KP-15).
Setiap keputusan lewat klaim CAS dan tercatat di audit_log; putaran kedua tidak mengubah/mengalarm apa pun lagi.

"Proses mati" disimulasikan dengan `asyncio.CancelledError` (cara server ASGI menghentikan request saat shutdown —
tidak ditangkap `except Exception` kompensasi lama) atau klaim `claimed()` yang tidak pernah dilanjutkan. Data lewat
produsen asli (seed produksi, PO → GR, Payment, Payment Run, pemindahan dana); hanya umur klaim yang dimundurkan.
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from core import db as core_db
from core.exceptions import ConflictError
from tests.test_tx_money_flows import (A, B, _approved_pay, _arm_after, _base, _db, _gr, _gr_pay, _run_setup, _today,
                                       run)


@pytest.fixture()
def rs(monkeypatch):
    return _db(monkeypatch, True)


@pytest.fixture()
def standalone(monkeypatch):
    return _db(monkeypatch, False)


async def _finance_manager() -> str:
    db = core_db.get_db()
    role = await db.roles.find_one({"code": "FINANCE_MANAGER", "deleted_at": None})
    await db.users.insert_one({"id": "u-fm", "email": "fm@contoh.com", "role_ids": [role["id"]], "status": "active",
                               "is_active": True, "deleted_at": None, "outlet_ids": ["*"]})
    return "u-fm"


async def _age(coll: str, doc_id: str, minutes: int = 20) -> None:
    """Mundurkan umur klaim (claimed_at bila ada, selain itu updated_at) — data lain tidak disentuh."""
    db = core_db.get_db()
    d = await db[coll].find_one({"id": doc_id})
    field = "claimed_at" if d.get("claimed_at") else "updated_at"
    old = (datetime.fromisoformat(d[field]) - timedelta(minutes=minutes)).isoformat()
    await db[coll].update_one({"id": doc_id}, {"$set": {field: old}})


async def _status(coll: str, doc_id: str) -> str:
    return (await core_db.get_db()[coll].find_one({"id": doc_id}))["status"]


async def _sweep_actions(doc_id: str) -> list[str]:
    return [a["action"] async for a in core_db.get_db().audit_log.find(
        {"entity_id": doc_id, "action": {"$regex": "^claim_sweep"}})]


def test_paying_without_effects_is_released_and_can_be_paid_again(rs):
    """Replica set: proses mati di dalam transaksi mark-paid → transaksi batal, tetapi klaim `paying` (di luar transaksi)
    tertinggal. Dulu: Payment terkunci selamanya (mark-paid → 409). Sekarang: ambang belum lewat → dibiarkan; setelah
    lewat → kembali `approved` (audit `claim_sweep.release`) dan bisa dibayar ulang tepat sekali."""
    from services import claim_sweeper, payment_service as ps

    async def go():
        ctx = await _base()
        gr = await _gr()
        pay = await _approved_pay(_gr_pay(ctx, gr))
        rs.fail_on("ap_ledgers", "update_one", asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
        assert await _status("payment_requests", pay["id"]) == "paying"
        with pytest.raises(ConflictError):
            await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)

        assert (await claim_sweeper.sweep())["released"] == 0                     # klaim masih baru
        assert await _status("payment_requests", pay["id"]) == "paying"
        await _age("payment_requests", pay["id"])
        out = await claim_sweeper.sweep()
        assert out["released"] == 1 and await _status("payment_requests", pay["id"]) == "approved"
        assert await _sweep_actions(pay["id"]) == ["claim_sweep.release"]
        assert (await claim_sweeper.sweep())["seen"] == 0                         # idempoten

        paid = await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
        assert paid["status"] == "paid"
        assert await core_db.get_db().journal_entries.count_documents({"source_id": pay["id"]}) == 1

    run(go())


def test_paying_with_journal_and_ap_settled_is_finished(standalone, monkeypatch):
    """Tanpa replica set: proses mati setelah AP dilunasi & JE terposting, sebelum status `paid`. Dulu: uang sudah keluar
    di buku tetapi Payment `paying` selamanya. Sekarang: diselesaikan ke `paid` dengan journal_entry_id JE itu."""
    from services import claim_sweeper, journal_service, payment_service as ps

    async def go():
        ctx = await _base()
        gr = await _gr()
        pay = await _approved_pay(_gr_pay(ctx, gr))
        _arm_after(monkeypatch, journal_service, "_post_journal", standalone, "payment_requests", "update_one",
                   asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
        db = core_db.get_db()
        je = await db.journal_entries.find_one({"source_type": "payment_request", "source_id": pay["id"]})
        assert je and await _status("payment_requests", pay["id"]) == "paying"
        await _age("payment_requests", pay["id"])

        out = await claim_sweeper.sweep()
        assert out["finished"] == 1
        doc = await db.payment_requests.find_one({"id": pay["id"]})
        assert doc["status"] == "paid" and doc["journal_entry_id"] == je["id"] and doc["paid_at"]
        assert await _sweep_actions(pay["id"]) == ["claim_sweep.finish"]
        assert (await claim_sweeper.sweep())["seen"] == 0

    run(go())


def test_partial_effects_are_left_alone_and_alert_finance_once(standalone, monkeypatch):
    """Tanpa replica set: AP sudah dilunasi tetapi JE belum ada saat proses mati → ambigu: TIDAK diubah, alarm ke
    Finance Manager (notifikasi `warn` + audit `claim_sweep.alert`), dan tidak diulang di putaran berikutnya."""
    from services import claim_sweeper, payment_service as ps

    async def go():
        ctx = await _base()
        fm = await _finance_manager()
        gr = await _gr()
        pay = await _approved_pay(_gr_pay(ctx, gr))
        standalone.fail_on("journal_entries", "insert_one", asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
        db = core_db.get_db()
        assert (await db.ap_ledgers.find_one({"gr_id": gr["id"]}))["payments"]          # efek sebagian
        await _age("payment_requests", pay["id"])

        out = await claim_sweeper.sweep()
        assert out["alerted"] == 1 and out["finished"] == out["released"] == 0
        assert await _status("payment_requests", pay["id"]) == "paying"
        notif = await db.notifications.find_one({"user_id": fm, "source_id": pay["id"]})
        assert notif and notif["type"] == "warn" and "paying" in notif["title"]
        assert (await claim_sweeper.sweep())["alerted"] == 0
        assert await db.notifications.count_documents({"user_id": fm, "source_id": pay["id"]}) == 1
        assert await _sweep_actions(pay["id"]) == ["claim_sweep.alert"]

    run(go())


def test_stuck_payment_run_and_its_pays_are_released(rs):
    """Replica set: proses mati saat eksekusi run → run `posting` + PAY `paying` (payment_run_id) tertinggal. Tanpa
    efek → run kembali `confirmed`, PAY `approved` tanpa payment_run_id; eksekusi ulang berhasil."""
    from services import claim_sweeper
    from services._finance import payment_runs as pr

    async def go():
        ctx = await _base()
        s = await _run_setup(ctx)
        rs.fail_on("ap_ledgers", "update_one", asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await pr.post_payment_run(s["run"], {}, user=B)
        db = core_db.get_db()
        assert await _status("payment_runs", s["run"]) == "posting"
        assert {p["status"] async for p in db.payment_requests.find({"id": {"$in": s["pays"]}})} == {"paying"}
        await _age("payment_runs", s["run"])
        for pid in s["pays"]:
            await _age("payment_requests", pid)

        out = await claim_sweeper.sweep()
        assert out["released"] == 1 and out["alerted"] == 0
        assert await _status("payment_runs", s["run"]) == "confirmed"
        pays = [p async for p in db.payment_requests.find({"id": {"$in": s["pays"]}})]
        assert {(p["status"], p.get("payment_run_id")) for p in pays} == {("approved", None)}
        assert (await pr.post_payment_run(s["run"], {}, user=B))["status"] == "posted"

    run(go())


def test_claimed_posting_finishes_with_journal_or_releases_without(standalone, monkeypatch):
    """Alur `claimed()` (pemindahan dana): (1) proses mati setelah jurnal, sebelum `posted` → diselesaikan dengan
    journal_entry_id; (2) proses mati tepat setelah klaim (blok tidak pernah dilanjutkan) → dilepas ke `submitted`
    lalu bisa disetujui normal."""
    from core.claims import claimed
    from services import cash_bank_service as cb, claim_sweeper

    async def go():
        ctx = await _base()
        kas = await cb.save_account({"code": "PC-1", "name": "Kas Kecil", "type": "petty_cash",
                                     "gl_account_id": ctx["coa"]["1102"]}, user=A)
        t1 = await cb.create_transfer({"from_account_id": ctx["bank"]["id"], "to_account_id": kas["id"],
                                       "amount": 500_000, "date": _today()}, user=A)
        t2 = await cb.create_transfer({"from_account_id": ctx["bank"]["id"], "to_account_id": kas["id"],
                                       "amount": 250_000, "date": _today()}, user=A)
        _arm_after(monkeypatch, cb, "_post_transfer_journal", standalone, "fund_transfers", "update_one",
                   asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await cb.approve_transfer(t1["id"], user=B)
        cm = claimed("fund_transfers", t2["id"], "submitted", "posting", "posted")
        await cm.__aenter__()                                                   # … lalu proses mati
        for t in (t1, t2):
            assert await _status("fund_transfers", t["id"]) == "posting"
            await _age("fund_transfers", t["id"])

        out = await claim_sweeper.sweep()
        assert (out["finished"], out["released"]) == (1, 1)
        db = core_db.get_db()
        d1 = await db.fund_transfers.find_one({"id": t1["id"]})
        je = await db.journal_entries.find_one({"source_type": "fund_transfer", "source_id": t1["id"]})
        assert d1["status"] == "posted" and d1["journal_entry_id"] == je["id"] and "claimed_at" not in d1
        d2 = await db.fund_transfers.find_one({"id": t2["id"]})
        assert d2["status"] == "submitted" and "claim_from" not in d2
        assert (await cb.approve_transfer(t2["id"], user=B))["status"] == "posted"

    run(go())


def test_sweeper_does_not_overwrite_a_claim_that_moved(rs):
    """CAS: keputusan diterapkan hanya bila klaim masih persis seperti yang dibaca (proses asli yang ternyata hidup
    menyelesaikan dokumennya lebih dulu → penyapu mundur, tidak menimpa)."""
    from services import claim_sweeper

    async def go():
        ctx = await _base()
        gr = await _gr()
        pay = await _approved_pay(_gr_pay(ctx, gr))
        db = core_db.get_db()
        await db.payment_requests.update_one({"id": pay["id"]}, {"$set": {"status": "paying",
                                                                         "updated_at": "2026-01-01T00:00:00+00:00"}})
        seen = await db.payment_requests.find_one({"id": pay["id"]}, {"_id": 0})
        await db.payment_requests.update_one({"id": pay["id"]}, {"$set": {"updated_at": datetime.now(timezone.utc)
                                                                         .isoformat()}})
        spec = next(s for s in claim_sweeper.SPECS if s.coll == "payment_requests")
        res = await claim_sweeper._apply(spec, seen, claim_sweeper.Decision("release", "uji", target="approved"))
        assert res == "raced" and await _status("payment_requests", pay["id"]) == "paying"
        assert await _sweep_actions(pay["id"]) == []

    run(go())
