import { RULE_FIELDS } from "@/components/shared/ruleFields";
import RuleField from "./RuleField";

export default function RuleFieldGrid({ ruleType, form, fields = RULE_FIELDS[ruleType] }) {
  return (
    <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-3 gap-y-4">
      {fields.map((f) => <RuleField key={f.key} field={f} form={form} />)}
    </div>
  );
}
