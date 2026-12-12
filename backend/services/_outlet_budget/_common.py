"""Shared imports + tiny helpers for outlet_budget package."""
from datetime import datetime, date, timezone

from core.audit import log as audit_log  # noqa: F401
from core.clock import today_local
from core.db import get_db, serialize  # noqa: F401
from core.exceptions import NotFoundError, ValidationError  # noqa: F401
from models.outlet_budget import BUCKETS  # noqa: F401


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today() -> date:
    """L-37: tanggal bisnis WIB (anggaran bulan berjalan), bukan tanggal UTC (00:00–07:00 WIB = kemarin)."""
    return today_local()
