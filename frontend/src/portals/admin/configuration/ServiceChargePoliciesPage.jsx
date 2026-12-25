import RuleListPage from "./RuleListPage";
import ServiceChargePolicyEditor from "./ServiceChargePolicyEditor";

const DEFAULT_DATA = {
  service_charge_pct: 0.05,
  lb_pct: 0.01,
  ld_pct: 0,
};

export default function ServiceChargePoliciesPage() {
  return (
    <RuleListPage
      ruleType="service_charge_policy"
      title="Service Charge Policies"
      description="Persen service charge dan potongan L&B/L&D. Sisanya dibagi ke karyawan menurut hari kerjanya."
      emptyTitle="Belum ada aturan service charge"
      emptyDescription="Tentukan persen service charge dan potongannya."
      EditorComponent={ServiceChargePolicyEditor}
      defaultRuleData={DEFAULT_DATA}
      testIdPrefix="service-charge"
    />
  );
}
