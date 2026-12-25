import RuleListPage from "./RuleListPage";
import AnomalyThresholdEditor from "./AnomalyThresholdEditor";

export default function AnomalyThresholdsPage() {
  return (
    <RuleListPage
      ruleType="anomaly_threshold_policy"
      title="Anomaly Thresholds"
      description="Ambang tiap deteksi anomali. Toko atau brand hanya perlu mengatur ambang yang berbeda dari Group."
      emptyTitle="Belum ada aturan di sini"
      emptyDescription="Ambang bawaan aplikasi berlaku."
      EditorComponent={AnomalyThresholdEditor}
      testIdPrefix="anomaly-threshold"
    />
  );
}
