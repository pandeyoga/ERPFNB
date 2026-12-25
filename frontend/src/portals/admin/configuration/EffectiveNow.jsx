/** Angka yang berlaku hari ini di lingkup terpilih beserta asalnya, dan aturan toko/brand di bawahnya yang lebih longgar.
 *  Aturan lama tidak pernah diubah otomatis; layar hanya menunjukkannya supaya admin bisa memutuskan. */
import { useLocation, Link } from "react-router-dom";
import { AlertTriangle } from "lucide-react";
import { RULE_FIELDS, fieldLabel, fieldText, sourceName } from "@/components/shared/ruleFields";

const LOOSER = "text-amber-800 dark:text-amber-400";

export default function EffectiveNow({ ruleType, now, noRuleText }) {
  const { pathname } = useLocation();
  const byKey = Object.fromEntries((RULE_FIELDS[ruleType] || []).map((f) => [f.key, f]));
  const label = (f) => (byKey[f.field] ? fieldLabel(byKey[f.field]) : f.field);
  const text = (f, side) => (byKey[f.field] ? fieldText(byKey[f.field], f[side]) : String(f[side]));

  return (
    <>
      <section className="glass-card p-4" data-testid="config-effective-now">
        <h3 className="text-sm font-semibold mb-3">Yang berlaku sekarang di {sourceName({ scope_type: now.scope_type, scope_name: now.scope_name })}</h3>
        {now.applies ? (
          <dl className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-3">
            {now.fields.map((f) => (
              <div key={f.field} data-testid={`effective-${f.field.replaceAll(/[._]/g, "-")}`}>
                <dt className="text-xs text-muted-foreground">{label(f)}</dt>
                <dd className="text-sm">
                  <span className="font-medium tabular-nums">{text(f, "value")}</span>
                  <span className="text-xs text-muted-foreground"> · dari {sourceName(f.source)}</span>
                  {f.looser && <span className={`block text-xs ${LOOSER}`}>Lebih longgar dari {sourceName(f.above_source)} ({text(f, "above")})</span>}
                </dd>
              </div>
            ))}
          </dl>
        ) : <p className="text-sm text-muted-foreground">{noRuleText}</p>}
      </section>

      {now.looser_below.length > 0 && (
        <section className="glass-card p-4" data-testid="config-looser-below">
          <h3 className={`text-sm font-semibold flex items-center gap-2 mb-2 ${LOOSER}`}>
            <AlertTriangle className="h-4 w-4 shrink-0" /> Ada aturan yang lebih longgar di bawah {sourceName({ scope_type: now.scope_type, scope_name: now.scope_name })}
          </h3>
          <ul className="space-y-2 text-sm">
            {now.looser_below.map((b) => (
              <li key={`${b.scope_type}:${b.scope_id}`} data-testid={`looser-${b.scope_id}`}>
                <Link className="font-medium underline underline-offset-2" to={`${pathname}?scope_type=${b.scope_type}&scope_id=${encodeURIComponent(b.scope_id)}`}>{sourceName(b)}</Link>
                {b.fields.map((f) => (
                  <p key={f.field} className="text-xs text-muted-foreground">
                    {label(f)}: <span className={`font-medium ${LOOSER}`}>{text(f, "value")}</span>, sedangkan {sourceName(f.above_source)} {text(f, "above")}
                  </p>
                ))}
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
