"""Bank recon shared constants and helpers."""
import logging
from core.clock import now_iso as _now  # noqa: F401 — re-ekspor untuk modul paket ini

logger = logging.getLogger("aurora.bank_recon")

DEFAULT_DATE_TOL_DAYS = 3
DEFAULT_AMOUNT_TOL = 1000  # Rp 1.000
