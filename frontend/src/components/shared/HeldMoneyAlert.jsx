/** Peringatan uang toko yang tertahan lebih lama dari batasnya (M-006): tunai belum disetor, kartu/QRIS belum masuk bank.
 *  `rows` = baris `held_money` dari server (kalimat & batas harinya dari sana); hanya yang terlambat yang tampil. */
import { AlertTriangle } from "lucide-react";
import { fmtRp } from "@/lib/format";
import { cn } from "@/lib/utils";

export default function HeldMoneyAlert({ rows, max = 5, showOutlet = true, className }) {
  const late = (rows || []).filter((r) => r.late);
  if (!late.length) return null;
  return (
    <div role="status" data-testid="held-money-alert"
      className={cn("rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-amber-800 dark:text-amber-400", className)}>
      <div className="flex items-center gap-2 text-sm font-semibold">
        <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden /> Uang toko belum masuk bank
      </div>
      <ul className="mt-1 divide-y divide-amber-500/20">
        {late.slice(0, max).map((r) => (
          <li key={`${r.outlet_id}-${r.kind}`} className="py-1.5 text-xs" data-testid={`held-money-${r.outlet_id}-${r.kind}`}>
            <div className="flex items-baseline justify-between gap-3 text-sm">
              <span className="min-w-0 font-medium">{showOutlet ? r.outlet_name : r.label}</span>
              <span className="shrink-0 font-semibold tabular-nums">{fmtRp(r.late_amount)}</span>
            </div>
            <p>{r.message}</p>
          </li>
        ))}
      </ul>
      {late.length > max && <p className="text-xs">dan {late.length - max} lainnya; lihat semuanya di Cash Position.</p>}
    </div>
  );
}
