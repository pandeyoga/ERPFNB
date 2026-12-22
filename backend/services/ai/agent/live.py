"""Jawaban Asisten AI yang sedang ditulis (streaming) + aliran SSE `GET /api/ai/agent/runs/{run_id}/stream`.

- `runtime.start_run` membuka `LiveRun` per run (kanal web). Delta teks dari `client.stream_create` ditambahkan ke draf,
  label langkah alat ke `steps`; pendengar SSE di proses yang sama dibangunkan lewat versi + `asyncio.Event`.
- Draf juga disimpan berkala ke `ai_runs.draft` = {text, v} (`$set` menimpa, bukan `$push` → dokumen run tidak
  membengkak) agar SSE yang dilayani worker lain tetap bisa mengikuti dengan mem-poll DB. `draft` dihapus (`$unset`)
  saat run selesai: jawaban final tetap `ai_runs.answer` + `ai_sessions.display` seperti sebelumnya.
- Draf mengikuti aturan jawaban final (`runtime._run`): teks ≥ 80 karakter yang ditulis di antara langkah alat tetap
  tampil; teks pendek sebelum memanggil alat dihapus lagi dari draf saat langkah itu selesai (event `text` dengan
  `at` < panjang draf klien). Saat `done`, klien memuat ulang sesi dan menampilkan jawaban final.

Protokol SSE (`text/event-stream`, satu baris `data:` JSON per event; urutan: snapshot awal → perubahan → `done`):
    event: step   data: {"i": 0, "label": "Membaca data: …"}
    event: text   data: {"at": 120, "delta": "…"}          → draf = draf.slice(0, at) + delta
    event: done   data: {"status": "done"|"failed"|"interrupted", "error": null}   (lalu aliran ditutup)
    event: error  data: {"message": "…"}                    (aliran gagal; klien kembali ke polling GET /runs/{id})
    : ping                                                  (komentar detak tiap ±15 dtk; juga komentar pembuka)
Aliran berhenti saat run selesai, klien putus, atau setelah `MAX_STREAM_S` (klien lalu mem-poll / menyambung ulang).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import AsyncIterator, Awaitable, Callable, Optional

from core.db import get_db

logger = logging.getLogger("aurora.ai.agent.live")

PERSIST_S = 0.6          # tulis draf ke DB paling sering tiap 0,6 dtk (pendengar lintas worker)
MAX_DRAFT = 120_000      # batas karakter draf (jawaban final tetap utuh di `answer`)
HEARTBEAT_S = 15.0       # komentar `: ping` bila tidak ada data selama ini
DB_POLL_S = 0.7          # interval baca DB untuk run yang dikerjakan worker lain
WAKE_S = 1.0             # batas tunggu perubahan in-process (cek klien putus secara berkala)
COALESCE_S = 0.05        # kumpulkan delta yang datang beruntun menjadi satu event
MAX_STREAM_S = 30 * 60   # aliran ditutup setelah 30 menit (klien kembali ke polling)
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
TERMINAL = ("done", "failed", "interrupted")


class LiveRun:
    """Status langsung satu run di proses ini: draf teks, langkah, status akhir."""

    def __init__(self, run_id: str):
        self.run_id = run_id
        self.text = ""
        self.steps: list[str] = []
        self.status = "running"
        self.error: Optional[str] = None
        self.version = 0
        self._seg_start = 0
        self._seg_open = False
        self._persisted_v = 0
        self._persist_at = 0.0
        self._waiters: set[asyncio.Event] = set()

    # ---- pendengar ----
    def _changed(self) -> None:
        self.version += 1
        for ev in list(self._waiters):
            ev.set()

    async def wait(self, since: int, timeout: float) -> None:
        """Tunggu sampai `version` berubah dari `since` (atau `timeout`)."""
        if self.version != since:
            return
        ev = asyncio.Event()
        self._waiters.add(ev)
        try:
            await asyncio.wait_for(ev.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            self._waiters.discard(ev)

    # ---- penulis (runtime) ----
    def begin_segment(self) -> None:
        """Satu panggilan model = satu segmen teks."""
        self._seg_start = len(self.text)
        self._seg_open = False

    async def on_text(self, delta: str) -> None:
        if not delta or len(self.text) >= MAX_DRAFT:
            return
        if not self._seg_open:
            self._seg_open = True
            if self.text:
                delta = "\n\n" + delta.lstrip()      # pemisah antar-segmen, sama seperti jawaban final
        self.text = (self.text + delta)[:MAX_DRAFT]
        self._changed()
        if time.monotonic() - self._persist_at >= PERSIST_S:
            await self.persist()

    async def end_segment(self, keep: bool) -> None:
        """Segmen selesai. `keep=False` → teksnya dibuang dari draf (teks pendek sebelum alat / penolakan)."""
        if not keep and len(self.text) > self._seg_start:
            self.text = self.text[:self._seg_start]
            self._changed()
        self._seg_open = False
        await self.persist()

    def add_step(self, label: str) -> None:
        self.steps.append(str(label or ""))
        self._changed()

    async def persist(self) -> None:
        if self._persisted_v == self.version:
            return
        v = self.version
        self._persist_at = time.monotonic()
        try:
            await get_db().ai_runs.update_one({"id": self.run_id, "status": "running"},
                                              {"$set": {"draft": {"text": self.text, "v": v}}})
        except Exception:  # noqa: BLE001 — draf hanya tampilan; jawaban final tetap tersimpan di akhir run
            logger.warning("draf run %s gagal disimpan", self.run_id, exc_info=True)
        self._persisted_v = v

    def finish(self, status: str, error: Optional[str]) -> None:
        self.status = status if status in TERMINAL else "done"
        self.error = error
        self._changed()


_LIVE: dict[str, LiveRun] = {}


def open_run(run_id: str) -> LiveRun:
    lr = LiveRun(run_id)
    _LIVE[run_id] = lr
    return lr


def get(run_id: str) -> Optional[LiveRun]:
    return _LIVE.get(run_id)


def close(run_id: str, status: str, error: Optional[str]) -> None:
    """Dipanggil runtime SETELAH jawaban final tersimpan (sesi + run) — pendengar lalu mengirim `done`."""
    lr = _LIVE.pop(run_id, None)
    if lr is not None:
        lr.finish(status, error)


# ---------------- SSE ----------------

def _event(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


async def _load(run_id: str) -> Optional[dict]:
    from . import runtime
    doc = await get_db().ai_runs.find_one(
        {"id": run_id}, {"_id": 0, "id": 1, "session_id": 1, "user_id": 1, "status": 1, "events": 1, "draft": 1,
                         "error": 1, "heartbeat_at": 1, "created_at": 1})
    return await runtime.reap_if_stale(doc) if doc else None


async def sse(run: dict, *, is_disconnected: Callable[[], Awaitable[bool]]) -> AsyncIterator[str]:
    """Aliran event untuk `run` (sudah dicek pemiliknya oleh `runtime.get_run`)."""
    run_id = run["id"]
    sent_text, sent_steps = "", 0
    started = last_out = time.monotonic()
    state: Optional[dict] = run
    lr = _LIVE.get(run_id)
    yield ": stream\n\n"
    try:
        while True:
            lr = lr or _LIVE.get(run_id)      # sekali in-process, tetap in-process (status akhir ada di objeknya)
            if lr is not None:
                steps, text, status, error, ver = lr.steps, lr.text, lr.status, lr.error, lr.version
            else:
                if state is None:
                    yield _event("error", {"message": "Run tidak ditemukan"})
                    return
                steps = [e.get("label") or "" for e in (state.get("events") or []) if e.get("type") == "step"]
                text = (state.get("draft") or {}).get("text") or ""
                status, error, ver = state.get("status") or "running", state.get("error"), None
            out = []
            for i in range(sent_steps, len(steps)):
                out.append(_event("step", {"i": i, "label": steps[i]}))
            sent_steps = len(steps)
            # run selesai: delta terakhir in-process tetap dikirim; draf DB sudah dihapus (kosong) → jangan dikosongkan
            if text != sent_text and (status == "running" or text):
                at = len(os.path.commonprefix([sent_text, text]))
                out.append(_event("text", {"at": at, "delta": text[at:]}))
                sent_text = text
            if status != "running":
                out.append(_event("done", {"status": status, "error": error}))
                yield "".join(out)
                return
            if out:
                yield "".join(out)
                last_out = time.monotonic()
            if await is_disconnected() or time.monotonic() - started > MAX_STREAM_S:
                return
            if time.monotonic() - last_out >= HEARTBEAT_S:
                yield ": ping\n\n"
                last_out = time.monotonic()
            budget = max(0.05, min(WAKE_S, HEARTBEAT_S - (time.monotonic() - last_out)))
            if lr is not None:
                await lr.wait(ver, budget)
                await asyncio.sleep(COALESCE_S)
            else:
                await asyncio.sleep(min(DB_POLL_S, budget))
                state = await _load(run_id)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — aliran opsional: klien kembali ke polling
        logger.exception("SSE run %s gagal", run_id)
        yield _event("error", {"message": "Aliran terputus — memuat ulang lewat polling"})
