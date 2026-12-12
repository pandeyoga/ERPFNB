"""Body route hak subjek data (KP-23; UU 27/2022 PDP) — field tak dikenal ditolak (P1-10 / G9).
Aturan isi (tujuan, aksi, kanal, bukti) tetap divalidasi di `services/consent_service.py`."""
from typing import Optional

from pydantic import Field

from models.money_in import BodyIn

_Text = Field(min_length=1, max_length=120)


class ConsentRecordIn(BodyIn):
    subject_type: str = _Text
    purpose: str = _Text
    action: str = _Text
    subject_id: Optional[str] = Field(None, max_length=120)
    phone: Optional[str] = Field(None, max_length=40)
    email: Optional[str] = Field(None, max_length=254)
    channel: Optional[str] = Field(None, max_length=40)
    evidence: Optional[dict] = None
    outlet_id: Optional[str] = Field(None, max_length=120)


class SubjectEraseIn(BodyIn):
    subject_type: str = _Text
    subject_id: str = _Text
    reason: str = Field(min_length=1, max_length=500)
    request_reference: Optional[str] = Field(None, max_length=120)
