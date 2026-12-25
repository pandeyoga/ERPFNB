/** EndOfDayWorkflow — Phase D UX continuous flow 2026-05-26.
 *
 * The classic "split flow" anti-pattern: outlet closing required navigating to
 * 5+ separate pages (Daily Sales → KDO/BDO/FDO → Petty Cash → Daily Close).
 *
 * This page consolidates the entire end-of-day routine into a single vertical
 * stepper with progress indicator. Each step renders the relevant existing
 * component INLINE (no navigation), so users complete the closing in one
 * continuous view.
 *
 * Tanda "Selesai" (M-224) dihitung server dari data per toko + tanggal (GET /outlet/daily-close/status): penjualan sudah
 * diajukan, order bukan draft, kas kecil beres, hari ditutup. Tidak ada tanda manual dan tidak disimpan di browser, jadi
 * sama di semua perangkat. Karena itu satu toko harus dipilih dulu.
 *
 * URL: /outlet/end-of-day
 *      /outlet/end-of-day?step=2&date=2026-12-14&outlet_id=…  (tautan langsung, mis. dari notifikasi)
 */
import { useState, useEffect, useCallback, useRef } from "react";
import { useSearchParams, Link } from "react-router-dom";
import {
  Receipt, ChefHat, Banknote, ClipboardCheck, CheckCircle2,
  ChevronRight, ChevronDown, ArrowRight, ArrowLeft, CircleDot, Circle, History, Store,
} from "lucide-react";
import { motion, AnimatePresence } from "framer-motion";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import api, { unwrap, unwrapError } from "@/lib/api";
import { InlineHelp } from "@/components/shared/InlineHelp";
import PageHeader from "@/components/shared/PageHeader";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { fmtDate, todayJakartaISO } from "@/lib/format";
import DailySalesList from "./DailySalesList";
import KdoBdoList from "./KdoBdoList";
import PettyCashList from "./PettyCashList";
import DailyClose from "./DailyClose";
import { useOutletScopeCtx } from "./OutletScopeContext";
import { allowedDailyOrderKinds } from "./dailyOrderKinds";
import { useAuth } from "@/lib/auth";

/** Penjualan yang sudah diajukan = tugas toko selesai (validasi dikerjakan Finance). */
const SALES_SENT = ["submitted", "validating", "validated"];

/** Jawaban server → { done, label } per langkah. `null` = belum ada data (belum dimuat / toko belum dipilih). */
export function stepStates(status) {
  if (!status) return {};
  const it = Object.fromEntries((status.items || []).map(i => [i.key, i]));
  const cash = it.cash_count;
  const open = cash?.required && !cash.ok && cash.status !== "not_ready" ? `Uang laci: ${cash.label}` : "Hari belum ditutup";
  return {
    sales: { done: SALES_SENT.includes(it.sales?.status), label: it.sales?.label },
    orders: { done: !!it.kdo_bdo?.ok, label: it.kdo_bdo?.label },
    cash: { done: !!it.petty_cash?.ok, label: it.petty_cash?.label },
    close: { done: !!status.closed, label: status.closed
      ? `Hari sudah ditutup oleh ${status.record?.closed_by_name || "petugas"}` : open },
  };
}

const STEPS = [
  {
    id: "sales",
    name: "Daily Sales",
    desc: "Ajukan penjualan tanggal itu untuk semua channel",
    icon: Receipt,
    accent: "from-violet-500/20 to-violet-500/5",
    helpId: "outlet-eod-sales",
    render: (ctx) => <DailySalesList key={ctx.date} embedded date={ctx.date} />,
  },
  {
    id: "orders",
    name: "Daily Orders",
    desc: "Konfirmasi KDO (Kitchen) / BDO (Bar) / FDO (Floor)",
    icon: ChefHat,
    accent: "from-amber-500/20 to-amber-500/5",
    helpId: "outlet-eod-inventory",
    render: () => <DailyOrdersStep />,
  },
  {
    id: "cash",
    name: "Petty Cash",
    desc: "Reconcile saldo kas operasional outlet",
    icon: Banknote,
    accent: "from-emerald-500/20 to-emerald-500/5",
    helpId: "outlet-eod-petty-cash",
    render: (ctx) => <PettyCashList embedded date={ctx.date} onChanged={ctx.refresh} />,
  },
  {
    id: "close",
    name: "Daily Close",
    desc: "Hitung uang laci, unggah slip setoran, lalu tutup hari",
    icon: ClipboardCheck,
    accent: "from-rose-500/20 to-rose-500/5",
    helpId: "outlet-eod-submit",
    render: (ctx) => <DailyClose embedded date={ctx.date} onDateChange={ctx.setDate} onClosed={ctx.refresh} onOrdersChanged={ctx.refresh} />,
  },
];

/** Langkah Daily Orders: satu tab per bagian yang boleh dibuka pengguna. */
function DailyOrdersStep() {
  const { can } = useAuth();
  const tabs = allowedDailyOrderKinds(can);
  const [tab, setTab] = useState(tabs[0]?.id);
  if (!tab) return <p className="text-sm text-muted-foreground">Pesanan bahan dibuat oleh staf dapur, bar, atau floor. Tidak ada yang perlu Anda isi di langkah ini.</p>;
  return (
    <div className="space-y-3">
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList aria-label="Bagian">
          {tabs.map(t => (
            <TabsTrigger key={t.id} value={t.id} data-testid={`eod-orders-${t.id}`}>
              {t.name} ({t.doc})
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>
      {/* key: paksa remount saat ganti bagian agar daftar dimuat ulang dari endpoint yang benar */}
      <KdoBdoList key={tab} kind={tab} />
    </div>
  );
}

export default function EndOfDayWorkflow() {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialStep = Math.max(0, Math.min(STEPS.length - 1, Number(searchParams.get("step") || 0)));
  const [activeIdx, setActiveIdx] = useState(initialStep);
  const [today] = useState(todayJakartaISO);
  const [date, setDate] = useState(() => (/^\d{4}-\d{2}-\d{2}$/.test(searchParams.get("date") || "") ? searchParams.get("date") : today));
  const { outletId, currentOutlet, scopedOutlets, setOutletId, loaded } = useOutletScopeCtx();
  const [status, setStatus] = useState(null);
  const [error, setError] = useState("");

  // Tautan notifikasi membawa toko: pilih toko itu sekali (bila termasuk toko pengguna)
  const linkedOutlet = useRef(searchParams.get("outlet_id"));
  useEffect(() => {
    if (!loaded || !linkedOutlet.current) return;
    const id = linkedOutlet.current;
    linkedOutlet.current = null;
    if (id !== outletId && scopedOutlets.some(o => o.id === id)) setOutletId(id);
  }, [loaded, outletId, scopedOutlets, setOutletId]);

  useEffect(() => {
    setSearchParams({ step: String(activeIdx), ...(date !== today ? { date } : {}) }, { replace: true });
  }, [activeIdx, date, today, setSearchParams]);

  const seq = useRef(0);
  const refresh = useCallback(async () => {
    const mine = ++seq.current;
    if (!outletId || !date) { setStatus(null); setError(""); return; }
    try {
      const st = unwrap(await api.get("/outlet/daily-close/status", { params: { outlet_id: outletId, date } }));
      if (mine === seq.current) { setStatus(st); setError(""); }
    } catch (e) {
      if (mine === seq.current) { setStatus(null); setError(unwrapError(e)); }
    }
  }, [outletId, date]);

  useEffect(() => { setStatus(null); }, [outletId, date]);         // jangan tampilkan tanda toko/tanggal sebelumnya
  useEffect(() => { refresh(); }, [refresh, activeIdx]);           // pindah langkah → data langkah tadi mungkin berubah
  useEffect(() => {
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [refresh]);

  const states = stepStates(status);
  const doneCount = STEPS.filter(s => states[s.id]?.done).length;
  const allDone = doneCount === STEPS.length;

  const goNext = () => setActiveIdx(i => Math.min(i + 1, STEPS.length - 1));
  const goPrev = () => setActiveIdx(i => Math.max(i - 1, 0));

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="end-of-day-workflow">
      <PageHeader
        icon={History}
        title="End of Day"
        subtitle={`Tutup hari operasional ${currentOutlet?.name || "toko"} ${fmtDate(date)} — 4 langkah dalam satu halaman.`}
        testId="eod-title"
        className="mb-0 md:mb-0"
        actions={
          <>
            {allDone && (
              <Badge variant="secondary" className="gap-1.5 text-emerald-800 dark:text-emerald-300 bg-emerald-500/15 border-emerald-500/30">
                <CheckCircle2 className="h-3.5 w-3.5" />
                Semua langkah selesai
              </Badge>
            )}
            <InlineHelp id="outlet-eod-workflow" placement="bottom-end" />
          </>
        }
      >
        {/* Progres = satu baris di header (sama dengan Period Closing), bukan kartu tersendiri (§10.3). */}
        <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
        <div>
          <Label htmlFor="eod-date" className="text-xs md:text-sm font-medium">Tanggal yang ditutup</Label>
          <Input id="eod-date" type="date" value={date} max={today} onChange={(e) => { if (e.target.value) setDate(e.target.value); }}
            className="glass-input mt-1 w-44" data-testid="eod-date" />
        </div>
        <div className="flex items-center gap-3 flex-1 min-w-[220px] max-w-xl h-9" data-testid="eod-progress">
          <div className="h-1.5 flex-1 rounded-full bg-foreground/10 overflow-hidden" role="progressbar"
            aria-valuemin={0} aria-valuemax={STEPS.length} aria-valuenow={doneCount}
            aria-label="Progres End of Day">
            <motion.div
              className="h-full grad-aurora"
              initial={false}
              animate={{ width: `${(doneCount / STEPS.length) * 100}%` }}
              transition={{ duration: 0.4, ease: "easeOut" }}
            />
          </div>
          <span className="text-xs tabular-nums text-muted-foreground whitespace-nowrap">
            {outletId ? `${doneCount} / ${STEPS.length} langkah selesai` : "Pilih toko dulu"}
          </span>
        </div>
        </div>
      </PageHeader>

      {loaded && !outletId && (
        <div className="glass-card p-4 flex items-start gap-3 text-sm border-l-4 border-l-amber-500" data-testid="eod-pick-outlet">
          <Store className="h-4 w-4 mt-0.5 shrink-0 text-amber-800 dark:text-amber-400" />
          <div>
            <div className="font-semibold">Pilih satu toko dulu</div>
            <div className="text-muted-foreground">Penutupan harian dihitung per toko per tanggal. Pilih toko lewat pemilih toko di kanan atas halaman ini.</div>
          </div>
        </div>
      )}
      {error && (
        <div className="glass-card p-3 flex items-center justify-between gap-3 flex-wrap text-sm border-l-4 border-l-red-500" data-testid="eod-status-error">
          <span>Status langkah gagal dimuat: {error}</span>
          <Button size="sm" variant="outline" onClick={refresh}>Muat ulang</Button>
        </div>
      )}

      {/* Steps — vertical accordion-style stepper */}
      <div className="space-y-3">
        {STEPS.map((step, idx) => {
          const Icon = step.icon;
          const isActive = !!outletId && idx === activeIdx;
          const state = states[step.id];
          const isDone = !!state?.done;

          return (
            <div
              key={step.id}
              className={cn(
                "glass-card overflow-hidden transition-all",
                isActive && "ring-2 ring-foreground/20",
              )}
              data-testid={`eod-step-${step.id}`}
            >
              {/* Step header */}
              <div className="w-full flex items-center gap-3 p-3 sm:p-4 hover:bg-foreground/5 transition-colors relative">
                <button
                  onClick={() => setActiveIdx(idx)}
                  disabled={!outletId}
                  className="absolute inset-0 w-full h-full z-0"
                  aria-expanded={isActive}
                  aria-label={`Toggle langkah ${idx + 1}: ${step.name}`}
                  data-testid={`eod-step-toggle-${step.id}`}
                />
                {/* Status dot */}
                <div className="shrink-0 relative z-10 pointer-events-none">
                  {isDone ? (
                    <div className="h-9 w-9 rounded-full bg-emerald-500/15 border border-emerald-500/30 flex items-center justify-center">
                      <CheckCircle2 className="h-5 w-5 text-emerald-700 dark:text-emerald-400" />
                    </div>
                  ) : isActive ? (
                    <div className={cn(
                      "h-9 w-9 rounded-full flex items-center justify-center bg-gradient-to-br",
                      step.accent,
                      "border border-border/40",
                    )}>
                      <CircleDot className="h-5 w-5" />
                    </div>
                  ) : (
                    <div className="h-9 w-9 rounded-full bg-foreground/5 border border-border/40 flex items-center justify-center">
                      <Circle className="h-4 w-4 text-muted-foreground" />
                    </div>
                  )}
                </div>

                {/* Step icon + name + desc */}
                <div className="flex-1 min-w-0 relative z-10 pointer-events-none">
                  <div className="flex items-center gap-2">
                    <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                      Langkah {idx + 1}
                    </span>
                    {isDone && (
                      <Badge variant="secondary" className="h-4 text-xs px-1.5 bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border-emerald-500/30">
                        Selesai
                      </Badge>
                    )}
                    {state && !isDone && (
                      <Badge variant="secondary" className="h-4 text-xs px-1.5">
                        Belum selesai
                      </Badge>
                    )}
                  </div>
                  <div className="flex items-center gap-2 mt-0.5">
                    <Icon className="h-4 w-4 text-muted-foreground" />
                    <span className="font-semibold text-sm">{step.name}</span>
                    {step.helpId && <span className="pointer-events-auto"><InlineHelp id={step.helpId} size="xs" placement="right" /></span>}
                  </div>
                  <p className="text-xs text-muted-foreground mt-1" data-testid={`eod-state-${step.id}`}>{state?.label || step.desc}</p>
                </div>

                {/* Chevron */}
                <div className="shrink-0 relative z-10 pointer-events-none">
                  {isActive ? (
                    <ChevronDown className="h-4 w-4 text-muted-foreground" />
                  ) : (
                    <ChevronRight className="h-4 w-4 text-muted-foreground" />
                  )}
                </div>
              </div>

              {/* Step body — only render when active (lazy) */}
              <AnimatePresence initial={false}>
                {isActive && (
                  <motion.div
                    initial={{ height: 0, opacity: 0 }}
                    animate={{ height: "auto", opacity: 1 }}
                    exit={{ height: 0, opacity: 0 }}
                    transition={{ duration: 0.25, ease: "easeInOut" }}
                    className="overflow-hidden"
                  >
                    <div className="px-4 pb-4 pt-2 border-t border-border/30">
                      {/* nested-cards: kartu halaman yang di-embed tampil datar di dalam kartu langkah */}
                      <div className="py-2 nested-cards">
                        {step.render({ date, setDate, refresh })}
                      </div>

                      {/* Step nav buttons */}
                      <div className="flex items-center justify-between gap-3 pt-3 border-t border-border/30">
                        <Button
                          variant="ghost"
                          onClick={goPrev}
                          disabled={activeIdx === 0}
                          data-testid={`eod-prev-${step.id}`}
                        >
                          <ArrowLeft className="h-4 w-4" /> Sebelumnya
                        </Button>
                        <div className="flex items-center gap-2">
                          {idx < STEPS.length - 1 && (
                            <Button
                              onClick={goNext}
                              data-testid={`eod-next-${step.id}`}
                            >
                              Lanjut
                              <ArrowRight className="h-3.5 w-3.5" />
                            </Button>
                          )}
                          {idx === STEPS.length - 1 && (
                            <Button asChild>
                              <Link
                                to="/outlet"
                                data-testid={`eod-finish`}
                              >
                                <CheckCircle2 className="h-4 w-4" />
                                Kembali ke Overview
                              </Link>
                            </Button>
                          )}
                        </div>
                      </div>
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          );
        })}
      </div>

      {/* Footer tip */}
      <div className="px-1 text-xs text-muted-foreground flex items-center gap-2">
        <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-700 dark:text-emerald-400" />
        Tanda Selesai dihitung dari data toko pada tanggal ini, jadi sama di semua perangkat. Hari baru terkunci setelah Langkah 4 dikirim.
      </div>
    </div>
  );
}
