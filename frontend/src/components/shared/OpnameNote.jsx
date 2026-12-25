/** Tanda "Belum opname: laba belum final" di layar laba (M-030). `opname` = blok `opname` dari server
 *  ({ final, badge, note, outlets }); tidak tampil bila semua toko sudah opname semua barangnya. */
import { AlertCircle } from "lucide-react";
import { cn } from "@/lib/utils";
import { fmtPct } from "@/lib/format";

/** Margin yang belum final dikirim kosong oleh server → tulis alasannya, bukan 0% atau 100%. */
export const marginText = (pct, digits = 1) => (pct == null ? "Belum final" : fmtPct(pct, digits));

export default function OpnameNote({ opname, className, testId = "opname-pending" }) {
  if (!opname || opname.final !== false) return null;
  return (
    <div role="status" data-testid={testId}
      className={cn("flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 text-sm text-amber-800 dark:text-amber-400", className)}>
      <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
      <div className="min-w-0">
        <div className="font-semibold">{opname.badge}</div>
        <p className="text-xs">{opname.note}</p>
      </div>
    </div>
  );
}
