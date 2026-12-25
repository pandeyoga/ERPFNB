/** ServiceChargePolicyEditor — Dialog editor for service_charge_policy.
 * % fields + hari kerja bawaan + live preview. Pembagiannya selalu menurut hari kerja, jadi tidak ada pilihan metode (M-382).
 */
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { QtyInput } from "@/components/shared/NumberInput";
import RuleEditorShell from "./RuleEditorShell";
import { fmtRp } from "@/lib/format";

export default function ServiceChargePolicyEditor(props) {
  return (
    <RuleEditorShell
      {...props}
      variant="dialog"
      size="max-w-3xl"
      renderBody={({ ruleData, setRuleData }) => {
        const sc = Number(ruleData.service_charge_pct ?? 0.05);
        const lb = Number(ruleData.lb_pct ?? 0.01);
        const ld = Number(ruleData.ld_pct ?? 0);
        const days = Number(ruleData.default_working_days ?? 22);

        function setField(f, v) { setRuleData({ ...ruleData, [f]: v }); }

        return (
          <div className="space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div>
                <Label htmlFor="sc-service-charge-pct" className="text-xs md:text-sm font-medium">Service Charge %</Label>
                <QtyInput
                  id="sc-service-charge-pct"
                  decimals={4}
                  placeholder="0"
                  value={sc}
                  onValueChange={(v) => setField("service_charge_pct", Number(v || 0))}
                  data-testid="sc-service-charge-pct"
                />
                <p className="text-xs text-muted-foreground mt-1 tabular-nums">{(sc * 100).toFixed(2)}% dari penjualan</p>
              </div>
              <div>
                <Label htmlFor="sc-lb-pct" className="text-xs md:text-sm font-medium">Potongan L&amp;B %</Label>
                <QtyInput
                  id="sc-lb-pct"
                  decimals={4}
                  placeholder="0"
                  value={lb}
                  onValueChange={(v) => setField("lb_pct", Number(v || 0))}
                  data-testid="sc-lb-pct"
                />
                <p className="text-xs text-muted-foreground mt-1 tabular-nums">{(lb * 100).toFixed(2)}% potongan loss/breakage</p>
              </div>
              <div>
                <Label htmlFor="sc-ld-pct" className="text-xs md:text-sm font-medium">Potongan L&amp;D %</Label>
                <QtyInput
                  id="sc-ld-pct"
                  decimals={4}
                  placeholder="0"
                  value={ld}
                  onValueChange={(v) => setField("ld_pct", Number(v || 0))}
                  data-testid="sc-ld-pct"
                />
                <p className="text-xs text-muted-foreground mt-1 tabular-nums">{(ld * 100).toFixed(2)}% potongan loss/damage</p>
              </div>
            </div>

            <div>
              <Label htmlFor="sc-days-input" className="text-xs md:text-sm font-medium">Default Hari Kerja per Bulan</Label>
              <Input
                id="sc-days-input"
                type="number"
                min={1}
                max={31}
                value={days}
                onChange={(e) => setField("default_working_days", Number(e.target.value || 22))}
                className="max-w-[120px]"
                data-testid="sc-days-input"
              />
            </div>

            {(lb + ld) > sc && sc > 0 && (
              <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-300" data-testid="sc-warning">
                Total potongan ({((lb + ld) * 100).toFixed(2)}%) melebihi service charge ({(sc * 100).toFixed(2)}%).
              </div>
            )}
          </div>
        );
      }}
      renderPreview={({ ruleData }) => {
        const sample = 100_000_000;
        const sc = Number(ruleData.service_charge_pct ?? 0.05);
        const lb = Number(ruleData.lb_pct ?? 0.01);
        const ld = Number(ruleData.ld_pct ?? 0);
        const gross = sample * sc;
        const lbAmt = gross * lb;
        const ldAmt = gross * ld;
        const net = gross - lbAmt - ldAmt;
        return (
          <div className="text-xs space-y-1 tabular-nums" data-testid="sc-preview">
            <div>Penjualan contoh: {fmtRp(sample)}</div>
            <div>SC ({(sc * 100).toFixed(2)}%): {fmtRp(gross)}</div>
            <div>L&amp;B ({(lb * 100).toFixed(2)}%): − {fmtRp(lbAmt)}</div>
            <div>L&amp;D ({(ld * 100).toFixed(2)}%): − {fmtRp(ldAmt)}</div>
            <div className="border-t border-border/40 pt-1 mt-1">
              <strong>Net pool karyawan: {fmtRp(net)}</strong>
            </div>
          </div>
        );
      }}
    />
  );
}
