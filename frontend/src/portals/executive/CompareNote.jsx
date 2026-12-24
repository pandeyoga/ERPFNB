import { fmtNumber } from "@/lib/format";

/** 6.8 → "+6,8%". */
export const signedPct = (v) => `${v > 0 ? "+" : ""}${fmtNumber(v, 1)}%`;

/** Catatan pembanding Profit Walk & Period Compare: rentang yang dipakai menghitung naik/turun, atau alasan tidak dihitung.
 *  `info` = blok `compare` dari server ({ range_label, comparable, note, cogs_note }). */
export default function CompareNote({ info }) {
  if (!info) return null;
  return (
    <div className="space-y-1 text-xs text-muted-foreground" data-testid="compare-note">
      <p>{info.note || `Naik/turun dihitung dari ${info.range_label}, sama dengan Laba Rugi.`}</p>
      {info.cogs_note && <p data-testid="compare-cogs-note">{info.cogs_note}</p>}
    </div>
  );
}
