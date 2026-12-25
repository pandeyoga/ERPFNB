/** RuleHistoryPanel — version timeline list per (scope, rule_type), dengan jejak tiap perubahan: nilai lama → baru, siapa, kapan.
 * Used in the right column of configuration list pages.
 */
import { useState } from "react";
import { History, ArrowUpDown, Clock } from "lucide-react";
import StatusPill from "@/components/shared/StatusPill";
import { Button } from "@/components/ui/button";
import { fmtDate, fmtDateTime, todayJakartaISO } from "@/lib/format";
import { describeChange } from "./ruleChanges";
import { cn } from "@/lib/utils";

function statusOf(rule) {
  if (!rule.active) return "disabled";
  const today = todayJakartaISO();
  if (rule.effective_from && rule.effective_from > today) return "draft";
  if (rule.effective_to && rule.effective_to < today) return "closed";
  return "active";
}

const SHOWN = 3;

/** `change_log` dari server sudah terbaru di atas. */
function RuleChanges({ rule }) {
  const [all, setAll] = useState(false);
  const log = rule.change_log || [];
  if (log.length === 0) return null;
  return (
    <div className="px-3 py-2 space-y-2 border-l-2 border-border ml-3 mt-1" data-testid={`config-rule-changes-${rule.id}`}>
      {(all ? log : log.slice(0, SHOWN)).map((c, i) => (
        <div key={`${c.at}-${i}`} className="text-xs">
          <p className="text-muted-foreground">{fmtDateTime(c.at)} · {c.by_name || "Pengguna yang sudah dihapus"}</p>
          {(c.changes || []).map((ch) => {
            const { label, before, after } = describeChange(rule.rule_type, ch);
            return <p key={ch.field} className="break-words">{label}: {before} → <span className="font-medium">{after}</span></p>;
          })}
        </div>
      ))}
      {log.length > SHOWN && (
        <Button size="sm" variant="ghost" onClick={() => setAll((v) => !v)} aria-expanded={all}
          data-testid={`config-rule-changes-toggle-${rule.id}`}>
          {all ? "Ringkas" : `Lihat semua ${log.length} perubahan`}
        </Button>
      )}
    </div>
  );
}

export default function RuleHistoryPanel({ items = [], onSelect, currentId, emptyHint }) {
  const changeCount = items.reduce((n, r) => n + (r.change_log?.length || 0), 0);
  return (
    <div className="glass-card p-4 sticky top-4" data-testid="config-rule-history-panel">
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <History className="h-4 w-4 text-foreground/60" />
          <h3 className="text-sm font-semibold">Riwayat Aturan</h3>
        </div>
        <span className="text-xs text-muted-foreground">{items.length} versi{changeCount > 0 ? ` · ${changeCount} perubahan` : ""}</span>
      </div>

      {items.length === 0 ? (
        <p className="text-xs text-muted-foreground py-4">
          {emptyHint || "Belum ada versi untuk scope ini."}
        </p>
      ) : (
        <ul className="space-y-2" data-testid="config-rule-history-list">
          {items.map((r) => {
            const status = statusOf(r);
            const isCurrent = r.id === currentId;
            return (
              <li key={r.id}>
                <button
                  type="button"
                  onClick={() => onSelect?.(r)}
                  className={cn(
                    "w-full text-left rounded-md border border-border/40 px-3 py-2.5",
                    "transition-colors hover:bg-foreground/[0.03]",
                    isCurrent && "border-foreground/30 bg-foreground/[0.04]",
                  )}
                  data-testid={`config-rule-history-${r.id}`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-mono text-muted-foreground">v{r.version}</span>
                        <StatusPill status={status} />
                      </div>
                      <p className="text-sm font-medium truncate mt-1">{r.name || r.rule_type}</p>
                      <p className="text-xs text-muted-foreground flex items-center gap-1 mt-0.5">
                        <Clock className="h-3 w-3" />
                        {r.effective_from ? fmtDate(r.effective_from) : "sejak awal"} — {r.effective_to ? fmtDate(r.effective_to) : "tanpa batas"}
                      </p>
                    </div>
                    {(r.overlaps_with?.length || 0) > 0 && (
                      <span
                        className="shrink-0 text-xs px-1.5 py-0.5 rounded-full bg-amber-500/10 text-amber-800 dark:text-amber-300"
                        title="Periode bentrok"
                      >
                        Bentrok
                      </span>
                    )}
                  </div>
                </button>
                <RuleChanges rule={r} />
              </li>
            );
          })}
        </ul>
      )}
      <div className="mt-3 pt-3 border-t border-border/40 flex items-center justify-between text-xs text-muted-foreground">
        <span className="inline-flex items-center gap-1">
          <ArrowUpDown className="h-3 w-3" />
          Versi terbaru di atas
        </span>
      </div>
    </div>
  );
}
