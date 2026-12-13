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

/** Status approval budget — label & warna dari kamus global StatusPill. */
const APPROVAL_STATUSES = ["draft", "submitted", "approved", "locked", "rejected"];

export { EMPTY_FORM, CATEGORIES, APPROVAL_STATUSES };
