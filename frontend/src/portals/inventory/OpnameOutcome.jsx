/** Jalannya pengesahan opname (M-187, M-188): besar selisih, siapa menghitung, siapa mengesahkan, kapan stok disesuaikan. */
import { AlertTriangle, CheckCircle2, Clock } from "lucide-react";
import KeyFacts from "@/components/shared/KeyFacts";
import { viewerDecision } from "@/components/shared/approvalDecision";
import { fmtDate, fmtDateTime, fmtRp } from "@/lib/format";
import { cn } from "@/lib/utils";

/** Izin menghitung = izin server (`_COUNTERS`, routers/inventory.py). */
export const canCount = (can) => ["outlet.opname.execute", "inventory.opname.start", "inventory.opname.submit"].some((p) => can(p));

function outcome(sess) {
  const limit = fmtRp(sess.approval_limit_idr || 0);
  const by = sess.people?.approved_by;
  switch (sess.status) {
    case "awaiting_approval":
      return { tone: "border-amber-500", icon: Clock, text: <>Menunggu disahkan manajer gudang atau keuangan, karena {Number(sess.approval_limit_idr) > 0
        ? `selisihnya di atas batas ${limit}` : "semua hasil opname harus disahkan (batasnya Rp 0)"}. <b>Stok belum berubah.</b> Sesudah disahkan, selisihnya dicatat per {fmtDate(sess.booking?.date || sess.opname_date)}.</> };
    case "posting": case "submitting":
      return { tone: "border-sky-500", icon: Clock, text: "Selisihnya sedang dibukukan. Muat ulang halaman sebentar lagi." };
    case "posted":
      return { tone: "border-emerald-500", icon: CheckCircle2,
        text: <>Stok sudah disesuaikan{sess.posted_at ? ` ${fmtDateTime(sess.posted_at)}` : ""}, dicatat per {fmtDate(sess.opname_date)}. {sess.late_booked_on
          ? `Kekurangan yang melebihi stok per tanggal itu dicatat per ${fmtDate(sess.late_booked_on)}. ` : ""}{by ? `Disahkan ${by}.` : sess.variance_abs_value != null ? `Selisihnya tidak melewati batas ${limit}, jadi langsung dibukukan.` : ""}</> };
    case "cancelled":
      return { tone: "border-muted-foreground", icon: AlertTriangle, text: `Sesi ini dibatalkan${sess.cancelled_reason ? ` (${sess.cancelled_reason})` : ""}. Hitungannya tidak dibukukan.` };
    default:
      return sess.rejected_reason ? { tone: "border-red-500", icon: AlertTriangle,
        text: <>Ditolak {sess.people?.rejected_by || "manajer"}{sess.rejected_at ? ` ${fmtDateTime(sess.rejected_at)}` : ""}: <b>{sess.rejected_reason}</b>. Betulkan hitungannya, lalu ajukan lagi.</> } : null;
  }
}

export default function OpnameOutcome({ sess }) {
  const o = outcome(sess);
  if (!o) return null;
  const Icon = o.icon;
  const p = sess.people || {};
  const { blocked } = viewerDecision(sess.viewer);
  return (
    <div className={cn("glass-card p-4 border-l-4 space-y-3", o.tone)} data-testid="opn-outcome">
      <p className="text-sm flex items-start gap-2" data-testid={sess.status === "in_progress" ? "opn-rejected-note" : "opn-closed-note"}>
        <Icon className="h-4 w-4 shrink-0 mt-0.5" aria-hidden /> <span>{o.text}</span>
      </p>
      {sess.status !== "in_progress" && sess.status !== "cancelled" && (
        <KeyFacts testId="opn-outcome-facts" items={[
          { label: "Barang dihitung", value: `${sess.counted_items || 0} dari ${sess.total_items || 0}`, numeric: true },
          { label: "Besar selisih", value: fmtRp(sess.variance_abs_value ?? Math.abs(sess.total_variance_value || 0)), numeric: true },
          { label: "Lebih", value: fmtRp(sess.variance_gain_value || 0), numeric: true, hidden: sess.variance_gain_value == null },
          { label: "Kurang", value: fmtRp(sess.variance_loss_value || 0), numeric: true, hidden: sess.variance_loss_value == null },
          { label: "Dihitung oleh", value: (p.counted_by?.length ? p.counted_by : [p.started_by]).filter(Boolean).join(", ") },
          { label: "Diajukan oleh", value: p.submitted_by },
          { label: "Disahkan oleh", value: p.approved_by, hidden: sess.status === "posted" && !p.approved_by },
        ]} />
      )}
      {(blocked || (sess.viewer && !sess.viewer.can_approve && sess.viewer.reason)) && (
        <p className={cn("text-xs", sess.booking?.problem ? "text-amber-800 dark:text-amber-400" : "text-muted-foreground")} data-testid="opn-approve-blocked">{blocked || sess.viewer.reason}</p>
      )}
    </div>
  );
}
