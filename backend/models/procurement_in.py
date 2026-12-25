"""Body route pengadaan (PR, PO, aksi dokumen, KDO/BDO/FDO, RFQ, katalog vendor) — G9 / P3 (L-39, S-21, S-22).

Dulu `payload: dict` mentah: baris PR disimpan APA ADANYA (`"lines": payload["lines"]`) dan baris PO disalin
(`{**ln, ...}`) → field apa pun (termasuk objek/operator) ikut tersimpan. Kini field daftar-putih per pemanggil:
- PR: `portals/procurement/PRForm.jsx`, `RestockAIDialog.jsx` (draf dari `ai_purchasing/restock.py`), KDO/BDO
  (`portals/outlet/DailyOrderForm.jsx`) lewat `kdo_bdo_service.create`, petunjuk agen AI.
- PO: `POFormPkg/index.jsx`, petunjuk agen AI (`tax_rate` boleh pecahan 0.11 ATAU persen 11 — service mengonversi).
- Aksi: `PRDetail`/`PODetail`/`GRList` mengirim `{note}` / `{reason}`; alasan wajib tetap dicek service (pesan sama).
Aturan tipe dari `models/money_in.py` (nominal, qty, tanggal, teks ketat). Pratinjau anggaran (`precheck-pr`, baca
saja) menerima baris form mentah KDO (`extra="ignore"`, qty boleh teks angka).
"""
from typing import Annotated, Optional

from pydantic import ConfigDict, Field, field_validator
from pydantic_core import PydanticCustomError

from models.money_in import (QTY_MAX, BodyIn, Id, Money, OptDate, Percent, Qty, ReqId, Short, Text,
                             _choice)


PrStatus = _choice("draft", "submitted")       # status lain ditetapkan server (P0-11)


class _LooseIn(BodyIn):
    """Body baca-saja / klien lama yang mengirim field tambahan: field lain DIBUANG (tidak diteruskan)."""
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


# ───────────────────────────── aksi dokumen (setujui / tolak / batal) ─────────────────────────────

class NoteIn(BodyIn):
    """`{note}` — setujui PR/PO/adjustment, setujui selisih three-way match (wajib dicek service)."""
    note: Optional[Text] = None


class ReasonIn(BodyIn):
    """`{reason}` — tolak/batal/tutup sisa; alasan kosong ditolak service dengan pesannya sendiri."""
    reason: Optional[Text] = None


class GrReverseIn(ReasonIn):
    """POST /api/procurement/grs/{id}/reverse."""
    reverse_date: OptDate = None


# ───────────────────────────── PR (juga KDO/BDO/FDO) ─────────────────────────────

class PrLineIn(BodyIn):
    item_id: Optional[Id] = None
    item_name: Optional[Short] = None
    name: Optional[Short] = None                 # KDO/BDO/FDO: nama bebas → item pending_review (kdo_bdo_service)
    qty: Qty
    unit: Optional[Short] = None
    est_cost: Optional[Money] = None             # PRForm
    estimated_price: Optional[Money] = None      # draf restock AI
    unit_cost: Optional[Money] = None
    # M-126: asal harga perkiraan server (kosong = harga diketik pembuatnya); dari riwayat → dihitung ulang tiap disimpan
    price_source: _choice("last_purchase", "reference", "offer", "estimate", "unknown") = None
    notes: Optional[Text] = None
    note: Optional[Text] = None                  # KDO/BDO


class PurchaseRequestIn(BodyIn):
    """POST /api/procurement/prs dan POST /api/outlet/{kdo,bdo,fdo} (sumber ditetapkan router KDO/BDO/FDO)."""
    outlet_id: Optional[Id] = None
    brand_id: Optional[Id] = None
    source: Optional[Short] = None               # manual | KDO | BDO | kdo | bdo | fdo (anggaran: kdo/bdo/fdo)
    request_date: OptDate = None
    needed_by: OptDate = None
    notes: Optional[Text] = None
    status: PrStatus = None
    lines: list[PrLineIn] = Field(min_length=1, max_length=500)

    @field_validator("lines", mode="before")
    @classmethod
    def _jumlah_terisi(cls, lines):
        """M-216: jumlah kosong/0/minus ditolak dengan menyebut baris & barangnya (bukan "lines.1.qty: harus > 0")."""
        for i, ln in enumerate(lines if isinstance(lines, list) else []):
            qty = ln.get("qty") if isinstance(ln, dict) else 1
            if qty is None or (isinstance(qty, (int, float)) and not qty > 0):
                nama = str(ln.get("name") or ln.get("item_name") or "").strip()[:80]
                raise PydanticCustomError("pr_line_qty", "Baris {baris}{nama}: jumlah harus lebih dari 0. Isi jumlahnya atau "
                                          "hapus barisnya.", {"baris": i + 1, "nama": f" ({nama})" if nama else ""})
        return lines


class PrUpdateIn(PurchaseRequestIn):
    """PUT draf PR / pesanan harian (M-127). Tanpa `status: submitted` = tetap draf; toko & tanggal kosong = tidak berubah."""


class _PrecheckLineIn(_LooseIn):
    item_id: Optional[Id] = None
    qty: Optional[Annotated[float, Field(ge=0, le=QTY_MAX, allow_inf_nan=False)]] = None
    unit: Optional[Short] = None                 # M-126: harga terakhir dikonversi ke satuan ini
    unit_cost: Optional[Annotated[float, Field(ge=0, allow_inf_nan=False)]] = None
    est_cost: Optional[Annotated[float, Field(ge=0, allow_inf_nan=False)]] = None
    price_source: Optional[Short] = None         # harga perkiraan (bukan ketikan) dihitung ulang, sama seperti saat disimpan


class PrecheckPrIn(_LooseIn):
    """POST /api/outlet-budget/precheck-pr — uji PR terhadap anggaran toko tanpa menyimpan."""
    outlet_id: Optional[Id] = None
    source: Optional[Short] = None
    request_date: OptDate = None
    needed_by: OptDate = None
    lines: list[_PrecheckLineIn] = Field(default_factory=list, max_length=500)


# ───────────────────────────── PO ─────────────────────────────

class PrLineRefIn(BodyIn):
    """Baris PR yang dipenuhi baris PO ini (M-135) — diisi form PO; tanpa ini dicocokkan lewat item/nama."""
    pr_id: ReqId
    line_index: Annotated[int, Field(strict=True, ge=0, le=10_000)]


class PoLineIn(BodyIn):
    item_id: Optional[Id] = None
    item_name: Optional[Short] = None
    qty: Qty
    unit: Optional[Short] = None
    unit_cost: Optional[Money] = None
    discount: Optional[Money] = None
    tax_rate: Optional[Percent] = None           # 0.11 atau 11 (persen) — service: > 1 → /100, maks 50%
    notes: Optional[Text] = None
    pr_refs: Optional[list[PrLineRefIn]] = Field(None, max_length=200)


class PurchaseOrderIn(BodyIn):
    """POST /api/procurement/pos (draft)."""
    vendor_id: Optional[Id] = None               # wajib — dicek service (pesan "Vendor wajib")
    outlet_id: Optional[Id] = None               # wajib — dicek service (pesan "Outlet wajib untuk PO")
    pr_ids: Optional[list[ReqId]] = Field(None, max_length=100)
    order_date: OptDate = None
    expected_delivery_date: OptDate = None
    payment_terms_days: Optional[Annotated[int, Field(strict=True, ge=0, le=365)]] = None
    notes: Optional[Text] = None
    lines: list[PoLineIn] = Field(min_length=1, max_length=500)


class PoEmailIn(BodyIn):
    """POST /api/procurement/pos/{id}/email — kosong = email supplier di master vendor."""
    to: Optional[list[Short]] = Field(None, max_length=20)
    subject: Optional[Short] = None
    message: Optional[Text] = None


# ───────────────────────────── RFQ ─────────────────────────────

class RfqItemIn(BodyIn):
    line_id: Optional[Id] = None                 # kunci baris; dibuat server bila kosong (M-147)
    line_no: Optional[Annotated[int, Field(strict=True, ge=1, le=10_000)]] = None
    item_id: Optional[Id] = None
    item_name: Optional[Short] = None
    qty: Optional[Qty] = None
    uom: Optional[Short] = None
    description: Optional[Text] = None
    est_unit_price: Optional[Money] = None


class _RfqFieldsIn(BodyIn):
    title: Optional[Short] = None
    outlet_id: Optional[Id] = None
    brand_id: Optional[Id] = None
    deadline: OptDate = None
    vendor_ids: Optional[list[ReqId]] = Field(None, max_length=200)
    pr_ids: Optional[list[ReqId]] = Field(None, max_length=100)
    notes: Optional[Text] = None
    items: Optional[list[RfqItemIn]] = Field(None, max_length=500)


class RfqCreateIn(_RfqFieldsIn):
    """POST /api/rfq (`portals/procurement/RFQDetail`). Minimal items atau pr_ids — dicek rfq_service."""


class RfqUpdateIn(_RfqFieldsIn):
    """PUT /api/rfq/{id} (RFQ terbuka). `status` hanya transisi sah (sent/cancelled) — dicek rfq_service."""
    status: Optional[Short] = None


class RfqQuoteLineIn(BodyIn):
    line_id: Optional[Id] = None                 # baris RFQ yang ditawar (M-147); tanpa ini dicocokkan item_id/urutan
    item_id: Optional[Id] = None
    item_name: Optional[Short] = None
    unit_price: Optional[Money] = None           # kosong/0 = supplier tidak menawar barang ini (M-148)
    moq: Optional[Annotated[float, Field(ge=0, le=QTY_MAX, strict=True, allow_inf_nan=False)]] = None
    lead_time_days: Optional[Annotated[int, Field(strict=True, ge=0, le=365)]] = None
    validity_date: OptDate = None
    notes: Optional[Text] = None


class RfqQuoteIn(BodyIn):
    """POST /api/rfq/{id}/quotes/{vendor_id} — penawaran satu supplier."""
    lines: list[RfqQuoteLineIn] = Field(default_factory=list, max_length=500)
    notes: Optional[Text] = None


# ───────────────────────────── katalog vendor ─────────────────────────────

class VendorItemManualIn(BodyIn):
    """POST /api/vendor-items/manual — harga supplier manual."""
    vendor_id: ReqId
    item_id: ReqId
    unit: Optional[Short] = None
    current_price: Optional[Money] = None
    notes: Optional[Text] = None
