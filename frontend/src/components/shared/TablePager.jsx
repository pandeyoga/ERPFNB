/** TablePager — kaki tabel berhalaman: "Menampilkan 1–100 dari 268" + Sebelumnya/Berikutnya.
 *
 * Jumlah baris selalu disebut supaya daftar yang terpotong tidak dikira lengkap (M-172). Tidak tampil bila kosong.
 * Props: page (mulai 1), pageSize, total, shown (baris di halaman ini; bawaan dihitung), onPage(page), disabled, testId
 */
import { Button } from "@/components/ui/button";
import { fmtNumber } from "@/lib/format";

export default function TablePager({ page, pageSize, total, shown, onPage, disabled = false, testId = "pager" }) {
  if (!total) return null;
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const from = (page - 1) * pageSize + 1;
  const to = Math.min(total, shown != null ? from + shown - 1 : page * pageSize);
  return (
    <div className="px-4 py-3 border-t border-border/50 flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground" data-testid={testId}>
      <span className="tabular-nums" aria-live="polite">Menampilkan {fmtNumber(from)}–{fmtNumber(to)} dari {fmtNumber(total)}</span>
      {pages > 1 && (
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" disabled={disabled || page <= 1} onClick={() => onPage(page - 1)} data-testid={`${testId}-prev`}>Sebelumnya</Button>
          <span className="tabular-nums">{page}/{pages}</span>
          <Button variant="outline" size="sm" disabled={disabled || page >= pages} onClick={() => onPage(page + 1)} data-testid={`${testId}-next`}>Berikutnya</Button>
        </div>
      )}
    </div>
  );
}
