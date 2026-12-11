/** navigationSchema/finance.js — Finance portal navigation.
 *
 * Struktur per fungsi (audit 30 Nov §3.2, F3a): Kas & Bank · Piutang · Hutang · Penjualan · Buku Besar · Aset &
 * Anggaran · Pajak · Tutup Buku · Laporan. Seksi berisi satu halaman tampil sebagai tautan langsung; isi tiap area ada
 * di tab hub-nya (mis. Kas & Bank: Rekening, Voucher, Pemindahan dana, Bank reconciliation, Cash position).
 */

import {
  LayoutDashboard, Wallet, FileSpreadsheet, CreditCard, ClipboardCheck, BookOpen, Landmark, FileCheck, Calendar,
  FileText,
} from "lucide-react";

export const financeNav = {
  id: "finance",
  name: "Keuangan",
  sections: [
    {
      id: "overview",
      name: "Ringkasan",
      icon: LayoutDashboard,
      items: [
        { id: "dashboard", name: "Ringkasan", path: "/finance" },
      ],
    },
    {
      id: "cash-bank",
      name: "Kas & Bank",
      icon: Wallet,
      items: [
        { id: "cash-bank", name: "Kas & Bank", path: "/finance/cash-bank", matchPaths: ["/finance/bank-recon", "/finance/cash-position"] },
      ],
    },
    {
      id: "receivables",
      name: "Piutang",
      icon: FileSpreadsheet,
      items: [
        { id: "ar", name: "Piutang (AR)", path: "/finance/ar", matchPaths: ["/finance/ar-invoices", "/finance/reservation-deposits"] },
      ],
    },
    {
      id: "payables",
      name: "Hutang",
      icon: CreditCard,
      items: [
        { id: "ap", name: "Hutang (AP)", path: "/finance/ap", matchPaths: ["/finance/payments", "/finance/payment-runs", "/finance/payment-run-templates", "/finance/payment-requests", "/finance/ap-aging", "/finance/vendor-scorecard"] },
      ],
    },
    {
      id: "sales",
      name: "Penjualan",
      icon: ClipboardCheck,
      items: [
        { id: "validation", name: "Sales Validation", path: "/finance/validation" },
        { id: "sales-refunds", name: "Refund penjualan", path: "/finance/sales-refunds" },
      ],
    },
    {
      id: "ledger",
      name: "Buku Besar",
      icon: BookOpen,
      items: [
        // Jurnal + buat jurnal (manual, auto-reverse) dalam satu menu — dulu "Journals" & "Manual Journal" terpisah.
        { id: "journals", name: "Jurnal", path: "/finance/journals", matchPaths: ["/finance/manual-journal", "/finance/recurring-journals"] },
        { id: "coa", name: "Chart of Accounts", path: "/finance/coa" },
        { id: "gl-mapping", name: "Pemetaan Akun", path: "/finance/gl-mapping" },
      ],
    },
    {
      id: "assets-budget",
      name: "Aset & Anggaran",
      icon: Landmark,
      items: [
        { id: "assets", name: "Fixed Assets", path: "/finance/assets" },
        { id: "budget-hub", name: "Budget", path: "/finance/budget-hub" },
      ],
    },
    {
      id: "tax",
      name: "Pajak",
      icon: FileCheck,
      items: [
        { id: "tax", name: "Tax & Compliance", path: "/finance/tax" },
      ],
    },
    {
      id: "period",
      name: "Tutup Buku",
      icon: Calendar,
      items: [
        { id: "period-closing-hub", name: "Period Closing", path: "/finance/period-closing" },
        { id: "reconciliation", name: "Rekonsiliasi", path: "/finance/reconciliation" },
      ],
    },
    {
      id: "reports",
      name: "Laporan",
      icon: FileText,
      items: [
        { id: "reports-hub", name: "Laporan Keuangan", path: "/finance/reports" },
      ],
    },
  ],
};
