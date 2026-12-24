/** PeriodClosingHub — Phase D4 UX continuous workflow 2026-05-26.
 *
 * Finance period closing was previously scattered across 3 separate menu items:
 *   - Periods
 *   - Closing Wizard
 *   - Anomaly Feed
 *
 * This hub consolidates them into a single continuous workflow with vertical
 * phases. Users see the complete picture and can navigate forward/backward
 * without losing context. Kesiapan tiap bulan dihitung sistem (kartu Kesiapan & Closing Wizard, satu daftar cek);
 * fase di sini hanya navigasi — tidak ada "Tandai Selesai" manual (M-044).
 *
 * Phases:
 *   1. Periods         — review open/closed periods + reopen if needed
 *   2. Anomaly Check   — review flagged transactions before closing
 *   3. Closing Wizard  — step-by-step close (reconcile, lock, post adjustments)
 *   4. Locked Period   — confirmation + audit trail
 *
 * URL: /finance/period-closing
 *      /finance/period-closing?phase=2  (deep link)
 */
import { useState, useEffect } from "react";
import { useSearchParams } from "react-router-dom";
import {
  Calendar, AlertTriangle, ClipboardCheck, Lock,
  ChevronRight, ChevronDown, ArrowRight, ArrowLeft, CircleDot, Circle,
} from "lucide-react";
import { motion, AnimatePresence } from "framer-motion";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import PeriodList from "./PeriodList";
import AnomalyFeed from "./AnomalyFeed";
import { InlineHelp } from "@/components/shared/InlineHelp";
import PageHeader from "@/components/shared/PageHeader";
import { GroupLevelBadge } from "@/components/shared/ScopeControls";
import EmptyState from "@/components/shared/EmptyState";
import CloseAssistantCard from "./CloseAssistantCard";

const PHASES = [
  {
    id: "periods",
    name: "Review Periods",
    desc: "Lihat status periode (open / locked) dan buka kembali jika perlu penyesuaian historis",
    icon: Calendar,
    accent: "from-violet-500/20 to-violet-500/5",
    helpId: "period-status",
    render: () => <PeriodList embedded />,
  },
  {
    id: "anomaly",
    name: "Anomaly Check",
    desc: "Tinjau transaksi yang ditandai sistem sebelum closing (saldo negatif, GL tidak seimbang, vendor duplikat, dll.)",
    icon: AlertTriangle,
    accent: "from-amber-500/20 to-amber-500/5",
    helpId: "finance-period-anomaly",
    render: () => <AnomalyFeed embedded />,
  },
  {
    id: "wizard",
    name: "Closing Wizard",
    desc: "Cek penjualan, rekonsiliasi bank, payroll, penyusutan, lalu tutup atau kunci periode",
    icon: ClipboardCheck,
    accent: "from-emerald-500/20 to-emerald-500/5",
    helpId: "finance-period-closing-je",
    render: ({ goTo }) => <ClosingWizardPlaceholder goTo={goTo} />,
  },
  {
    id: "locked",
    name: "Lock & Audit Trail",
    desc: "Periode sudah dikunci — tinjau audit trail dan buat laporan closing",
    icon: Lock,
    accent: "from-rose-500/20 to-rose-500/5",
    helpId: "finance-period-lock",
    render: ({ goTo }) => <LockedPhasePlaceholder goTo={goTo} />,
  },
];

/** Fase 3/4 tidak punya konten sendiri: arahkan ke Fase 1 (daftar periode + tombol Wizard)
 * di halaman ini — bukan ke /finance/periods yang merupakan duplikat Fase 1. */
function ClosingWizardPlaceholder({ goTo }) {
  return (
    <div className="p-1">
      <EmptyState
        icon={ClipboardCheck}
        title="Jalankan Closing Wizard per periode"
        description="Pilih periode di Fase 1 lalu klik tombol Wizard pada baris periode yang ingin ditutup."
        action={(
          <Button variant="outline" size="sm" onClick={() => goTo(0)} data-testid="pc-goto-periods-from-wizard">
            Ke Fase 1: Review Periods <ArrowRight />
          </Button>
        )}
      />
    </div>
  );
}

function LockedPhasePlaceholder({ goTo }) {
  return (
    <div className="p-1">
      <EmptyState
        icon={Lock}
        title="Period Lock & Audit Trail"
        description="Periode dikunci lewat tombol Kunci di Closing Wizard atau Fase 1. Status kunci & waktu penguncian terlihat di Fase 1."
        action={(
          <Button variant="outline" size="sm" onClick={() => goTo(0)} data-testid="pc-goto-periods-from-lock">
            Ke Fase 1: Review Periods <ArrowRight />
          </Button>
        )}
      />
    </div>
  );
}

export default function PeriodClosingHub() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialPhase = Math.max(0, Math.min(PHASES.length - 1, Number(searchParams.get("phase") || 0)));
  const [activeIdx, setActiveIdx] = useState(initialPhase);

  // Pertahankan param lain (mis. ?id= dari Anomaly Feed di Fase 2) saat menyimpan fase aktif.
  useEffect(() => {
    setSearchParams((p) => {
      const n = new URLSearchParams(p);
      n.set("phase", String(activeIdx));
      return n;
    }, { replace: true });
  }, [activeIdx, setSearchParams]);

  const goNext = () => { if (activeIdx < PHASES.length - 1) setActiveIdx(activeIdx + 1); };
  const goPrev = () => { if (activeIdx > 0) setActiveIdx(activeIdx - 1); };

  return (
    <div data-testid="period-closing-hub">
      <PageHeader
        icon={ClipboardCheck}
        title="Period Closing"
        subtitle="4 fase berurutan — Review Periods → Anomaly Check → Closing Wizard → Lock"
        actions={(
          <>
            <GroupLevelBadge />
            <InlineHelp id="period-status" placement="bottom-end" />
          </>
        )}
      />

      <div className="space-y-3">
        <CloseAssistantCard />
        {PHASES.map((phase, idx) => {
          const Icon = phase.icon;
          const isActive = idx === activeIdx;
          return (
            <div key={phase.id}
              className={cn("glass-card overflow-hidden transition-all", isActive && "ring-2 ring-foreground/20")}
              data-testid={`pc-phase-${phase.id}`}
            >
              <div className="w-full flex items-center gap-3 p-3 hover:bg-foreground/3 transition-colors relative">
                <button onClick={() => setActiveIdx(idx)}
                  type="button"
                  className="absolute inset-0 w-full h-full z-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded-[inherit]"
                  aria-expanded={isActive}
                  aria-label={`Buka fase ${idx + 1}: ${phase.name}`}
                  data-testid={`pc-phase-toggle-${phase.id}`}
                />
                <div className="shrink-0 relative z-10 pointer-events-none">
                  {isActive ? (
                    <div className={cn("h-9 w-9 rounded-full flex items-center justify-center bg-gradient-to-br border border-border/40", phase.accent)}>
                      <CircleDot className="h-5 w-5" />
                    </div>
                  ) : (
                    <div className="h-9 w-9 rounded-full bg-foreground/5 border border-border/40 flex items-center justify-center">
                      <Circle className="h-4 w-4 text-muted-foreground" />
                    </div>
                  )}
                </div>
                <div className="flex-1 min-w-0 relative z-10 pointer-events-none">
                  <span className="block text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">Fase {idx + 1}</span>
                  <div className="flex items-center gap-2 mt-0.5">
                    <Icon className="h-4 w-4 text-muted-foreground" />
                    <h3 className="font-semibold text-sm md:text-base">{phase.name}</h3>
                    {phase.helpId && <span className="pointer-events-auto"><InlineHelp id={phase.helpId} size="xs" placement="right" /></span>}
                  </div>
                  <p className="text-xs text-muted-foreground mt-0.5">{phase.desc}</p>
                </div>
                <div className="shrink-0 relative z-10 pointer-events-none">
                  {isActive ? <ChevronDown className="h-4 w-4 text-muted-foreground" /> : <ChevronRight className="h-4 w-4 text-muted-foreground" />}
                </div>
              </div>

              <AnimatePresence initial={false}>
                {isActive && (
                  <motion.div initial={{ height: 0, opacity: 0 }} animate={{ height: "auto", opacity: 1 }}
                    exit={{ height: 0, opacity: 0 }} transition={{ duration: 0.25, ease: "easeInOut" }}
                    className="overflow-hidden">
                    <div className="px-3 pb-3 pt-3 border-t border-border/30">
                      <div className="pb-3 nested-cards">{phase.render({ goTo: setActiveIdx })}</div>
                      <div className="flex items-center justify-between gap-3 pt-3 border-t border-border/30">
                        <Button variant="ghost" onClick={goPrev} disabled={activeIdx === 0}
                          data-testid={`pc-prev-${phase.id}`}><ArrowLeft /> Sebelumnya</Button>
                        {idx < PHASES.length - 1 && (
                          <Button onClick={goNext} data-testid={`pc-next-${phase.id}`}>
                            Lanjut <ArrowRight />
                          </Button>
                        )}
                      </div>
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          );
        })}
      </div>
    </div>
  );
}
