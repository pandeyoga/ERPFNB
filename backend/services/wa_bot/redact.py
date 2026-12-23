"""PIN persetujuan & kode tautan tidak pernah tersimpan/tercatat polos (log `wa_messages`, percakapan agen).

Dulu pesan masuk dicatat apa adanya: "PIN 135790" bisa dibaca siapa pun yang membuka log pesan/backup, dan PIN dengan
penulisan lain ("PIN: 135790", "pin saya 135790") malah diteruskan ke agen sehingga tersimpan di percakapan."""
from __future__ import annotations

import re
from typing import Optional

from core.db import get_db

MASK = "••••••"
PIN_CMD = re.compile(r"^\s*pin\s*[:=]?\s*(\d{4,8})\s*$", re.I)
LINK_CMD = re.compile(r"^\s*(link|hubungkan|tautkan)\s+([A-Za-z0-9]{4,16})\s*$", re.I)
BARE_PIN = re.compile(r"^\s*(\d{6})\s*$")
# "pin saya 135790", "SETUJUI 1 pin 13 57 90" — PIN selalu 6 digit; kata lain berawalan pin (pinjaman, pindah) tidak kena
_PIN_IN_TEXT = re.compile(r"(\bpin(?![a-z])[^\d\n]{0,25})\d(?:[ \-]?\d){5}(?!\d)", re.I)


def redact(text: Optional[str]) -> str:
    """Teks aman untuk disimpan/diteruskan: PIN dan kode tautan disamarkan, sisanya apa adanya."""
    t = text or ""
    if PIN_CMD.match(t):
        return f"PIN {MASK}"
    m = LINK_CMD.match(t)
    if m:                                                  # awalan perintah dipertahankan (hitungan percobaan LINK)
        return f"{m.group(1)} {MASK}"
    return _PIN_IN_TEXT.sub(lambda x: x.group(1) + MASK, t)


def redact_log(text: Optional[str]) -> str:
    """Seperti `redact`, ditambah pesan yang isinya hanya 6 digit (kemungkinan besar PIN) — khusus log pesan."""
    return MASK if BARE_PIN.match(text or "") else redact(text)


async def migrate_plaintext_pins() -> dict:
    """Migrasi sekali jalan: samarkan PIN/kode tautan yang terlanjur tersimpan di log pesan & percakapan WhatsApp."""
    from services.ai import privacy
    db = get_db()
    n = 0
    async for row in db.wa_messages.find({"text": {"$regex": r"\d{4,}|\d[ \-]\d|^\s*(link|hubungkan|tautkan)\s", "$options": "i"}},
                                         {"_id": 1, "text": 1, "direction": 1}):
        clean = redact_log(row["text"]) if row.get("direction") == "in" else redact(row["text"])
        if clean != row["text"]:
            await db.wa_messages.update_one({"_id": row["_id"]}, {"$set": {"text": clean}})
            n += 1
    return {"pesan": n, "percakapan": await privacy.scrub_sessions("whatsapp", redact)}
