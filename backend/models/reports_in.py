"""Body route laporan (Report Builder & laporan tersimpan) — G9 / P3 (S-21, S-22).

Dulu `payload: dict` mentah: definisi laporan tersimpan (`config`) disimpan APA ADANYA, id filter bisa berupa objek
operator. Pemanggil: `portals/finance/ReportBuilder.jsx` (jalankan, simpan, ekspor Excel). Dimensi/metrik divalidasi
terhadap katalog di `services/_reports_analytics/report_builder.py`; lingkup toko/brand dipersempit router.
"""
from typing import Annotated, Optional

from pydantic import Field

from models.money_in import BodyIn, Id, ReqId, Short, Text, _choice

_Ids = Optional[list[ReqId]]
SortDir = _choice("asc", "desc")
Limit = Annotated[int, Field(strict=True, ge=1, le=5000)]


class _BuilderFieldsIn(BodyIn):
    dimensions: list[Short] = Field(default_factory=list, max_length=10)
    metrics: list[Short] = Field(default_factory=list, max_length=30)
    period_from: Optional[Short] = None
    period_to: Optional[Short] = None
    outlet_ids: _Ids = Field(None, max_length=1000)
    brand_ids: _Ids = Field(None, max_length=200)
    vendor_ids: _Ids = Field(None, max_length=1000)
    category_ids: _Ids = Field(None, max_length=500)
    sort_by: Optional[Short] = None
    sort_dir: SortDir = None
    limit: Optional[Limit] = None


class ReportBuilderRunIn(_BuilderFieldsIn):
    """POST /api/reports/builder/run (bawaan limit 100, urutan desc)."""


class SavedReportConfigIn(_BuilderFieldsIn):
    """Definisi laporan tersimpan — isi yang dimuat ulang ReportBuilder (`loadSavedConfig`)."""
    type: Optional[Short] = None                 # "builder"
    title: Optional[Short] = None


class SavedReportIn(BodyIn):
    """POST /api/reports/saved (id = ubah milik sendiri) & PATCH /api/reports/saved/{id}."""
    id: Optional[Id] = None
    name: Optional[Short] = None                 # wajib — dicek service ("Nama report wajib")
    description: Optional[Text] = None
    config: Optional[SavedReportConfigIn] = None
    public: Optional[bool] = Field(None, strict=True)
