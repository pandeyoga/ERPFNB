/** Jejak perubahan aturan bisnis (`change_log`, services/_business_rules/changes.py) → kalimat untuk pemakai. */
import { fmtDate } from "@/lib/format";
import { RULE_FIELDS, fieldLabel, fieldText } from "./ruleFields";

const date = (none) => (v) => (v ? fmtDate(v) : none);
const COMMON = {
  name: ["Nama"],
  description: ["Deskripsi"],
  active: ["Status", (v) => (v ? "Aktif" : "Diarsipkan")],
  effective_from: ["Mulai berlaku", date("sejak awal")],
  effective_to: ["Berakhir", date("tanpa batas")],
  scope_type: ["Cakupan"],
  scope_id: ["Brand/toko"],
};
// Isian yang sudah tidak dipakai, supaya riwayat lamanya tetap terbaca
const OLD = {
  service_charge_pct: { type: "pct", label: "Service charge (tidak dipakai lagi)" },
  default_working_days: { type: "number", unit: " hari", decimals: 0, label: "Hari kerja per bulan (tidak dipakai lagi)" },
};

const plain = (v) => (v == null || v === "" ? "kosong" : typeof v === "object" ? JSON.stringify(v) : String(v));

/** `{field, before?, after?}` → `{label, before, after}`. Sisi yang tidak ada = saat itu mengikuti aturan di atasnya. */
export function describeChange(rule, change) {
  const key = change.field.replace(/^rule_data\./, "");
  const field = key !== change.field && ((RULE_FIELDS[rule.rule_type] || []).find((f) => f.key === key) || OLD[key]);
  const [label, format = plain] = field ? [fieldLabel(field), (v) => fieldText(field, v)] : COMMON[change.field] || [key.replaceAll("_", " ")];
  const missing = rule.scope_type === "group" ? "bawaan aplikasi" : "mengikuti aturan di atasnya";
  const show = (side) => (side in change ? format(change[side]) : missing);
  return { label, before: show("before"), after: show("after") };
}
