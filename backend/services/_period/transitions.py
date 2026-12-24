"""Period status transitions: close, lock, reopen.

L-31 / P1-12 (audit data 2026-12-12) — kunci periode tanpa celah:
- tutup/kunci BERURUTAN: bulan N hanya bisa ditutup bila bulan N-1 sudah tertutup/terkunci (kecuali N periode pertama)
  dan tidak ada periode lebih lama yang masih `open`;
- buka kembali hanya periode tertutup TERBARU (izin `finance.period.unlock` di router + jejak audit), sehingga periode
  tertutup selalu membentuk awalan tanpa lubang;
- M-504: periode kosong sebelum pembukuan dimulai (`_books_start`; sisa versi lama yang menyimpan 12 periode tiap kali
  sebuah tahun dilihat/diketik, termasuk 0002 & 0202) tidak ikut urutan; saat bulan sesudahnya ditutup ikut tertutup;
- transisi status atomik (`core.claims.claim_transition`): dua permintaan bersamaan tidak sama-sama menang.

L-44 / A1-17 (P2-5): setiap close — dan kunci langsung dari `open` (dulu melewati settlement sama sekali) — menghitung
ulang settlement PPN periode; settlement lama yang basi setelah periode dibuka ulang dibalik & diganti versi baru
(`tax_settlement.generate_tax_settlement_je`), tidak dipakai diam-diam.
"""
from __future__ import annotations

from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition
from core.db import get_db, serialize
from core.exceptions import ConflictError, ValidationError
from models.money_in import YEAR_MIN
from services._period._common import (
    CLOSED_STATUSES, _now, assert_period, gap_reason, latest_closed_period, logger, next_period,
)
from services._period.crud import get_period, register_period
from services._period.checks import closing_checks
from services._period.tax_settlement import generate_tax_settlement_je


_FIRST_YEAR = f"{YEAR_MIN:04d}-01"


async def _books_start(db) -> Optional[str]:
    """Bulan pertama pembukuan: jurnal tertua, atau periode tertua yang benar-benar pernah ditutup/dibuat orang.

    Dokumen `auto_created` yang masih `open` tanpa jurnal dan `gap_closed` tidak dihitung: tidak pernah dipakai."""
    je = await db.journal_entries.find_one({"deleted_at": None, "period": {"$gte": _FIRST_YEAR}}, {"_id": 0, "period": 1},
                                           sort=[("period", 1)])
    used = await db.accounting_periods.find_one(
        {"period": {"$gte": _FIRST_YEAR}, "$or": [{"auto_created": {"$ne": True}},
                                                  {"status": {"$in": list(CLOSED_STATUSES)}, "gap_closed": {"$ne": True}}]},
        {"_id": 0, "period": 1}, sort=[("period", 1)])
    return min((d["period"] for d in (je, used) if d), default=None)


async def _close_empty_before(period: str) -> None:
    """Sesudah `period` tertutup: bulan kosong yang lebih lama ikut tertutup, supaya tidak ada celah `open` (L-31).

    `_assert_close_order` sudah memastikan yang masih `open` di sini hanya bulan sebelum pembukuan dimulai."""
    now = _now()
    await get_db().accounting_periods.update_many(
        {"period": {"$lt": period}, "status": "open"},
        {"$set": {"status": "closed", "gap_closed": True, "closed_at": now, "closed_by": "system", "updated_at": now,
                  "close_reason": gap_reason(period)}})


async def _assert_close_order(period: str, action: str) -> None:
    """Tutup/kunci berurutan: semua bulan sejak pembukuan dimulai sampai sebelum `period` sudah tertutup."""
    db = get_db()
    start = await _books_start(db)
    if not start or start >= period:
        return  # periode pertama yang pernah dipakai
    older_open = await db.accounting_periods.find_one({"period": {"$gte": start, "$lt": period}, "status": "open"},
                                                       sort=[("period", 1)])
    last = await latest_closed_period(db)
    first = next_period(last) if last and last >= start else start     # bulan tertua yang belum pernah ditutup
    if older_open:
        first = min(first, older_open["period"])
    if first < period:
        raise ValidationError(f"Periode {first} belum ditutup — {action} periode itu dulu (berurutan, tanpa celah)",
                              code="CLOSING_ORDER")


async def _transition(period: str, *, to_status: str, user: dict, reason: Optional[str] = None,
                      allowed_from: tuple[str, ...]) -> dict:
    p = await register_period(period)     # periode belum terdaftar dibuat dengan status implisit (L-31)
    cur = p.get("status", "open")
    if cur == to_status:
        raise ConflictError(f"Period {period} sudah {to_status}")
    if cur not in allowed_from:
        raise ValidationError(
            f"Tidak dapat ke '{to_status}' dari status '{cur}' (dibolehkan: {','.join(allowed_from)})"
        )
    update: dict = {}
    if to_status == "closed":
        update["closed_at"] = _now()
        update["closed_by"] = user["id"]
        if reason:
            update["close_reason"] = reason
    if to_status == "locked":
        update["locked_at"] = _now()
        update["locked_by"] = user["id"]
        if reason:
            update["lock_reason"] = reason
    if to_status == "open":
        update["reopened_at"] = _now()
        update["reopened_by"] = user["id"]
        update["reopen_reason"] = reason or ""
        update["closed_at"] = None
        update["locked_at"] = None
    # Atomik: hanya menang bila status masih `cur` (klik ganda / dua pengguna → satu 409)
    after = await claim_transition("accounting_periods", p["id"], cur, to_status, set_fields=update,
                                   message=f"Status periode {period} sudah berubah — muat ulang lalu coba lagi")
    await audit_log(
        user_id=user["id"], entity_type="accounting_period",
        entity_id=p["id"], action=f"transition_{to_status}",
        before=p, after=serialize(after), reason=reason,
    )
    return serialize(after)


async def close_period(period: str, *, user: dict, reason: Optional[str] = None) -> dict:
    """Set status to 'closed'. Auto-generates tax settlement JE."""
    assert_period(period)
    cur = (await get_period(period)).get("status", "open")
    if cur != "open":
        raise ConflictError(f"Period {period} sudah {cur}")
    res = await closing_checks(period)
    if res["summary"]["blockers"]:
        failures = [c for c in res["checks"] if c["status"] == "fail" and c.get("blocker")]
        names = ", ".join(c["label"] for c in failures)
        raise ValidationError(f"Tidak dapat close: blocker check gagal — {names}", code="CLOSING_BLOCKED")
    # CTL-08 / L-31: periods must close in order (before any side effect); tax settlement failure aborts the close
    await _assert_close_order(period, "tutup")
    settlement_je = await generate_tax_settlement_je(period, user=user)
    if settlement_je:
        logger.info(f"Tax settlement JE for {period}: {settlement_je.get('doc_no')}")
    done = await _transition(period, to_status="closed", user=user, reason=reason, allowed_from=("open",))
    await _close_empty_before(period)
    return done


async def lock_period(period: str, *, user: dict, reason: Optional[str] = None) -> dict:
    """Set status to 'locked'. Allowed from: open or closed (dari open: berurutan seperti tutup)."""
    assert_period(period)
    res = await closing_checks(period)
    if res["summary"]["blockers"]:
        failures = [c for c in res["checks"] if c["status"] == "fail" and c.get("blocker")]
        names = ", ".join(c["label"] for c in failures)
        raise ValidationError(f"Tidak dapat lock: blocker check gagal — {names}", code="LOCKING_BLOCKED")
    was_open = (await get_period(period)).get("status", "open") == "open"
    if was_open:
        await _assert_close_order(period, "kunci")
        # L-44: kunci langsung dari open juga menutup buku pajak periode — settlement dihitung (ulang) dulu
        await generate_tax_settlement_je(period, user=user)
    done = await _transition(period, to_status="locked", user=user, reason=reason, allowed_from=("open", "closed"))
    if was_open:
        await _close_empty_before(period)
    return done


async def reopen_period(period: str, *, user: dict, reason: str) -> dict:
    """Reopen a closed/locked period. Reason mandatory; hanya periode tertutup TERBARU (L-31)."""
    if not reason or not reason.strip():
        raise ValidationError("Alasan reopen wajib")
    assert_period(period)
    last = await latest_closed_period(get_db())
    if last and period < last:
        raise ValidationError(
            f"Hanya periode tertutup terakhir ({last}) yang bisa dibuka kembali — buka berurutan dari yang terbaru",
            code="REOPEN_ORDER")
    return await _transition(period, to_status="open", user=user, reason=reason.strip(), allowed_from=("closed", "locked"))
