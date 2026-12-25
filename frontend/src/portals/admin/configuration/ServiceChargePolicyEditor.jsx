/** ServiceChargePolicyEditor — potongan L&B/L&D dari service charge yang terkumpul. Cara membaginya tidak dipilih di sini:
 *  selalu menurut hari kerja yang diisi manajer toko (M-362). Persen service charge tidak ada di sini karena yang dibagi adalah
 *  service charge yang benar-benar diterima toko, bukan hasil perkalian (M-382). */
import RuleEditorShell from "./RuleEditorShell";
import RuleFieldGrid from "./RuleFieldGrid";
import { fmtRp } from "@/lib/format";

const SAMPLE = 5_000_000;

export default function ServiceChargePolicyEditor(props) {
  return (
    <RuleEditorShell
      {...props}
      variant="dialog"
      size="max-w-2xl"
      renderBody={(form) => (
        <div className="space-y-4">
          <RuleFieldGrid ruleType="service_charge_policy" form={form} />
          <p className="text-xs text-muted-foreground" data-testid="sc-allocation-note">
            Sisanya dibagi ke karyawan toko menurut hari kerja yang diisi manajer toko tiap bulan di Outlet › Hari Kerja.
          </p>
        </div>
      )}
      renderPreview={(form) => {
        const [lb, ld] = ["lb_pct", "ld_pct"].map((k) => SAMPLE * (form.get(k).value || 0));
        return (
          <div className="text-xs space-y-1 tabular-nums" data-testid="sc-preview">
            <div>Contoh service charge terkumpul: {fmtRp(SAMPLE)}</div>
            <div>Potongan L&amp;B: − {fmtRp(lb)}</div>
            <div>Potongan L&amp;D: − {fmtRp(ld)}</div>
            <div className="border-t border-border/40 pt-1 mt-1"><strong>Dibagi ke karyawan: {fmtRp(SAMPLE - lb - ld)}</strong></div>
          </div>
        );
      }}
    />
  );
}
