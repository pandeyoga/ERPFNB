/** ApprovalProgress — visualizes multi-tier approval state for an entity.
 *  Props:
 *    state: { has_workflow, tier, amount, steps, current_step_idx, is_complete, is_rejected, executed_steps }
 *    compact?: boolean
 *    amountLabel?: sama dengan `amount_label` antrean ("Total Estimasi" → ditandai perkiraan)
 */
import { CheckCircle2, Circle, XCircle, Clock } from "lucide-react";
import { fmtApprovalAmount } from "@/lib/format";
import { cn } from "@/lib/utils";

export default function ApprovalProgress({ state, compact = false, amountLabel }) {
  if (!state) return null;
  if (state.is_rejected) {
    return (
      <div className="rounded-xl border border-red-500/30 bg-red-500/5 p-3 text-sm text-red-800 dark:text-red-400 inline-flex items-center gap-2">
        <XCircle className="h-4 w-4" /> Ditolak
      </div>
    );
  }
  if (!state.has_workflow) {
    return (
      <div className="text-xs text-muted-foreground inline-flex items-center gap-2">
        <Clock className="h-3.5 w-3.5" /> Tanpa matriks persetujuan — cukup satu penyetuju
      </div>
    );
  }
  const steps = state.steps || [];
  const curIdx = state.current_step_idx;
  const approved = (state.executed_steps || []).filter((e) => e.action === "approved");
  return (
    <div className={cn("space-y-2", compact && "space-y-1")}>
      <div className="flex items-center justify-between">
        <div className="text-xs uppercase tracking-wide text-muted-foreground font-semibold">{state.tier?.label || "Tier"}</div>
        <div className="text-xs tabular-nums">{fmtApprovalAmount({ amount: state.amount, amount_label: amountLabel, amount_unknown: state.unknown_prices?.length > 0 })}</div>
      </div>
      {state.highest_reason && <p className="text-xs" data-testid="approval-highest-reason">{state.highest_reason}</p>}
      <div className="flex items-stretch gap-2">
        {steps.map((s, i) => {
          const done = i < approved.length;
          const isCurrent = curIdx === i;
          return (
            <div key={i} className={cn(
              "flex-1 rounded-xl border px-3 py-2 transition-colors",
              done ? "border-emerald-500/40 bg-emerald-500/5" :
              isCurrent ? "border-aurora/40 bg-aurora/5" :
              "border-border/50 bg-foreground/[0.02]",
            )}>
              <div className="flex items-center gap-2">
                {done
                  ? <CheckCircle2 className="h-3.5 w-3.5 text-emerald-700 dark:text-emerald-400" />
                  : isCurrent
                    ? <Clock className="h-3.5 w-3.5 text-aurora animate-pulse" />
                    : <Circle className="h-3.5 w-3.5 text-muted-foreground" />}
                <span className="text-xs font-semibold">{s.label || `Tahap ${i + 1}`}</span>
              </div>
              {!compact && (
                <div className="text-xs text-muted-foreground mt-0.5 truncate">
                  {done ? `Disetujui ${approved[i]?.approver_name || ""}`.trim() : isCurrent ? "Menunggu keputusan" : "Belum giliran"}
                </div>
              )}
            </div>
          );
        })}
      </div>
      {state.is_complete && (
        <div className="text-xs text-emerald-700 dark:text-emerald-400 inline-flex items-center gap-2">
          <CheckCircle2 className="h-3.5 w-3.5" /> Semua tahap sudah disetujui
        </div>
      )}
    </div>
  );
}
