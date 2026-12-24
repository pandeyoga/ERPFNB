/** Baris jurnal (akun, memo, debit, kredit) — dipakai daftar Jurnal, pengajuan jurnal & jurnal berulang, supaya orang
 * kedua melihat akun debit/kredit sebelum memposting atau menyetujui (M-480, SEC-1). */
import { fmtRp } from "@/lib/format";

const num = (v) => parseFloat(v) || 0;

/** Baris jurnal sebagai teks untuk dialog konfirmasi: "Dr 5304 Biaya admin — Rp 900.000". */
export function journalLinesText(lines) {
  return (lines || []).map((l) => {
    const dr = num(l.dr);
    return `${dr ? "Dr" : "Cr"} ${l.coa_code || ""} ${l.coa_name || l.coa_id || ""} — ${fmtRp(dr || num(l.cr))}`.replace(/ {2,}/g, " ");
  }).join("\n");
}

const ROW = "grid grid-cols-[minmax(0,1fr)_6.5rem_6.5rem] sm:grid-cols-[minmax(0,1fr)_8rem_8rem] gap-3";
const AMT = "text-right tabular-nums";

export default function JournalLines({ lines, testId }) {
  if (!lines?.length) return <p className="text-sm text-muted-foreground">Tidak ada baris jurnal.</p>;
  const total = (k) => lines.reduce((s, l) => s + num(l[k]), 0);
  return (
    <div className="space-y-1 text-xs" data-testid={testId}>
      <div className={`${ROW} text-[11px] uppercase tracking-wide text-muted-foreground font-semibold`}>
        <span>Baris Jurnal ({lines.length})</span><span className="text-right">Debit</span><span className="text-right">Kredit</span>
      </div>
      <ul>
        {lines.map((l, i) => (
          <li key={i} className={`${ROW} border-t border-border/30 py-1.5`}>
            <span className="min-w-0">
              <span className="text-muted-foreground tabular-nums">{l.coa_code}</span>{" "}
              <span className="font-medium">{l.coa_name || l.coa_id}</span>
              {l.dim_outlet_name ? <span className="text-muted-foreground"> · {l.dim_outlet_name}</span> : null}
              {l.memo ? <span className="text-muted-foreground"> · {l.memo}</span> : null}
            </span>
            <span className={AMT}>{num(l.dr) ? fmtRp(l.dr) : "—"}</span>
            <span className={AMT}>{num(l.cr) ? fmtRp(l.cr) : "—"}</span>
          </li>
        ))}
      </ul>
      <div className={`${ROW} border-t-2 border-border/60 py-1.5 font-semibold`}>
        <span>Total</span><span className={AMT}>{fmtRp(total("dr"))}</span><span className={AMT}>{fmtRp(total("cr"))}</span>
      </div>
    </div>
  );
}
