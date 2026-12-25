"""Skema daftar-putih untuk form PUBLIK tanpa login (P0-14, audit data 2026-12-12).

Temuan S-06 / R3-04 / E-26 (reservasi), R3-14 (lamaran kerja), R3-11 (analytics CMS): endpoint publik menerima
`payload: dict` utuh → mass assignment (DP "paid" + nominal, member_id, brand_id, source, status) dan operator Mongo
(`{"$ne": null}`) yang ikut tersimpan / dipakai di filter.

Aturan semua model di sini:
- Hanya field daftar-putih yang diteruskan; field lain DIABAIKAN (`extra="ignore"`) — halaman publik lama masih
  mengirim `deposit_status: "none"`/`source`, jadi diabaikan lebih aman daripada memutus form. Nilai field internal
  (DP, member, brand, source, status) ditetapkan server.
- Tipe ketat (`StrictStr`/int + pola/panjang): objek/array (termasuk operator `$...`) → 422.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Optional, Union

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StrictStr, field_validator

_EMAIL_RX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _optional_email(v: Optional[str]) -> Optional[str]:
    if not v:
        return None
    if not _EMAIL_RX.match(v):
        raise ValueError("Format email tidak valid")
    return v.lower()


class _PublicIn(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class PublicSpecialRequestsIn(_PublicIn):
    type: Optional[StrictStr] = Field(None, max_length=40)
    notes: Optional[StrictStr] = Field(None, max_length=1000)


class PublicReservationIn(_PublicIn):
    """Form reservasi website (`frontend/src/pages/public/Reservation.jsx`)."""
    outlet_id: StrictStr = Field(min_length=1, max_length=64)
    reservation_date: StrictStr = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    reservation_time: StrictStr = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    pax: int = Field(ge=1, le=500)
    customer_name: StrictStr = Field(min_length=1, max_length=120)
    customer_phone: StrictStr = Field(min_length=1, max_length=40)      # isi: `_reservation._common.require_guest_phone`
    customer_email: Optional[StrictStr] = Field(None, max_length=200)
    area_preference: Optional[StrictStr] = Field(None, max_length=80)
    table_preference: Optional[StrictStr] = Field(None, max_length=80)
    special_requests: Optional[Union[PublicSpecialRequestsIn, StrictStr]] = None
    notes: Optional[StrictStr] = Field(None, max_length=1000)

    @field_validator("reservation_date")
    @classmethod
    def _real_date(cls, v: str) -> str:
        date.fromisoformat(v)          # ValueError → 422
        return v

    @field_validator("customer_email")
    @classmethod
    def _email(cls, v: Optional[str]) -> Optional[str]:
        return _optional_email(v)

    def to_payload(self) -> dict:
        """Dict untuk `_reservation.create_reservation(..., trusted=False)`; `special_requests` teks → {type, notes}."""
        data = self.model_dump()
        sr = data.get("special_requests")
        if isinstance(sr, str):
            data["special_requests"] = {"type": "other", "notes": sr[:1000]} if sr else None
        return data


PUBLIC_RESERVATION_FIELDS = frozenset(PublicReservationIn.model_fields)


class PublicJobApplicationIn(_PublicIn):
    """Form lamaran halaman Karier (`frontend/src/pages/public/Careers.jsx`). `cv_url`/`status` dari publik diabaikan."""
    job_id: Optional[StrictStr] = Field(None, max_length=64)
    name: StrictStr = Field(min_length=1, max_length=120)
    email: EmailStr
    phone: Optional[StrictStr] = Field(None, max_length=32)
    message: Optional[StrictStr] = Field(None, max_length=5000)


def _plain(text: str) -> str:
    """Teks polos: tag HTML & karakter kendali dibuang (baris baru tetap). "harga < 50rb" bukan tag, jadi utuh."""
    text = re.sub(r"</?[a-zA-Z!][^>]*>", "", text)
    return "".join(c for c in text if c == "\n" or c.isprintable()).strip()


class PublicContactIn(_PublicIn):
    """Formulir kontak situs (`frontend/src/pages/public/Contact.jsx`, M-309)."""
    name: StrictStr = Field(min_length=1, max_length=120)
    email: Optional[StrictStr] = Field(None, max_length=200)
    phone: Optional[StrictStr] = Field(None, max_length=40)              # isi: `customer_service.require_phone`
    outlet_id: Optional[StrictStr] = Field(None, max_length=64)          # kosong = pesan umum
    subject: StrictStr = Field(min_length=1, max_length=150)
    message: StrictStr = Field(min_length=1, max_length=3000)
    fax: Optional[StrictStr] = Field(None, max_length=200)               # isian jebakan robot, tersembunyi di layar

    @field_validator("name", "subject", "message")
    @classmethod
    def _text(cls, v: str) -> str:
        v = _plain(v)
        if not v:
            raise ValueError("Tulis dengan teks biasa, tanpa kode HTML")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v: Optional[str]) -> Optional[str]:
        return _optional_email(v)


class PublicPageViewIn(_PublicIn):
    """Pelacakan tampilan halaman publik (analytics CMS)."""
    content_type: StrictStr = Field("unknown", min_length=1, max_length=40)
    content_id: StrictStr = Field("unknown", min_length=1, max_length=120)

    @field_validator("content_id", mode="before")
    @classmethod
    def _id_as_text(cls, v):
        if isinstance(v, int) and not isinstance(v, bool):
            return str(v)
        return v
