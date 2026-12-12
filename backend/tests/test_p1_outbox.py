"""Transactional outbox (audit data 2026-12-12: L-33 / R1-10 / R2-03 / R4-13; P1-13 sisa "transaksi → outbox").

Dulu: notifikasi, cek anomali & harga vendor setelah GR / mark-paid / payment run dijalankan "setelah commit,
best-effort" — galat hanya di-log, proses yang mati tepat sesudah commit menghilangkannya tanpa jejak. Sekarang niat efek
samping ditulis ke koleksi `outbox` DI DALAM transaksi bisnis (commit → pasti ada, abort → ikut batal), dikirim segera
setelah commit (`flush`) atau oleh job `outbox_dispatch`: at-least-once, klaim atomik per entri, kunci idempoten,
retry dengan backoff, dead-letter → audit + alarm pemilik + /api/health `degraded`.

Data dibuat lewat produsen asli (seed produksi, PO → GR, Payment, Payment Run) dengan `tests/fake_tx.py` (replica set
tiruan dengan rollback) — tanpa jaringan.
"""
from datetime import datetime, timedelta, timezone

import mongomock_motor
import pytest

from core import db as core_db
from core import outbox
from tests.test_tx_money_flows import (B, _approved_pay, _base, _boom_once, _db, _gr, _gr_pay, _run_setup, _today,
                                       run)


@pytest.fixture()
def rs(monkeypatch):
    return _db(monkeypatch, True)


@pytest.fixture()
def plain(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1_outbox"]
    monkeypatch.setattr(core_db, "_db", mdb)
    return mdb


def _past(seconds: int = 1) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


async def _entries(**flt) -> list[dict]:
    return [e async for e in core_db.get_db().outbox.find(flt, {"_id": 0})]


async def _paid_notifs(pay_id: str) -> int:
    return await core_db.get_db().notifications.count_documents({"source_id": pay_id,
                                                                 "title": {"$regex": "^Payment paid"}})


# ── atomik bersama transaksi bisnis ─────────────────────────────────────────────────────────────────────────────
def test_mark_paid_side_effect_is_written_in_the_business_transaction(rs):
    """L-33: transaksi mark-paid batal → TIDAK ada entri outbox (niat ikut batal); berhasil → entri ditulis dengan sesi
    transaksi yang sama dengan status `paid`, lalu dikirim setelah commit (status `done`, notifikasi tanpa sesi)."""
    from services import payment_service as ps

    async def go():
        ctx = await _base()
        gr = await _gr()
        pay = await _approved_pay(_gr_pay(ctx, gr))
        rs.commit_faults.append((RuntimeError("commit gagal disuntik"), True))   # semua tulisan + enqueue sudah jalan
        with pytest.raises(RuntimeError, match="commit gagal"):
            await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
        assert await _entries(source_id=pay["id"]) == [] and await _paid_notifs(pay["id"]) == 0
        assert (await core_db.get_db().payment_requests.find_one({"id": pay["id"]}))["status"] == "approved"

        paid = await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
        [entry] = await _entries(source_id=pay["id"])
        assert entry["kind"] == "notification.push" and entry["status"] == "done" and entry["attempts"] == 1
        assert entry["key"] == f"payment_request:{pay['id']}:paid:{paid['journal_entry_id']}"
        sess = rs.sessions[-1]
        assert rs.sessions_for("outbox", "update_one")[-2:] == [sess, None]        # enqueue di transaksi | kirim
        assert rs.sessions_for("payment_requests", "update_one")[-1] is sess       # bersama status paid
        assert rs.sessions_for("notifications", "insert_one")[-1] is None           # kirim setelah commit
        assert await _paid_notifs(pay["id"]) == 1

    run(go())


def test_side_effect_survives_process_death_after_commit(rs, monkeypatch):
    """Proses mati tepat setelah commit (flush tidak sempat jalan) → dulu notifikasi hilang tanpa jejak; sekarang entri
    `pending` tetap ada dan job `outbox_dispatch` mengirimnya tepat sekali."""
    from services import payment_service as ps
    from services._scheduler.jobs import job_outbox_dispatch

    async def go():
        ctx = await _base()
        gr = await _gr()
        pay = await _approved_pay(_gr_pay(ctx, gr))

        async def died(_keys):
            return {"done": 0, "pending": 0, "dead": 0}
        monkeypatch.setattr(outbox, "flush", died)
        await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=B)
        assert await _paid_notifs(pay["id"]) == 0
        assert [e["status"] for e in await _entries(source_id=pay["id"])] == ["pending"]

        await job_outbox_dispatch()
        await job_outbox_dispatch()                                                 # kedua: tidak ada lagi
        assert await _paid_notifs(pay["id"]) == 1
        assert [e["status"] for e in await _entries(source_id=pay["id"])] == ["done"]

    run(go())


def test_gr_hooks_go_through_outbox_and_are_retried(rs, monkeypatch):
    """GR: cek anomali vendor & harga aktual katalog vendor item dicatat atomik bersama GR. Hook gagal → dulu hanya
    `logger.warning` (harga katalog tidak pernah ter-update); sekarang entri `pending` dengan backoff & galat terakhir,
    diulang job sampai berhasil."""
    from services import vendor_item_service

    async def go():
        await _base()
        _boom_once(monkeypatch, vendor_item_service, "upsert_from_gr", RuntimeError("katalog sementara down"))
        gr = await _gr()
        sess = rs.sessions[-1]
        assert rs.sessions_for("outbox", "update_one")[-4:] == [sess, sess, None, None]   # 2 enqueue | 2 kirim
        by_kind = {e["kind"]: e for e in await _entries(source_id=gr["id"])}
        assert by_kind["anomaly.gr_live"]["status"] == "done"
        vi = by_kind["vendor_item.gr_price"]
        assert vi["status"] == "pending" and vi["attempts"] == 1 and "katalog sementara down" in vi["last_error"]
        assert vi["next_attempt_at"] > datetime.now(timezone.utc).isoformat()       # backoff, bukan langsung
        assert await core_db.get_db().vendor_items.count_documents({"last_gr_date": {"$ne": None}}) == 0

        assert (await outbox.dispatch_due())["done"] == 0                           # belum jatuh tempo
        await core_db.get_db().outbox.update_one({"id": vi["id"]}, {"$set": {"next_attempt_at": _past()}})
        assert (await outbox.dispatch_due())["done"] == 1
        vi_doc = await core_db.get_db().vendor_items.find_one({"vendor_id": "v-1", "item_id": "i-1"})
        assert vi_doc and vi_doc.get("last_gr_date")                               # harga aktual GR akhirnya masuk

    run(go())


def test_payment_run_notification_is_enqueued_in_transaction(rs):
    from services._finance import payment_runs as pr

    async def go():
        ctx = await _base()
        s = await _run_setup(ctx)
        await pr.post_payment_run(s["run"], {}, user=B)
        [entry] = await _entries(source_id=s["run"])
        assert entry["key"] == f"payment_run:{s['run']}:posted" and entry["status"] == "done"
        assert rs.sessions_for("outbox", "update_one")[-2:] == [rs.sessions[-1], None]
        n = await core_db.get_db().notifications.count_documents({"source_id": s["run"]})
        assert n == 1

    run(go())


# ── mesin dispatch ──────────────────────────────────────────────────────────────────────────────────────────────
def test_enqueue_is_idempotent_by_key_and_rejects_unknown_kind(plain):
    async def go():
        payload = {"user_id": "u1", "type": "info", "title": "Halo"}
        k1 = await outbox.enqueue("notification.push", payload, key="uji:1")
        k2 = await outbox.enqueue("notification.push", {**payload, "title": "Lain"}, key="uji:1")
        assert k1 == k2 == "uji:1" and len(await _entries()) == 1
        assert (await _entries())[0]["payload"]["title"] == "Halo"
        with pytest.raises(ValueError, match="tidak dikenal"):
            await outbox.enqueue("tidak.ada", {})

    run(go())


def test_redelivery_after_lost_lease_does_not_duplicate_notification(plain):
    """At-least-once: pekerja mati setelah notifikasi terkirim tetapi sebelum entri ditandai `done` → lease habis →
    entri diambil ulang; id notifikasi tetap per entri → tetap satu notifikasi."""
    async def go():
        db = core_db.get_db()
        key = await outbox.enqueue("notification.push", {"user_id": "u1", "type": "info", "title": "Halo"}, key="uji:2")
        entry = await outbox._claim(key=key)                         # pekerja 1 mengklaim …
        from services.outbox_handlers import notification_push
        await notification_push(dict(entry["payload"]), dispatch_key=entry["id"])   # … mengirim, lalu mati
        assert await outbox._claim(key=key) is None                  # lease masih berlaku: pekerja lain tidak ambil
        await db.outbox.update_one({"key": key}, {"$set": {"lease_until": _past()}})
        assert (await outbox.dispatch_due())["done"] == 1
        assert await db.notifications.count_documents({"title": "Halo"}) == 1
        e = (await _entries(key=key))[0]
        assert e["status"] == "done" and e["attempts"] == 2

    run(go())


def test_dead_letter_after_max_attempts_alerts_owner_and_can_be_retried(plain, monkeypatch):
    """Gagal terus → backoff bertahap → `dead` setelah max_attempts: audit `outbox.dead`, alarm ke peran ops
    (SUPER_ADMIN), /api/health `degraded`. `retry_dead` mengembalikan ke antrean dan terkirim setelah pulih."""
    from services import metrics_service, outbox_handlers

    calls = {"n": 0, "fail": True}

    async def flaky(payload, *, dispatch_key):
        calls["n"] += 1
        if calls["fail"]:
            raise RuntimeError("provider down")
    monkeypatch.setitem(outbox_handlers.HANDLERS, "uji.flaky", flaky)

    async def go():
        db = core_db.get_db()
        await db.roles.insert_one({"id": "r-sa", "code": "SUPER_ADMIN", "permissions": ["*"], "deleted_at": None})
        await db.users.insert_one({"id": "u-ops", "role_ids": ["r-sa"], "status": "active", "is_active": True,
                                   "deleted_at": None})
        key = await outbox.enqueue("uji.flaky", {}, key="uji:3", max_attempts=3)
        delays = []
        for _ in range(3):
            await outbox.dispatch_due()
            e = (await _entries(key=key))[0]
            if e["status"] == "pending":
                delays.append((datetime.fromisoformat(e["next_attempt_at"]) - datetime.fromisoformat(e["updated_at"]))
                              .total_seconds())
                await db.outbox.update_one({"key": key}, {"$set": {"next_attempt_at": _past()}})
        e = (await _entries(key=key))[0]
        assert e["status"] == "dead" and e["attempts"] == 3 and calls["n"] == 3
        assert [round(d) for d in delays] == [outbox.backoff_seconds(1), outbox.backoff_seconds(2)] == [30, 60]
        assert await db.audit_log.count_documents({"entity_type": "outbox", "action": "outbox.dead"}) == 1
        alert = await db.notifications.find_one({"user_id": "u-ops"})
        assert alert and alert["type"] == "warn" and "uji.flaky" in alert["title"]
        h = await metrics_service.health_extended()
        assert h["status"] == "degraded" and "outbox_dead_letters" in h["degraded_reasons"] and h["outbox_dead"] == 1
        assert (await metrics_service.collect_metrics())["outbox"]["dead_items"][0]["key"] == key

        calls["fail"] = False
        assert (await outbox.retry_dead(e["id"]))["status"] == "pending"
        assert (await outbox.dispatch_due())["done"] == 1
        assert (await _entries(key=key))[0]["status"] == "done"
        assert (await metrics_service.health_extended())["status"] == "ok"

    run(go())


def test_flush_inside_transaction_is_skipped(rs):
    """flush hanya setelah commit — dipanggil di dalam transaksi tidak mengirim apa pun (efek samping tidak boleh
    terjadi sebelum tulisan bisnisnya pasti)."""
    from core.tx import run_in_transaction

    async def go():
        out = {}

        async def _write():
            key = await outbox.enqueue("notification.push", {"user_id": "u1", "type": "info", "title": "T"}, key="uji:4")
            out.update(await outbox.flush([key]))
        await run_in_transaction(_write)
        assert out == {"done": 0, "pending": 0, "dead": 0}
        assert (await _entries(key="uji:4"))[0]["status"] == "pending"

    run(go())


def test_outbox_jobs_are_registered_under_scheduler_lock():
    from services._scheduler import _state, registry
    registry._ensure_registered()
    for job in ("outbox_dispatch", "claim_sweeper", "data_invariants"):
        assert job in _state._JOB_REGISTRY, job
    assert _state._JOB_REGISTRY["outbox_dispatch"]["cron"] == "* * * * *"
