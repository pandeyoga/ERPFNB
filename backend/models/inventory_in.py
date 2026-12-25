"""Body route persediaan: penyesuaian stok & stock opname — G9 / P3 (L-39 / E-44, S-21, L-15).

Dulu `payload: dict` mentah: baris penyesuaian membawa field apa pun ke dokumen (harga klien diabaikan service sejak
L-15, tetapi field asing tetap tersimpan) dan hitungan opname "abc"/objek baru ditolak jauh di service. Pemanggil:
`portals/inventory/AdjustmentList.jsx`, `OpnameList.jsx`, `OpnameSession.jsx`, `TransferDetail.jsx` (batal), petunjuk
agen AI. Nilai tetap dihitung server dari rata-rata tertimbang toko (`_inventory/valuation.py`, ADR-0004); baris boleh
menunjuk batch (ADR-0013: `batch_id` / `batch_no` / `expiry_date`, dicek `_inventory/batches.check_lines`).
"""
from typing import Annotated, Literal, Optional

from pydantic import Field

from models.money_in import (QTY_MAX, BodyIn, Code, Id, Money, NonNegQty, OptDate, Qty, ReqId, Short, Text)

# Selisih qty penyesuaian: bertanda (−5 = buang / hilang), ≠ 0 dicek service (pesan per baris).
SignedQty = Annotated[float, Field(ge=-QTY_MAX, le=QTY_MAX, strict=True, allow_inf_nan=False)]


class AdjustmentLineIn(BodyIn):
    item_id: ReqId
    item_name: Optional[Short] = None
    qty_delta: SignedQty
    unit: Optional[Short] = None                 # kosong = satuan dasar item; lain → dikonversi (L-16)
    unit_cost: Optional[Money] = None            # diterima demi klien lama tetapi DIABAIKAN (L-15/E-22: nilai server)
    notes: Optional[Text] = None
    batch_id: Optional[Id] = None
    batch_no: Optional[Code] = None
    expiry_date: OptDate = None


class AdjustmentIn(BodyIn):
    """POST /api/inventory/adjustments — diajukan untuk persetujuan; nilai = rata-rata tertimbang toko."""
    outlet_id: ReqId
    adjustment_date: OptDate = None
    reason: Optional[Text] = None                # wajib — dicek service; waste/damage/expired hanya qty_delta minus (M-193)
    direction: Optional[Literal["in", "out"]] = None   # jenis yang dipilih di layar; tanda qty_delta harus searah
    notes: Optional[Text] = None
    lines: list[AdjustmentLineIn] = Field(min_length=1, max_length=500)


class WasteLineIn(BodyIn):
    item_id: ReqId
    qty: Qty
    unit: Optional[Short] = None                 # kosong = satuan dasar barang


class WasteIn(BodyIn):
    """POST /api/inventory/waste — bahan terbuang dari toko (M-194): stok berkurang setelah disahkan orang lain."""
    outlet_id: ReqId
    cause: Literal["rusak", "tumpah", "kedaluwarsa", "salah_masak", "lainnya"]
    notes: Optional[Text] = None                 # wajib bila `lainnya` — dicek service
    photo_id: Optional[Id] = None                # unggahan milik pencatat (`POST /api/uploads`)
    lines: list[WasteLineIn] = Field(min_length=1, max_length=50)
    confirmed_item_ids: list[ReqId] = Field(default_factory=list, max_length=50)   # jumlahnya melebihi stok, sudah dipastikan benar


Period = Annotated[str, Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]


class OpnamePeriodIn(BodyIn):
    """PATCH /api/inventory/opname/{id}/period — ganti bulan sesi yang masih dihitung."""
    period: Period


class OpnameStartIn(BodyIn):
    """POST /api/inventory/opname/start — snapshot stok sistem toko. `period` = bulan ini (bawaan) atau bulan lalu."""
    outlet_id: ReqId
    period: Optional[Period] = None
    notes: Optional[Text] = None


class OpnameLineIn(BodyIn):
    item_id: ReqId
    counted_qty: Optional[NonNegQty] = None      # L-39 / A2-12: hitungan fisik ≥ 0 (kosong = belum dihitung)
    notes: Optional[Text] = None
    # ADR-0013 (F4-B): item terlacak dihitung per batch — `batch_id` dari snapshot sesi, atau nomor + kedaluwarsa
    # untuk batch yang baru ditemukan saat hitung
    batch_id: Optional[Id] = None
    batch_no: Optional[Code] = None
    expiry_date: OptDate = None


class OpnameSubmitIn(BodyIn):
    """POST /api/inventory/opname/{id}/submit — barang berselisih besar atau baru dihitung sebagian batchnya yang sudah
    dipastikan benar (M-189)."""
    confirmed_item_ids: list[ReqId] = Field(default_factory=list, max_length=5000)


class OpnameCancelIn(BodyIn):
    """POST /api/inventory/opname/{id}/cancel — sesi yang belum diajukan (S-4)."""
    reason: Optional[Text] = None


class OpnameLinesIn(BodyIn):
    """PATCH /api/inventory/opname/{id}/lines — simpan progres hitung."""
    lines: list[OpnameLineIn] = Field(default_factory=list, max_length=5000)
