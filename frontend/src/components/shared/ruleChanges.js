/** Jejak perubahan aturan bisnis (`change_log`, services/_business_rules/changes.py) → kalimat untuk pemakai. */
import { fmtDate, fmtNumber, fmtRp } from "@/lib/format";

const limitRp = (v) => (v == null ? "tanpa batas" : fmtRp(v));
const pct = (v) => (v == null ? "kosong" : `${fmtNumber(v * 100, 2)}%`);
const days = (v) => (v == null ? "kosong" : `${fmtNumber(v)} hari`);
const yesNo = (yes, no) => (v) => (v ? yes : no);
const date = (none) => (v) => (v ? fmtDate(v) : none);

const COMMON = {
  name: ["Nama"],
  description: ["Deskripsi"],
  active: ["Status", yesNo("Aktif", "Diarsipkan")],
  effective_from: ["Mulai berlaku", date("sejak awal")],
  effective_to: ["Berakhir", date("tanpa batas")],
  scope_type: ["Cakupan"],
  scope_id: ["Brand/toko"],
};
const DATA = {
  control_limits_policy: {
    opname_approval_idr: ["Selisih opname yang harus disahkan", fmtRp],
    transfer_loss_approval_idr: ["Barang kurang antar toko yang harus disetujui", fmtRp],
    incentive_max_pct: ["Insentif paling tinggi", pct],
    advance_max_salary_multiple: ["Kasbon paling tinggi", (v) => (v == null ? "tanpa batas" : `${fmtNumber(v, 2)} kali gaji`)],
    cash_deposit_days: ["Peringatan setoran tunai", days],
    card_settlement_days: ["Peringatan uang kartu/QRIS", days],
  },
  petty_cash_policy: {
    approval_threshold: ["Batas tanpa persetujuan", limitRp],
    max_per_txn: ["Maksimum per transaksi", limitRp],
    monthly_limit: ["Batas belanja sebulan per toko", limitRp],
    require_receipt: ["Foto struk", yesNo("wajib", "tidak wajib")],
  },
  service_charge_policy: {
    service_charge_pct: ["Service charge", pct],
    lb_pct: ["Potongan L&B", pct],
    ld_pct: ["Potongan L&D", pct],
    default_working_days: ["Hari kerja per bulan", days],
  },
};
const ANOMALY = {
  sales_deviation: "Deviasi Sales Harian",
  vendor_price_spike: "Lonjakan Harga Vendor",
  vendor_leadtime: "Lead Time Vendor Memburuk",
  ap_cash_spike: "Lonjakan Pengeluaran Kas/AP",
};

function plain(v) {
  if (v == null || v === "") return "kosong";
  if (typeof v === "boolean") return v ? "aktif" : "nonaktif";
  if (typeof v === "number") return fmtNumber(v, 4);
  return typeof v === "string" ? v : JSON.stringify(v);
}

function fieldOf(ruleType, field) {
  if (!field.startsWith("rule_data.")) return COMMON[field] || [field];
  const key = field.slice("rule_data.".length);
  const known = DATA[ruleType]?.[key];
  if (known) return known;
  const [section, ...rest] = key.split(".");
  const words = (rest.length ? rest.join(" ") : section).replaceAll("_", " ");
  return [ANOMALY[section] && rest.length ? `${ANOMALY[section]}, ${words}` : words];
}

/** `{field, before?, after?}` → `{label, before, after}`. Nilai yang belum pernah diisi: batas kontrol memakai bawaan. */
export function describeChange(ruleType, change) {
  const [label, format = plain] = fieldOf(ruleType, change.field);
  const missing = ruleType === "control_limits_policy" ? "bawaan" : "belum diisi";
  const show = (side) => (side in change ? format(change[side]) : missing);
  return { label, before: show("before"), after: show("after") };
}
