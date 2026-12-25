import RuleListPage from "./RuleListPage";
import ServiceChargePolicyEditor from "./ServiceChargePolicyEditor";

const DEFAULT_DATA = {
  service_charge_pct: 0.05,
  lb_pct: 0.01,
  ld_pct: 0,
  default_working_days: 22,
};

export default function ServiceChargePoliciesPage() {
  return (
    <RuleListPage
      ruleType="service_charge_policy"
      title="Service Charge Policies"
      description="Persentase service charge dan potongan L&B/L&D sebelum dibagi ke karyawan."
      emptyTitle="Belum ada aturan service charge"
      emptyDescription="Tentukan persentase service charge dan potongannya untuk payroll."
      EditorComponent={ServiceChargePolicyEditor}
      defaultRuleData={DEFAULT_DATA}
      testIdPrefix="service-charge"
    />
  );
}
