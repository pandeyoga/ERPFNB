/** PettyCashPolicyEditor — batas belanja kas kecil toko. Hanya kolom yang sungguh dijalankan (M-382): server memakainya setiap
 *  kali belanja kas kecil disimpan (`services/petty_cash_rules.py`). Kosong = tanpa batas, 0 = semua menunggu persetujuan. */
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { MoneyInput } from "@/components/shared/NumberInput";
import RuleEditorShell from "./RuleEditorShell";
import { fmtRp } from "@/lib/format";

const LIMITS = [
  { field: "approval_threshold", label: "Batas tanpa persetujuan", testId: "pc-approval-threshold-input",
    hint: "Belanja di atas angka ini menunggu persetujuan keuangan. Isi 0 bila semua belanja harus disetujui." },
  { field: "max_per_txn", label: "Maksimum per transaksi", testId: "pc-max-per-txn-input",
    hint: "Satu belanja di atas angka ini selalu menunggu persetujuan keuangan, walau batas di atas dikosongkan." },
  { field: "monthly_limit", label: "Batas belanja sebulan per toko", testId: "pc-monthly-limit-input",
    hint: "Bila total belanja kas kecil toko bulan itu melewati angka ini, belanja berikutnya menunggu persetujuan." },
];
const num = (v) => (v === "" || v == null ? null : Number(v));
const show = (v) => (num(v) == null ? "tanpa batas" : fmtRp(num(v)));

export default function PettyCashPolicyEditor(props) {
  return (
    <RuleEditorShell
      {...props}
      variant="dialog"
      size="max-w-2xl"
      renderBody={({ ruleData, setRuleData }) => {
        const set = (field, value) => setRuleData({ ...ruleData, [field]: value });
        return (
          <div className="space-y-4">
            {LIMITS.map((l) => (
              <div key={l.field}>
                <Label htmlFor={l.testId} className="text-xs md:text-sm font-medium">{l.label} (Rp)</Label>
                <MoneyInput
                  id={l.testId}
                  value={ruleData[l.field] ?? ""}
                  onValueChange={(v) => set(l.field, num(v))}
                  placeholder="Tanpa batas"
                  className="mt-1 max-w-xs"
                  aria-describedby={`${l.testId}-hint`}
                  data-testid={l.testId}
                />
                <p id={`${l.testId}-hint`} className="text-xs text-muted-foreground mt-1">{l.hint} Kosongkan bila tanpa batas.</p>
              </div>
            ))}
            <div className="flex items-center justify-between gap-3 rounded-lg border border-border/40 px-3 py-2">
              <div>
                <Label htmlFor="pc-require-receipt-switch" className="text-xs md:text-sm font-medium">Wajib foto struk</Label>
                <p className="text-xs text-muted-foreground">Belanja tanpa foto struk tidak bisa disimpan.</p>
              </div>
              <Switch
                id="pc-require-receipt-switch"
                checked={ruleData.require_receipt !== false}
                onCheckedChange={(v) => set("require_receipt", v)}
                data-testid="pc-require-receipt-switch"
              />
            </div>
          </div>
        );
      }}
      renderPreview={({ ruleData }) => (
        <div className="text-xs space-y-1 tabular-nums">
          {LIMITS.map((l) => <p key={l.field}>{l.label}: <strong>{show(ruleData[l.field])}</strong></p>)}
          <p>Foto struk: <strong>{ruleData.require_receipt !== false ? "wajib" : "tidak wajib"}</strong></p>
        </div>
      )}
    />
  );
}
