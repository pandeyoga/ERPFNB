"""Sidik baris mutasi bank & klaim rekonsiliasi per baris fisik (audit data 2026-12-12 P2-5 / L-43, A1-12 / E-30).

P1-7 mengunci TARGET (satu Payment/JE hanya menutup satu mutasi). Sisanya: BARIS mutasi yang sama bisa direkonsiliasi
dua kali bila rekening koran tumpang tindih diunggah sebagai dua sesi (mis. ekspor "30 hari terakhir" tiap minggu) —
baris kembar di sesi kedua lalu "memakan" target lain bernominal sama, atau aturan/AI memposting biaya admin dua kali.

- `row_key` = sidik baris fisik: rekening + tanggal + nominal + keterangan ternormalisasi + urutan kemunculan baris
  identik di berkas itu (dua "BIAYA ADM 6.500" di hari yang sama tetap dua baris). Saldo & referensi sengaja tidak
  dipakai: format ekspor bank berbeda (CSV vs XLS) sering tidak memuatnya.
- Klaim `bank_recon_row_claims` (index unik `(bank_account_id, row_key)`) ditulis di transaksi commit sesi dan dihapus
  saat commit dibatalkan → satu baris fisik hanya terekonsiliasi di SATU sesi (409 `RECON_ROW_USED`), juga bila dua
  sesi tumpang tindih di-commit bersamaan.
- P3 (sisa temuan P2-5): rekon AI mengklaim baris fisik SEBELUM memposting jurnal penyesuaian (`claim_for_apply`, sesi
  masih pending) — dulu hanya query `in_use_elsewhere`, sehingga dua sesi tumpang tindih yang menerapkan usulan
  bersamaan sama-sama lolos dan jurnalnya ganda. Klaim itu dipakai lagi saat commit sesi yang sama dan dilepas saat
  barisnya dilepas (`unmatch_row`) atau jurnal/pencocokannya gagal.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from typing import Iterable

from pymongo.errors import DuplicateKeyError

from core.db import get_db
from core.exceptions import ConflictError
from core.money import HALF_UP, dual, to_cents
from services._money.spec import mark as money_mark

COLL = "bank_recon_row_claims"


def _norm_desc(s) -> str:
    return re.sub(r"[^0-9a-z]+", " ", str(s or "").lower()).strip()


def _amount(v) -> str:
    try:
        return f"{round(float(v or 0), 2):.2f}"
    except (TypeError, ValueError):
        return "0.00"


def assign_row_keys(bank_account_id: str, rows: list[dict]) -> list[dict]:
    """Isi `row_key` setiap baris (deterministik dari isi & urutan baris; baris yang sudah punya kunci dibiarkan)."""
    seen: dict[str, int] = {}
    for r in rows:
        base = "|".join((str(bank_account_id or ""), str(r.get("date") or ""), _amount(r.get("amount")),
                         _norm_desc(r.get("description"))))
        n = seen.get(base, 0)
        seen[base] = n + 1
        if not r.get("row_key"):
            r["row_key"] = hashlib.sha256(f"{base}#{n}".encode()).hexdigest()[:40]
    return rows


async def claims_elsewhere(session: dict, rows: Iterable[dict] | None = None) -> dict[str, str]:
    """{row_key: session_id lain} untuk baris sesi ini yang sudah terekonsiliasi (commit) di sesi lain."""
    assign_row_keys(session.get("bank_account_id"), session.get("rows") or [])
    keys = [r["row_key"] for r in (rows if rows is not None else session.get("rows") or []) if r.get("row_key")]
    if not keys:
        return {}
    return {c["row_key"]: c["session_id"] async for c in get_db()[COLL].find(
        {"bank_account_id": session.get("bank_account_id"), "row_key": {"$in": keys},
         "session_id": {"$ne": session["id"]}}, {"_id": 0, "row_key": 1, "session_id": 1})}


def used_message(row: dict) -> str:
    return (f"Baris mutasi {row.get('date')} {row.get('description') or ''} ({_amount(row.get('amount'))}) sudah "
            "direkonsiliasi di sesi lain (rekening koran tumpang tindih) — tandai pengecualian atau lepas pasangannya")


def _amount_sen(row: dict) -> dict:
    """Nominal baris pada klaim: integer sen + cermin rupiah (ADR-0012 F3)."""
    return dual("amount", to_cents(row.get("amount") or 0, rounding=HALF_UP))


async def claim_rows(session: dict, rows: list[dict], now: str) -> list[str]:
    """Klaim baris fisik untuk sesi ini (dipanggil di transaksi commit). Sudah diklaim sesi lain → 409 `RECON_ROW_USED`.
    → id klaim yang ditulis (untuk kompensasi tanpa transaksi)."""
    db = get_db()
    assign_row_keys(session.get("bank_account_id"), session.get("rows") or [])
    # baris yang sudah diklaim SESI INI (rekon AI sebelum commit) tidak diklaim ulang — dibaca dulu, bukan
    # menangkap DuplicateKeyError di dalam transaksi
    own = {c["row_key"] async for c in db[COLL].find(
        {"session_id": session["id"], "row_key": {"$in": [r["row_key"] for r in rows]}}, {"_id": 0, "row_key": 1})}
    written: list[str] = []
    for row in rows:
        if row["row_key"] in own:
            continue
        doc = {"id": str(uuid.uuid4()), "bank_account_id": session.get("bank_account_id"), "row_key": row["row_key"],
               "session_id": session["id"], "row_id": row["id"], "date": row.get("date"), **_amount_sen(row),
               "target_type": row.get("match_target_type"), "target_id": row.get("match_target_id"),
               "created_at": now, **money_mark(COLL)}
        try:
            await db[COLL].insert_one(doc)
        except DuplicateKeyError:
            # bukan find_one di dalam transaksi: galat diteruskan, transaksi commit dibatalkan utuh
            raise ConflictError(used_message(row), code="RECON_ROW_USED")
        written.append(doc["id"])
    return written


async def release_rows(session_id: str, ids: list[str] | None = None, *, row_keys: list[str] | None = None) -> int:
    q: dict = {"session_id": session_id}
    if ids is not None:
        q["id"] = {"$in": ids}
    if row_keys is not None:
        q["row_key"] = {"$in": row_keys}
    return (await get_db()[COLL].delete_many(q)).deleted_count


async def claim_for_apply(session: dict, row: dict, now: str) -> str | None:
    """Klaim ATOMIK baris fisik untuk rekon AI sebelum jurnal penyesuaian diposting (P3, sisa temuan P2-5 / L-43).

    → id klaim baru (pemanggil melepasnya bila posting/pencocokan gagal), None bila sesi ini sudah memegangnya.
    Dipegang sesi lain (pending atau committed) → 409 `RECON_ROW_USED`; index unik menjamin satu pemenang."""
    db = get_db()
    assign_row_keys(session.get("bank_account_id"), session.get("rows") or [])
    doc = {"id": str(uuid.uuid4()), "bank_account_id": session.get("bank_account_id"), "row_key": row["row_key"],
           "session_id": session["id"], "row_id": row["id"], "date": row.get("date"), **_amount_sen(row),
           "target_type": None, "target_id": None, "source": "ai_apply", "created_at": now, **money_mark(COLL)}
    try:
        await db[COLL].insert_one(doc)   # di luar transaksi (rekon AI tidak berjalan dalam run_in_transaction)
        return doc["id"]
    except DuplicateKeyError:
        cur = await db[COLL].find_one({"bank_account_id": doc["bank_account_id"], "row_key": doc["row_key"]},
                                      {"_id": 0, "session_id": 1})
        if cur and cur.get("session_id") == session["id"]:
            return None
        raise ConflictError(used_message(row), code="RECON_ROW_USED")


async def in_use_elsewhere(session: dict, row: dict) -> str | None:
    """Sesi lain yang sudah merekonsiliasi (commit) ATAU sedang memasangkan baris fisik ini → id-nya; selain itu None.
    Dipakai rekon AI sebelum memposting jurnal penyesuaian (L-43 / A1-13: sesi tumpang tindih = jurnal ganda)."""
    claims = await claims_elsewhere(session, [row])
    if claims:
        return next(iter(claims.values()))
    other = await get_db().bank_recon_sessions.find_one(
        {"bank_account_id": session.get("bank_account_id"), "id": {"$ne": session["id"]}, "deleted_at": None,
         "status": {"$in": ["pending", "committing", "committed"]},
         "rows": {"$elemMatch": {"row_key": row.get("row_key"), "matched": True}}}, {"_id": 0, "id": 1})
    return (other or {}).get("id")
