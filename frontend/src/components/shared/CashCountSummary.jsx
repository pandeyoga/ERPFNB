/**
 * Hitungan uang tunai di laci (M-228): terhitung vs seharusnya, rinciannya, selisih + alasan, dan hitungan sebelumnya.
 * Dipakai layar tutup hari toko dan rincian penjualan yang diperiksa Finance, supaya keduanya melihat angka yang sama.
 */
import { cn } from "@/lib/utils";
import { fmtDateTime, fmtRp } from "@/lib/format";

const rp = (v) => fmtRp(v || 0, { decimals: 2 });
export const cashDiffText = (diff) => (diff ? `${diff < 0 ? "kurang" : "lebih"} ${rp(Math.abs(diff))}` : "cocok");

/** Satu kalimat untuk baris daftar & dialog validasi; null bila cocok atau belum dihitung. Hanya `cash_count` dari server yang
 *  dibaca: `cash_difference` di laporan penjualan adalah angka saat menghitung, basi begitu penjualannya diubah. */
export function cashDiffNote(ds) {
  const { difference, reason } = ds?.cash_count || {};
  return difference ? `Uang laci ${cashDiffText(difference)}${reason ? `: ${reason}` : ", belum ada alasannya"}` : null;
}

const Line = ({ label, value, className }) => (
  <div className={cn("flex justify-between gap-3", className)}>
    <span>{label}</span><span className="tabular-nums font-medium whitespace-nowrap">{value}</span>
  </div>
);

export default function CashCountSummary({ count }) {
  const diff = count.difference;
  const by = [count.counted_by_name && `oleh ${count.counted_by_name}`, count.counted_at && fmtDateTime(count.counted_at)].filter(Boolean).join(", ");
  return (
    <div className="space-y-2 text-sm" data-testid="cash-count-summary">
      {(count.breakdown || []).map((b) => <Line key={b.key} label={b.label} value={rp(b.amount)} className="text-muted-foreground" />)}
      <Line label="Seharusnya di laci" value={rp(count.expected)} className="border-t border-border/50 pt-2" />
      <Line label="Hasil hitungan" value={rp(count.counted)} />
      <Line label="Selisih" value={diff ? cashDiffText(diff) : "Cocok"}
        className={cn("border-t border-border/50 pt-2 font-semibold", diff ? "text-amber-800 dark:text-amber-400" : "text-emerald-700 dark:text-emerald-400")} />
      {!!diff && <p>{count.reason ? <><strong>Alasan:</strong> {count.reason}</> : "Alasan belum diisi."}</p>}
      <p className="text-xs text-muted-foreground">Dihitung {by || "toko"}. Uang modal laci dan kas kecil tidak termasuk.</p>
      {(count.history || []).length > 0 && (
        <ul className="text-xs text-muted-foreground space-y-1" data-testid="cash-count-history">
          {count.history.map((h, i) => (
            <li key={h.at || i}>Hitungan sebelumnya: {rp(h.counted)}, {cashDiffText(h.difference)}{h.reason ? ` (${h.reason})` : ""}{h.by_name ? `, oleh ${h.by_name}` : ""}{h.at ? `, ${fmtDateTime(h.at)}` : ""}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
