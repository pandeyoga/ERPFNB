"""Tes kontrak retensi data (audit skema AK6 / B6). Offline, mongomock.

Data dibuat lewat PRODUSEN ASLI tiap koleksi (penulis audit log, notifikasi, perekam run scheduler, sink log DB, sesi
QA, cache OCR, sesi & run agen AI, file agen, log WA, riwayat otomasi). Lalu HANYA field umur yang dimundurkan, dengan
tipe aslinya dipertahankan (string tetap string). Mesin retensi (`services/archival_service.py`, job `data_retention`)
harus: memindahkan dokumen lama ke `<koleksi>_archive` dengan `_id` yang sama atau menghapusnya sesuai kebijakan
registri, tidak menyentuh dokumen baru, idempoten (run kedua no-op, crash di antara arsip & hapus tidak menggandakan
arsip), menghormati override env, dan tidak menghapus data AI bila `retention_days` kebijakan AI kosong.

Bug lama yang ditangkap: cutoff string tidak cocok dengan field BSON datetime; `_id` dibuang saat arsip (run ulang
setelah crash → arsip ganda); `scheduler_runs` diarsip berdasarkan `started_at` padahal perekam menulis `ran_at`;
env dibaca saat impor; retensi AI terpisah dari arsip.
"""
import asyncio
import contextlib
import logging
import os
import pathlib
import types
from datetime import datetime, timedelta, timezone

import pytest
from mongomock_motor import AsyncMongoMockClient

from core import collections as reg
from core import db as core_db
from core.config import settings
from services import archival_service  # diimpor saat modul dimuat (env override harus dibaca saat run)
from tests.ai_fakes import stream_from_create

USER = {"id": "u1", "email": "u1@x", "full_name": "Uji", "role_ids": [], "outlet_ids": ["*"],
        "permissions": ["ai.agent.use", "ai.agent.automate"]}
AI_COLLS = ["ai_sessions", "ai_runs", "ai_files", "wa_messages", "ai_automation_runs"]
ARCHIVE_COLLS = ["audit_log", "notifications", "log_entries", "scheduler_runs", "ai_qa_sessions"]
# Retensi akhir arsip `<koleksi>_archive` (S-20 / A3-18 / E-58: dulu tak terdaftar & disimpan selamanya)
FINAL_ARCHIVES = [c + "_archive" for c in ARCHIVE_COLLS]
# Data pribadi / publik dengan retensi (S-17 / S-18 / S-20, audit 12 Des 2026)
PII_DELETE_COLLS = ["job_applications", "content_analytics_daily", "telegram_webhook_updates",
                    "site_messages",   # M-309: pesan formulir kontak situs (nama & kontak tamu) 1 tahun
                    "consent_ledger"]  # KP-23: ledger persetujuan (bukti Pasal 24 UU PDP) dihapus setelah 5 thn


def run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def mdb(monkeypatch, tmp_path):
    db = AsyncMongoMockClient()["t_retention"]
    monkeypatch.setattr(core_db, "_db", db)
    monkeypatch.setattr(settings, "feature_ai_enabled", True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    for name in reg.RETENTION:
        monkeypatch.delenv(reg.retention_env(name), raising=False)
    monkeypatch.delenv("RETENTION_OCR_CACHE_DAYS", raising=False)
    from core import runtime_config
    runtime_config.invalidate()
    return db


@pytest.fixture()
def fake_model(monkeypatch):
    """Model tiruan untuk run agen (produsen ai_sessions/ai_runs) — tanpa jaringan."""
    from services.ai import client as ai

    async def fake_create(**kw):
        return types.SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5", usage=types.SimpleNamespace(
            input_tokens=5, output_tokens=3), content=[types.SimpleNamespace(
                model_dump=lambda **k: {"type": "text", "text": "Siap."})])
    monkeypatch.setattr(ai, "create", fake_create)
    monkeypatch.setattr(ai, "stream_create", stream_from_create(fake_create))  # runtime memakai stream


# ---------------------------------------------------------------- produsen asli

async def _produce(coll: str, tag: str) -> None:
    """Satu dokumen baru di `coll` lewat penulis aslinya."""
    if coll == "audit_log":
        from core.audit import log
        await log(user_id="u1", entity_type="uji", entity_id=tag, action="create")
    elif coll == "notifications":
        from services import notification_service
        await notification_service.push(user_id="u1", type="info", title=f"Notif {tag}")
    elif coll == "log_entries":
        from core.logging_config import DBLogSink
        sink = DBLogSink()
        sink.emit(logging.LogRecord("aurora.uji", logging.INFO, __file__, 1, f"log {tag}", None, None))
        assert await sink.flush_to_db() == 1
    elif coll == "scheduler_runs":
        from services._scheduler._state import _record_run
        await _record_run("anomaly_scan", status="ok", duration_ms=1)
    elif coll == "ai_qa_sessions":
        from services.ai_executive_qa_service import _save_session
        await _save_session(f"qa-{tag}", [{"role": "user", "content": "omzet?"}], USER)
    elif coll == "ocr_receipt_cache":
        from services.ai_ocr_service import _cache_set
        await _cache_set(f"hash-{tag}", "image/png", {"total": 1000})
    elif coll == "idempotency_keys":  # kunci POST uang (core/idempotency.py, P0-15)
        from core.idempotency import run_once

        async def _effect():
            return {"id": f"doc-{tag}"}

        async def _load(i):
            return {"id": i}
        await run_once("uji", f"kunci-{tag}", user_id="u1", payload={"tag": tag}, run=_effect, load=_load)
    elif coll in ("ai_sessions", "ai_runs"):
        from services.ai.agent import runtime
        if await core_db.get_db()[coll].count_documents({"tag_uji": tag}):
            return
        out = await runtime.start_run(USER, message=f"halo {tag}")
        while (await runtime.get_run(out["run_id"], USER))["status"] == "running":
            await asyncio.sleep(0.01)
        db = core_db.get_db()
        await db.ai_sessions.update_one({"id": out["session_id"]}, {"$set": {"tag_uji": tag}})
        await db.ai_runs.update_one({"id": out["run_id"]}, {"$set": {"tag_uji": tag}})
    elif coll == "ai_files":
        from services.ai.agent.executor import save_file
        await save_file(b"isi laporan", filename=f"lap-{tag}.csv", content_type="text/csv", user=USER, source="GET /api/x")
    elif coll == "wa_messages":
        from services.wa_bot.service import _log
        await _log(None, "6281234@s.whatsapp.net", "in", "text", f"halo {tag}")
    elif coll == "ai_automation_runs":
        from services.ai.automations import run_one
        await run_one({"id": f"auto-{tag}", "owner_id": "pemilik-hilang", "kind": "kondisi", "name": "Uji"}, manual=True)
    elif coll == "ai_notify_queue":  # hasil otomasi yang ditunda jam tenang (services/ai/notify.py)
        from core.clock import now_local
        from services.ai import notify, prefs
        loc = now_local()
        await prefs.set_prefs(USER, quiet_hours={"mode": "atur", "start": (loc - timedelta(hours=1)).strftime("%H:%M"),
                                                 "end": (loc + timedelta(hours=1)).strftime("%H:%M")})
        res = await notify.deliver(USER, {"title": f"Otomasi {tag}", "text": "hasil"}, channels=["app"])
        assert res["ditunda_sampai"], "jam tenang tidak menunda"
    elif coll == "invariant_runs":  # job data_invariants (P1-9 / L-25)
        from services.data_invariants import run_invariants
        await run_invariants(trigger="manual", alert=False)
    elif coll == "outbox":  # transactional outbox (L-33): hanya entri terkirim (`done_at`) yang dihapus retensi
        from core import outbox
        key = await outbox.enqueue("notification.push", {"user_id": "u1", "type": "info", "title": f"Notif {tag}"},
                                   key=f"uji-retensi:{tag}")
        assert (await outbox.flush([key]))["done"] == 1
    elif coll.endswith(reg.ARCHIVE_SUFFIX):  # arsip: dokumen sumber lewat produsen asli → dipindah mesin arsip
        src = coll[: -len(reg.ARCHIVE_SUFFIX)]
        db = core_db.get_db()
        before = await _ids(src)
        await _produce(src, f"{tag}-arsip")
        fresh = list((await _ids(src)) - before)
        docs = await db[src].find({"_id": {"$in": fresh}}).to_list(None)
        await archival_service._archive_batch(db, src, docs, {"_id": {"$in": fresh}})
    elif coll == "job_applications":
        from services.job_application_service import create_application
        await create_application({"name": f"Pelamar {tag}", "email": f"pelamar-{tag}@contoh.com"})
    elif coll == "site_messages":
        from services.site_message_service import submit
        await submit({"name": f"Tamu {tag}", "email": "tamu@contoh.com", "subject": "Uji", "message": "Isi"})
    elif coll == "consent_ledger":  # ledger persetujuan UU PDP (KP-23): retensi 5 thn, umur dari `recorded_at`
        from services import consent_service
        await consent_service.record(subject_type="contact", purpose="marketing_whatsapp", action="grant",
                                     channel="admin", recorded_by="u1", phone=f"0812{abs(hash(tag)) % 10**8:08d}",
                                     evidence={"method": "uji_retensi"})
    elif coll == "content_analytics_daily":
        from models.public_forms import PublicPageViewIn
        from routers.public_content import track_page_view
        await track_page_view(PublicPageViewIn(content_type="page", content_id=f"hal-{tag}"))
    elif coll == "telegram_webhook_updates":
        from services.telegram_service import first_delivery
        db = core_db.get_db()
        assert await first_delivery(await db.telegram_webhook_updates.count_documents({}) + 1000)
    else:  # pragma: no cover
        raise AssertionError(f"tidak ada produsen untuk {coll}")


def _shift(value, days: int):
    """Mundurkan nilai umur, tipe asli dipertahankan (string ISO tetap string, datetime tetap datetime)."""
    if isinstance(value, datetime):
        return value - timedelta(days=days)
    assert isinstance(value, str), f"field umur bertipe {type(value).__name__}"
    return (datetime.fromisoformat(value) - timedelta(days=days)).isoformat()


async def _age(coll: str, ids, days: int, *, as_datetime: bool = False) -> None:
    db = core_db.get_db()
    field = reg.RETENTION[coll].age_field
    async for d in db[coll].find({"_id": {"$in": list(ids)}}):
        v = d[field]
        if as_datetime:  # data lama/pulihan berformat BSON datetime (format campur, audit §5)
            v = datetime.fromisoformat(v) if isinstance(v, str) else v
            v = v if v.tzinfo else v.replace(tzinfo=timezone.utc)
        await db[coll].update_one({"_id": d["_id"]}, {"$set": {field: _shift(v, days)}})


async def _ids(coll: str) -> set:
    return {d["_id"] async for d in core_db.get_db()[coll].find({}, {"_id": 1})}


async def _arch_ids(coll: str) -> set:
    """_id di `<coll>_archive`; arsip akhir (`*_archive`) tidak punya arsip lagi."""
    name = coll + reg.ARCHIVE_SUFFIX
    return await _ids(name) if reg.is_registered(name) else set()


async def _old_and_new(colls, days_for, *, as_datetime: bool = False) -> dict:
    """Per koleksi: dokumen 'lama' (umur dimundurkan days_for(coll)+5 hari) dan 'baru', lewat produsen asli.
    Satu produsen bisa menulis beberapa koleksi (run agen → ai_sessions + ai_runs), jadi dibuat per fase."""
    pre = {c: await _ids(c) for c in colls}
    for c in colls:
        await _produce(c, "lama")
    old = {c: await _ids(c) - pre[c] for c in colls}
    for c in colls:
        assert old[c], f"produsen {c} tidak menulis"
        await _age(c, old[c], days_for(c) + 5, as_datetime=as_datetime)
    for c in colls:
        await _produce(c, "baru")
    new = {c: await _ids(c) - pre[c] - old[c] for c in colls}
    for c in colls:
        assert new[c], f"produsen {c} tidak menulis"
        if as_datetime:
            await _age(c, new[c], 0, as_datetime=True)
    return {"old": old, "new": new}


def _fixed_days(c: str) -> int:
    return reg.RETENTION[c].days


def _stored_files() -> list[str]:
    """Nama objek file agen di storage lokal (UPLOAD_DIR tes)."""
    return sorted(f.name for f in pathlib.Path(os.environ["UPLOAD_DIR"]).rglob("*.csv"))


# ---------------------------------------------------------------- registri

def test_policy_registry_is_valid():
    assert set(reg.RETENTION) == set(ARCHIVE_COLLS) | set(AI_COLLS) | {"ocr_receipt_cache", "idempotency_keys",
                                                                        "invariant_runs", "outbox", "ai_notify_queue"} \
        | set(FINAL_ARCHIVES) | set(PII_DELETE_COLLS)
    for name, pol in reg.RETENTION.items():
        assert reg.is_registered(name) and pol.age_field
        assert pol.action in reg.RETENTION_ACTIONS and pol.days_from in reg.RETENTION_SOURCES
        assert (pol.days or 0) > 0 if pol.days_from == "fixed" else pol.days is None
        if pol.action == "archive":
            assert reg.is_registered(name + reg.ARCHIVE_SUFFIX)
        if pol.on_delete:
            assert callable(archival_service._hook(pol.on_delete))
    assert {n for n, p in reg.RETENTION.items() if p.days_from == "ai_policy"} == set(AI_COLLS)


def test_age_field_is_what_producers_write(mdb, fake_model):
    """Kontrak nama field: tiap produsen asli menulis field umur kebijakan (dulu scheduler_runs memakai `started_at`,
    padahal perekam menulis `ran_at` → riwayat scheduler tidak pernah terarsip)."""
    async def go():
        for coll, pol in reg.RETENTION.items():
            await _produce(coll, "x")
            doc = await core_db.get_db()[coll].find_one({})
            assert isinstance(doc.get(pol.age_field), (str, datetime)), f"{coll}.{pol.age_field} tidak ditulis produsen"
    run(go())


# ---------------------------------------------------------------- job harian (seluruh kebijakan)

def test_daily_job_applies_whole_policy_and_is_idempotent(mdb, fake_model):
    from services._scheduler.jobs import job_data_retention
    from services.ai import client as ai_client

    async def go():
        await ai_client.update_policy({"retention_days": 90}, user={"id": "admin"})
        data = await _old_and_new(list(reg.RETENTION), lambda c: _fixed_days(c) if c not in AI_COLLS else 90)
        files_before = _stored_files()
        assert len(files_before) == 2
        await job_data_retention()
        for c, pol in reg.RETENTION.items():
            src = await _ids(c)
            assert not (data["old"][c] & src), f"{c}: dokumen lama masih ada"
            assert data["new"][c] <= src, f"{c}: dokumen baru ikut terhapus"
            arch = await _arch_ids(c)
            if pol.action == "archive":
                assert data["old"][c] <= arch, f"{c}: arsip tidak memakai _id asli"
            else:
                assert not arch, f"{c}: aksi delete tidak boleh mengarsip"
        # hook ai_files: objek storage file lama ikut dihapus, file baru tetap
        assert _stored_files() == [f for f in files_before if "baru" in f]

        snapshot = {c: (await _ids(c), await _arch_ids(c)) for c in reg.RETENTION}
        await job_data_retention()                                                       # run kedua: no-op
        res = await archival_service.run_archival(max_seconds=30)
        assert not res["errors"] and not res["more"]
        assert all(r["archived"] == 0 and r["deleted"] == 0 for r in res["summary"].values())
        assert snapshot == {c: (await _ids(c), await _arch_ids(c)) for c in reg.RETENTION}
    run(go())


# ---------------------------------------------------------------- bug yang diperbaiki (gagal di kode lama)

def test_archive_keeps_original_id(mdb):
    """Arsip menyimpan `_id` asli (dulu dibuang) — termasuk riwayat scheduler (`ran_at`)."""
    async def go():
        data = await _old_and_new(ARCHIVE_COLLS, _fixed_days)
        await archival_service.run_archival()
        for c in ARCHIVE_COLLS:
            assert data["old"][c] == await _ids(c + reg.ARCHIVE_SUFFIX), c
            assert data["new"][c] == await _ids(c), c
    run(go())


def test_datetime_age_field_is_matched(mdb):
    """Field umur BSON datetime (data lama/pulihan) ikut tercocokkan — dulu cutoff string tidak pernah cocok."""
    async def go():
        data = await _old_and_new(ARCHIVE_COLLS + ["ocr_receipt_cache"], _fixed_days, as_datetime=True)
        db = core_db.get_db()
        for c in data["old"]:
            doc = await db[c].find_one({"_id": next(iter(data["old"][c]))})
            assert isinstance(doc[reg.RETENTION[c].age_field], datetime)
        await archival_service.run_archival()
        for c in data["old"]:
            assert data["new"][c] == await _ids(c), f"{c}: datetime lama tidak terarsip/terhapus"
        assert data["old"]["notifications"] == await _ids("notifications_archive")
    run(go())


class _CrashOnDelete:
    """Pembungkus db: delete_many pertama di koleksi `coll` gagal (proses mati setelah salin ke arsip)."""

    def __init__(self, inner, coll):
        self._inner, self._coll, self.left = inner, coll, 1

    def _wrap(self, name, c):
        return _CrashColl(c, self) if name == self._coll else c

    def __getitem__(self, name):
        return self._wrap(name, self._inner[name])

    def __getattr__(self, name):
        return self._wrap(name, getattr(self._inner, name))


class _CrashColl:
    def __init__(self, inner, owner):
        self._inner, self._owner = inner, owner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def delete_many(self, *a, **k):
        if self._owner.left:
            self._owner.left -= 1
            raise RuntimeError("crash setelah salin ke arsip")
        return await self._inner.delete_many(*a, **k)


def test_crash_between_archive_and_delete_does_not_duplicate(mdb, monkeypatch):
    async def go():
        data = await _old_and_new(["audit_log"], _fixed_days)
        monkeypatch.setattr(core_db, "_db", _CrashOnDelete(mdb, "audit_log"))
        with contextlib.suppress(RuntimeError):
            res = await archival_service.run_archival(collections=["audit_log"])
            assert "audit_log" in res["errors"]
        assert data["old"]["audit_log"] <= await _ids("audit_log")                      # belum terhapus
        monkeypatch.setattr(core_db, "_db", mdb)
        res = await archival_service.run_archival(collections=["audit_log"])
        assert not res["errors"] and res["summary"]["audit_log"]["deleted"] == 1
        assert await mdb.audit_log_archive.count_documents({}) == 1                     # tidak ganda
        assert data["old"]["audit_log"] == await _ids("audit_log_archive")
        assert data["new"]["audit_log"] == await _ids("audit_log")
    run(go())


def test_env_override_is_read_at_run_time(mdb, monkeypatch):
    async def go():
        await _produce("notifications", "20h")
        n20 = await _ids("notifications")
        await _age("notifications", n20, 20)
        await _produce("notifications", "5h")
        n5 = await _ids("notifications") - n20
        await _age("notifications", n5, 5)
        await _produce("ocr_receipt_cache", "20h")
        await _age("ocr_receipt_cache", await _ids("ocr_receipt_cache"), 20)

        monkeypatch.setenv("RETENTION_NOTIFICATIONS_DAYS", "10")
        monkeypatch.setenv("RETENTION_OCR_CACHE_DAYS", "10")                              # nama env lama tetap diterima
        res = await archival_service.run_archival(collections=["notifications", "ocr_receipt_cache"])
        assert res["summary"]["notifications"]["retention_days"] == 10
        assert await _ids("notifications_archive") == n20 and await _ids("notifications") == n5
        assert not await _ids("ocr_receipt_cache")

        monkeypatch.setenv("RETENTION_NOTIFICATIONS_DAYS", "bukan-angka")                 # tidak valid → default
        assert (await archival_service.stats())["notifications"]["retention_days"] == 90
    run(go())


def test_ai_retention_days_empty_keeps_everything(mdb, fake_model):
    from services._scheduler.jobs import job_data_retention
    from services.ai import client as ai_client
    from services.ai import privacy

    async def go():
        data = await _old_and_new(AI_COLLS, lambda c: 400)
        for days in (None, 0):
            await ai_client.update_policy({"retention_days": days}, user={"id": "admin"})
            assert (await ai_client.get_policy())["retention_days"] is None
            await job_data_retention()
            assert await privacy.apply_retention() == {"aktif": False}
            for c in AI_COLLS:
                assert data["old"][c] | data["new"][c] == await _ids(c), c
        st = await archival_service.stats()
        assert all(st[c]["retention_days"] is None and st[c]["eligible"] == 0 for c in AI_COLLS)
    run(go())


def test_privacy_apply_retention_uses_shared_engine(mdb, fake_model):
    """Rute /api/ai/retention/run (privacy.apply_retention) tetap mengembalikan bentuk lama, memakai mesin bersama:
    field datetime ikut terhapus, objek storage file lama ikut dihapus."""
    from services.ai import privacy

    async def go():
        data = await _old_and_new(AI_COLLS, lambda c: 180, as_datetime=True)
        res = await privacy.apply_retention(180)
        assert res["aktif"] is True and len(res["batas"]) == 10
        assert {k: res[k] for k in privacy.RETENTION_LABELS} == {k: 1 for k in privacy.RETENTION_LABELS}
        for c in AI_COLLS:
            assert data["new"][c] == await _ids(c), c
        files = _stored_files()
        assert len(files) == 1 and "baru" in files[0]                                   # objek file lama dihapus
    run(go())


def test_time_budget_reports_remaining_work(mdb):
    async def go():
        data = await _old_and_new(["notifications"], _fixed_days)
        await _produce("notifications", "lama2")
        extra = await _ids("notifications") - data["old"]["notifications"] - data["new"]["notifications"]
        await _age("notifications", extra, 95)
        res = await archival_service.run_archival(collections=["notifications"], max_seconds=0)
        assert res["more"] and res["summary"]["notifications"]["deleted"] == 0
        res = await archival_service.run_archival(collections=["notifications"], batch_size=1)
        assert not res["more"] and res["summary"]["notifications"]["deleted"] == 2
        assert await _ids("notifications") == data["new"]["notifications"]
    run(go())


# ---------------------------------------------------------------- job & endpoint

def test_job_rename_keeps_old_id_working(mdb, monkeypatch):
    from services._scheduler import _state, api, registry
    registry._ensure_registered()
    assert "data_retention" in _state._JOB_REGISTRY and "ai_retention" not in _state._JOB_REGISTRY
    assert _state._JOB_REGISTRY["data_retention"]["func"].__name__ == "job_data_retention"

    async def go():
        await _state._record_run("ai_retention", status="ok", duration_ms=1)            # riwayat lama
        await _state._record_run("data_retention", status="ok", duration_ms=1)
        runs = await api.list_runs(job_id="data_retention")
        assert sorted(r["job_id"] for r in runs["items"]) == ["ai_retention", "data_retention"]
        called = []

        async def fake_job():
            called.append(1)
        monkeypatch.setitem(_state._JOB_REGISTRY["data_retention"], "func", fake_job)
        out = await api.run_job_now("ai_retention")                                       # id lama tetap jalan
        assert out["job_id"] == "data_retention"
        await asyncio.sleep(0.05)
        assert called == [1]
    run(go())


def test_admin_endpoints_show_policy(mdb):
    from core.exceptions import ValidationError
    from routers import admin_ops

    async def go():
        await _old_and_new(["audit_log"], _fixed_days)
        st = (await admin_ops.get_archival_stats(_={}))["data"]
        assert set(st) == set(reg.RETENTION)
        a = st["audit_log"]
        assert (a["action"], a["retention_days"], a["age_field"], a["total"], a["eligible"], a["archive_total"]) == \
            ("archive", 180, "timestamp", 2, 1, 0)
        assert st["ai_sessions"]["action"] == "delete" and st["ai_sessions"]["archive_total"] is None
        dry = (await admin_ops.run_archival(admin_ops.ArchivalRunIn(dry_run=True), _={}))["data"]
        assert dry["summary"]["audit_log"]["eligible"] == 1 and await mdb.audit_log.count_documents({}) == 2
        body = admin_ops.ArchivalRunIn(retention_overrides={"audit_log": 400})
        out = (await admin_ops.run_archival(body, _={}))["data"]
        assert out["summary"]["audit_log"]["deleted"] == 0
        with pytest.raises(ValidationError):
            await admin_ops.run_archival(admin_ops.ArchivalRunIn(retention_overrides={"orders": 5}), _={})
    run(go())
