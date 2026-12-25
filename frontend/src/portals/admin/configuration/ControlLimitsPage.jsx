import RuleListPage from "./RuleListPage";
import ControlLimitsEditor from "./ControlLimitsEditor";

export default function ControlLimitsPage() {
  return (
    <RuleListPage
      ruleType="control_limits_policy"
      title="Control Limits"
      description="Batas yang butuh orang kedua, batas insentif dan kasbon, dan hari peringatan uang yang belum masuk bank."
      emptyTitle="Belum ada aturan di sini"
      emptyDescription="Batas bawaan aplikasi berlaku."
      EditorComponent={ControlLimitsEditor}
      testIdPrefix="control-limits"
    />
  );
}
