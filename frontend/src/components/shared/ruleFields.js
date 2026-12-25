/** Isian aturan bisnis: satu daftar untuk formulir, "Yang berlaku sekarang", dan Riwayat Aturan. Kunci = kunci di `rule_data`
 *  (ambang anomali: "detektor.isian"), sama dengan KINDS di backend/services/_business_rules/inherit.py. */
import { fmtDate, fmtNumber, fmtRp, todayJakartaISO } from "@/lib/format";

const days = { type: "number", unit: " hari", decimals: 0 };
const TYPES = {
  rp: { format: (v) => fmtRp(v) },
  pct: { format: (v) => `${fmtNumber(v * 100, 2)}%`, decimals: 2 },
  number: { format: (v, f) => `${fmtNumber(v, f.decimals ?? 2)}${f.unit || ""}` },
  switch: { format: (v, f) => (v === false ? f.off : f.on) },
};
const detector = (key, label, hint, fields) => ({ key, label, hint, fields: [
  { key: `${key}.enabled`, type: "switch", label: "Deteksi", on: "aktif", off: "mati", testId: `sec-${key}-enabled` },
  ...fields.map((f) => ({ ...f, key: `${key}.${f.key}` })),
] });

/** Ambang anomali per detektor (urutan & kelompok di formulirnya). */
export const DETECTORS = [
  detector("sales_deviation", "Deviasi Sales Harian", "Penjualan tervalidasi dibandingkan rata-rata hari-hari sebelumnya di toko yang sama.", [
    { key: "sigma_mild", type: "number", unit: "σ", label: "Batas Mild (σ)", testId: "sd-sigma-mild" },
    { key: "sigma_severe", type: "number", unit: "σ", label: "Batas Severe (σ)", testId: "sd-sigma-severe" },
    { key: "window_days", ...days, label: "Hari pembanding", testId: "sd-window" },
    { key: "min_points", ...days, label: "Minimum hari yang ada penjualannya", testId: "sd-min-points" },
  ]),
  detector("vendor_price_spike", "Lonjakan Harga Vendor", "Harga per satuan dibandingkan rata-rata barang & vendor yang sama.", [
    { key: "pct_mild", type: "number", unit: "%", label: "Batas Mild (%)", testId: "vps-pct-mild" },
    { key: "pct_severe", type: "number", unit: "%", label: "Batas Severe (%)", testId: "vps-pct-severe" },
    { key: "window_days", ...days, label: "Hari pembanding", testId: "vps-window" },
  ]),
  detector("vendor_leadtime", "Lead Time Vendor Memburuk", "Lama PO sampai barang datang dibandingkan rata-rata vendor itu.", [
    { key: "days_mild", type: "number", unit: " hari", label: "Batas Mild (hari)", testId: "vlt-days-mild" },
    { key: "days_severe", type: "number", unit: " hari", label: "Batas Severe (hari)", testId: "vlt-days-severe" },
    { key: "window_days", ...days, label: "Hari pembanding", testId: "vlt-window" },
  ]),
  detector("ap_cash_spike", "Lonjakan Pengeluaran Kas/AP", "Perkiraan uang keluar bulan ini dibandingkan rata-rata 3 bulan terakhir.", [
    { key: "pct_mild", type: "number", unit: "%", label: "Batas Mild (%)", testId: "apcs-pct-mild" },
    { key: "pct_severe", type: "number", unit: "%", label: "Batas Severe (%)", testId: "apcs-pct-severe" },
  ]),
];

export const RULE_FIELDS = {
  control_limits_policy: [
    { key: "opname_approval_idr", type: "rp", label: "Selisih opname yang harus disahkan", testId: "cl-opname-approval-idr-input",
      help: "Selisih di atas nilai ini menunggu disahkan sebelum stok dan pembukuan berubah. Isi 0 bila semua opname harus disahkan." },
    { key: "transfer_loss_approval_idr", type: "rp", label: "Barang kurang antar toko yang harus disetujui", testId: "cl-transfer-loss-approval-idr-input",
      help: "Alasan selalu wajib. Di atas nilai ini, kekurangan juga harus disetujui manajer gudang." },
    { key: "incentive_max_pct", type: "pct", label: "Insentif paling tinggi (% dari penjualan)", testId: "cl-incentive-max-pct-input",
      help: "Insentif di atas persentase ini ditolak." },
    { key: "advance_max_salary_multiple", type: "number", unit: " kali gaji", decimals: 2, label: "Kasbon paling tinggi (kali gaji sebulan)", testId: "cl-advance-max-salary-multiple-input",
      help: "Dihitung bersama kasbon yang belum lunas. Kosongkan bila tidak ada batas." },
    { key: "cash_deposit_days", ...days, label: "Peringatan setoran tunai (hari)", testId: "cl-cash-deposit-days-input",
      help: "Uang tunai toko yang belum disetor lebih lama dari ini diperingatkan." },
    { key: "card_settlement_days", ...days, label: "Peringatan uang kartu/QRIS (hari)", testId: "cl-card-settlement-days-input",
      help: "Uang kartu/QRIS yang belum masuk bank lebih lama dari ini diperingatkan." },
  ],
  petty_cash_policy: [
    { key: "approval_threshold", type: "rp", label: "Batas tanpa persetujuan", testId: "pc-approval-threshold-input",
      help: "Belanja di atas angka ini menunggu persetujuan keuangan. Isi 0 bila semua belanja harus disetujui. Kosongkan bila tanpa batas." },
    { key: "max_per_txn", type: "rp", label: "Maksimum per transaksi", testId: "pc-max-per-txn-input",
      help: "Satu belanja di atas angka ini selalu menunggu persetujuan keuangan, walau batas di atas dikosongkan. Kosongkan bila tanpa batas." },
    { key: "monthly_limit", type: "rp", label: "Batas belanja sebulan per toko", testId: "pc-monthly-limit-input",
      help: "Bila total belanja kas kecil toko bulan itu melewati angka ini, belanja berikutnya menunggu persetujuan. Kosongkan bila tanpa batas." },
    { key: "require_receipt", type: "switch", label: "Foto struk", on: "wajib", off: "tidak wajib", testId: "pc-require-receipt-switch",
      help: "Bila wajib, belanja tanpa foto struk tidak bisa disimpan." },
  ],
  service_charge_policy: [
    { key: "lb_pct", type: "pct", label: "Potongan L&B (%)", testId: "sc-lb-pct", help: "Potongan loss & breakage dari service charge yang terkumpul." },
    { key: "ld_pct", type: "pct", label: "Potongan L&D (%)", testId: "sc-ld-pct", help: "Potongan loss & damage dari service charge yang terkumpul." },
  ],
  anomaly_threshold_policy: DETECTORS.flatMap((d) => d.fields.map((f) => ({ ...f, section: d.label }))),
};

/** Nilai → teks. null = tanpa batas; `undefined` = belum diisi. */
export const fieldText = (field, value) => (value === null ? "tanpa batas" : value === undefined ? "belum diisi" : TYPES[field.type].format(value, field));
export const fieldLabel = (field) => (field.section ? `${field.section}: ${field.label}` : field.label);
export const fieldDecimals = (field) => field.decimals ?? TYPES[field.type].decimals ?? (field.type === "rp" ? 0 : 2);

/** Asal nilai dari server ({scope_type, scope_name} | null) → "Group", "brand Aurora", "toko Kemang", "bawaan aplikasi". */
export function sourceName(source) {
  if (!source) return "bawaan aplikasi";
  if (source.scope_type === "group") return "Group";
  return `${source.scope_type === "brand" ? "brand" : "toko"} ${source.scope_name || ""}`.trim();
}

/** Status aturan untuk StatusPill. `overridden_by` = data lama yang bentrok; yang dipakai aturan lain. */
export function ruleStatus(rule) {
  if (!rule?.active) return "disabled";
  const today = todayJakartaISO();
  if (rule.effective_from && rule.effective_from > today) return "scheduled";
  if (rule.effective_to && rule.effective_to < today) return "ended";
  return rule.overridden_by ? "superseded" : "active";
}

export const effectiveText = (rule) => `${rule?.effective_from ? fmtDate(rule.effective_from) : "sejak awal"} → ${rule?.effective_to ? fmtDate(rule.effective_to) : "tanpa batas"}`;
