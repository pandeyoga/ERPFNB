import { fmtRp } from "@/lib/format";
/** ReservationList/constants.js */
/**
 * Outlet Portal — Reservation Management
 * Statuses: pending, waitlist, confirmed, rescheduled, cancelled, completed, no_show
 * DP/Downpayment: amount, status, payment_method, dp_deadline, dp_reference, dp_paid_at
 */
import {
  CheckCircle2, XCircle,
  CalendarX, CalendarClock, ListOrdered,
  Banknote, CreditCard, Wallet, QrCode, Clock3, CheckCheck,
} from "lucide-react";

// ─── STATUS CONFIG ──────────────────────────────────────────────

const STATUS_CONFIG = {
  pending:     { label: "Menunggu",       color: "bg-amber-100 dark:bg-amber-500/15 text-amber-700 dark:text-amber-400 border-amber-300 dark:border-amber-500/30",    dot: "bg-amber-500",   icon: Clock3 },
  waitlist:    { label: "Waitlist",       color: "bg-teal-100 dark:bg-teal-500/15 text-teal-700 dark:text-teal-400 border-teal-300 dark:border-teal-500/30",       dot: "bg-teal-500",    icon: ListOrdered },
  confirmed:   { label: "Dikonfirmasi",   color: "bg-blue-100 dark:bg-blue-500/15 text-blue-700 dark:text-blue-400 border-blue-300 dark:border-blue-500/30",       dot: "bg-blue-500",    icon: CheckCircle2 },
  rescheduled: { label: "Dijadwal Ulang", color: "bg-indigo-100 dark:bg-indigo-500/15 text-indigo-700 dark:text-indigo-400 border-indigo-300 dark:border-indigo-500/30", dot: "bg-indigo-500",  icon: CalendarClock },
  completed:   { label: "Selesai",        color: "bg-emerald-100 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-400 border-emerald-300 dark:border-emerald-500/30", dot: "bg-emerald-500", icon: CheckCheck },
  cancelled:   { label: "Dibatalkan",     color: "bg-red-100 dark:bg-red-500/15 text-red-700 dark:text-red-400 border-red-300 dark:border-red-500/30",          dot: "bg-red-400",     icon: XCircle },
  no_show:     { label: "Tidak Hadir",    color: "bg-muted/40 text-muted-foreground border-border",       dot: "bg-gray-400",    icon: CalendarX },
};

// ─── DEPOSIT STATUS CONFIG ───────────────────────────────────────
const DEPOSIT_CONFIG = {
  none:      { label: "Tidak Diperlukan",  color: "text-muted-foreground" },
  pending:   { label: "Menunggu Pembayaran", color: "text-amber-800 dark:text-amber-400" },
  paid:      { label: "Lunas",             color: "text-emerald-700 dark:text-emerald-400" },
  applied:   { label: "Dipakai di Tagihan", color: "text-emerald-700 dark:text-emerald-400" },
  refund_pending: { label: "Menunggu Pengembalian", color: "text-amber-800 dark:text-amber-400" },
  refunded:  { label: "Dikembalikan",      color: "text-blue-700 dark:text-blue-400" },
  forfeited: { label: "Hangus",            color: "text-red-700 dark:text-red-400" },
};

const PAYMENT_METHODS = [
  { value: "cash",         label: "Cash",         icon: Banknote },
  { value: "transfer_bank",label: "Transfer Bank", icon: CreditCard },
  { value: "qris",         label: "QRIS",         icon: QrCode },
  { value: "ovo",          label: "OVO",          icon: Wallet },
  { value: "gopay",        label: "GoPay",        icon: Wallet },
  { value: "dana",         label: "DANA",         icon: Wallet },
  { value: "shopeepay",    label: "ShopeePay",    icon: Wallet },
  { value: "other",        label: "Lainnya",      icon: Wallet },
];

// M-264: DP yang ditandai lunas langsung dijurnal — petugas melihat uangnya masuk ke mana sebelum menyimpan. "Lainnya"
// belum punya akun tujuan (server menolak), jadi tidak ditawarkan saat DP lunas.
const RECEIVABLE_METHODS = PAYMENT_METHODS.filter((m) => m.value !== "other");
const DP_TARGET = { cash: "Kas di Tangan", transfer_bank: "rekening bank utama" };

/** Keterangan di bawah pilihan metode saat DP ditandai lunas; null = belum dipilih. */
function dpTargetText(method) {
  if (!method || method === "other") return null;
  return `Uang masuk ke ${DP_TARGET[method] || "Piutang kartu/QRIS (sampai cair ke bank)"}, dicatat sebagai uang muka pelanggan.`;
}

const SOURCE_LABELS = {
  website: "Website", whatsapp: "WhatsApp", phone: "Telepon", walkin: "Walk-in", app: "App",
};

function fmtDate(d) {
  if (!d) return "—";
  return new Date(d).toLocaleDateString("id-ID", { day: "numeric", month: "short", year: "numeric" });
}

/** Isi dialog pembatalan: nasib DP ditulis apa adanya (uangnya tidak kembali sendiri). */
export const cancelDescription = (r) => `Reservasi atas nama ${r.customer_name || "-"} akan dibatalkan.${r.deposit_status === "paid"
  ? ` DP ${fmtRp(r.deposit_amount)} belum dikembalikan otomatis: statusnya menjadi "${DEPOSIT_CONFIG.refund_pending.label}" sampai uangnya dikembalikan atau dinyatakan hangus lewat panel DP.` : ""}`;

export { STATUS_CONFIG, DEPOSIT_CONFIG, PAYMENT_METHODS, RECEIVABLE_METHODS, dpTargetText, SOURCE_LABELS, fmtRp, fmtDate };
