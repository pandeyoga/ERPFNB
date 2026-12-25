import RuleListPage from "./RuleListPage";
import ServiceChargePolicyEditor from "./ServiceChargePolicyEditor";

export default function ServiceChargePoliciesPage() {
  return (
    <RuleListPage
      ruleType="service_charge_policy"
      title="Service Charge Policies"
      description="Potongan L&B dan L&D dari service charge yang terkumpul. Sisanya dibagi ke karyawan menurut hari kerjanya."
      emptyTitle="Belum ada aturan di sini"
      emptyDescription="Potongan bawaan aplikasi berlaku."
      EditorComponent={ServiceChargePolicyEditor}
      testIdPrefix="service-charge"
    />
  );
}
