"""W1-SEC: alarm operasional — job terjadwal gagal, backup host gagal, throttle, heartbeat pemantau luar.

Dulu job yang gagal hanya tercatat di `scheduler_runs` (tidak ada yang diberi tahu) dan skrip backup harian yang gagal
hanya menulis ke log cron. Sekarang:
- job terjadwal gagal → alarm ops (notifikasi Super Admin + Telegram ops), maks. 1 per job per 6 jam (atomik lintas worker);
- `python -m services.ops_alerts backup-failed` (dipanggil deploy/backup.sh) → alarm ops, key `backup`;
- job `ops_heartbeat` → ping HEALTHCHECK_PING_URL (DB menjawab) atau <url>/fail; kosong = tidak ada request;
- deploy/backup.sh (dijalankan dengan `docker`/`curl` tiruan): retensi bertingkat, cek disk, alarm & ping saat gagal.
Tanpa jaringan: mongomock + httpx MockTransport + skrip tiruan.
"""
from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import time
from datetime import timedelta

import httpx
import pytest

from tests.inprocess_api import fresh_db, make_user, run
from tests.race import race, yield_db_ops

REPO = pathlib.Path(__file__).resolve().parents[2]


@pytest.fixture()
def db(monkeypatch):
    mdb = fresh_db(monkeypatch, "t_ops_alerts")
    monkeypatch.delenv("TELEGRAM_OPS_CHAT_ID", raising=False)
    monkeypatch.delenv("HEALTHCHECK_PING_URL", raising=False)
    from services import ops_alerts
    ops_alerts._mem_throttle.clear()
    return mdb


async def _super_admin(db) -> str:
    await make_user(db, ["*"], uid="u-sa")
    await db.roles.update_one({"id": "r-u-sa"}, {"$set": {"code": "SUPER_ADMIN"}})
    return "u-sa"


async def _notifs(db, title_prefix: str) -> list[dict]:
    return [n async for n in db.notifications.find({"title": {"$regex": f"^{title_prefix}"}}, {"_id": 0})]


# ───────────────────────────── throttle ─────────────────────────────

def test_throttle_one_alert_per_key_per_window(db):
    from core.clock import now_utc
    from services import ops_alerts

    async def scenario():
        await _super_admin(db)
        assert await ops_alerts.alert_throttled("k1", "Alarm A", "isi") is True
        assert await ops_alerts.alert_throttled("k1", "Alarm A", "isi") is False
        assert await ops_alerts.alert_throttled("k1", "Alarm A", "isi") is False
        assert await ops_alerts.alert_throttled("k2", "Alarm B", "isi") is True   # key lain tidak tertahan
        state = await db.ops_alert_state.find_one({"_id": "k1"})
        assert state["suppressed"] == 2 and state["alerts"] == 1
        # jendela lewat → terkirim lagi, menyebut jumlah yang ditahan
        await db.ops_alert_state.update_one({"_id": "k1"}, {"$set": {"last_alert_at": now_utc() - timedelta(hours=7)}})
        assert await ops_alerts.alert_throttled("k1", "Alarm A", "isi") is True
        return await _notifs(db, "Alarm A")

    rows = run(scenario())
    assert len(rows) == 2 and rows[0]["user_id"] == "u-sa" and rows[0]["type"] == "warn"
    assert "2 kejadian serupa" in rows[1]["body"]


def test_throttle_is_atomic_across_workers(db, monkeypatch):
    from services import ops_alerts
    yield_db_ops(monkeypatch)

    async def scenario():
        await _super_admin(db)
        ok, errs = await race(*[ops_alerts.alert_throttled("job:x", "Alarm C", "isi") for _ in range(5)])
        assert not errs
        return ok, await _notifs(db, "Alarm C")

    ok, rows = run(scenario())
    assert sorted(ok) == [False, False, False, False, True]
    assert len(rows) == 1


def test_throttle_falls_back_to_memory_when_db_down(monkeypatch):
    from core import db as core_db
    from services import ops_alerts
    monkeypatch.setattr(core_db, "_db", None)        # get_db() → RuntimeError
    ops_alerts._mem_throttle.clear()
    sent = []

    async def fake_alert(title, body, **kw):
        sent.append(title)
        return 0
    monkeypatch.setattr(ops_alerts, "alert", fake_alert)
    assert run(ops_alerts.alert_throttled("db-down", "T", "b")) is True
    assert run(ops_alerts.alert_throttled("db-down", "T", "b")) is False
    assert sent == ["T"]


# ───────────────────────────── job terjadwal gagal ─────────────────────────────

def test_scheduled_job_failure_alerts_once(db, monkeypatch):
    from services._scheduler import _state

    async def claim(job_id):
        return True
    monkeypatch.setattr(_state, "_claim_tick", claim)

    async def boom():
        raise RuntimeError("koneksi ke penyedia putus untuk budi@contoh.com")

    async def scenario():
        await _super_admin(db)
        job = _state._wrap_job("demo_job", boom, scheduled=True)
        await job()
        await job()                                           # gagal lagi < 6 jam → ditahan
        await _state._wrap_job("demo_job", boom, scheduled=False)()   # "Jalankan sekarang": galat tampil di UI, tanpa alarm
        runs = [r async for r in db.scheduler_runs.find({"job_id": "demo_job"})]
        return runs, await _notifs(db, "Job terjadwal gagal")

    runs, rows = run(scenario())
    assert [r["status"] for r in runs] == ["error", "error", "error"]
    assert len(rows) == 1
    assert rows[0]["title"] == "Job terjadwal gagal: demo_job" and rows[0]["link"] == "/admin/operations/scheduler"
    assert rows[0]["source_type"] == "scheduler_job" and rows[0]["source_id"] == "demo_job"


def test_successful_job_does_not_alert(db, monkeypatch):
    from services._scheduler import _state

    async def claim(job_id):
        return True
    monkeypatch.setattr(_state, "_claim_tick", claim)

    async def fine():
        return None

    async def scenario():
        await _super_admin(db)
        await _state._wrap_job("ok_job", fine, scheduled=True)()
        return await _notifs(db, "Job terjadwal gagal")

    assert run(scenario()) == []


def test_alarm_failure_never_breaks_scheduler(db, monkeypatch):
    from services import ops_alerts
    from services._scheduler import _state

    async def claim(job_id):
        return True

    async def broken(*a, **k):
        raise RuntimeError("notifikasi mati")

    async def boom():
        raise ValueError("x")
    monkeypatch.setattr(_state, "_claim_tick", claim)
    monkeypatch.setattr(ops_alerts, "job_failed", broken)
    run(_state._wrap_job("j", boom, scheduled=True)())     # tidak melempar


# ───────────────────────────── backup gagal (CLI) ─────────────────────────────

def test_backup_failed_cli_alerts_super_admin(db, monkeypatch):
    from core import db as core_db
    from services import ops_alerts

    async def noop():
        return None
    monkeypatch.setattr(core_db, "init_db", noop)
    monkeypatch.setattr(core_db, "close_db", noop)

    async def scenario():
        await _super_admin(db)
        assert await ops_alerts._cli(["backup-failed", "--detail", "langkah 'cek sisa disk' gagal (exit 1)"]) == 0
        assert await ops_alerts._cli(["backup-failed", "--detail", "lagi"]) == 0      # ditahan
        return await _notifs(db, "Backup harian gagal")

    rows = run(scenario())
    assert len(rows) == 1 and "cek sisa disk" in rows[0]["body"] and "fnb-erp-backup" in rows[0]["body"]


# ───────────────────────────── heartbeat ─────────────────────────────

def _mock_http(monkeypatch, status=200):
    hits: list[str] = []
    real = httpx.AsyncClient

    def handler(request):
        hits.append(str(request.url))
        assert request.method == "GET" and request.content == b""     # tanpa data apa pun
        return httpx.Response(status)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return hits


def test_heartbeat_noop_without_url(db, monkeypatch):
    from services import ops_alerts
    hits = _mock_http(monkeypatch)
    assert run(ops_alerts.heartbeat()) == {"configured": False}
    assert hits == []


def test_heartbeat_pings_ok_or_fail(db, monkeypatch):
    from core import db as core_db
    from core import runtime_config
    from services import ops_alerts
    hits = _mock_http(monkeypatch)
    monkeypatch.setenv("HEALTHCHECK_PING_URL", "https://hc.example/ping/abc/")
    runtime_config.invalidate()
    assert run(ops_alerts.heartbeat()) == {"configured": True, "db_ok": True, "pinged": True}

    async def down():
        return False
    monkeypatch.setattr(core_db, "db_ping", down)
    assert run(ops_alerts.heartbeat())["db_ok"] is False
    assert hits == ["https://hc.example/ping/abc/", "https://hc.example/ping/abc/fail"]


def test_heartbeat_rejects_non_http_url_and_monitor_errors(db, monkeypatch):
    from services import ops_alerts
    hits = _mock_http(monkeypatch, status=404)
    assert run(ops_alerts.ping_healthcheck(url="file:///etc/passwd")) is False
    assert run(ops_alerts.ping_healthcheck(url="https://hc.example/x")) is False      # 404 → False, tidak melempar
    assert hits == ["https://hc.example/x"]


def test_heartbeat_job_registered_every_5_minutes():
    from services._scheduler import _state
    from services._scheduler.registry import _ensure_registered
    _ensure_registered()
    assert _state._JOB_REGISTRY["ops_heartbeat"]["cron"] == "*/5 * * * *"


def test_ping_urls_are_env_only_settings(db, monkeypatch):
    """URL pemantau = konfigurasi infra: tidak bisa diatur dari Admin UI (server mem-ping URL pilihan pengguna) dan
    dibaca skrip backup host dari .env."""
    from core.exceptions import ValidationError
    from services._system_settings import crud
    from services._system_settings.catalog import is_env_only
    assert is_env_only("HEALTHCHECK_PING_URL") and is_env_only("BACKUP_PING_URL")
    with pytest.raises(ValidationError):
        run(crud.set_value("HEALTHCHECK_PING_URL", "https://evil.example/", user={"id": "u"}))
    monkeypatch.setenv("HEALTHCHECK_PING_URL", "https://hc.example/1")
    assert run(crud.get_value("HEALTHCHECK_PING_URL")) == "https://hc.example/1"


# ───────────────────────────── deploy/backup.sh (docker & curl tiruan) ─────────────────────────────

_FAKE_DOCKER = """#!/usr/bin/env bash
# docker tiruan: compose exec -T <svc> <cmd...>
echo "$*" >> "$FAKE_LOG"
args=" $* "
case "$args" in
  *" mongosh "*) echo rs0 ;;
  *" mongodump "*) [ -n "${FAKE_DUMP_FAIL:-}" ] && exit 3; printf 'dump-'
    while [ -n "${FAKE_DUMP_GATE:-}" ] && [ ! -e "$FAKE_DUMP_GATE" ]; do sleep 0.05; done; printf 'bytes' ;;
  *" tar czf "*) printf 'tar-bytes' ;;
  *" services.ops_alerts "*) exit 0 ;;
esac
"""
_FAKE_CURL = """#!/usr/bin/env bash
echo "curl ${@: -1}" >> "$FAKE_LOG"
"""

needs_bash = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("flock")), reason="butuh bash + flock")


def _backup_env(tmp_path, **extra):
    app = tmp_path / "app"
    bdir = tmp_path / "backups"
    stub = tmp_path / "bin"
    for d in (app, bdir, stub):
        d.mkdir(exist_ok=True)
    (app / ".env").write_text("DB_NAME=fnb_erp\nBACKUP_PING_URL=https://hc.example/backup-uuid\n")
    for name, body in (("docker", _FAKE_DOCKER), ("curl", _FAKE_CURL)):
        p = stub / name
        p.write_text(body)
        p.chmod(0o755)
    log = tmp_path / "calls.log"
    env = {**os.environ, "PATH": f"{stub}:{os.environ['PATH']}", "FAKE_LOG": str(log),
           "BACKUP_LOCK_FILE": str(tmp_path / "backup.lock"), **extra}
    for k in ("BACKUP_KEEP_DAILY", "BACKUP_KEEP_WEEKLY", "BACKUP_KEEP_MONTHLY", "BACKUP_MIN_FREE_MB"):
        if k not in extra:
            env.pop(k, None)
    env.setdefault("BACKUP_MIN_FREE_MB", "0")
    return app, bdir, log, env


def _run_backup(app, bdir, env):
    return subprocess.run(["bash", str(REPO / "deploy" / "backup.sh"), "--app-dir", str(app), "--backup-dir", str(bdir)],
                          env=env, capture_output=True, text=True, timeout=60)


@needs_bash
def test_backup_script_success_tiers_and_ping(tmp_path):
    app, bdir, log, env = _backup_env(tmp_path)
    old = time.time() - 20 * 86400
    for name in ("db-2026-01-01-0230.archive.gz", "uploads-2026-01-01-0230.tar.gz", "pre-replset-lama.archive.gz"):
        (bdir / name).write_text("lama")
        os.utime(bdir / name, (old, old))
    (bdir / "weekly").mkdir()
    for i in range(1, 11):                                    # 10 minggu lama → disimpan 8 terbaru (termasuk minggu ini)
        (bdir / "weekly" / f"2025-W{i:02d}--db-x{i}.archive.gz").write_text("w")
    res = _run_backup(app, bdir, env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "backup OK" in res.stdout and "(oplog)" in res.stdout
    daily = sorted(p.name for p in bdir.iterdir() if p.is_file())
    assert len(daily) == 2 and daily[0].startswith("db-") and daily[1].startswith("uploads-")   # yang > 14 hari dihapus
    assert not list(bdir.glob("*.part"))
    db_file = bdir / daily[0]
    assert db_file.read_text() == "dump-bytes"
    for tier in ("weekly", "monthly"):
        links = sorted((bdir / tier).glob(f"*--{daily[0]}"))
        assert len(links) == 1 and links[0].stat().st_ino == db_file.stat().st_ino      # hard link, bukan salinan
    weekly_keys = {p.name.split("--")[0] for p in (bdir / "weekly").iterdir()}
    assert len(weekly_keys) == 8 and "2025-W01" not in weekly_keys and "2025-W02" not in weekly_keys
    calls = log.read_text()
    assert "curl https://hc.example/backup-uuid\n" in calls and "/fail" not in calls
    assert "services.ops_alerts" not in calls
    # jalan kedua di minggu/bulan yang sama: tidak menambah kunci mingguan/bulanan baru
    res = _run_backup(app, bdir, env)
    assert res.returncode == 0
    assert len({p.name.split("--")[0] for p in (bdir / "monthly").iterdir()}) == 1


@needs_bash
def test_backup_script_disk_check_failure_alarms(tmp_path):
    app, bdir, log, env = _backup_env(tmp_path, BACKUP_MIN_FREE_MB="999999999")
    res = _run_backup(app, bdir, env)
    assert res.returncode == 1
    assert "backup GAGAL: langkah 'cek sisa disk' gagal" in res.stdout
    assert not list(bdir.glob("db-*")) and not list(bdir.glob("*.part"))
    calls = log.read_text()
    assert "curl https://hc.example/backup-uuid/fail" in calls
    assert "exec -T backend python -m services.ops_alerts backup-failed --detail langkah 'cek sisa disk'" in calls
    assert "mongodump" not in calls                           # tidak mencoba dump bila disk kurang


@needs_bash
def test_backup_script_dump_failure_cleans_partial(tmp_path):
    app, bdir, log, env = _backup_env(tmp_path, FAKE_DUMP_FAIL="1")
    res = _run_backup(app, bdir, env)
    assert res.returncode == 1 and "langkah 'mongodump' gagal" in res.stdout
    assert not list(bdir.glob("*.part")) and not list(bdir.glob("db-*"))
    assert "/fail" in log.read_text()


@needs_bash
def test_backup_script_second_run_leaves_running_backup_alone(tmp_path):
    """Cron 02:30 + backup manual bersamaan: yang tidak mendapat kunci berhenti tanpa menyentuh berkas `.part` yang sedang
    ditulis. Dulu trap-nya menghapus SEMUA `*.part` → backup yang berjalan ikut gagal di `mv` (tidak ada backup hari itu)."""
    gate = tmp_path / "gate"
    app, bdir, log, env = _backup_env(tmp_path, FAKE_DUMP_GATE=str(gate))
    cmd = ["bash", str(REPO / "deploy" / "backup.sh"), "--app-dir", str(app), "--backup-dir", str(bdir)]
    first = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(200):
            if any(p.stat().st_size for p in bdir.glob("db-*.part")):
                break
            time.sleep(0.05)
        [part] = bdir.glob("db-*.part")
        second = _run_backup(app, bdir, env)
        assert second.returncode == 1 and "Backup lain sedang berjalan" in second.stderr
        assert part.exists()                                                      # kode lama: terhapus
        assert "/fail" not in log.read_text() and "backup GAGAL" not in second.stdout      # bukan alarm palsu
        gate.touch()
        out, _ = first.communicate(timeout=60)
    finally:
        gate.touch()
        first.kill()
    assert first.returncode == 0, out                                             # kode lama: gagal di langkah mongodump
    [db_file] = bdir.glob("db-*.archive.gz")
    assert db_file.read_text() == "dump-bytes" and not list(bdir.glob("*.part"))


@needs_bash
def test_backup_script_cleans_stale_partial_of_dead_run(tmp_path):
    """Sisa `.part` proses yang mati mendadak (listrik/kill -9) dibersihkan backup berikutnya setelah memegang kunci."""
    app, bdir, _log, env = _backup_env(tmp_path)
    (bdir / "db-2026-01-01-0230.archive.gz.part").write_text("setengah")
    assert _run_backup(app, bdir, env).returncode == 0
    assert not list(bdir.glob("*.part"))


@needs_bash
def test_backup_script_uses_healthcheck_url_fallback_and_rejects_bad_settings(tmp_path):
    app, bdir, log, env = _backup_env(tmp_path)
    (app / ".env").write_text("HEALTHCHECK_PING_URL=https://hc.example/hb\nBACKUP_KEEP_DAILY=7\n")
    assert _run_backup(app, bdir, env).returncode == 0
    assert "curl https://hc.example/hb\n" in log.read_text()
    (app / ".env").write_text("BACKUP_KEEP_DAILY=tujuh\n")
    res = _run_backup(app, bdir, env)
    assert res.returncode == 2 and "harus angka" in res.stderr


def test_install_sh_installs_backup_wrapper():
    """install.sh memasang `fnb-erp-backup` sebagai pembungkus deploy/backup.sh (logika ikut ter-update bersama kode)."""
    src = (REPO / "deploy" / "install.sh").read_text()
    assert 'exec bash "$APP_DIR/deploy/backup.sh" --app-dir "$APP_DIR" --backup-dir "$BACKUP_DIR"' in src
    assert "mongodump" not in src.split("── 7. backup harian")[1].split("── 8. cek akhir")[0]
