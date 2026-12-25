/** Helpers shared by /admin/configuration/* pages. */
import { confirmDialog } from "@/components/shared/confirmDialog";

// Nama jenis aturan = nama tab di /admin/configuration (istilah ERP berbahasa Inggris).
export const RULE_LABELS = {
  sales_input_schema: "Sales Schema",
  petty_cash_policy: "Petty Cash Policy",
  service_charge_policy: "Service Charge Policy",
  incentive_policy: "Incentive Scheme",
  anomaly_threshold_policy: "Anomaly Threshold",
  control_limits_policy: "Control Limits",
};

/** Simpan/aktifkan aturan. Bila server menjawab ada aturan aktif yang bentrok (409 RULE_OVERLAP), akibatnya ditanyakan dulu; setuju →
 *  dikirim lagi dengan `replace`. `request(params)` → respons; null = dibatalkan. */
export async function sendRule(request) {
  try {
    return await request({});
  } catch (e) {
    const err = e?.response?.data?.errors?.[0];
    if (err?.code !== "RULE_OVERLAP") throw e;
    const yes = await confirmDialog({
      title: "Ganti aturan yang sedang aktif?", description: err.message, confirmText: "Ganti aturan", destructive: false, testId: "rule-replace-dialog",
    });
    return yes ? request({ replace: true }) : null;
  }
}
