"""Retensi data — satu kebijakan, satu job (audit skema AK6 / B6).

Kebijakan per koleksi ada di registri `core/collections.py` (`RETENTION`); job harian `data_retention`
(`services/_scheduler`) memanggil `run_archival()` untuk SEMUA kebijakan. Tombol di Admin › Operations › Archival dan
`services.ai.privacy.apply_retention()` (retensi AI) memakai mesin yang sama.

- Umur: field umur bisa string ISO atau BSON datetime (data lama/pulihan berformat campur). MongoDB hanya
  membandingkan nilai dalam kelompok tipe yang sama, jadi filter memakai `$or` string-cutoff ∪ datetime-cutoff.
- `archive`: salin batch DENGAN `_id` asli ke `<koleksi>_archive` (`insert_many(ordered=False)`; duplikat `_id` =
  sudah diarsip oleh run yang terputus → arsip disamakan dengan versi sumber), lalu hapus dari sumber HANYA `_id` yang
  terbukti ada di arsip. Run ulang setelah crash di antara dua langkah tidak membuat baris arsip ganda.
- `delete`: hapus permanen; hook `on_delete` per koleksi dipanggil dulu (mis. objek storage `ai_files`).
- Hari: `fixed` = default registri, override env `RETENTION_<KOLEKSI>_DAYS`; `ai_policy` = `retention_days` kebijakan
  AI (None/0 = simpan selamanya → dilewati). `retention_overrides` (Admin/privasi) menimpa keduanya.
- Batch diulang sampai habis atau anggaran waktu (`max_seconds`, dibagi rata per koleksi) habis → `more=True`,
  sisanya diproses run berikutnya.
"""
from __future__ import annotations

import importlib
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from core.collections import ARCHIVE_SUFFIX, RETENTION, Retention, retention_env
from core.db import get_db
from core.exceptions import ValidationError

logger = logging.getLogger("aurora.retention")

JOB_MAX_SECONDS = 600.0  # anggaran waktu job harian


def _now() -> datetime:
    return datetime.now(timezone.utc)


def cutoff_for(days: int, now: Optional[datetime] = None) -> datetime:
    return (now or _now()) - timedelta(days=int(days))


def age_filter(field: str, cutoff: datetime) -> dict:
    """Dokumen yang field umurnya < cutoff, baik disimpan sebagai string ISO maupun BSON datetime."""
    return {"$or": [{field: {"$lt": cutoff.isoformat()}}, {field: {"$lt": cutoff}}]}


def _env_days(name: str, pol: Retention) -> int | None:
    for var in (retention_env(name), pol.env_alias):
        raw = os.environ.get(var) if var else None
        if raw in (None, ""):
            continue
        try:
            return max(1, int(raw))
        except ValueError:
            logger.warning("%s=%r bukan angka — memakai default %s hari", var, raw, pol.days)
    return pol.days


async def _ai_policy_days() -> int | None:
    from services.ai import client as ai_client
    days = (await ai_client.get_policy()).get("retention_days")
    return int(days) if days else None


def _check_overrides(overrides: Optional[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    unknown = sorted(set(overrides or {}) - set(RETENTION))
    if unknown:
        raise ValidationError(f"Koleksi tanpa kebijakan retensi: {', '.join(unknown)}")
    for name, days in (overrides or {}).items():
        try:
            out[name] = int(days)
        except (TypeError, ValueError):
            raise ValidationError(f"Hari retensi {name} harus angka") from None
        if out[name] < 1:
            raise ValidationError(f"Hari retensi {name} minimal 1")
    return out


async def resolve_policies(retention_overrides: Optional[dict] = None,
                           collections: Optional[list[str]] = None) -> list[dict]:
    """Kebijakan efektif saat ini: [{name, policy, days (None = simpan selamanya), env}]."""
    overrides = _check_overrides(retention_overrides)
    names = [n for n in RETENTION if collections is None or n in collections]
    ai_days: int | None = None
    if any(RETENTION[n].days_from == "ai_policy" and n not in overrides for n in names):
        ai_days = await _ai_policy_days()
    out = []
    for name in names:
        pol = RETENTION[name]
        if name in overrides:
            days = overrides[name]
        elif pol.days_from == "ai_policy":
            days = ai_days
        else:
            days = _env_days(name, pol)
        out.append({"name": name, "policy": pol, "days": days,
                    "env": retention_env(name) if pol.days_from == "fixed" else None})
    return out


def _hook(path: str):
    mod, _, fn = path.partition(":")
    return getattr(importlib.import_module(mod), fn)


async def _archive_batch(db, name: str, docs: list[dict], q: dict) -> tuple[int, int]:
    """Salin batch ke arsip (dengan _id asli), lalu hapus dari sumber hanya _id yang sudah ada di arsip."""
    from pymongo.errors import BulkWriteError
    arch = db[name + ARCHIVE_SUFFIX]
    try:
        await arch.insert_many(docs, ordered=False)
    except BulkWriteError as e:
        errors = (e.details or {}).get("writeErrors") or []
        if not errors or any(err.get("code") != 11000 for err in errors):
            raise
        # Sudah diarsip oleh run yang terputus sebelum hapus → samakan arsip dengan versi sumber terbaru.
        for err in errors:
            doc = docs[err["index"]]
            await arch.replace_one({"_id": doc["_id"]}, doc)
    ids = [d["_id"] for d in docs]
    present = [d["_id"] async for d in arch.find({"_id": {"$in": ids}}, {"_id": 1})]
    if not present:
        return 0, 0
    res = await db[name].delete_many({"$and": [{"_id": {"$in": present}}, q]})
    return len(present), res.deleted_count


async def _delete_batch(db, name: str, pol: Retention, docs: list[dict], q: dict) -> int:
    if pol.on_delete:
        await _hook(pol.on_delete)(docs)
    res = await db[name].delete_many({"$and": [{"_id": {"$in": [d["_id"] for d in docs]}}, q]})
    return res.deleted_count


async def _apply_one(db, name: str, pol: Retention, q: dict, *, batch_size: int, deadline: float) -> dict:
    archived = deleted = 0
    projection = None if (pol.action == "archive" or pol.on_delete) else {"_id": 1}
    while time.monotonic() < deadline:
        docs = await db[name].find(q, projection).limit(batch_size).to_list(batch_size)
        if not docs:
            break
        if pol.action == "archive":
            a, d = await _archive_batch(db, name, docs, q)
            archived += a
        else:
            d = await _delete_batch(db, name, pol, docs, q)
        deleted += d
        if d == 0:  # tidak ada kemajuan → berhenti, jangan berputar
            break
    more = bool(await db[name].find_one(q, {"_id": 1}))
    return {"archived": archived, "deleted": deleted, "more": more}


async def stats(retention_overrides: Optional[dict] = None) -> dict:
    """Kebijakan efektif + jumlah dokumen per koleksi (tanpa mengubah data)."""
    db = get_db()
    out: dict[str, dict] = {}
    now = _now()
    for p in await resolve_policies(retention_overrides):
        name, pol, days = p["name"], p["policy"], p["days"]
        cutoff = cutoff_for(days, now) if days else None
        row = {"action": pol.action, "days_from": pol.days_from, "retention_days": days, "env": p["env"],
               "age_field": pol.age_field, "cutoff": cutoff.isoformat() if cutoff else None,
               "total": -1, "eligible": 0, "archive_total": None}
        try:
            row["total"] = await db[name].estimated_document_count()
            if cutoff:
                row["eligible"] = await db[name].count_documents(age_filter(pol.age_field, cutoff))
            if pol.action == "archive":
                row["archive_total"] = await db[name + ARCHIVE_SUFFIX].estimated_document_count()
        except Exception as e:  # noqa: BLE001
            row["error"] = str(e)[:300]
        out[name] = row
    return out


async def run_archival(
    *,
    retention_overrides: Optional[dict] = None,
    batch_size: int = 1000,
    dry_run: bool = False,
    max_seconds: float = 25.0,
    collections: Optional[list[str]] = None,
) -> dict:
    """Jalankan kebijakan retensi (semua koleksi, atau `collections`). Kegagalan satu koleksi dicatat di `error`
    koleksi itu tanpa menghentikan koleksi lain."""
    db = get_db()
    batch_size = max(1, int(batch_size))
    started = _now()
    policies = await resolve_policies(retention_overrides, collections)
    deadline = time.monotonic() + max(0.0, float(max_seconds))
    summary: dict[str, dict] = {}
    for i, p in enumerate(policies):
        name, pol, days = p["name"], p["policy"], p["days"]
        row: dict = {"action": pol.action, "retention_days": days, "age_field": pol.age_field, "cutoff": None}
        summary[name] = row
        if not days:
            row.update(skipped="simpan_selamanya", archived=0, deleted=0, more=False)
            continue
        cutoff = cutoff_for(days, started)
        row["cutoff"] = cutoff.isoformat()
        q = age_filter(pol.age_field, cutoff)
        try:
            if dry_run:
                row.update(dry_run=True, eligible=await db[name].count_documents(q))
                continue
            # anggaran waktu dibagi rata ke koleksi yang tersisa (backlog satu koleksi tidak menghabiskan semuanya)
            now = time.monotonic()
            share = now + max(0.0, deadline - now) / (len(policies) - i)
            row.update(await _apply_one(db, name, pol, q, batch_size=batch_size, deadline=share))
        except Exception as e:  # noqa: BLE001
            logger.exception("retensi %s gagal", name)
            row["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    return {"summary": summary, "dry_run": dry_run,
            "more": any(r.get("more") for r in summary.values()),
            "errors": {n: r["error"] for n, r in summary.items() if r.get("error")},
            "started_at": started.isoformat(), "finished_at": _now().isoformat()}
