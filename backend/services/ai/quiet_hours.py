"""Jam tenang notifikasi Asisten AI / Monitor & Otomasi (rencana §6.9 & §11 "prioritas, ringkasan, jam tenang").

- Jendela waktu dalam zona bisnis (WIB, `core.clock`), boleh melewati tengah malam (21:00–07:00).
- Kebijakan umum: `ai_policy.quiet_hours` {enabled, start, end} — bawaan MATI (admin AI menyalakan di Pengaturan AI).
- Per pengguna: `ai_user_prefs.quiet_hours` {mode: ikut | mati | atur, start, end} lewat `services/ai/prefs.py`
  (ikut = mengikuti kebijakan umum; mati = selalu kirim; atur = jendela sendiri).
- Yang ditunda: hasil otomasi berprioritas normal (`services/ai/notify.py`) → dikirim saat jendela berakhir.
  Otomasi berprioritas **kritis** dan alarm sistem (anggaran 100%, keamanan) tidak pernah ditunda.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Optional

from core.clock import TZ, UTC, now_utc
from core.exceptions import ValidationError

HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
USER_MODES = ("ikut", "mati", "atur")


def _hhmm(v: Any, field: str) -> str:
    s = str(v or "").strip()
    if len(s) == 4 and s[1] == ":":
        s = "0" + s
    if not HHMM.match(s):
        raise ValidationError("Format jam HH:MM (00:00–23:59)", field=field)
    return s


def normalize(v: Any, *, base: Optional[dict] = None, field: str = "quiet_hours") -> dict:
    """Kebijakan umum {enabled, start, end}; field yang tidak dikirim mengikuti `base`. Awal = akhir ditolak."""
    from services.ai.client import DEFAULT_QUIET_HOURS
    cur = {**DEFAULT_QUIET_HOURS, **(base or {})}
    v = dict(v or {})
    out = {"enabled": bool(v["enabled"]) if v.get("enabled") is not None else bool(cur.get("enabled")),
           "start": _hhmm(v.get("start") or cur["start"], f"{field}.start"),
           "end": _hhmm(v.get("end") or cur["end"], f"{field}.end")}
    if out["start"] == out["end"]:
        raise ValidationError("Jam mulai dan jam selesai jam tenang tidak boleh sama", field=f"{field}.end")
    return out


def normalize_user(v: Any, *, base: Optional[dict] = None) -> dict:
    """Preferensi pengguna {mode, start, end} (start/end dipakai bila mode = atur)."""
    cur = {"mode": "ikut", "start": "21:00", "end": "07:00", **(base or {})}
    v = dict(v or {})
    mode = v.get("mode") or cur["mode"]
    if mode not in USER_MODES:
        raise ValidationError("mode harus ikut | mati | atur", field="quiet_hours.mode")
    out = {"mode": mode, "start": _hhmm(v.get("start") or cur["start"], "quiet_hours.start"),
           "end": _hhmm(v.get("end") or cur["end"], "quiet_hours.end")}
    if mode == "atur" and out["start"] == out["end"]:
        raise ValidationError("Jam mulai dan jam selesai jam tenang tidak boleh sama", field="quiet_hours.end")
    return out


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def in_window(local: datetime, start: str, end: str) -> bool:
    """`local` (zona bisnis) berada di jendela [start, end)? Jendela boleh melewati tengah malam."""
    t, s, e = local.hour * 60 + local.minute, _minutes(start), _minutes(end)
    return s <= t < e if s < e else (t >= s or t < e)


def window_end(local: datetime, start: str, end: str) -> datetime:
    """Akhir jendela yang sedang berjalan (zona bisnis) — dipanggil hanya bila `in_window` benar."""
    e = _minutes(end)
    cand = local.replace(hour=e // 60, minute=e % 60, second=0, microsecond=0)
    if cand <= local:
        cand += timedelta(days=1)
    return cand


async def window_for(user_id: Optional[str]) -> Optional[dict]:
    """Jendela jam tenang yang berlaku untuk pengguna: {start, end, sumber: pengguna|umum}, atau None (tanpa jam tenang)."""
    from services.ai import client as ai_client, prefs
    pref = await prefs.quiet_hours_pref(user_id) if user_id else None
    if pref and pref.get("mode") == "mati":
        return None
    if pref and pref.get("mode") == "atur":
        return {"start": pref["start"], "end": pref["end"], "sumber": "pengguna"}
    g = (await ai_client.get_policy()).get("quiet_hours") or {}
    if g.get("enabled") and g.get("start") and g.get("end") and g["start"] != g["end"]:
        return {"start": g["start"], "end": g["end"], "sumber": "umum"}
    return None


async def defer_until(user_id: Optional[str], now: Optional[datetime] = None) -> Optional[datetime]:
    """Instan UTC akhir jam tenang bila `now` (bawaan sekarang) jatuh di jam tenang pengguna; None = kirim sekarang."""
    w = await window_for(user_id)
    if not w:
        return None
    local = (now or now_utc()).astimezone(TZ)
    if not in_window(local, w["start"], w["end"]):
        return None
    return window_end(local, w["start"], w["end"]).astimezone(UTC)
