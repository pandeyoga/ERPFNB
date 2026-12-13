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


# F1 — GL/jurnal & aset tetap, F2 — AP/AR/payment (rencana §6). Fase berikut menambah koleksinya di sini. Ditulis sebagai literal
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
    # F2 — AP/AR/payment + nota kredit/debit (rencana §6 F2). Tidak dikonversi (dicatat, bukan lupa): tarif/harga
    # satuan (`ar_invoices.lines.unit_price`, `credit_notes.lines.unit_cost` — ADR-0004), sub-dokumen pajak
    # `ar_invoices.ppn_terms.*` & `lines.dpp_faktur/dpp_nilai_lain` (turunan `compute_ppn_document`, F5).
    "ar_invoices": CollSpec(version=1, scalars=("subtotal", "tax_amount", "total_amount", "paid_amount", "outstanding",
                                                "credited_amount", "credited_offset", "refunded_amount",
                                                "written_off_amount"),
                            arrays={"lines": ("discount", "dpp", "ppn")},
                            zero_default=("paid_amount", "credited_amount", "credited_offset", "refunded_amount",
                                          "written_off_amount", "lines.discount", "lines.ppn")),
    "ar_receipts": CollSpec(version=1, scalars=("amount",)),
    "ap_ledgers": CollSpec(version=1, scalars=("amount", "balance", "ppn_amount", "dpp_amount", "debit_note_amount",
                                               "refunded_amount", "subtotal", "dpp", "pph23_amount"),
                           arrays={"payments": ("amount",)},
                           zero_default=("ppn_amount", "dpp_amount", "debit_note_amount", "refunded_amount")),
    "credit_notes": CollSpec(version=1, scalars=("total", "tax_amount", "net_amount"),
                             arrays={"lines": ("net", "tax")}, zero_default=("tax_amount",)),
    "payment_requests": CollSpec(version=1, scalars=("amount", "wh_amount"), zero_default=("wh_amount",)),
    "payment_runs": CollSpec(version=1, scalars=("total_amount", "net_amount", "total_wht"), zero_default=("total_wht",)),
    "payment_run_templates": CollSpec(version=1, scalars=("total_amount",), arrays={"items": ("amount",)}),
}


def mark(coll: str) -> dict:
    """Fragmen dokumen untuk penulis koleksi sen: `{_money_v: versi}` (dokumen baru langsung bertanda)."""
    return {MARK: MONEY_SPEC[coll].version}
