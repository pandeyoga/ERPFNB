"""Batas per nomor HP (atau email) untuk formulir situs tanpa login, dari jaringan mana pun (S6).

Kuota per jaringan (`core/middleware.py`) dipakai bersama tamu di satu Wi-Fi, jadi tidak bisa terlalu ketat. Batas ini yang
menahan satu nomor dibanjiri pesan atau dicoba berulang dari banyak jaringan. Hitungannya sama untuk nomor yang terdaftar
maupun tidak, jadi jawabannya tidak memberi tahu siapa yang menjadi member.
"""
import hashlib
import re

from core.exceptions import TooManyRequestsError, wait_label
from core.rate_limiter import limiter
from services.customer_service import phone_key


async def take(form: str, contact: str) -> None:
    """Pakai satu jatah formulir `form` untuk kontak ini; habis → 429."""
    who = contact.strip().lower() if "@" in contact else re.sub(r"^620+", "62", phone_key(contact) or "")      # +62 (0)812… = 0812…
    if not who:
        return
    d = await limiter.check("public_contact", f"{form}:{hashlib.sha256(who.encode()).hexdigest()[:24]}")
    if not d.allowed:
        raise TooManyRequestsError(f"Terlalu banyak kiriman dengan {'email' if '@' in who else 'nomor'} ini. "
                                   f"Coba lagi dalam {wait_label(d.retry_after_sec)}, atau hubungi toko.")
