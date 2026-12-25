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

/** Jumlah stok/bahan: sampai 3 desimal tanpa nol berlebih — 2.5 → "2,5", 12 → "12", 0.125 → "0,125" (M-175).
 *  Pakai ini untuk semua qty; `fmtNumber` (tanpa desimal) untuk hitungan dokumen/baris, `fmtRp` untuk uang. */
export function fmtQty(value, maxDecimals = 3) {
  if (value == null || value === "" || isNaN(value)) return "-";
  const n = Number(Number(value).toFixed(maxDecimals));
  return (n === 0 ? 0 : n).toLocaleString("id-ID", { maximumFractionDigits: maxDecimals });   // -0 → 0
}

const QTY_THOUSANDS = /^\d{1,3}(\.\d{3})+$/;

/** Isian jumlah → angka. Koma dan titik sama-sama diterima sebagai desimal ("44,5" = "44.5"); titik ribuan diterima bila
 *  jelas ("1.250,5", "1.250.000"). null = kosong. NaN = tidak bisa dibaca atau meragukan ("1.250" bisa 1250 atau 1,25):
 *  jangan ditebak, tampilkan `qtyError` (M-189). */
export function parseQty(value) {
  if (typeof value === "number") return value;
  const s = String(value ?? "").replace(/\s/g, "");
  if (!s) return null;
  const [whole, frac, more] = s.split(",");
  if (more === undefined && frac !== undefined && QTY_THOUSANDS.test(whole) && /^\d*$/.test(frac)) {
    return Number(`${whole.replace(/\./g, "")}.${frac || 0}`);
  }
  if (QTY_THOUSANDS.test(s)) {
    if (s.split(".").length > 2) return Number(s.replace(/\./g, ""));
    if (!s.startsWith("0")) return NaN;
  }
  return /^(\d+[.,]?\d*|[.,]\d+)$/.test(s) ? Number(s.replace(",", ".")) : NaN;
}

/** Penjelasan kenapa isian jumlah belum bisa dipakai; null bila sudah benar atau kosong. */
export function qtyError(value) {
  if (!Number.isNaN(parseQty(value))) return null;
  const s = String(value).trim();
  if (QTY_THOUSANDS.test(s)) return `Meragukan: tulis ${s.replace(".", "")} atau ${s.replace(".", ",").replace(/0+$/, "")}`;
  return "Isi angka, contoh 12,5";
}

/** Nilai untuk kotak isian jumlah: angka dari server ditulis dengan koma; teks yang sedang diketik dibiarkan. */
export function qtyText(value) {
  return typeof value === "number" ? String(value).replace(".", ",") : value ?? "";
}

/** Persen untuk dibaca: 88.9 → "88,9%", 94 → "94%". Koma desimal, tanpa nol berlebih. `value` sudah dalam persen. Jangan
 *  `toFixed()` di layar: hasilnya titik desimal (dijaga `ds.decimal-point` di scripts/ux_audit.py). */
export function fmtPct(value, decimals = 1) {
  return value == null || value === "" || isNaN(value) ? "-" : `${fmtQty(value, decimals)}%`;
}

/** Persen perubahan/selisih, dengan tanda: 6.57 → "+6,6%", -3.2 → "-3,2%". */
export function fmtPctChange(value, decimals = 1) {
  const text = fmtPct(value, decimals);
  return /^[1-9]|^0,/.test(text) ? `+${text}` : text;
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

/** "Selamat pagi/siang/sore/malam" menurut jam WIB, batas jam sama dengan server (`daily_briefing_service._greeting_for_hour`). */
export function greetingWIB(now = new Date()) {
  const h = dayjs(now).tz(TZ).hour();
  if (h < 4) return "Selamat malam";
  if (h < 11) return "Selamat pagi";
  if (h < 15) return "Selamat siang";
  return h < 18 ? "Selamat sore" : "Selamat malam";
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

/** "2026-11" → "November 2026" (kalimat untuk pengguna). */
export function periodLabel(period) {
  if (!/^\d{4}-\d{2}$/.test(period || "")) return period || "-";
  return new Date(`${period}-01T00:00:00Z`).toLocaleDateString("id-ID", { month: "long", year: "numeric", timeZone: "UTC" });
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
  if (item?.amount_unknown) return "Harga belum diketahui";      // PR dengan barang tanpa harga (M-126), bukan Rp 0
  if (item?.amount == null && item?.days_count != null) return `${Number(item.days_count).toLocaleString("id-ID")} hari`;
  const unit = NON_MONEY_UNITS[item?.amount_label];
  if (unit) return `${Number(item.amount || 0).toLocaleString("id-ID")} ${unit}`;
  // nominal PR dari harga pembelian terakhir / ketikan peminta, belum harga supplier
  return `${fmtRp(item?.amount || 0)}${item?.amount_label === "Total Estimasi" ? " (perkiraan)" : ""}`;
}
