/** QtyInput — kotak isian jumlah stok. Teks (bukan type="number"): peramban berbahasa Inggris membuang koma, sehingga
 * "44,5" tersimpan 445 (M-189). Koma dan titik diterima; tulisan yang meragukan ditandai, tidak ditebak.
 *
 * Props: value (angka server atau teks yang sedang diketik), onChange(teks), testId, className (kotak), + props <Input>.
 * Baca hasilnya dengan `parseQty` (null = kosong, NaN = belum benar).
 */
import { useId } from "react";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { qtyError, qtyText } from "@/lib/format";

export default function QtyInput({ value, onChange, className, testId, ...props }) {
  const errId = useId();
  const error = qtyError(value);
  return (
    <div className="min-w-0">
      <Input {...props} type="text" inputMode="decimal" autoComplete="off" value={qtyText(value)} onChange={(e) => onChange(e.target.value)}
        aria-invalid={!!error} aria-describedby={error ? errId : undefined}
        className={cn("glass-input text-right tabular-nums", error && "border-destructive", className)} data-testid={testId} />
      {error && <p id={errId} className="mt-1 text-xs text-destructive text-right">{error}</p>}
    </div>
  );
}
