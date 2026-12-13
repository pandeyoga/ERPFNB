"""Body route reservasi staf — G9 / P3 (S-21, L-18, L-37, L-39).

Dulu `payload: dict` mentah. Pemanggil: `portals/outlet/ReservationForm.jsx` (buat & ubah: seluruh isi form, termasuk
field DP & status DP saat ini yang dikunci), `ReservationListPkg` / `CRMHub` (status), `RescheduleDialog`
(jadwal ulang), petunjuk agen AI (`special_requests` teks). Aturan DP (status awal, nominal > 0, DP lunas tidak
diubah lewat form) tetap di `services/_reservation` (P1-5); model hanya menjaga tipe/format di batas.
Form publik tanpa login memakai `models/public_forms.PublicReservationIn` (P0-14).
"""
from typing import Annotated, Literal, Optional, Union

from pydantic import Field, StringConstraints

from models.money_in import (BodyIn, Code, Deadline, DpMethod, Id, IsoDate, Money, OptDate, ReqId, Short, Text,
                             _choice)
from models.reservation import DEPOSIT_STATUSES, RESERVATION_STATUSES

# Status DP yang bisa terbaca form (termasuk status antara klaim `_reservation/deposit._transition`) — form mengirim
# ulang status saat ini; perubahan yang tidak sah ditolak service.
DEPOSIT_STATUS_ANY = tuple(DEPOSIT_STATUSES) + ("receiving", "applying", "refunding", "forfeiting")

DepositStatusAny = _choice(*DEPOSIT_STATUS_ANY)
NotifyChannel = _choice("whatsapp", "email", "sms")
Time = Annotated[str, StringConstraints(strict=True, strip_whitespace=True,
                                        pattern=r"^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$")]
Pax = Annotated[int, Field(strict=True, ge=1, le=500)]


class SpecialRequestsIn(BodyIn):
    type: Optional[Short] = None                 # anniversary | birthday | dietary | other
    notes: Optional[Text] = None


class _ReservationFieldsIn(BodyIn):
    outlet_id: Optional[Id] = None
    brand_id: Optional[Id] = None
    reservation_date: OptDate = None
    reservation_time: Optional[Time] = None
    pax: Optional[Pax] = None
    customer_name: Optional[Short] = None
    customer_phone: Optional[Annotated[str, StringConstraints(strict=True, strip_whitespace=True,
                                                              max_length=40)]] = None
    customer_email: Optional[Short] = None
    area_preference: Optional[Short] = None
    table_preference: Optional[Short] = None
    special_requests: Optional[Union[SpecialRequestsIn, Text]] = None
    deposit_amount: Optional[Money] = None
    deposit_status: DepositStatusAny = None
    dp_payment_method: DpMethod = None
    dp_deadline: Deadline = None
    dp_reference: Optional[Code] = None
    notes: Optional[Text] = None
    outlet_notes: Optional[Text] = None
    source: Optional[Short] = None               # phone | walkin | whatsapp | app | admin …


class ReservationCreateIn(_ReservationFieldsIn):
    """POST /api/reservations (staf). DP awal hanya none/pending/paid (paid → jurnal kewajiban) — dicek service."""
    outlet_id: ReqId
    reservation_date: IsoDate
    reservation_time: Time
    customer_name: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]
    customer_phone: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=40)]


class ReservationUpdateIn(_ReservationFieldsIn):
    """PUT /api/reservations/{id} — hanya field yang boleh diubah dipakai service; DP lewat PATCH /deposit."""


class ReservationStatusIn(BodyIn):
    """POST /api/reservations/{id}/status."""
    status: Literal[tuple(RESERVATION_STATUSES)]
    reason: Optional[Text] = None


class ReservationRescheduleIn(BodyIn):
    """POST /api/reservations/{id}/reschedule."""
    new_date: IsoDate
    new_time: Time
    reason: Optional[Text] = None


class ReservationNotifyIn(BodyIn):
    """POST /api/reservations/{id}/notify — antrean pesan konfirmasi (bawaan whatsapp)."""
    channel: NotifyChannel = None


class ReservationSettingsIn(BodyIn):
    """PUT /api/reservations/settings/{outlet_id} — field yang tidak dikirim kembali ke bawaan (perilaku lama)."""
    time_slots: Optional[list[Annotated[str, StringConstraints(strict=True, strip_whitespace=True,
                                                               max_length=20)]]] = Field(None, max_length=200)
    area_options: Optional[list[Short]] = Field(None, max_length=100)
    deposit_required: Optional[bool] = Field(None, strict=True)
    deposit_amount: Optional[Money] = None
    max_pax: Optional[Annotated[int, Field(strict=True, ge=1, le=100_000)]] = None
    advance_days: Optional[Annotated[int, Field(strict=True, ge=0, le=3650)]] = None
    notes_template: Optional[Text] = None
