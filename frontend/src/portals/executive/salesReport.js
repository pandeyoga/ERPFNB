/** Kalimat kartu penjualan berjalan (M-061): "belum ada laporan" dibedakan dari Rp 0. Dipakai Overview, Sales Analytics,
 *  dan PDF laporan. `k` = ringkasan GET /executive/kpis. Server lama (tanpa hitungan toko) → perilaku lama. */
import { fmtDate, fmtNumber, fmtRp } from "@/lib/format";

export const NOT_REPORTED = "Belum ada laporan";

export function todaySales(kpis) {
  const k = kpis || {};
  const reported = k.today_reported_outlets;
  if (reported == null) return { value: fmtRp(k.sales_today || 0), sub: "Daily sales tervalidasi" };
  const all = k.outlets_expected || 0;
  const waiting = k.today_awaiting_validation > 0 ? `${fmtNumber(k.today_awaiting_validation)} menunggu validasi` : null;
  const join = (...parts) => parts.filter(Boolean).join(" · ");
  if (reported > 0) {
    return {
      value: fmtRp(k.sales_today),
      sub: join(reported < all ? `${reported} dari ${all} toko sudah melapor` : `Semua toko (${all}) sudah melapor`, waiting),
    };
  }
  const yesterday = k.sales_yesterday == null ? "Kemarin juga belum ada laporan"
    : `Kemarin ${fmtRp(k.sales_yesterday)}${k.yesterday_reported_outlets < all ? ` (${k.yesterday_reported_outlets} toko)` : ""}`;
  return { value: NOT_REPORTED, sub: join(all ? `0 dari ${all} toko` : null, waiting, yesterday) };
}

export function weekSales(kpis) {
  const k = kpis || {};
  return { value: k.wtd_reported_days === 0 ? NOT_REPORTED : fmtRp(k.sales_wtd), sub: k.week_start ? `Sejak ${fmtDate(k.week_start, "DD MMM")}` : undefined };
}
