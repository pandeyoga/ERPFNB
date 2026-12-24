"""Shared helpers for period_service subpackage."""
import logging
from typing import Optional

from core.db import get_db
from core.clock import now_iso as _now, today_local
from core.exceptions import ValidationError
from models.money_in import YEAR_MIN

logger = logging.getLogger("aurora.period")

# Status yang menolak posting. "locked" = kunci keras (lebih kuat dari "closed").
CLOSED_STATUSES = ("closed", "locked")


def _valid_period(period: str) -> bool:
    try:
        y, m = period.split("-")
        return len(y) == 4 and y.isdigit() and len(m) == 2 and 1 <= int(m) <= 12
    except Exception:  # noqa: BLE001
        return False


def assert_period(period: str) -> None:
    """Periode `YYYY-MM` dengan tahun wajar (M-504: angka yang baru setengah diketik, mis. 0202, bukan periode)."""
    if not _valid_period(period):
        raise ValidationError("period harus YYYY-MM")
    assert_year(int(period[:4]))


def assert_year(year: int) -> None:
    last = today_local().year + 1
    if not YEAR_MIN <= year <= last:
        raise ValidationError(f"Tahun {year} di luar rentang — pilih antara {YEAR_MIN} dan {last}", field="year",
                              code="PERIOD_INVALID")


def next_period(period: str) -> str:
    """Periode sesudahnya (`2026-12` → `2027-01`)."""
    y, m = int(period[:4]), int(period[5:7])
    return f"{y + (m == 12):04d}-{m % 12 + 1:02d}"


async def latest_closed_period(db=None) -> Optional[str]:
    """Periode tertutup/terkunci TERBARU (string `YYYY-MM`), None bila belum ada yang ditutup."""
    doc = await (db if db is not None else get_db()).accounting_periods.find_one(
        {"status": {"$in": list(CLOSED_STATUSES)}}, {"_id": 0, "period": 1}, sort=[("period", -1)])
    return doc["period"] if doc else None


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


async def first_unclosed_before(period: str) -> Optional[str]:
    """Bulan tertua yang harus ditutup lebih dulu sebelum `period` (None = urutan sudah beres)."""
    db = get_db()
    start = await _books_start(db)
    if not start or start >= period:
        return None                       # periode pertama yang pernah dipakai
    older_open = await db.accounting_periods.find_one({"period": {"$gte": start, "$lt": period}, "status": "open"},
                                                       {"_id": 0, "period": 1}, sort=[("period", 1)])
    last = await latest_closed_period(db)
    first = next_period(last) if last and last >= start else start     # bulan tertua yang belum pernah ditutup
    if older_open:
        first = min(first, older_open["period"])
    return first if first < period else None


async def implicit_status(period: str, db=None) -> tuple[str, Optional[str]]:
    """Status periode yang BELUM terdaftar → (status, periode tertutup terakhir).

    L-31 / R4-23 / E-18 (kunci periode tanpa celah): periode yang lebih lama dari periode tertutup terakhir dianggap
    `closed` — dulu dibuat `open` otomatis sehingga jurnal bisa masuk ke bulan lama yang sudah dilaporkan (mis. tahun
    yang belum pernah dibuka di layar Periode). Periode sesudahnya `open` seperti biasa.
    """
    last = await latest_closed_period(db)
    return status_below(period, last), last


def status_below(period: str, last_closed: Optional[str]) -> str:
    """Status implisit periode belum terdaftar bila periode tertutup terakhir = `last_closed` (lihat implicit_status)."""
    return "closed" if last_closed and period < last_closed else "open"


def gap_reason(last_closed: Optional[str]) -> str:
    return (f"Periode belum terdaftar dan lebih lama dari periode tertutup terakhir ({last_closed}) — "
            "dianggap tertutup (kunci periode tanpa celah, L-31). Bukukan koreksi di periode berjalan.")


def new_period_doc(period: str, status: str, last_closed: Optional[str] = None) -> dict:
    """Dokumen periode yang dibuat otomatis (posting pertama / tutup buku) dengan status `implicit_status`."""
    import uuid
    now = _now()
    doc = {
        "id": str(uuid.uuid4()), "period": period, "fiscal_year": int(period[:4]), "status": status,
        "auto_created": True, "created_at": now, "updated_at": now,
    }
    if status == "closed":
        doc.update({"closed_at": now, "closed_by": "system", "close_reason": gap_reason(last_closed),
                    "gap_closed": True})
    return doc
