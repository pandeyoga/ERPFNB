"""Spesifikasi field uang per koleksi yang sudah dikonversi ke integer sen (ADR-0012; rencana §2.1, §3).

KONTRAK (dibaca gerbang G17/G18 dan mesin migrasi — nama & bentuk jangan diubah):
- `MONEY_SPEC: dict[str, CollSpec]` — kunci = nama koleksi (`core/collections.py`).
- `CollSpec.version`  — versi migrasi `money_sen.<koleksi>` (naikkan → backfill/repair dijalankan ulang sekali).
- `CollSpec.scalars`  — field rupiah tingkat dokumen (`total_dr` → `total_dr_sen`).
- `CollSpec.arrays`   — larik baris → field rupiah per baris, mis. `{"lines": ("dr", "cr")}` (`lines[].dr_sen`).
- `CollSpec.zero_default` — field yang memang berawal 0: kosong/None dibaca 0 (bukan "tak terbaca"). Skalar ditulis
  nama field (`accumulated_dep`), field larik ditulis `<larik>.<field>` (`lines.dr`). Field lain yang kosong dibiarkan
  tanpa `_sen` (pembaca memakai cadangan `money.read_cents`); teks bebas/NaN = tak terbaca → migrasi gagal.
"""
from __future__ import annotations

from dataclasses import dataclass, field

MARK = "_money_v"     # tanda dokumen sudah dikonversi ke versi spesifikasi koleksinya


@dataclass(frozen=True)
class CollSpec:
    version: int
    scalars: tuple[str, ...]
    arrays: dict[str, tuple[str, ...]] = field(default_factory=dict)
    zero_default: tuple[str, ...] = ()

    def fields(self) -> list[str]:
        """Semua path field rupiah: skalar lalu `<larik>.<field>`."""
        return [*self.scalars, *(f"{a}.{f}" for a, fs in self.arrays.items() for f in fs)]


# F1 — GL/jurnal & aset tetap (rencana §6). Fase berikut menambah koleksinya di sini. Ditulis sebagai literal
# (argumen kata kunci) agar bisa dibaca statis oleh gerbang.
MONEY_SPEC: dict[str, CollSpec] = {
    "journal_entries": CollSpec(version=1, scalars=("total_dr", "total_cr"), arrays={"lines": ("dr", "cr")},
                                zero_default=("lines.dr", "lines.cr")),
    "recurring_journals": CollSpec(version=1, scalars=("amount",), arrays={"lines": ("dr", "cr")},
                                   zero_default=("lines.dr", "lines.cr")),
    "manual_journal_requests": CollSpec(version=1, scalars=("total",), arrays={"lines": ("dr", "cr")},
                                        zero_default=("lines.dr", "lines.cr")),
    "fixed_assets": CollSpec(version=1, scalars=("purchase_cost", "current_cost", "salvage_value", "accumulated_dep",
                                                 "book_value"),
                             zero_default=("salvage_value", "accumulated_dep")),
    # F4 — persediaan & pengadaan (rencana §6). Harga/biaya PER SATUAN (`unit_cost`, `avg_cost`, `invoice_unit_cost`,
    # `est_cost`/`est_unit_price`) tetap tarif desimal (ADR-0012 §4, ADR-0004: tidak pernah dijumlahkan; harga per gram
    # bisa < 1 sen). Field larik hanya yang selalu ada di SETIAP baris sejak dokumen dibuat (cek Σ per baris);
    # nominal yang baru muncul kemudian (transfer `received_value`/`short_value`) tetap ditulis-ganda lewat `dual`.
    # `goods_receipts.paid_amount`/`credited_amount` ditulis modul F2 (`$inc`) → masuk spesifikasi di fase F2.
    "inventory_movements": CollSpec(version=1, scalars=("total_cost", "total_value")),
    "inventory_cost_balances": CollSpec(version=1, scalars=("value",), zero_default=("value",)),
    "goods_receipts": CollSpec(version=1, scalars=("subtotal", "discount_total", "tax_total", "grand_total"),
                               arrays={"lines": ("discount", "tax_amount", "total_cost")},
                               zero_default=("lines.discount", "lines.tax_amount")),
    "purchase_orders": CollSpec(version=1, scalars=("subtotal", "discount_total", "tax_total", "grand_total"),
                                arrays={"lines": ("discount", "total")}, zero_default=("lines.discount",)),
    "transfers": CollSpec(version=1, scalars=("total_value", "shortage_value"), arrays={"lines": ("total_cost",)}),
    "adjustments": CollSpec(version=1, scalars=("total_value", "net_value", "gain_value", "loss_value", "posted_value"),
                            arrays={"lines": ("total_cost",)}),
    "opname_sessions": CollSpec(version=1, scalars=("total_variance_value", "variance_gain_value",
                                                    "variance_loss_value"),
                                arrays={"lines": ("variance_value",)}, zero_default=("lines.variance_value",)),
}


def mark(coll: str) -> dict:
    """Fragmen dokumen untuk penulis koleksi sen: `{_money_v: versi}` (dokumen baru langsung bertanda)."""
    return {MARK: MONEY_SPEC[coll].version}
