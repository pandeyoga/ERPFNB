"""Waktu di model respons (ADR-0014).

pymongo mengembalikan BSON Date sebagai datetime NAIF ber-UTC. Bila model menuliskannya apa adanya, browser membacanya
sebagai jam lokal: transaksi poin tampil mundur 7 jam di WIB, dan tanggalnya salah antara 00.00 dan 07.00. `UtcDatetime`
menulis offset-nya di JSON; nilai di Python tidak berubah. Dokumen `dict` sudah ditangani `core.db.serialize`.
"""
from datetime import datetime
from typing import Annotated

from pydantic import PlainSerializer

from core.clock import as_utc

UtcDatetime = Annotated[datetime, PlainSerializer(lambda v: as_utc(v).isoformat(), return_type=str, when_used="json")]
