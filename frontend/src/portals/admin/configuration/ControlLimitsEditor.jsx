/** ControlLimitsEditor — batas kontrol lintas modul (backend/services/control_limits.py). */
import RuleEditorShell from "./RuleEditorShell";
import RuleFieldGrid from "./RuleFieldGrid";

export default function ControlLimitsEditor(props) {
  return <RuleEditorShell {...props} variant="dialog" size="max-w-2xl" renderBody={(form) => <RuleFieldGrid ruleType="control_limits_policy" form={form} />} />;
}
