"""Samaran PII bawaan untuk daftar & ekspor (P1-11 / S-20, keputusan pemilik KP-05). Dasar: UU 27/2022 (PDP) Pasal 16
ayat (2) huruf a & e (pemrosesan terbatas & melindungi keamanan data) — naskah resmi; cakupan field & siapa yang boleh
melihat tanpa samaran = keputusan pemilik, tafsirannya perlu dikonfirmasi konsultan. Persetujuan & hapus data subjek:
`services/consent_service.py` (KP-23).

Aturan: data pribadi (telepon, email, NIK/KTP, NPWP, nomor rekening, alamat, BPJS, tanggal lahir) DISAMARKAN di daftar
dan ekspor yang terbuka untuk peran umum. Tampil utuh hanya untuk pengguna `*` atau pemegang `admin.pii.read` (atau izin
domain yang memang butuh, mis. HR untuk data karyawan — ditentukan pemanggil lewat `extra_perms`).
Pola nama field & teks memakai `services.ai.privacy` (satu definisi PII untuk AI dan non-AI).
"""
from __future__ import annotations

from typing import Any, Iterable

PII_READ_PERM = "admin.pii.read"


def can_read_pii(user: dict | None, extra_perms: Iterable[str] = ()) -> bool:
    perms = set((user or {}).get("permissions") or [])
    return "*" in perms or PII_READ_PERM in perms or any(p in perms for p in extra_perms)


def _mask_one(v: Any) -> Any:
    from services.ai import privacy
    if v in (None, ""):
        return v
    if isinstance(v, str):
        masked = privacy.mask_text(v)
        return masked if masked != v else privacy._mask_value(v)
    return privacy._mask_value(v)


def mask_fields(doc: dict, fields: Iterable[str]) -> dict:
    """Salinan `doc` dengan field tertentu disamarkan (format tetap dikenali: 0812****34, a***@***)."""
    out = dict(doc)
    for f in fields:
        if f in out and not isinstance(out[f], (dict, list, bool)):
            out[f] = _mask_one(out[f])
    return out


def mask_pii(doc: Any) -> Any:
    """Samarkan semua field PII (berdasarkan nama field + pola teks) — rekursif."""
    from services.ai import privacy
    return privacy.mask(doc)


def for_user(doc: Any, user: dict | None, extra_perms: Iterable[str] = ()) -> Any:
    """`doc` apa adanya untuk pengguna berhak; tersamar untuk lainnya."""
    return doc if can_read_pii(user, extra_perms) else mask_pii(doc)
