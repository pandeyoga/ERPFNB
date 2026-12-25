/** VoucherRedemption/constants.js */
/**
 * VoucherRedemption.jsx — Sprint CRM-B
 * Outlet Voucher Redemption Station
 *
 * Flow: Lookup Customer → See Active Vouchers / Enter Code → Verify → Confirm Claim → Success
 * Side panel: Today’s Redemption Log (live)
 */
import {
  CheckCircle2, XCircle,
  AlertTriangle,
} from "lucide-react";
import { fmtDate, isoDateJakarta } from "@/lib/format";

// ── Constants ─────────────────────────────────────────────────────────────────

const TIER_CONFIG = {
  bronze:   { label: "Bronze",   className: "bg-amber-100 dark:bg-amber-500/15 text-amber-800 dark:text-amber-400 border-amber-200 dark:border-amber-500/30" },
  silver:   { label: "Silver",   className: "bg-muted/40 text-foreground border-border" },
  gold:     { label: "Gold",     className: "bg-yellow-100 dark:bg-yellow-500/15 text-yellow-800 dark:text-yellow-400 border-yellow-300 dark:border-yellow-500/30" },
  platinum: { label: "Platinum", className: "bg-purple-100 dark:bg-purple-500/15 text-purple-800 dark:text-purple-400 border-purple-200 dark:border-purple-500/30" },
};

const STATUS_CONFIG = {
  valid:            { label: "Voucher Valid",       icon: CheckCircle2, color: "text-emerald-700 dark:text-emerald-400", bg: "bg-emerald-50 border-emerald-200" },
  expired:          { label: "Voucher Kadaluarsa",  icon: XCircle,      color: "text-red-700 dark:text-red-400",     bg: "bg-red-50 border-red-200" },
  used:             { label: "Voucher Sudah Dipakai",icon: XCircle,     color: "text-red-700 dark:text-red-400",     bg: "bg-red-50 border-red-200" },
  already_claimed:  { label: "Sudah Diklaim",       icon: XCircle,      color: "text-red-700 dark:text-red-400",     bg: "bg-red-50 border-red-200" },
  invalid:          { label: "Kode Tidak Valid",    icon: AlertTriangle, color: "text-amber-800 dark:text-amber-400",  bg: "bg-amber-50 border-amber-200" },
  benefit_unset:    { label: "Isi Voucher Belum Diatur", icon: AlertTriangle, color: "text-amber-800 dark:text-amber-400", bg: "bg-amber-500/10 border-amber-500/30" },
  ambiguous:        { label: "Pilih Jenis Voucher", icon: AlertTriangle, color: "text-amber-800 dark:text-amber-400", bg: "bg-amber-500/10 border-amber-500/30" },
  customer_mismatch:{ label: "Bukan Milik Customer",icon: AlertTriangle, color: "text-amber-800 dark:text-amber-400",  bg: "bg-amber-50 border-amber-200" },
};

const STEP = { LOOKUP: 0, VERIFY: 1, CONFIRM: 2, SUCCESS: 3 };

// ── Helpers ───────────────────────────────────────────────────────────────────
const fmtTime = (dt) => (dt ? fmtDate(dt, "HH:mm") : "-");
function daysUntil(dt) {
  if (!dt) return null;
  // berlaku sampai akhir hari terakhirnya (WIB): 0 = hari ini hari terakhir, negatif = sudah lewat
  return Math.round((new Date(isoDateJakarta(new Date(dt))) - new Date(isoDateJakarta())) / 86400000);
}

// ── Sub-components ────────────────────────────────────────────────────────────
export { TIER_CONFIG, STATUS_CONFIG, STEP, fmtTime, daysUntil };
