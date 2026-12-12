"""Transactional outbox — efek samping dicatat ATOMIK bersama tulisan bisnis, lalu dikirim terpisah
(audit data 2026-12-12: L-33 / R1-10 / R2-03 / R4-13; P1-13 "transaksi → outbox").

Masalah yang ditutup: alur uang (GR, mark-paid, payment run, …) menjalankan notifikasi, WhatsApp/Telegram, hook AI &
cek anomali "setelah commit, best-effort". Proses yang mati tepat sesudah commit (restart, OOM, deploy) menghilangkan efek
itu tanpa jejak; efek yang gagal hanya tercatat di log. Dengan outbox, niat efek samping ditulis sebagai dokumen
`outbox` DI DALAM transaksi yang sama dengan dokumen bisnisnya: commit → niat pasti ada; abort → niat ikut batal.

    from core import outbox

    async def _write():
        ...tulisan bisnis...
        await outbox.enqueue("notification.push", {...}, key=f"payment_request:{pid}:paid:{je_id}")
    await run_in_transaction(_write)
    await outbox.flush([key])          # kirim segera (perilaku lama); gagal/proses mati → job outbox_dispatch

Jaminan:
- at-least-once: entri `pending` dikirim job `outbox_dispatch` (tiap menit) atau `flush` sesudah commit; entri
  `processing` yang pekerjanya mati diambil ulang setelah `LEASE_SECONDS`;
- klaim atomik per entri (`find_one_and_update`) → beberapa worker/instance tidak mengirim entri yang sama bersamaan;
- `key` unik = kunci idempotensi enqueue (retry transaksi / klik ganda tidak menggandakan entri); handler menerima
  `dispatch_key` (= id entri) untuk efek yang idempoten (mis. notifikasi ber-id tetap);
- gagal → diulang dengan backoff (30 dtk × 2^n, maks 1 jam); setelah `max_attempts` → `dead` (dead-letter: tercatat
  di audit_log + alarm pemilik, terlihat di Admin › Monitoring, bisa dikirim ulang `retry_dead`).

Handler per `kind` didaftarkan di `services/outbox_handlers.py` (HANDLERS). Handler WAJIB idempoten — bisa terpanggil
lebih dari sekali bila proses mati setelah efek terkirim tetapi sebelum entri ditandai `done`.

Mode fallback (MongoDB standalone/mongomock tanpa transaksi): `enqueue` menulis langsung; galatnya dicatat & ditelan
(perilaku lama "best-effort" — tulisan bisnis sudah terjadi dan tidak bisa dibatalkan). Di dalam transaksi galat enqueue
diteruskan (transaksi batal utuh: lebih baik gagal daripada efek samping hilang diam-diam).
"""
from __future__ import annotations

import logging
import os
import socket
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.db import current_session, get_db

logger = logging.getLogger("aurora.outbox")

COLLECTION = "outbox"
MAX_ATTEMPTS = 8
LEASE_SECONDS = 300
BACKOFF_BASE_SECONDS = 30
BACKOFF_MAX_SECONDS = 3600
STATUSES = ("pending", "processing", "done", "dead")
WORKER = f"{socket.gethostname()}:{os.getpid()}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _col():
    return get_db()[COLLECTION]


def _handler(kind: str):
    from services.outbox_handlers import HANDLERS
    fn = HANDLERS.get(kind)
    if fn is None:
        raise ValueError(f"kind outbox tidak dikenal: {kind!r} (daftarkan di services/outbox_handlers.py)")
    return fn


def backoff_seconds(attempts: int) -> int:
    """Jeda sebelum percobaan berikutnya setelah `attempts` percobaan gagal."""
    return int(min(BACKOFF_BASE_SECONDS * (2 ** max(attempts - 1, 0)), BACKOFF_MAX_SECONDS))


async def enqueue(kind: str, payload: dict, *, key: Optional[str] = None, max_attempts: int = MAX_ATTEMPTS,
                  source_type: Optional[str] = None, source_id: Optional[str] = None) -> str:
    """Catat niat efek samping `kind` (handler di services/outbox_handlers.py). Panggil DI DALAM `run_in_transaction`
    bersama tulisan bisnis. Mengembalikan `key` (untuk `flush`). `key` sama = entri sama (idempoten)."""
    from core.tx import tx_active
    _handler(kind)  # kind salah → galat saat pengembangan, bukan entri yatim
    key = key or f"{kind}:{uuid.uuid4()}"
    now = _iso(_now())
    doc = {"id": str(uuid.uuid4()), "key": key, "kind": kind, "payload": payload, "status": "pending",
           "attempts": 0, "max_attempts": int(max_attempts), "next_attempt_at": now, "last_error": None,
           "source_type": source_type, "source_id": source_id, "created_at": now, "updated_at": now}
    try:
        await _col().update_one({"key": key}, {"$setOnInsert": doc}, upsert=True)
    except DuplicateKeyError:
        if tx_active():
            raise          # dalam transaksi: biarkan transaksi diulang (upsert bersamaan berkunci sama)
    except Exception:
        if tx_active():
            raise
        logger.exception("outbox: enqueue %s (%s) gagal — efek samping tidak tercatat (mode tanpa transaksi)", kind, key)
    return key


async def _claim(*, key: Optional[str] = None, entry_id: Optional[str] = None) -> Optional[dict]:
    """Ambil satu entri yang jatuh tempo (atau yang lease-nya habis) secara atomik."""
    now = _now()
    flt: dict[str, Any] = {"$or": [{"status": "pending", "next_attempt_at": {"$lte": _iso(now)}},
                                   {"status": "processing", "lease_until": {"$lte": _iso(now)}}]}
    if key is not None:
        flt["key"] = key
    if entry_id is not None:
        flt["id"] = entry_id
    return await _col().find_one_and_update(
        flt, {"$set": {"status": "processing", "lease_until": _iso(now + timedelta(seconds=LEASE_SECONDS)),
                       "claimed_at": _iso(now), "worker": WORKER, "updated_at": _iso(now)},
              "$inc": {"attempts": 1}},
        sort=[("next_attempt_at", 1)], return_document=ReturnDocument.AFTER)


async def _deliver(entry: dict) -> str:
    """Jalankan handler entri yang sudah diklaim; tulis hasilnya (CAS pada `attempts`). → status akhir entri."""
    mine = {"id": entry["id"], "status": "processing", "attempts": entry["attempts"]}
    try:
        await _handler(entry["kind"])(dict(entry.get("payload") or {}), dispatch_key=entry["id"])
    except Exception as e:  # noqa: BLE001 — galat handler = percobaan gagal, bukan galat dispatcher
        err = f"{type(e).__name__}: {e}"[:500]
        now = _now()
        if entry["attempts"] >= int(entry.get("max_attempts") or MAX_ATTEMPTS):
            res = await _col().update_one(mine, {"$set": {"status": "dead", "dead_at": _iso(now), "last_error": err,
                                                          "updated_at": _iso(now)},
                                                 "$unset": {"lease_until": ""}})
            if res.modified_count:
                logger.error("outbox: %s (%s) DEAD setelah %d percobaan: %s", entry["kind"], entry["key"],
                             entry["attempts"], err)
                await _on_dead(entry, err)
            return "dead"
        nxt = now + timedelta(seconds=backoff_seconds(entry["attempts"]))
        await _col().update_one(mine, {"$set": {"status": "pending", "next_attempt_at": _iso(nxt), "last_error": err,
                                                "updated_at": _iso(now)},
                                       "$unset": {"lease_until": ""}})
        logger.warning("outbox: %s (%s) gagal (percobaan %d), diulang %s: %s", entry["kind"], entry["key"],
                       entry["attempts"], _iso(nxt), err)
        return "pending"
    now = _iso(_now())
    await _col().update_one(mine, {"$set": {"status": "done", "done_at": now, "last_error": None, "updated_at": now},
                                   "$unset": {"lease_until": ""}})
    return "done"


async def _on_dead(entry: dict, err: str) -> None:
    """Dead-letter: jejak audit + alarm pemilik (best-effort; tidak pernah menggagalkan dispatcher)."""
    try:
        from core.audit import log as audit_log
        await audit_log(user_id=None, entity_type="outbox", entity_id=entry["id"], action="outbox.dead",
                        after={"kind": entry["kind"], "key": entry["key"], "attempts": entry["attempts"],
                               "source_type": entry.get("source_type"), "source_id": entry.get("source_id")},
                        reason=err)
        from services import ops_alerts
        await ops_alerts.alert(
            f"Efek samping gagal permanen: {entry['kind']}",
            f"{entry['key']} — {entry['attempts']} percobaan gagal. Galat terakhir: {err[:200]}. "
            "Periksa Admin › Monitoring › Metrics (Outbox) lalu kirim ulang.",
            link="/admin/operations", source_type="outbox", source_id=entry["id"], audience="ops")
    except Exception:  # noqa: BLE001
        logger.exception("outbox: alarm dead-letter gagal")


async def flush(keys: Iterable[str]) -> dict:
    """Kirim segera entri `keys` (dipanggil SETELAH commit). Tidak pernah melempar galat: entri yang gagal/terlewat
    tetap `pending` dan diambil job `outbox_dispatch`. Diabaikan bila dipanggil di dalam transaksi."""
    out = {"done": 0, "pending": 0, "dead": 0}
    if current_session() is not None:
        logger.warning("outbox.flush dipanggil di dalam transaksi — dilewati (efek samping dikirim setelah commit)")
        return out
    for key in keys:
        if not key:
            continue
        try:
            entry = await _claim(key=key)
            if entry:
                out[await _deliver(entry)] += 1
        except Exception:  # noqa: BLE001 — tulisan bisnis sudah commit; job mengulang
            logger.exception("outbox: flush %s gagal — diulang job outbox_dispatch", key)
    return out


async def dispatch_due(*, max_items: int = 200, max_seconds: float = 25.0) -> dict:
    """Job `outbox_dispatch`: kirim entri yang jatuh tempo sampai habis / anggaran habis."""
    out = {"done": 0, "pending": 0, "dead": 0}
    if current_session() is not None:
        return out
    deadline = time.monotonic() + max_seconds
    for _ in range(max_items):
        if time.monotonic() > deadline:
            break
        entry = await _claim()
        if not entry:
            break
        out[await _deliver(entry)] += 1
    return out


async def retry_dead(entry_id: str) -> Optional[dict]:
    """Kirim ulang entri `dead` (aksi admin): kembali `pending`, percobaan dihitung dari nol."""
    now = _iso(_now())
    doc = await _col().find_one_and_update(
        {"id": entry_id, "status": "dead"},
        {"$set": {"status": "pending", "attempts": 0, "next_attempt_at": now, "updated_at": now, "retried_at": now},
         "$unset": {"dead_at": ""}},
        return_document=ReturnDocument.AFTER)
    if doc:
        doc.pop("_id", None)
    return doc


async def dead_count() -> int:
    """Jumlah entri dead-letter (untuk /api/health — murah, memakai index status)."""
    return await _col().count_documents({"status": "dead"})


async def stats(*, dead_limit: int = 20) -> dict:
    """Ringkasan untuk Monitoring/health: jumlah per status, umur entri pending tertua, daftar dead-letter terbaru."""
    col = _col()
    counts = {s: await col.count_documents({"status": s}) for s in ("pending", "processing", "dead")}
    oldest = await col.find_one({"status": "pending"}, {"_id": 0, "created_at": 1}, sort=[("created_at", 1)])
    dead = await col.find({"status": "dead"}, {"_id": 0, "id": 1, "kind": 1, "key": 1, "attempts": 1,
                                               "last_error": 1, "dead_at": 1, "source_type": 1, "source_id": 1}
                          ).sort("dead_at", -1).limit(dead_limit).to_list(dead_limit)
    return {**counts, "oldest_pending_at": (oldest or {}).get("created_at"), "dead_items": dead}


async def ensure_indexes(db) -> None:
    """Dipanggil core.db.ensure_indexes: kunci idempotensi unik + antrean jatuh tempo."""
    await db[COLLECTION].create_index([("key", 1)], unique=True, name="outbox_key_unique")
    await db[COLLECTION].create_index([("status", 1), ("next_attempt_at", 1)], name="outbox_status_due")
    await db[COLLECTION].create_index([("status", 1), ("lease_until", 1)], name="outbox_status_lease")
