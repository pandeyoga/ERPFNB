"""Kosakata tunggal `inventory_movements.movement_type` (audit data 2026-12-12: L-40 / E-43, A2-09, B-05).

Dulu penulis memakai `receipt/transfer_out/transfer_in/adjustment/opname_diff/return_to_vendor/opening`, sedangkan pembaca
(AI, KPI waste, rekonsiliasi) mencari `purchase_receive/sale/wastage/production_in` yang tidak pernah ditulis → hasil 0
yang tampak meyakinkan. Semua penulis & pembaca memakai konstanta di sini; `tests/test_p1_inventory_valuation.py`
memindai literal `movement_type` di kode dan menolak nilai di luar `MOVEMENT_TYPES`. Data lama dipetakan idempoten oleh
`services._inventory.valuation.migrate_inventory_ledger` (startup) lewat `LEGACY_MAP`.

Penilaian (rata-rata tertimbang bergerak, KP-03) per jenis:
- `COST_BEARING`: nilai dari dokumen sumber (harga GR, saldo awal, biaya kirim transfer, nilai retur ke vendor) —
  mengubah rata-rata.
- `AVG_VALUED`: dinilai server pada rata-rata berjalan saat posting (pemakaian, transfer keluar, penyesuaian, selisih
  opname) — rata-rata tidak berubah; nilai dari klien diabaikan (E-22).
"""
from __future__ import annotations

from typing import Optional

RECEIPT = "receipt"                    # GR (pembelian) — masuk
OPENING = "opening"                    # saldo awal (Impor Cerdas) — masuk
TRANSFER_IN = "transfer_in"            # terima transfer / batal transfer kembali ke asal — masuk
TRANSFER_OUT = "transfer_out"          # kirim transfer (barang masuk "dalam perjalanan") — keluar
RETURN_TO_VENDOR = "return_to_vendor"  # retur pembelian (debit note) — keluar, dinilai harga retur
ISSUE = "issue"                        # pemakaian/penjualan/produksi (data lama `sale`, `consumption`) — keluar
ADJUSTMENT = "adjustment"              # penyesuaian stok (alasan di `reason`: waste/damage/correction/other) — ±
OPNAME_DIFF = "opname_diff"            # selisih stok opname — ±

MOVEMENT_TYPES: dict[str, str] = {
    RECEIPT: "Penerimaan barang (GR)",
    OPENING: "Saldo awal",
    TRANSFER_IN: "Transfer masuk",
    TRANSFER_OUT: "Transfer keluar",
    RETURN_TO_VENDOR: "Retur ke vendor",
    ISSUE: "Pemakaian",
    ADJUSTMENT: "Penyesuaian",
    OPNAME_DIFF: "Selisih opname",
}

COST_BEARING = frozenset({RECEIPT, OPENING, TRANSFER_IN, RETURN_TO_VENDOR})
AVG_VALUED = frozenset({TRANSFER_OUT, ISSUE, ADJUSTMENT, OPNAME_DIFF})
INBOUND = frozenset({RECEIPT, OPENING, TRANSFER_IN})            # qty > 0
OUTBOUND = frozenset({TRANSFER_OUT, RETURN_TO_VENDOR, ISSUE})   # qty < 0
SIGNED = frozenset({ADJUSTMENT, OPNAME_DIFF})                   # qty ±

# Usage Log / pemakaian: jenis keluar operasional (+ penyesuaian/opname bernilai negatif — difilter qty < 0).
USAGE_TYPES = (ISSUE, TRANSFER_OUT, OPNAME_DIFF, ADJUSTMENT)
# Alasan penyesuaian yang dihitung sebagai waste (KPI waste; dulu mencari movement_type `wastage` yang tak pernah ditulis).
# `expired` = buang barang kedaluwarsa (ADR-0013 / L-48; baris penyesuaian boleh menunjuk `batch_id`).
EXPIRED_REASON = "expired"
WASTE_REASONS = ("waste", "damage", EXPIRED_REASON)
# Alasan baku penyesuaian → kalimat untuk pengguna (antrean persetujuan, pesan galat). Alasan lain = teks bebas.
REASON_LABELS: dict[str, str] = {"waste": "Terbuang", "damage": "Rusak", EXPIRED_REASON: "Kedaluwarsa",
                                 "correction": "Koreksi", "other": "Lainnya", "production": "Produksi"}

# Nilai lama → (jenis kanonis, alasan). Hanya untuk migrasi data lama/seed; kode baru wajib konstanta di atas.
LEGACY_MAP: dict[str, tuple[str, Optional[str]]] = {
    "purchase_receive": (RECEIPT, None),
    "purchase": (RECEIPT, None),
    "sale": (ISSUE, None),
    "consumption": (ISSUE, None),
    "production_out": (ISSUE, None),
    "usage": (ISSUE, None),
    "wastage": (ADJUSTMENT, "waste"),
    "waste": (ADJUSTMENT, "waste"),
    "production_in": (ADJUSTMENT, "production"),
}


def normalize(movement_type: Optional[str]) -> str:
    """Jenis kanonis untuk nilai apa pun (kanonis/lama). Nilai tak dikenal → ValueError."""
    t = (movement_type or "").strip().lower()
    if t in MOVEMENT_TYPES:
        return t
    if t in LEGACY_MAP:
        return LEGACY_MAP[t][0]
    raise ValueError(f"movement_type tidak dikenal: {movement_type!r}")


def aliases(movement_type: Optional[str]) -> list[str]:
    """Nilai yang dicari pembaca untuk satu jenis: kanonis + nilai lama yang dipetakan ke sana (data yang belum
    termigrasi tetap terbaca). Nilai tak dikenal → ValueError."""
    canon = normalize(movement_type)
    return [canon] + sorted(k for k, (c, _r) in LEGACY_MAP.items() if c == canon)


def label(movement_type: Optional[str]) -> str:
    try:
        return MOVEMENT_TYPES[normalize(movement_type)]
    except ValueError:
        return str(movement_type or "-")


def normalize_reason(reason: Optional[str]) -> str:
    """Alasan penyesuaian: kode baku ditulis huruf kecil ("Waste" → "waste", dibaca KPI waste), teks bebas tetap."""
    text = (reason or "").strip()
    return text.lower() if text.lower() in REASON_LABELS else text


def reason_label(reason: Optional[str]) -> str:
    return REASON_LABELS.get(normalize_reason(reason), reason or "-")


def describe_for_ai() -> str:
    """Teks kosakata untuk katalog dataset AI (satu sumber dengan penulis)."""
    return "/".join(MOVEMENT_TYPES)
