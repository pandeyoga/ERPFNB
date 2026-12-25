import RuleListPage from "./RuleListPage";
import PettyCashPolicyEditor from "./PettyCashPolicyEditor";

export default function PettyCashPoliciesPage() {
  return (
    <RuleListPage
      ruleType="petty_cash_policy"
      title="Petty Cash Policies"
      description="Batas belanja kas kecil toko dan kewajiban foto struk. Belanja di atas batas menunggu persetujuan keuangan."
      emptyTitle="Belum ada aturan di sini"
      emptyDescription="Belum ada aturan kas kecil: semua belanja langsung tercatat tanpa batas dan tanpa wajib foto struk."
      EditorComponent={PettyCashPolicyEditor}
      testIdPrefix="petty-cash"
    />
  );
}
