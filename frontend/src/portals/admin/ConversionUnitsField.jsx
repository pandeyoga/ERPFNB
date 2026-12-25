/** Master Data → Items: konversi satuan beli ke satuan dasar (mis. 1 dus = 12 kg). Dipakai PR, RFQ, PO, dan GR (M-162). */
import { Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { QtyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";

export default function ConversionUnitsField({ value, onChange, baseUnit }) {
  const rows = value || [];
  const base = baseUnit || "satuan dasar";
  const set = (i, patch) => onChange(rows.map((r, idx) => (idx === i ? { ...r, ...patch } : r)));
  return (
    <div className="space-y-1.5" data-testid="master-field-conversion_units">
      <Label className="text-xs md:text-sm font-medium">Konversi satuan</Label>
      <p className="text-xs text-muted-foreground">Untuk barang yang dibeli per dus, karung, atau pak. Contoh: 1 dus = 12 {base}.</p>
      {rows.map((r, i) => (
        <div key={i} className="flex items-center gap-2 text-sm" data-testid={`conversion-row-${i}`}>
          <span>1</span>
          <Input value={r.unit || ""} placeholder="dus" aria-label={`Nama satuan konversi ${i + 1}`}
            onChange={(e) => set(i, { unit: e.target.value })} className="glass-input w-28" data-testid={`conversion-unit-${i}`} />
          <span>=</span>
          <QtyInput decimals={6} value={r.factor ?? ""} placeholder="12" aria-label={`Isi satuan konversi ${i + 1} dalam ${base}`}
            onValueChange={(v) => set(i, { factor: v })} className="glass-input w-24 text-right tabular-nums" data-testid={`conversion-factor-${i}`} />
          <span className="text-muted-foreground">{base}</span>
          <Button variant="ghost" size="icon-sm" aria-label={`Hapus konversi ${i + 1}`}
            onClick={() => onChange(rows.filter((_, idx) => idx !== i))} data-testid={`conversion-remove-${i}`}><Trash2 /></Button>
        </div>
      ))}
      <Button type="button" size="sm" variant="outline" onClick={() => onChange([...rows, { unit: "", factor: "" }])} data-testid="conversion-add">
        <Plus /> Tambah satuan
      </Button>
    </div>
  );
}
