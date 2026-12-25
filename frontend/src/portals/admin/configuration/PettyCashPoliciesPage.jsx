import RuleListPage from "./RuleListPage";
import PettyCashPolicyEditor from "./PettyCashPolicyEditor";

const DEFAULT_DATA = {
  monthly_limit: 5_000_000,
  max_per_txn: 500_000,
  approval_threshold: 250_000,
  require_receipt: true,
};

export default function PettyCashPoliciesPage() {
  return (
    <RuleListPage
      ruleType="petty_cash_policy"
      title="Petty Cash Policies"
      description="Batas belanja kas kecil toko dan kewajiban foto struk. Belanja di atas batas menunggu persetujuan keuangan."
      emptyTitle="Belum ada kebijakan kas kecil"
      emptyDescription="Tanpa kebijakan, semua belanja kas kecil langsung tercatat tanpa batas."
      EditorComponent={PettyCashPolicyEditor}
      defaultRuleData={DEFAULT_DATA}
      testIdPrefix="petty-cash"
    />
  );
}
