"""Bank recon shared constants and helpers."""
import logging
from core.clock import now_iso

logger = logging.getLogger("aurora.bank_recon")

DEFAULT_DATE_TOL_DAYS = 3
DEFAULT_AMOUNT_TOL = 1000  # Rp 1.000


def _now() -> str:
    # P2-1 (L-37): dulu datetime.now() naif (jam server) — ditulis ke journal_entries/payment_requests.reconciled_at &
    # updated_at bercampur dengan stempel UTC ber-offset; sekarang stempel kanonik core.clock.
    return now_iso()
