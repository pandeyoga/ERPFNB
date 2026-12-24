/** Kalimat kartu penjualan berjalan (M-061): "belum ada laporan" dibedakan dari Rp 0. Dipakai Overview, Sales Analytics,
 *  PDF laporan, dan Owner Cockpit. `k` = ringkasan GET /executive/kpis. Server lama (tanpa hitungan toko) → perilaku lama. */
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

/** Total revenue kemarin di /owner. `digest.yesterday_report` = toko yang sudah/belum melapor; server lama → perilaku lama. */
export function yesterdaySales(digest) {
  const r = digest?.yesterday_report;
  const value = fmtRp(digest?.yesterday_total || 0);
  if (!r) return { value, note: null };
  const n = r.awaiting_validation > 0 ? fmtNumber(r.awaiting_validation) : null;
  const waiting = n ? ` ${n} laporan menunggu validasi Finance.` : "";
  if (!r.reported) {
    return n ? { value: "Menunggu validasi", empty: true, note: `${n} dari ${r.expected} toko sudah melapor, belum divalidasi Finance.` }
      : { value: NOT_REPORTED, empty: true, note: `0 dari ${r.expected} toko sudah melapor.` };
  }
  if (!r.missing?.length) return { value, note: `Semua toko (${r.expected}) sudah melapor.` };
  return { value, note: `${r.reported} dari ${r.expected} toko sudah melapor. Belum: ${r.missing.join(", ")}.${waiting}` };
}

export function weekSales(kpis) {
  const k = kpis || {};
  return { value: k.wtd_reported_days === 0 ? NOT_REPORTED : fmtRp(k.sales_wtd), sub: k.week_start ? `Sejak ${fmtDate(k.week_start, "DD MMM")}` : undefined };
}
