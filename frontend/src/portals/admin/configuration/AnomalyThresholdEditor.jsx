/** AnomalyThresholdEditor — ambang tiap detektor anomali; detektor yang mati menyembunyikan angkanya. */
import { AlertTriangle, TrendingUp, Truck, Banknote } from "lucide-react";
import { DETECTORS } from "@/components/shared/ruleFields";
import RuleEditorShell from "./RuleEditorShell";
import RuleField from "./RuleField";
import RuleFieldGrid from "./RuleFieldGrid";

const ICONS = { sales_deviation: AlertTriangle, vendor_price_spike: TrendingUp, vendor_leadtime: Truck, ap_cash_spike: Banknote };

export default function AnomalyThresholdEditor(props) {
  return (
    <RuleEditorShell {...props} variant="sheet" size="sm:max-w-2xl" renderBody={(form) => (
      <div className="space-y-4">
        {DETECTORS.map((d) => {
          const Icon = ICONS[d.key];
          const [enabled, ...fields] = d.fields;
          return (
            <section key={d.key} className="rounded-[calc(var(--radius)-2px)] border border-border/40 p-3 space-y-3" data-testid={`sec-${d.key}`}>
              <div>
                <h5 className="font-semibold text-sm flex items-center gap-2"><Icon className="h-4 w-4" /> {d.label}</h5>
                <p className="text-xs text-muted-foreground">{d.hint}</p>
              </div>
              <RuleField field={enabled} form={form} />
              {form.get(enabled.key).value !== false && <RuleFieldGrid fields={fields} form={form} />}
            </section>
          );
        })}
      </div>
    )} />
  );
}
