/** Satu isian aturan: angka yang sekarang berlaku beserta asalnya. Yang belum diubah di sini mengikuti aturan di atasnya
 *  (toko → brand → Group → bawaan) dan tidak ikut tersimpan. `form` dibuat RuleEditorShell. */
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { QtyInput, MoneyInput } from "@/components/shared/NumberInput";
import { fieldDecimals, fieldText, sourceName } from "@/components/shared/ruleFields";
import { cn } from "@/lib/utils";

const isLooser = (how, now, was) => (how === "off" ? was !== false && now === false
  : how === "higher" && was !== null && (now === null || now > was));

export default function RuleField({ field, form }) {
  const { own, value, info } = form.get(field.key);
  const id = field.testId;
  const pct = field.type === "pct";
  const shown = value == null ? "" : pct ? Number((value * 100).toFixed(4)) : value;
  const parse = (raw) => (raw === "" ? null : pct ? Number((Number(raw) / 100).toFixed(6)) : Number(raw));
  const missing = own && value === null && !info.unlimited_ok;
  const above = sourceName(info.above_source);
  const NumInput = field.type === "rp" ? MoneyInput : QtyInput;

  return (
    <div data-testid={`rule-field-${field.key.replaceAll(/[._]/g, "-")}`}>
      <div className={cn(field.type === "switch" && "flex items-center justify-between gap-3")}>
        <Label htmlFor={id} className="text-xs md:text-sm font-medium">{field.label}{field.type === "rp" ? " (Rp)" : ""}</Label>
        {field.type === "switch" ? (
          <span className="inline-flex items-center gap-2 text-sm">
            {fieldText(field, value !== false)}
            <Switch id={id} checked={value !== false} onCheckedChange={(v) => form.set(field.key, v)} aria-describedby={`${id}-source`} data-testid={id} />
          </span>
        ) : (
          <NumInput
            id={id}
            decimals={fieldDecimals(field)}
            value={shown}
            onValueChange={(v) => form.set(field.key, parse(v))}
            // 0 tampil kosong berpetunjuk "0"; tanpa batas dan belum diisi dibedakan lewat petunjuknya
            placeholder={value === 0 ? "0" : info.unlimited_ok ? "Tanpa batas" : "Belum diisi"}
            className={cn("mt-1", !own && "text-muted-foreground")}
            aria-invalid={missing || undefined}
            aria-describedby={`${id}-source`}
            data-testid={id}
          />
        )}
      </div>
      <div id={`${id}-source`} className="text-xs text-muted-foreground mt-1" data-testid={`${id}-source`}>
        {!own ? `Mengikuti ${above}.` : (
          <>
            {missing ? <span className="text-destructive">Isi angkanya, atau ikuti {above}. </span>
              : isLooser(info.looser_if, value, info.above)
                ? <span className="font-medium text-amber-800 dark:text-amber-400">Lebih longgar dari {above} ({fieldText(field, info.above)}). </span>
                : `Diatur di sini. Tanpa ini: ${fieldText(field, info.above)} (${above}). `}
            <Button type="button" variant="link" size="sm" className="px-0" onClick={() => form.unset(field.key)} data-testid={`${id}-follow`}>
              Ikuti {above}
            </Button>
          </>
        )}
      </div>
      {field.help && <p className="text-xs text-muted-foreground">{field.help}</p>}
    </div>
  );
}
