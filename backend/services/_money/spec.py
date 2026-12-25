"""Spesifikasi field uang per koleksi yang sudah dikonversi ke integer sen (ADR-0012; rencana §2.1, §3).

KONTRAK (dibaca gerbang G17/G18 dan mesin migrasi — nama & bentuk jangan diubah):
- `MONEY_SPEC: dict[str, CollSpec]` — kunci = nama koleksi (`core/collections.py`).
- `CollSpec.version`  — versi migrasi `money_sen.<koleksi>` (naikkan → backfill/repair dijalankan ulang sekali).
- `CollSpec.scalars`  — field rupiah tingkat dokumen (`total_dr` → `total_dr_sen`).
- `CollSpec.arrays`   — larik baris → field rupiah per baris, mis. `{"lines": ("dr", "cr")}` (`lines[].dr_sen`);
  larik bersarang dengan titik (F5): `{"employees.allowances": ("amount",)}` (`employees[].allowances[].amount_sen`).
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
    # F6 — loyalty, voucher, FOC, reservasi & budget toko. Poin loyalty (`points`, `total_points`) BUKAN uang;
    # `rewards`/`redemptions` tanpa field uang ledger. DP kosong = tidak ada DP (0); budget kosong = 0.
    # P4: nominal DP dikembalikan / ditahan (biaya pembatalan) — hanya ada pada DP `refunded` sejak P4. BUKAN
    # `zero_default` dan versi TIDAK dinaikkan: dokumen lama tanpa field ini tidak dituntut punya `_sen` (cek `verify`/
    # `money_mirror`/`--check` tetap hijau tanpa backfill); pembaca memakai DP tersimpan sebagai nominal kembali.
    "reservations": CollSpec(version=1, scalars=("deposit_amount", "dp_refund_amount", "dp_retained_amount"),
                             zero_default=("deposit_amount",)),
    "vouchers": CollSpec(version=1, scalars=("value", "redeemed_amount"), zero_default=("redeemed_amount",)),
    "customers": CollSpec(version=1, scalars=("total_spend",)),
    "loyalty_transactions": CollSpec(version=1, scalars=("amount",)),
    "foc_entries": CollSpec(version=1, scalars=("amount",)),
    "lb_fund_ledger": CollSpec(version=1, scalars=("amount", "balance_after")),
    "outlet_budgets": CollSpec(version=1, scalars=("kdo_budget", "fdo_budget", "bdo_budget", "combined_budget",
                                                   "total_budget"),
                               zero_default=("kdo_budget", "fdo_budget", "bdo_budget", "combined_budget",
                                             "total_budget")),
    "budget_increase_requests": CollSpec(version=1, scalars=("requested_amount", "approved_amount",
                                                             "related_pr_amount")),
    # F3 — kas/bank, kas kecil & penjualan harian. Baris larik penjualan harian: kosong = 0 (form lama mengirim "").
    "daily_sales": CollSpec(version=1, scalars=("grand_total", "service_charge", "tax_amount", "voucher_discount_amount",
                                                "service_charge_expected", "service_charge_variance",
                                                "cash_counted", "cash_expected", "cash_difference"),    # M-228: uang laci
                            arrays={"channels": ("gross", "discount", "net"), "payment_breakdown": ("amount",),
                                    "revenue_buckets": ("amount",), "reopen_history": ("grand_total",),
                                    "cash_counts": ("counted_cash", "opening_float"), "cash_breakdown": ("amount",),
                                    "cash_count_history": ("counted", "expected", "difference")},
                            zero_default=("service_charge", "tax_amount", "voucher_discount_amount", "channels.gross",
                                          "channels.discount", "channels.net", "payment_breakdown.amount",
                                          "revenue_buckets.amount")),
    "sales_transactions": CollSpec(version=1, scalars=("gross", "discount", "net", "service_charge", "tax", "total",
                                                       "refund", "commission", "payout")),
    "sales_lines": CollSpec(version=1, scalars=("price", "amount")),
    "cash_accounts": CollSpec(version=1, scalars=("current_balance", "opening_balance"),
                              zero_default=("current_balance", "opening_balance")),
    "cash_vouchers": CollSpec(version=1, scalars=("total",), arrays={"lines": ("amount",)}),
    "fund_transfers": CollSpec(version=1, scalars=("amount", "fee"), zero_default=("fee",)),
    "petty_cash_balances": CollSpec(version=1, scalars=("balance",), zero_default=("balance",)),
    "petty_cash_transactions": CollSpec(version=1, scalars=("amount", "balance_after")),
    "bank_recon_sessions": CollSpec(version=1, scalars=("total_inflow", "total_outflow", "amount_tol"),
                                    zero_default=("total_inflow", "total_outflow")),
    "bank_recon_row_claims": CollSpec(version=1, scalars=("amount",)),
    "daily_close_records": CollSpec(version=1, scalars=("sales_total", "petty_cash_balance", "cash_counted", "cash_expected",
                                                        "cash_difference"),
                                    arrays={"checklist": ("grand_total", "balance"), "cash_breakdown": ("amount",),
                                            "cash_counts": ("counted_cash", "opening_float")}),
    "urgent_purchases": CollSpec(version=1, scalars=("total",)),
    # F5 — payroll, HR & pajak. Larik bersarang ditulis `<larik>.<larik anak>` (`employees.allowances`). Rincian hitung
    # pajak/BPJS (`pph21_detail`, `pph21_components`, `bpjs_detail`, `by_type`) tetap rupiah: keluaran mesin
    # `_pph21` / tarif BPJS (kunci dinamis), dibaca ekspor e-Bupot 21 apa adanya.
    "payroll_cycles": CollSpec(
        version=1,
        scalars=("total_gross", "total_deductions", "total_allowances", "total_bpjs_employee", "total_bpjs_employer",
                 "total_pph21", "total_advance_repayment", "total_take_home", "total_overtime"),
        arrays={"employees": ("basic", "allowances_total", "service_share", "incentive_share", "overtime_pay", "gross",
                              "bpjs_employee", "bpjs_employer", "pph21", "pph21_bruto", "deductions", "variable_pay",
                              "advance_repayment", "take_home", "monthly_pay"),
                "employees.allowances": ("amount",), "employees.advance_lines": ("amount",)},
        zero_default=("total_overtime", "total_advance_repayment", "employees.overtime_pay",
                      "employees.advance_repayment", "employees.service_share", "employees.incentive_share",
                      "employees.variable_pay")),
    "salary_masters": CollSpec(version=1, scalars=("basic_salary", "prior_income_net", "prior_income_tax"), arrays={"components": ("amount",)},
                               zero_default=("basic_salary", "components.amount")),
    "employee_advances": CollSpec(version=1, scalars=("principal", "monthly_installment"),
                                  arrays={"schedule": ("amount",)}),
    "reimbursements": CollSpec(version=1, scalars=("amount",)),
    "incentive_runs": CollSpec(version=1, scalars=("base_sales", "total_amount"),
                               arrays={"allocations": ("amount", "base_amount")},
                               zero_default=("total_amount", "allocations.amount")),
    "service_charge_periods": CollSpec(version=1, scalars=("gross_service", "lb_amount", "ld_amount", "distributable"),
                                       arrays={"allocations": ("amount",)},
                                       zero_default=("lb_amount", "ld_amount", "allocations.amount")),
    "tax_invoices": CollSpec(version=1, scalars=("dpp", "dpp_nilai_lain", "ppn", "ppnbm", "total"),
                             arrays={"lines": ("price", "discount", "tax_base", "other_tax_base", "vat")},
                             zero_default=("ppnbm", "lines.discount")),
    "withholding_transactions": CollSpec(version=1, scalars=("gross_amount", "wh_amount", "net_amount")),
    "efaktur_export_jobs": CollSpec(version=1, scalars=("total_dpp", "total_ppn")),
    "ebupot_export_jobs": CollSpec(version=1, scalars=("total_dpp", "total_pph")),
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
    # F7b — turunan AI/analisis: hanya log yang nominalnya DIBACA ULANG sebagai angka (forecast guard: Σ nominal berisiko
    # di widget eksekutif). `forecast_value`/`ci_band`/`deviation_pct` = estimasi/statistik → tetap desimal. Tetap rupiah
    # (rencana §6 F7): digest_logs (arsip kirim, tidak dibaca ulang), recon_analyses (salinan baris mutasi bank rupiah —
    # dibaca ulang lewat to_cents), pricelist_analyses (harga satuan), anomaly_events (salinan tampilan temuan),
    # system_configs (konfigurasi).
    "forecast_guard_logs": CollSpec(version=1, scalars=("amount", "mtd_amount", "projected")),
    # F7a — turunan keuangan yang dibaca ulang sebagai angka (riwayat saldo rekening kas, delta antar-snapshot).
    # Snapshot pertama rekening tanpa delta = 0.
    "cash_balance_snapshots": CollSpec(version=1, scalars=("balance", "delta"), zero_default=("delta",)),
}


def mark(coll: str) -> dict:
    """Fragmen dokumen untuk penulis koleksi sen: `{_money_v: versi}` (dokumen baru langsung bertanda)."""
    return {MARK: MONEY_SPEC[coll].version}
