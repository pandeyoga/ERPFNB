/** Pajak dokumen pembelian (PO & GR). Isian kolom Pajak = PERSEN: "11" = 11%. Pecahan lama (0,11) tetap dibaca 11%,
 *  sama dengan server (`procurement_service.tax_fraction`). Hitungannya sama dengan yang dibukukan server: diskon
 *  dipotong per baris, pajak per tarif dibulatkan sekali ke sen (`doc_tax`). */
import { QtyInput } from "@/components/shared/NumberInput";

export const taxFraction = (v) => {
  const n = Number(v) || 0;
  return n >= 1 ? Math.round(n * 1e4) / 1e6 : n;
};
/** Tarif tersimpan (0.11) atau isian (11) → angka persen untuk layar: 11. */
export const taxPercent = (v) => Math.round(taxFraction(v) * 1e6) / 1e4;

/** lines: [{ net, rate }] — net rupiah sesudah diskon, rate pecahan (0.11). */
export function docTotals(lines) {
  const byRate = new Map();
  lines.forEach(({ net, rate }) => byRate.set(rate, (byRate.get(rate) || 0) + Math.round(net * 100)));
  let subtotal = 0, tax = 0;
  byRate.forEach((sen, rate) => { subtotal += sen; tax += Math.round(sen * rate); });
  return { subtotal: subtotal / 100, tax: tax / 100, grand: (subtotal + tax) / 100 };
}

/** Isian tarif pajak dalam persen; ketikan 0,11 dirapikan menjadi 11 saat kotaknya ditinggalkan. */
export function TaxPercentInput({ value, onChange, className = "w-16", testId, ...props }) {
  return (
    <span className="inline-flex items-center gap-1">
      <QtyInput {...props} value={value} decimals={2} placeholder="0" onValueChange={(v) => onChange(v.replace("-", ""))}
        onBlur={() => { const n = Number(value) || 0; if (n > 0 && n < 1) onChange(String(taxPercent(n))); }}
        className={`glass-input ${className}`} data-testid={testId} />
      <span className="text-sm text-muted-foreground" aria-hidden="true">%</span>
    </span>
  );
}
