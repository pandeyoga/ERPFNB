"""Baris mutasi bank yang jurnal penyesuaiannya DIAJUKAN dan menunggu diposting orang lain (SEC-2).

Dipakai Analisis AI (`ai_finance/recon.apply`) dan aturan rekonsiliasi (`rules.apply_rules`): jurnal di atas batas kecil
(`SMALL_POST_LIMIT_SEN` per jurnal, `SMALL_DAY_LIMIT_SEN` per orang per hari) tidak lagi dibukukan oleh orang yang menekan tombolnya, tetapi masuk pengajuan jurnal
(`_finance/journal_requests.py`). Baris sesinya ditandai `journal_request_id`:
- selama pengajuan itu hidup (`submitted`/`posting`) baris tidak bisa diajukan/dibukukan lagi;
- begitu orang lain memposting, baris dipasangkan ke jurnalnya (`match_posted`);
- ditolak/ditarik → baris bebas lagi. Yang menentukan selalu status pengajuannya, bukan tanda di baris, sehingga
  proses yang berhenti di tengah tidak menggantung baris (`sync` membereskan).
"""
from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator, Optional

from core.db import get_db
from core.exceptions import AuroraException, ConflictError, NotFoundError
from core.money import HALF_UP, cents_to_float, sum_cents, to_cents
from services._bank_recon.row_keys import assign_row_keys, release_rows
from utils.rupiah import rp

logger = logging.getLogger("aurora.bank_recon")
LINK_TYPE = "bank_recon_row"
SMALL_POST_LIMIT_SEN = 100_000 * 100     # Rp 100.000 per usulan: biaya admin/materai boleh langsung dibukukan
SMALL_DAY_LIMIT_SEN = 500_000 * 100      # Rp 500.000 per orang per hari: nominal besar yang dipecah kecil-kecil tetap diperiksa
OPEN = ("submitted", "posting")


def total_sen(lines: list[dict]) -> int:
    """Total debit usulan jurnal dalam sen (usulan disimpan rupiah — ADR-0012 §4)."""
    return sum_cents(to_cents(ln.get("dr") or 0, rounding=HALF_UP) for ln in lines or [])


class Allowance:
    """Jatah satu orang untuk membukukan jurnal rekonsiliasi kecil tanpa orang kedua. Dipakai berurutan:
    `take(total)` → "small" (langsung, jatah berkurang), "second" (harus diposting orang lain), atau "override" (seharusnya
    orang lain, tetapi pelaku memegang izin eksplisit `finance.sod.override` — wajib dicatat)."""

    def __init__(self, room: int, override: bool):
        self.room, self.override = room, override

    def take(self, total: int) -> str:
        if total <= min(SMALL_POST_LIMIT_SEN, self.room):
            self.room -= total
            return "small"
        return "override" if self.override else "second"


async def small_allowance(user: dict) -> Allowance:
    """Jatah hari ini (WIB): batas harian dikurangi jurnal rekonsiliasi yang sudah dibukukan langsung oleh orang ini."""
    from core.clock import business_day_bounds, today_str
    from services._approval.permissions import has_sod_override
    from services._finance.reads import direct_recon_total_sen
    spent = await direct_recon_total_sen(user["id"], since=business_day_bounds(today_str())[0])
    return Allowance(max(SMALL_DAY_LIMIT_SEN - spent, 0), await has_sod_override(user))


@asynccontextmanager
async def direct_slot(user: dict, total: int) -> AsyncIterator[str]:
    """Putusan `Allowance.take` untuk SATU jurnal; jurnalnya wajib dibukukan di dalam blok ini. Jatah dibaca ulang tiap
    jurnal di dalam kunci per orang: dua layar rekonsiliasi yang dibukukan bersamaan tidak lagi memakai sisa jatah yang
    sama (uji layar: Rp 999.880 langsung, padahal batasnya Rp 500.000). Jurnal di atas batas per jurnal tidak memakai
    jatah, jadi tanpa kunci."""
    from core.claims import short_lock
    from services._approval.permissions import has_sod_override
    if total > SMALL_POST_LIMIT_SEN:
        yield "override" if await has_sod_override(user) else "second"
        return
    async with short_lock(f"recon_direct:{user['id']}",
                          message="Jurnal rekonsiliasi Anda yang lain sedang dibukukan — coba lagi sebentar"):
        yield (await small_allowance(user)).take(total)


async def notify_submitted(session_id: str, submitted: list[dict], *, user: dict) -> None:
    """Satu pemberitahuan untuk semua jurnal yang diajukan dari satu tombol (bukan satu per baris)."""
    if not submitted:
        return
    from services._finance.journal_requests import notify_posters
    total = rp(cents_to_float(sum_cents(to_cents(x["total"]) for x in submitted)))
    await notify_posters(title="Jurnal rekonsiliasi bank menunggu posting", outlet_id=None, exclude={user["id"]},
                         body=f"{len(submitted)} jurnal · total {total}", source_type="bank_recon_session",
                         source_id=session_id)


async def submit_row(session: dict, row: dict, payload: dict, *, user: dict) -> dict:
    """Ajukan jurnal penyesuaian satu baris mutasi. Tanda di baris ditulis DULU (compare-and-set) supaya dua proses tidak
    mengajukan baris yang sama; pengajuan gagal (validasi) → tandanya dilepas."""
    from services._finance.journal_requests import submit_request
    db = get_db()
    rid, before = str(uuid.uuid4()), row.get("journal_request_id")
    got = await db.bank_recon_sessions.update_one(
        {"id": session["id"], "status": "pending", "deleted_at": None,
         "rows": {"$elemMatch": {"id": row["id"], "matched": {"$ne": True}, "journal_request_id": before}}},
        {"$set": {"rows.$.journal_request_id": rid}, "$inc": {"rev": 1}})
    if not got.modified_count:
        raise ConflictError("Baris mutasi baru saja dicocokkan/diajukan pengguna lain — muat ulang halaman",
                            code="RECON_SESSION_CHANGED")
    try:
        return await submit_request(payload, user=user, request_id=rid, notify=False,
                                    link={"type": LINK_TYPE, "session_id": session["id"], "row_id": row["id"]})
    except BaseException:
        await db.bank_recon_sessions.update_one(
            {"id": session["id"], "rows": {"$elemMatch": {"id": row["id"], "journal_request_id": rid}}},
            {"$set": {"rows.$.journal_request_id": None}, "$inc": {"rev": 1}})
        raise


async def _row(link: dict) -> tuple[Optional[dict], Optional[dict]]:
    from services._bank_recon.session import get_session
    try:
        session = await get_session(link["session_id"])
    except NotFoundError:
        return None, None
    return session, next((r for r in session.get("rows") or [] if r["id"] == link["row_id"]), None)


async def assert_open(link: dict, request_id: str) -> None:
    """Sebelum pengajuan diposting: baris mutasinya masih terbuka? Bila tidak, jurnal itu akan membukukan mutasi yang
    sudah tertangani (ganda) → 409 dengan jalan keluar: tolak pengajuannya."""
    session, row = await _row(link)
    if not session or not row or row.get("journal_request_id") != request_id:
        raise ConflictError("Baris mutasi bank untuk pengajuan ini sudah tidak ada atau sudah diajukan ulang — tolak "
                            "pengajuan ini", code="RECON_ROW_USED")
    if session.get("status") != "pending":
        raise ConflictError("Sesi rekonsiliasi bank untuk pengajuan ini sudah diselesaikan — buka kembali sesinya dulu, "
                            "atau tolak pengajuan ini", code="RECON_ROW_USED")
    if row.get("matched"):
        raise ConflictError(f"Baris mutasi ini sudah dicocokkan ke {row.get('match_target_doc_no') or 'transaksi lain'} — "
                            "tolak pengajuan ini supaya tidak tercatat dua kali", code="RECON_ROW_USED")


async def match_posted(link: dict, je: dict, *, user: dict) -> Optional[str]:
    """Pasangkan baris mutasi ke jurnal yang baru diposting. → pesan bila gagal (jurnalnya sah, jadi galat pencocokan
    dilaporkan ke pemosting, bukan membatalkan posting)."""
    from services._bank_recon.session import set_manual_match
    for last in (False, True):     # sekali ulang: sesi bisa berubah (rev) tepat saat baris dipasangkan
        try:
            await set_manual_match(link["session_id"], link["row_id"], "journal_entry", je["id"], user=user)
            return None
        except AuroraException as e:
            if last:
                logger.warning("pengajuan rekon %s diposting tetapi baris %s tidak tercocokkan: %s", je.get("doc_no"),
                               link["row_id"], e)
                return (f"Jurnal {je.get('doc_no')} sudah diposting, tetapi baris mutasinya belum tercocokkan ({e}). "
                        "Cocokkan manual di Rekonsiliasi Bank.")
    return None


async def release(link: dict, request_id: str) -> None:
    """Pengajuan ditolak/ditarik: baris & klaim baris fisiknya dilepas supaya bisa diusulkan lagi (juga di sesi lain)."""
    session, row = await _row(link)
    if not session or not row or row.get("journal_request_id") != request_id:
        return
    await get_db().bank_recon_sessions.update_one(
        {"id": session["id"], "rows": {"$elemMatch": {"id": row["id"], "journal_request_id": request_id}}},
        {"$set": {"rows.$.journal_request_id": None}, "$inc": {"rev": 1}})
    if not row.get("matched"):
        assign_row_keys(session.get("bank_account_id"), session.get("rows") or [])
        await release_rows(session["id"], row_keys=[row["row_key"]])


async def sync(session: dict, *, user: dict) -> dict[str, str]:
    """{row_id: id pengajuan} untuk baris yang jurnalnya masih menunggu orang lain. Pengajuan yang sudah diposting tetapi
    barisnya belum terpasang (proses berhenti di tengah; diselesaikan penyapu klaim) dipasangkan di sini."""
    from services._finance.journal_requests import request_states
    marked = {r["id"]: r["journal_request_id"] for r in session.get("rows") or []
              if r.get("journal_request_id") and not r.get("matched")}
    if not marked:
        return {}
    states = await request_states(list(marked.values()))
    waiting: dict[str, str] = {}
    for row_id, rid in marked.items():
        st = states.get(rid) or {}
        if st.get("status") in OPEN:
            waiting[row_id] = rid
        elif st.get("journal_entry_id"):
            await match_posted({"session_id": session["id"], "row_id": row_id},
                               {"id": st["journal_entry_id"], "doc_no": st.get("journal_doc_no")}, user=user)
    return waiting
