"""Shared helpers for period_service subpackage."""
import logging
from datetime import datetime, timezone
from typing import Optional

from core.db import get_db

logger = logging.getLogger("aurora.period")

# Status yang menolak posting. "locked" = kunci keras (lebih kuat dari "closed").
CLOSED_STATUSES = ("closed", "locked")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _valid_period(period: str) -> bool:
    try:
        y, m = period.split("-")
        return len(y) == 4 and y.isdigit() and len(m) == 2 and 1 <= int(m) <= 12
    except Exception:  # noqa: BLE001
        return False


def prev_period(period: str) -> str:
    """Periode sebelumnya (`2027-01` → `2026-12`)."""
    y, m = int(period[:4]), int(period[5:7])
    return f"{y - (m == 1):04d}-{(m - 2) % 12 + 1:02d}"


async def latest_closed_period(db=None) -> Optional[str]:
    """Periode tertutup/terkunci TERBARU (string `YYYY-MM`), None bila belum ada yang ditutup."""
    doc = await (db if db is not None else get_db()).accounting_periods.find_one(
        {"status": {"$in": list(CLOSED_STATUSES)}}, {"_id": 0, "period": 1}, sort=[("period", -1)])
    return doc["period"] if doc else None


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
    """Dokumen periode yang dibuat otomatis (layar Periode / posting pertama) dengan status `implicit_status`."""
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
