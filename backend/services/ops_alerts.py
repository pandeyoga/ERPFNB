"""Alarm berpemilik untuk kontrol data (audit data 2026-12-12: L-25 / R1-13 / KP-15 — "alarm harus dapat
ditindaklanjuti dan punya penerima").

Penerima = pengguna AKTIF yang memegang peran pemilik alarm:
- `audience="finance"` (rekonsiliasi `data_invariants`, penyapu klaim dokumen uang): peran Finance Lead. Keputusan
  KP-15 → peran keuangan terdekat yang ada: `FINANCE_MANAGER`. Bisa diganti lewat env `ALERT_FINANCE_ROLES`
  (kode peran dipisah koma);
- `audience="ops"` (dead-letter outbox): env `ALERT_OPS_ROLES`, bawaan `SUPER_ADMIN`.
Bila tidak ada satu pun pengguna aktif di peran itu, alarm jatuh ke pemegang izin super (`*`) agar tidak pernah tanpa
penerima. Notifikasi bertipe `warn` (ikut dikirim ke WhatsApp bila pengguna menautkan nomornya) + Telegram ops
(`TELEGRAM_OPS_CHAT_ID`, best-effort).

Alarm operasional (W1-SEC):
- `alert_throttled(key, ...)`: paling banyak 1 alarm per `key` per `THROTTLE_HOURS` jam, atomik lintas worker (koleksi
  `ops_alert_state`); kejadian yang ditahan dihitung dan disebut di alarm berikutnya.
- `job_failed(job_id, err)`: job terjadwal gagal (`services/_scheduler/_state._wrap_job`) → alarm ops, key `job:<id>`.
- Backup harian host (`deploy/backup.sh`) gagal → `python -m services.ops_alerts backup-failed --detail "..."` (key
  `backup`); skrip juga mem-ping `<URL>/fail` pemantau luar sendiri, jadi alarm tetap sampai walau backend mati.
- `ping_healthcheck()`: heartbeat ke pemantau luar (`HEALTHCHECK_PING_URL`, mis. healthchecks.io — env saja, lihat
  `_system_settings/catalog.ENV_ONLY_SETTINGS`) dari job `ops_heartbeat`; tanpa data apa pun (GET kosong).
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import socket
import time
from datetime import timedelta
from typing import Optional

from core.db import get_db

logger = logging.getLogger("aurora.ops_alerts")

_DEFAULT_ROLES = {"finance": "FINANCE_MANAGER", "ops": "SUPER_ADMIN"}


def owner_role_codes(audience: str = "finance") -> list[str]:
    raw = os.environ.get(f"ALERT_{audience.upper()}_ROLES") or _DEFAULT_ROLES.get(audience, "FINANCE_MANAGER")
    return [c.strip() for c in raw.split(",") if c.strip()]


async def owner_user_ids(audience: str = "finance") -> list[str]:
    """Id pengguna aktif pemilik alarm (lihat docstring modul)."""
    from core.security import is_active_user
    db = get_db()

    async def users_in(role_filter: dict) -> list[str]:
        role_ids = [r["id"] async for r in db.roles.find({**role_filter, "deleted_at": None}, {"_id": 0, "id": 1})]
        if not role_ids:
            return []
        users = await db.users.find({"role_ids": {"$in": role_ids}, "deleted_at": None, "status": "active"},
                                    {"_id": 0, "id": 1, "status": 1, "deleted_at": 1, "is_active": 1,
                                     "active": 1}).to_list(200)
        return sorted({u["id"] for u in users if is_active_user(u)})

    ids = await users_in({"code": {"$in": owner_role_codes(audience)}})
    return ids or await users_in({"permissions": "*"})


async def alert(title: str, body: str, *, link: Optional[str] = None, source_type: Optional[str] = None,
                source_id: Optional[str] = None, audience: str = "finance") -> int:
    """Kirim alarm ke pemilik (notifikasi + Telegram ops). Mengembalikan jumlah penerima notifikasi. Tidak melempar."""
    sent = 0
    try:
        from services import notification_service
        for uid in await owner_user_ids(audience):
            await notification_service.push(user_id=uid, type="warn", title=title, body=body, link=link,
                                            source_type=source_type, source_id=source_id)
            sent += 1
    except Exception:  # noqa: BLE001 — alarm tidak boleh menggagalkan job yang memanggilnya
        logger.exception("alarm '%s' gagal dikirim ke pemilik", title)
    if not sent:
        logger.error("alarm tanpa penerima (peran %s kosong): %s — %s", owner_role_codes(audience), title, body)
    try:
        chat_id = os.environ.get("TELEGRAM_OPS_CHAT_ID")
        if chat_id:
            from services import telegram_service
            await telegram_service.send_message(chat_id, f"⚠️ *{title}*\n{body}")
    except Exception:  # noqa: BLE001
        logger.warning("alarm Telegram ops gagal: %s", title)
    return sent


# ── Throttle, alarm job/backup, heartbeat (W1-SEC) ─────────────────────────────────────────────────────────────────
THROTTLE_HOURS = 6.0
_mem_throttle: dict[str, float] = {}   # cadangan bila DB bermasalah (per proses)


async def _claim_throttle(key: str, hours: float) -> tuple[bool, int]:
    """(boleh_kirim, jumlah kejadian yang ditahan sejak alarm terakhir).

    Atomik lintas worker: upsert bersyarat pada `_id=key`. Dokumen yang masih di dalam jendela tidak cocok dengan filter,
    sehingga upsert mencoba menyisipkan `_id` yang sama → DuplicateKeyError → ditahan (hitung `suppressed`). DB
    bermasalah → throttle di memori proses: alarm tetap dikirim, paling banyak sekali per jendela per worker."""
    from pymongo import ReturnDocument
    from pymongo.errors import DuplicateKeyError
    from core.clock import now_utc
    now = now_utc()
    try:
        db = get_db()
        try:
            before = await db.ops_alert_state.find_one_and_update(
                {"_id": key, "$or": [{"last_alert_at": {"$lt": now - timedelta(hours=hours)}},
                                     {"last_alert_at": None}]},
                {"$set": {"last_alert_at": now, "suppressed": 0}, "$inc": {"alerts": 1}},
                upsert=True, return_document=ReturnDocument.BEFORE)
            return True, int((before or {}).get("suppressed") or 0)
        except DuplicateKeyError:
            await db.ops_alert_state.update_one({"_id": key},
                                                {"$inc": {"suppressed": 1}, "$set": {"last_suppressed_at": now}})
            return False, 0
    except Exception:  # noqa: BLE001 — throttle tidak boleh membuat alarm hilang
        logger.warning("throttle alarm '%s' via DB gagal — pakai throttle memori", key, exc_info=True)
        mono = time.monotonic()
        last = _mem_throttle.get(key)
        if last is not None and mono - last < hours * 3600:
            return False, 0
        _mem_throttle[key] = mono
        return True, 0


async def alert_throttled(key: str, title: str, body: str, *, hours: float = THROTTLE_HOURS, audience: str = "ops",
                          link: Optional[str] = None, source_type: Optional[str] = None,
                          source_id: Optional[str] = None) -> bool:
    """`alert` paling banyak sekali per `key` per `hours` jam. True = terkirim (bukan ditahan). Tidak melempar."""
    allowed, suppressed = await _claim_throttle(key, hours)
    if not allowed:
        logger.warning("alarm '%s' ditahan (maks. 1 per %g jam): %s", key, hours, title)
        return False
    if suppressed:
        body = f"{body}\n({suppressed} kejadian serupa sesudah alarm sebelumnya tidak dikirim — maks. 1 alarm per {hours:g} jam.)"
    await alert(title, body, link=link, source_type=source_type, source_id=source_id, audience=audience)
    return True


def _short(err: BaseException | str, limit: int = 300) -> str:
    text = str(err).strip() or (type(err).__name__ if isinstance(err, BaseException) else "")
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def job_failed(job_id: str, err: BaseException | str) -> bool:
    """Job terjadwal gagal → alarm ops (maks. 1 per job per 6 jam). Riwayat lengkap: Admin › Monitoring › Scheduler."""
    return await alert_throttled(
        f"job:{job_id}", f"Job terjadwal gagal: {job_id}",
        f"Job {job_id} gagal: {_short(err)}. Riwayat & jalankan ulang: Admin › Monitoring › Scheduler.",
        link="/admin/operations/scheduler", source_type="scheduler_job", source_id=job_id)


async def backup_failed(detail: str) -> bool:
    """Backup harian host (deploy/backup.sh) gagal → alarm ops (maks. 1 per 6 jam)."""
    return await alert_throttled(
        "backup", "Backup harian gagal",
        f"Backup database/upload gagal di {socket.gethostname()}: {_short(detail)}. "
        "Cek: sudo tail -50 /var/log/fnb-erp-backup.log — lalu jalankan ulang: sudo fnb-erp-backup (docs/RUNBOOK.md).",
        source_type="backup", source_id="daily")


def _ping_url(url: Optional[str]) -> Optional[str]:
    url = (url or "").strip()
    return url if url.startswith(("https://", "http://")) else None


async def ping_healthcheck(*, fail: bool = False, url: Optional[str] = None) -> bool:
    """GET ke `HEALTHCHECK_PING_URL` (atau `url`); `fail=True` → `<url>/fail` (konvensi healthchecks.io). Tanpa data.
    Kosong/bukan http(s) → tidak melakukan apa pun (False). Tidak melempar."""
    if url is None:
        from core.runtime_config import get_setting
        url = await get_setting("HEALTHCHECK_PING_URL")
    target = _ping_url(url)
    if not target:
        return False
    if fail:
        target = target.rstrip("/") + "/fail"
    try:
        import httpx
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as c:
            r = await c.get(target)
        if r.status_code >= 400:
            logger.warning("heartbeat ping ditolak pemantau (HTTP %s)", r.status_code)
            return False
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("heartbeat ping gagal: %s", type(e).__name__)
        return False


async def heartbeat() -> dict:
    """Job `ops_heartbeat`: DB menjawab → ping OK; DB tidak menjawab → ping /fail. Pemantau luar membunyikan alarm bila
    ping berhenti (VPS/backend/scheduler mati) atau menerima /fail."""
    from core.db import db_ping
    from core.runtime_config import get_setting
    url = _ping_url(await get_setting("HEALTHCHECK_PING_URL"))
    if not url:
        return {"configured": False}
    db_ok = await db_ping()
    return {"configured": True, "db_ok": db_ok, "pinged": await ping_healthcheck(fail=not db_ok, url=url)}


async def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m services.ops_alerts",
                                 description="Alarm ops dari skrip host (deploy/backup.sh).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backup-failed", help="kirim alarm backup gagal (maks. 1 per 6 jam)")
    b.add_argument("--detail", default="tanpa keterangan")
    a = ap.parse_args(argv)
    from core.db import close_db, init_db
    try:
        await init_db()
    except Exception:  # noqa: BLE001 — DB mati: alert() tetap mencoba Telegram ops (token dari env)
        logger.warning("DB tidak tersedia untuk alarm %s", a.cmd)
    try:
        sent = await backup_failed(a.detail)
        print("alarm terkirim" if sent else "alarm ditahan (sudah dikirim < 6 jam lalu)")
        return 0
    finally:
        await close_db()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_cli()))
