import dayjs from "dayjs";
import "dayjs/locale/id";
import relativeTime from "dayjs/plugin/relativeTime";
import timezone from "dayjs/plugin/timezone";
import utc from "dayjs/plugin/utc";

dayjs.extend(utc);
dayjs.extend(timezone);
dayjs.extend(relativeTime);
dayjs.locale("id");
dayjs.tz.setDefault("Asia/Jakarta");

export const TZ = "Asia/Jakarta";

/** Rp 1.234.567 with no decimals. Spasi setelah "Rp" = NBSP (\u00A0) agar "Rp" tidak terpisah
 *  dari angka saat kolom sempit (sebelumnya nominal pecah jadi dua baris di tabel). */
export function fmtRp(value, opts = {}) {
  if (value == null || isNaN(value)) return "-";
  const n = Number(value);
  const sign = n < 0 ? "-" : "";
  const abs = Math.abs(n);
  const formatted = abs.toLocaleString("id-ID", {
    maximumFractionDigits: opts.decimals ?? 0,
  });
  return `${sign}Rp\u00A0${formatted}`;
}

export function fmtNumber(value, decimals = 0) {
  if (value == null || isNaN(value)) return "-";
  return Number(value).toLocaleString("id-ID", { maximumFractionDigits: decimals });
}

export function fmtPct(value, decimals = 1) {
  if (value == null || isNaN(value)) return "-";
  return `${(value > 0 ? "+" : "")}${Number(value).toFixed(decimals)}%`;
}

/** "23 Apr 2026" — spasi = NBSP agar tanggal tidak terpecah dua baris di kolom sempit. */
export function fmtDate(d, fmt = "DD MMM YYYY") {
  if (!d) return "-";
  return dayjs(d).tz(TZ).format(fmt).replace(/ /g, "\u00A0");
}

/** "23 Apr 2026 17:42" */
export function fmtDateTime(d) {
  if (!d) return "-";
  return dayjs(d).tz(TZ).format("DD MMM YYYY HH:mm");
}

/** "2 jam lalu" */
export function fmtRelative(d) {
  if (!d) return "-";
  return dayjs(d).fromNow();
}

export function todayJakartaISO() {
  return dayjs().tz(TZ).format("YYYY-MM-DD");
}

/** Tanggal bisnis WIB "YYYY-MM-DD" dari Date/ISO (pengganti `d.toISOString().slice(0, 10)` yang memakai tanggal UTC
 *  dan mundur sehari pukul 00:00–07:00 WIB — L-37). */
export function isoDateJakarta(d = new Date()) {
  return dayjs(d).tz(TZ).format("YYYY-MM-DD");
}

/** Periode bisnis WIB "YYYY-MM" (bulan ini, atau `monthsAgo` bulan lalu) — pengganti `new Date().toISOString().slice(0, 7)`
 *  yang pada tanggal 1 pukul 00:00–07:00 WIB masih memberi bulan sebelumnya (L-37 / P2-1). */
export function periodJakarta(monthsAgo = 0) {
  return dayjs().tz(TZ).subtract(monthsAgo, "month").format("YYYY-MM");
}

/** Rentang tanggal satu bulan "YYYY-MM" untuk filter `date_from`/`date_to` (kedua ujung ikut dihitung server):
 *  hari pertama s.d. hari TERAKHIR bulan itu — bukan tanggal 1 bulan berikut (M-022). */
export function monthDateRange(period) {
  if (!/^\d{4}-\d{2}$/.test(period || "")) return {};
  const [y, m] = period.split("-").map(Number);
  const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
  return { date_from: `${period}-01`, date_to: `${period}-${String(last).padStart(2, "0")}` };
}

export function initials(name) {
  if (!name) return "??";
  const parts = name.trim().split(/\s+/);
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

// Aliases for consistency across codebase
export const formatCurrency = fmtRp;
export const formatDateID = fmtDate;

export { dayjs };

/** Nilai item antrean persetujuan: uang (Rp) kecuali profil bersatuan non-uang (lembur = jam, cuti = hari;
 *  `amount_label` dari backend routers/approvals.py). */
const NON_MONEY_UNITS = { Jam: "jam", Hari: "hari" };
export function fmtApprovalAmount(item) {
  const unit = NON_MONEY_UNITS[item?.amount_label];
  return unit ? `${Number(item.amount || 0).toLocaleString("id-ID")} ${unit}` : fmtRp(item?.amount || 0);
}
