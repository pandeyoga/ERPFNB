"""Body route sourcing & market list (harga acuan, penawaran supplier, pengaturan) — G9 / P3 (S-21, S-22, L-38).

Dulu `payload: dict` mentah. Pemanggil frontend: `portals/procurement/sourcing/*` (form penawaran mengirim ulang
seluruh dokumen penawaran dari server saat ubah — field turunan seperti `vendor_name`/`unit_norm` DIBUANG, bukan
ditolak), `SupplierOffers` (impor CSV), `PriceListAIDialog` (usulan `ai_purchasing/pricelist.py`),
`BenchmarkWorksheet` (acuan massal & setujui item baru), `SourcingSettings`, `priceCheck.jsx`; agen AI lewat
petunjuk body. Validasi bisnis (harga > 0, satuan, tanggal berlaku, sumber, wilayah) tetap di
`services/sourcing_service.py` / `market_list_service.py` — baris massal yang salah dilaporkan per baris (`errors`),
jadi tanggal baris impor diteruskan sebagai teks (format salah = bawaan service, perilaku lama).
"""
from typing import Annotated, Optional

from pydantic import ConfigDict, Field

from models.money_in import MONEY_MAX, QTY_MAX, BodyIn, Id, Money, OptDate, ReqId, Short, Text, _choice

_NUM = dict(allow_inf_nan=False)
Price = Annotated[float, Field(ge=0, le=MONEY_MAX, strict=True, **_NUM)]
PeriodType = _choice("weekly", "monthly", "quarterly")   # sourcing_service.PERIOD_TYPES


class _IgnoreIn(BodyIn):
    """Klien mengirim ulang dokumen server (field turunan) — field lain dibuang, tidak diteruskan."""
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


# ───────────────────────────── pengaturan & cek harga ─────────────────────────────

class SourcingSettingsIn(BodyIn):
    """PUT /api/sourcing/settings — kirim hanya yang diubah; rentang angka dicek service."""
    default_period_type: PeriodType = None
    category_period_types: Optional[dict[ReqId, Optional[Short]]] = Field(None, max_length=1000)
    alert_pct: Optional[Annotated[float, Field(**_NUM)]] = None
    min_quotes: Optional[Annotated[float, Field(**_NUM)]] = None
    expiring_days: Optional[Annotated[float, Field(**_NUM)]] = None
    analysis_days: Optional[Annotated[float, Field(**_NUM)]] = None


class PriceCheckLineIn(_IgnoreIn):
    item_id: Optional[Id] = None
    unit: Optional[Short] = None
    unit_cost: Optional[Price] = None


class PriceCheckIn(BodyIn):
    """POST /api/sourcing/price-check (baca saja) — 200 baris pertama yang dicek."""
    lines: list[PriceCheckLineIn] = Field(default_factory=list, max_length=1000)
    outlet_id: Optional[Id] = None
    vendor_id: Optional[Id] = None
    on: OptDate = None


# ───────────────────────────── harga acuan ─────────────────────────────

class _BenchmarkFieldsIn(BodyIn):
    item_id: Optional[Id] = None
    unit: Optional[Short] = None
    price: Optional[Price] = None
    region_id: Optional[Id] = None
    period_type: PeriodType = None
    period_id: Optional[Id] = None
    source: Optional[Short] = None               # survey | offers_median | manual | import | previous
    source_note: Optional[Text] = None


class BenchmarkIn(_BenchmarkFieldsIn):
    """POST /api/sourcing/benchmarks."""
    on: OptDate = None


class BenchmarkRowIn(_BenchmarkFieldsIn):
    on: Optional[Short] = None


class BenchmarkBulkIn(BodyIn):
    """POST /api/sourcing/benchmarks/bulk — galat per baris di `errors`."""
    rows: list[BenchmarkRowIn] = Field(default_factory=list, max_length=5000)


# ───────────────────────────── penawaran supplier ─────────────────────────────

class _OfferFieldsIn(_IgnoreIn):
    vendor_id: Optional[Id] = None
    item_id: Optional[Id] = None
    unit: Optional[Short] = None
    price: Optional[Price] = None
    min_order_qty: Optional[Annotated[float, Field(ge=0, le=QTY_MAX, strict=True, **_NUM)]] = None
    lead_time_days: Optional[Annotated[float, Field(ge=0, le=3650, strict=True, **_NUM)]] = None
    region_id: Optional[Id] = None
    source: Optional[Short] = None               # rfq | contract | manual | import
    source_ref: Optional[Short] = None
    notes: Optional[Text] = None


class OfferIn(_OfferFieldsIn):
    """POST /api/sourcing/offers & PUT /api/sourcing/offers/{id}."""
    valid_from: OptDate = None
    valid_to: OptDate = None


class OfferRowIn(_OfferFieldsIn):
    valid_from: Optional[Short] = None
    valid_to: Optional[Short] = None


class OfferBulkIn(BodyIn):
    """POST /api/sourcing/offers/bulk — impor CSV / price list AI; galat per baris di `errors`."""
    rows: list[OfferRowIn] = Field(default_factory=list, max_length=5000)


# ───────────────────────────── market list (acuan kuartalan lama) ─────────────────────────────

class MarketQuarterIn(BodyIn):
    """POST /api/market-list/quarters (angka boleh teks "2026" seperti dulu)."""
    year: Annotated[int, Field(ge=2000, le=2100)]
    quarter: Annotated[int, Field(ge=1, le=4)]


class MarketItemApproveIn(BodyIn):
    """POST /api/market-list/items/{id}/approve — kategori wajib, harga acuan opsional (0 = tidak diisi)."""
    category_id: ReqId
    ref_price: Optional[Money] = None


class MarketApprovalIn(BodyIn):
    """Satu baris setujui massal — id kosong/tak dikenal dilaporkan per baris (`results.failed`)."""
    item_id: Optional[Id] = None
    category_id: Optional[Id] = None
    ref_price: Optional[Money] = None


class MarketBulkApproveIn(BodyIn):
    """POST /api/market-list/items/bulk-approve."""
    approvals: list[MarketApprovalIn] = Field(default_factory=list, max_length=1000)


class MarketPriceRowIn(BodyIn):
    """Satu baris harga acuan massal — galat (item tak dikenal dsb.) dilaporkan per baris."""
    item_id: Optional[Id] = None
    unit: Optional[Short] = None
    ref_price: Optional[Money] = None
    notes: Optional[Text] = None


class MarketPriceIn(BodyIn):
    """POST /api/market-list/prices."""
    quarter_id: ReqId
    item_id: ReqId
    unit: Optional[Short] = None
    ref_price: Money
    notes: Optional[Text] = None


class MarketPriceBulkIn(BodyIn):
    """POST /api/market-list/prices/bulk — galat per baris di `errors`."""
    quarter_id: ReqId
    prices: list[MarketPriceRowIn] = Field(default_factory=list, max_length=5000)
