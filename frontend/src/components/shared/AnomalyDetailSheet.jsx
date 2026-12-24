/** Panel rincian satu temuan anomali: apa yang terjadi, angka kunci, kemungkinan penyebab, riwayat, dan (bila `onTriage`
 *  diisi) tindak lanjutnya. Dipakai Anomaly Feed Finance dan Anomaly Detection eksekutif. */
import { useEffect, useState } from "react";
import {
  CheckCircle2, Clock, XCircle, Eye, TrendingUp, Info, Zap, ExternalLink, FileText, UserPlus, MessageSquare,
} from "lucide-react";
import { fmtRp, fmtRelative, fmtDateTime } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetFooter,
} from "@/components/ui/sheet";
import SimpleSelect from "@/components/shared/SimpleSelect";
import StatusPill, { statusLabel } from "@/components/shared/StatusPill";

export const SEVERITY_LABELS = {
  severe: "Severe",
  critical: "Critical",
  high: "High",
  mild: "Mild",
  medium: "Medium",
  low: "Low",
  none: "None",
};

/** Kelompok tampilan severity. Data demo/seed memakai high/medium/low selain severe/mild —
 * tanpa pemetaan ini "HIGH" tampil hijau dan tile Severe/Mild menghitung 0. */
export function sevBucket(sev) {
  if (sev === "severe" || sev === "critical" || sev === "high") return "severe";
  if (sev === "mild" || sev === "medium") return "mild";
  return "none";
}

export function severityStyle(sev) {
  const b = sevBucket(sev);
  if (b === "severe") return "bg-red-500/15 text-red-800 dark:text-red-300 ring-1 ring-red-500/30";
  if (b === "mild") return "bg-amber-500/15 text-amber-800 dark:text-amber-300 ring-1 ring-amber-500/30";
  return "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 ring-1 ring-emerald-500/30";
}

// Phase 5C.2: Root cause suggestions & module links by anomaly type
function getRootCauseSuggestion(event) {
  const type = event.type;
  
  switch (type) {
    case "sales_deviation":
      return {
        reason: "Penjualan outlet berbeda signifikan dari baseline historis (rata-rata + stddev).",
        causes: [
          "Perubahan operasional (tutup sementara, renovasi, event khusus)",
          "Perubahan kompetitor atau pasar lokal",
          "Masalah sistem POS atau input data",
          "Seasonality atau hari libur yang tidak diprediksi",
        ],
        actions: [
          { label: "Cek Daily Sales", link: "/outlet/daily-sales" },
          { label: "Lihat tren di Reports", link: "/finance/reports?tab=comparatives" },
        ],
      };
    case "vendor_price_spike":
      return {
        reason: "Harga vendor naik drastis dibanding rata-rata historis pembelian item ini.",
        causes: [
          "Vendor menaikkan harga resmi",
          "Perubahan currency rate (import)",
          "Salah input harga di PO",
          "Item berbeda tapi kode sama",
        ],
        actions: [
          { label: "Cek Purchase Orders", link: "/procurement/po" },
          { label: "Cek daftar vendor", link: "/procurement/vendors" },
        ],
      };
    case "vendor_leadtime":
      return {
        reason: "Waktu pengiriman vendor melebihi threshold (avg + threshold_days).",
        causes: [
          "Vendor terlambat kirim",
          "Logistik delay",
          "Salah input tanggal PO/GR",
          "Item out of stock dari vendor",
        ],
        actions: [
          { label: "Cek Goods Receipt", link: "/procurement/gr" },
          { label: "Cek Vendor Scorecard", link: "/procurement/vendor-scorecard" },
        ],
      };
    case "ap_cash_spike":
      return {
        reason: "Total AP atau kas keluar harian melebihi threshold drastis.",
        causes: [
          "Pembayaran bulk besar (supplier payment run)",
          "Invoice duplikat",
          "Pembayaran di-advance tanpa approval",
          "Transaksi tidak biasa (fraud risk)",
        ],
        actions: [
          { label: "Cek AP Aging", link: "/finance/ap?tab=ap-aging" },
          { label: "Cek Journals", link: "/finance/journals" },
        ],
      };
    default:
      return {
        reason: "Anomali terdeteksi berdasarkan threshold konfigurasi sistem.",
        causes: ["Tinjau detail anomali untuk menentukan akar penyebab."],
        actions: [],
      };
  }
}

/** `onTriage` kosong = hanya baca: pembaca tanpa akses Anomaly Feed (mis. General Manager) melihat isi temuannya di tempat. */
export default function AnomalyDetailSheet({ event, onClose, onTriage, users = [] }) {
  const { user } = useAuth();
  const [note, setNote] = useState("");
  const [assignedTo, setAssignedTo] = useState(""); // Phase 5C.3
  
  useEffect(() => {
    setNote("");
    setAssignedTo(event?.assigned_to || "");
  // eslint-disable-next-line react-hooks/exhaustive-deps -- form direset hanya saat event berganti (id), bukan saat field event diperbarui
  }, [event?.id]);

  if (!event) return null;
  const sev = event.severity || "none";
  const ctx = event.context || {};
  const readOnly = !onTriage;
  const disabled = event.status === "resolved" || event.status === "false_positive";
  
  // Phase 5C.2: Get root cause analysis
  const rootCause = getRootCauseSuggestion(event);
  const nextSteps = rootCause.actions.filter((x) => canOpenPath(user, x.link));   // tautan hanya bila route-nya terbuka
  
  // Phase 5C.3: Comments timeline
  const comments = event.comments || [];

  return (
    <Sheet open={!!event} onOpenChange={(v) => { if (!v) onClose(); }}>
      <SheetContent side="right" className="w-full sm:max-w-2xl overflow-y-auto" data-testid="anomaly-detail-sheet">
        <SheetHeader>
          <SheetTitle className="flex items-center gap-2">
            <span className={cn("text-[11px] uppercase font-bold px-2 py-0.5 rounded", severityStyle(sev))}>
              {SEVERITY_LABELS[sev] || sev}
            </span>
            <span>{event.title}</span>
          </SheetTitle>
          <SheetDescription>
            {event.type_label || event.type} · {fmtDateTime(event.created_at)}
          </SheetDescription>
        </SheetHeader>

        <div className="py-4 space-y-4">
          {/* Phase 5C.2: Structured explanation sections */}
          
          {/* 1. Reason & Message */}
          <div className="space-y-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-muted-foreground">
              <Info className="h-4 w-4" />
              <span>Apa yang terjadi</span>
            </div>
            <div className="glass-input rounded-xl p-3 text-sm whitespace-pre-wrap">
              {event.message || event.description}
            </div>
          </div>

          {/* 2. Key Numbers: Expected vs Actual + Impact */}
          <div className="space-y-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-muted-foreground">
              <TrendingUp className="h-4 w-4" />
              <span>Angka kunci</span>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="glass-input rounded-xl p-3 border-2 border-amber-500/20">
                <div className="text-[11px] uppercase text-muted-foreground tracking-wide font-semibold mb-1">
                  Aktual (teramati)
                </div>
                <div className="text-lg font-bold text-amber-800 dark:text-amber-400 tabular-nums">
                  {event.type === "vendor_leadtime" 
                    ? `${event.observed_value?.toFixed?.(1) || event.observed_value} hari`
                    : fmtRp(event.observed_value)
                  }
                </div>
              </div>
              
              <div className="glass-input rounded-xl p-3 border-2 border-sky-500/20">
                <div className="text-[11px] uppercase text-muted-foreground tracking-wide font-semibold mb-1">
                  Ekspektasi (baseline)
                </div>
                <div className="text-lg font-bold text-sky-700 dark:text-sky-400 tabular-nums">
                  {event.type === "vendor_leadtime"
                    ? `${event.baseline_value?.toFixed?.(1) || event.baseline_value} hari`
                    : fmtRp(event.baseline_value)
                  }
                </div>
              </div>
              
              {event.deviation_pct != null && (
                <div className="glass-input rounded-xl p-3 col-span-2 border-2 border-red-500/20">
                  <div className="flex items-center justify-between">
                    <div>
                      <div className="text-[11px] uppercase text-muted-foreground tracking-wide font-semibold mb-1">
                        Deviasi (dampak)
                      </div>
                      <div className={cn(
                        "text-xl font-bold tabular-nums",
                        (event.deviation_pct >= 0) !== (event.type === "sales_deviation") ? "text-red-700 dark:text-red-400" : "text-emerald-700 dark:text-emerald-400"
                      )}>
                        {event.deviation_pct >= 0 ? "+" : ""}{event.deviation_pct.toFixed(1)}%
                      </div>
                    </div>
                    {event.z_score != null && (
                      <div className="text-right">
                        <div className="text-[11px] uppercase text-muted-foreground tracking-wide font-semibold mb-1">
                          Z-Score (σ)
                        </div>
                        <div className="text-base font-semibold tabular-nums text-muted-foreground">
                          {event.z_score.toFixed(2)}
                        </div>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* 3. Threshold Applied */}
          {event.threshold_snapshot && (
            <div className="space-y-2">
              <div className="flex items-center gap-2 text-sm font-semibold text-muted-foreground">
                <Zap className="h-4 w-4" />
                <span>Threshold deteksi</span>
              </div>
              <div className="glass-input rounded-xl p-3 text-xs">
                <div className="space-y-1">
                  {Object.entries(event.threshold_snapshot).map(([key, val]) => (
                    <div key={key} className="flex justify-between items-center">
                      <span className="text-muted-foreground">{key}:</span>
                      <span className="font-semibold tabular-nums">{typeof val === "number" ? val.toFixed(2) : String(val)}</span>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}

          {/* 4. Root Cause Analysis (Phase 5C.2) */}
          <div className="space-y-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-muted-foreground">
              <FileText className="h-4 w-4" />
              <span>Kemungkinan penyebab</span>
            </div>
            <div className="glass-input rounded-xl p-3 space-y-2">
              <div className="text-xs text-muted-foreground italic">
                {rootCause.reason}
              </div>
              <ul className="text-xs space-y-1 pl-4">
                {rootCause.causes.map((cause, i) => (
                  <li key={i} className="list-disc">{cause}</li>
                ))}
              </ul>
            </div>
          </div>

          {/* 5. Suggested Actions & Links (Phase 5C.2) */}
          {nextSteps.length > 0 && (
            <div className="space-y-2">
              <div className="flex items-center gap-2 text-sm font-semibold text-muted-foreground">
                <ExternalLink className="h-4 w-4" />
                <span>Langkah berikutnya</span>
              </div>
              <div className="flex flex-wrap gap-2">
                {nextSteps.map((action, i) => (
                  <Button key={action.link} variant="outline" size="sm" asChild>
                    <a href={action.link} target="_blank" rel="noopener noreferrer" data-testid={`anomaly-action-link-${i}`}>
                      {action.label}
                      <ExternalLink />
                    </a>
                  </Button>
                ))}
              </div>
            </div>
          )}

          {/* Context metadata */}
          {ctx && Object.keys(ctx).length > 0 && (
            <div className="glass-input rounded-xl p-3 text-xs">
              <div className="font-semibold mb-1 text-muted-foreground uppercase text-[11px] tracking-wide">Konteks tambahan</div>
              <div className="space-y-0.5">
                {Object.entries(ctx).map(([k, v]) => (
                  <div key={k} className="flex justify-between">
                    <span className="text-muted-foreground">{k}:</span>
                    <span className="tabular-nums break-all text-right">{typeof v === "object" ? JSON.stringify(v) : String(v ?? "—")}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Source link */}
          {event.source_type && event.source_id && (
            <div className="text-xs text-muted-foreground">
              Sumber: <span className="font-medium tabular-nums text-foreground">{event.source_type} · {event.source_doc_no || event.source_id.slice(0, 8)}</span>
            </div>
          )}

          {/* History of actions */}
          {event.acknowledged_at && (
            <div className="text-xs text-muted-foreground">
              Ditinjau: {fmtDateTime(event.acknowledged_at)}
              {event.acknowledged_note && ` — "${event.acknowledged_note}"`}
            </div>
          )}
          {event.resolved_at && (
            <div className="text-xs text-muted-foreground">
              Selesai: {fmtDateTime(event.resolved_at)}
              {event.resolution_note && ` — "${event.resolution_note}"`}
            </div>
          )}

          {/* Phase 5C.3: Comments Timeline */}
          {comments.length > 0 && (
            <div className="space-y-2">
              <div className="flex items-center gap-2 text-sm font-semibold text-muted-foreground">
                <MessageSquare className="h-4 w-4" />
                <span>Riwayat aktivitas</span>
              </div>
              <div className="glass-input rounded-xl p-3 space-y-3 max-h-48 overflow-y-auto">
                {comments.map((c, i) => (
                  <div key={i} className="border-l-2 border-sky-500/30 pl-3 text-xs">
                    <div className="flex items-center justify-between mb-1">
                      <span className="font-semibold text-foreground">{c.user_name}</span>
                      <span className="text-xs text-muted-foreground">{fmtRelative(c.timestamp)}</span>
                    </div>
                    <div className="text-muted-foreground mb-1">
                      Aksi: <StatusPill status={c.action} />
                    </div>
                    {c.note && <div className="text-foreground italic">"{c.note}"</div>}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Phase 5C.3: Assign User */}
          {!readOnly && !disabled && users.length > 0 && (
            <div className="space-y-2">
              <div className="flex items-center gap-2 text-sm font-semibold text-muted-foreground">
                <UserPlus className="h-4 w-4" />
                <span>Tugaskan ke</span>
              </div>
              {/* Bug fix: shadcn SelectItem tidak boleh value="" (Radix error) → SimpleSelect memetakan "" ↔ sentinel. */}
              <SimpleSelect
                value={assignedTo}
                onValueChange={setAssignedTo}
                ariaLabel="Tugaskan ke"
                placeholder="Pilih pengguna…"
                className="w-full"
                testId="anomaly-assign-user"
                options={[
                  { value: "", label: "Belum ditugaskan" },
                  ...users.map(u => ({ value: u.id, label: u.full_name || u.email })),
                ]}
              />
              {assignedTo && assignedTo !== event.assigned_to && (
                <div className="text-xs text-amber-800 dark:text-amber-400">
                  Penugasan disimpan saat Anda memilih aksi triage di bawah.
                </div>
              )}
            </div>
          )}

          {/* Note input */}
          {!readOnly && !disabled && (
            <div>
              <Label htmlFor="anomaly-triage-note" className="text-xs md:text-sm font-medium">Catatan triage (opsional)</Label>
              <Textarea
                id="anomaly-triage-note"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="Tulis konteks atau alasan keputusan…"
                rows={3}
                className="mt-1"
                data-testid="anomaly-triage-note"
              />
            </div>
          )}
        </div>

        <SheetFooter className="flex-col sm:flex-col gap-2">
          {readOnly && !disabled && (
            <div className="text-xs text-muted-foreground text-center py-2">
              Berstatus "{statusLabel(event.status)}". Tindak lanjut dicatat tim Finance di Anomaly Feed.
            </div>
          )}
          {!readOnly && !disabled && (
            <div className="grid grid-cols-2 gap-2 w-full">
              <Button
                variant="outline"
                onClick={() => onTriage(event.id, "acknowledged", note, assignedTo)}
                data-testid="anomaly-ack-btn"
              >
                <Eye /> Tandai ditinjau
              </Button>
              <Button
                variant="outline"
                onClick={() => onTriage(event.id, "investigating", note, assignedTo)}
                data-testid="anomaly-investigate-btn"
              >
                <Clock /> Selidiki
              </Button>
              <Button
                onClick={() => onTriage(event.id, "resolved", note, assignedTo)}
                data-testid="anomaly-resolve-btn"
              >
                <CheckCircle2 /> Selesaikan
              </Button>
              <Button
                variant="outline"
                onClick={() => onTriage(event.id, "false_positive", note, assignedTo)}
                data-testid="anomaly-fp-btn"
              >
                <XCircle /> Bukan anomali
              </Button>
            </div>
          )}
          {disabled && (
            <div className="text-xs text-muted-foreground text-center py-2">
              Anomali berstatus "{statusLabel(event.status)}". Tidak ada aksi lanjutan.
            </div>
          )}
        </SheetFooter>
      </SheetContent>
    </Sheet>
  );
}
