/** BudgetManagement/constants.js */
import { periodJakarta } from "@/lib/format";

const EMPTY_FORM = { name: "", period: periodJakarta(), notes: "", lines: [], scope: "outlet", outlet_id: "", brand_id: "" };
const CATEGORIES = [
  { code: "REV", name: "Revenue" },
  { code: "COGS", name: "HPP / COGS" },
  { code: "OPEX", name: "Operating Expenses" },
  { code: "PAYROLL", name: "Payroll" },
  { code: "MKTG", name: "Marketing" },
  { code: "DEP", name: "Depreciation" },
  { code: "TAX", name: "Tax Expense" },
];

const PL_TYPES = ["revenue", "cogs", "expense"];

/** Akun yang bisa dianggarkan: pendapatan/HPP/beban yang bisa diposting (bukan akun header/neraca). */
const isBudgetable = (c) => PL_TYPES.includes(c.type) && c.is_postable !== false;

/** Kategori awal baris dari jenis akun; beban → "" = ditentukan server (payroll, marketing, penyusutan, …). */
const lineCategory = (c) => ({ revenue: "REV", cogs: "COGS" }[c.type] || "");

/** Pendapatan, biaya, dan laba dari baris budget — tidak dijumlahkan jadi satu (M-024). */
function budgetTotals(lines) {
  const sum = (rows) => rows.reduce((s, l) => s + (parseFloat(l.amount) || 0), 0);
  const revenue = sum((lines || []).filter((l) => l.category === "REV"));
  const expense = sum((lines || []).filter((l) => l.category !== "REV"));
  return { revenue, expense, net: revenue - expense };
}

/** Status approval budget — label & warna dari kamus global StatusPill. */
const APPROVAL_STATUSES = ["draft", "submitted", "approved", "locked", "rejected"];

export { EMPTY_FORM, CATEGORIES, APPROVAL_STATUSES, isBudgetable, lineCategory, budgetTotals };
