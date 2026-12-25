/**
 * ExecutiveHome — dashboard with KPIs, sales trend, brand mix donut, AP aging widget,
 * filters (period + brand multi-select + outlet multi-select), live mode, export PDF.
 *
 * Phase 9A polish.
 */
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  BarChart3, ArrowRight, TrendingUp, Wallet, ClipboardCheck,
  Receipt, Building2, Layers, Activity, Pause, Play, FileText,
  GitCompareArrows, X,
} from "lucide-react";
import { InlineHelp } from "@/components/shared/InlineHelp";
import { toast } from "sonner";
import {
  useBrands,
  useOutlets,
  useExecutiveKPIs,
  useSalesTrend,
  useBrandMix,
  useAPAgingSummary,
  useDashboardPreset,
} from "@/hooks/useExecutiveDashboard";
import { usePeriodParam, withPeriod } from "./usePeriodParam";
import CompactStatCard from "@/components/shared/CompactStatCard";
import PageHeader from "@/components/shared/PageHeader";
import AIInsightsCard from "@/components/shared/AIInsightsCard";
import AskAIBar from "@/components/ai/AskAIBar";
import SalesTrendChart from "@/components/shared/SalesTrendChart";
import ForecastGuardWidget from "@/components/shared/ForecastGuardWidget";
import AnomalyOverviewWidget from "@/components/shared/AnomalyOverviewWidget";
import SalesHeatmapWidget from "@/components/shared/SalesHeatmapWidget";
import LoadingState from "@/components/shared/LoadingState";
import DataTable from "@/components/shared/DataTable";
import PeriodPicker from "@/components/shared/PeriodPicker";
import MultiSelectFilter from "@/components/shared/MultiSelectFilter";
import BrandMixDonut from "@/components/shared/BrandMixDonut";
import APAgingStackedBar from "@/components/shared/APAgingStackedBar";
import CashPositionWidget from "@/components/shared/CashPositionWidget";
import DashboardPresetSelector from "@/components/shared/DashboardPresetSelector";
import CollapsibleSection from "@/components/shared/CollapsibleSection";
import { Button } from "@/components/ui/button";
import SegmentedFilter from "@/components/shared/SegmentedFilter";
import { fmtRp, fmtNumber, fmtDate, periodJakarta, fmtPct } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import { useScope } from "@/contexts/ScopeContext";
import OpnameNote from "@/components/shared/OpnameNote";
import { todaySales, weekSales } from "./salesReport";

const RANGES = [
  { v: 7, l: "7d" },
  { v: 14, l: "14d" },
  { v: 30, l: "30d" },
  { v: 60, l: "60d" },
];

// Phase F3 — preset → which sections to render
const PRESET_SECTIONS = {
  kpi_overview:      { ai: true,  cash: true,  filters: true, kpiRow: true,  trend: true,  brandMix: true,  apAging: true,  guard: true,  anomaly: true  },
  brand_performance: { ai: false, cash: false, filters: true, kpiRow: true,  trend: true,  brandMix: true,  apAging: false, guard: false, anomaly: false },
  anomaly_watch:     { ai: true,  cash: false, filters: true, kpiRow: true,  trend: false, brandMix: false, apAging: false, guard: true,  anomaly: true  },
  finance_view:      { ai: false, cash: true,  filters: true, kpiRow: true,  trend: false, brandMix: false, apAging: true,  guard: true,  anomaly: false },
};
const DEFAULT_EXEC_PRESET = "kpi_overview";

export default function ExecutiveHome() {
  const { user, can } = useAuth();
  const navigate = useNavigate();

  const [period, setPeriod] = usePeriodParam();
  const [brandIds, setBrandIds] = useState([]);
  const [outletIds, setOutletIds] = useState([]);
  const [days, setDays] = useState(30);

  const [liveMode, setLiveMode] = useState(false);
  const [lastRefresh, setLastRefresh] = useState(null);
  const [exporting, setExporting] = useState(false);
  const [activePreset, setActivePreset] = useState(DEFAULT_EXEC_PRESET);

  // React Query hooks - replaces manual useState + useEffect
  const { data: brandList = [] } = useBrands();
  const { data: outletList = [] } = useOutlets();
  const { data: presetData } = useDashboardPreset("dashboard_preset_executive");

  // Load saved preset from user preferences
  useEffect(() => {
    if (presetData && PRESET_SECTIONS[presetData]) {
      setActivePreset(presetData);
    }
  }, [presetData]);

  const sections = PRESET_SECTIONS[activePreset] || PRESET_SECTIONS[DEFAULT_EXEC_PRESET];

  const filterParams = useMemo(() => {
    const p = {};
    if (brandIds.length) p.brand_ids = brandIds.join(",");
    if (outletIds.length) p.outlet_ids = outletIds.join(",");
    return p;
  }, [brandIds, outletIds]);
  const periodParams = useMemo(() => ({ period, ...filterParams }), [period, filterParams]);

  // React Query hooks for dashboard data
  const { data: kpis, isLoading: loadingK, refetch: refetchKpis } = useExecutiveKPIs(periodParams, sections.kpiRow);
  const { data: trend, isLoading: loadingT, refetch: refetchTrend } = useSalesTrend(filterParams, days, sections.trend);
  const { data: brandMix, isLoading: loadingMix, refetch: refetchBrandMix } = useBrandMix(periodParams, sections.brandMix);
  const { data: apAging, isLoading: loadingAp, refetch: refetchApAging } = useAPAgingSummary(sections.apAging);

  // Manual refetch all for live mode
  async function reloadAll() {
    await Promise.all([
      refetchKpis(),
      refetchTrend(),
      refetchBrandMix(),
      refetchApAging(),
    ]);
    setLastRefresh(new Date());
  }

  // Live mode auto-refresh every 60s
  useEffect(() => {
    if (!liveMode) return;
    const id = setInterval(() => reloadAll(), 60_000);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- interval dipasang ulang hanya saat liveMode berubah
  }, [liveMode]);

  // Filter lokal di DALAM konteks TopNav (DESIGN_SYSTEM §10.7): Brand hanya saat konteks Semua brand,
  // Outlet hanya toko dalam konteks.
  const { scope: ctxScope, contextOutlets, label: scopeLabel } = useScope();
  const showBrandFilter = ctxScope.level === "group" && brandList.length > 1;
  const outletOptions = useMemo(() => {
    const inCtx = outletList.filter(o => contextOutlets.some(c => c.id === o.id));
    if (brandIds.length === 0) return inCtx;
    return inCtx.filter(o => brandIds.includes(o.brand_id));
  }, [outletList, brandIds, contextOutlets]);

  // Data yang disaring brand/toko; kartu yang tetap seluruh Group (AP Aging) diberi lencana (M-063).
  const narrowed = ctxScope.level !== "group" || brandIds.length > 0 || outletIds.length > 0;
  const currentMonth = period === periodJakarta();
  const today = todaySales(kpis);
  const week = weekSales(kpis);

  async function exportPdf() {
    setExporting(true);
    try {
      // Dokumen teks dari data yang sedang tampil (M-065); jspdf baru diunduh saat ekspor, bukan saat dashboard dibuka
      const { saveExecReport } = await import("./execReportPdf");
      const names = (ids, list) => ids.map((id) => list.find((x) => x.id === id)?.label || id).join(", ");
      saveExecReport({
        scopeLabel, period, printedAt: fmtDate(new Date().toISOString(), "DD MMM YYYY HH:mm"),
        filters: [
          brandIds.length ? `Brand: ${names(brandIds, brandList)}` : null,
          outletIds.length ? `Toko: ${names(outletIds, outletList)}` : null,
        ].filter(Boolean),
        kpis,
        trend: sections.trend ? trend : null,
        brandMix: sections.brandMix ? brandMix : null,
        apAging: sections.apAging ? apAging : null,
      });
    } catch (e) {
      console.error(e);
      toast.error("PDF tidak bisa dibuat. Muat ulang halaman lalu coba lagi.");
    } finally {
      setExporting(false);
    }
  }

  if (!user) return null;

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="executive-home-page">
      <div data-testid="executive-header">
        <PageHeader
          icon={BarChart3}
          className="mb-0 md:mb-0"
          title={
            <span className="inline-flex items-center gap-2">
              Sales Analytics
              <InlineHelp id="exec-kpi-overview" size="xs" placement="right" />
            </span>
          }
          subtitle={`KPI, tren penjualan & AI insights — ${scopeLabel}`}
          actions={
            <>
              <Button
                variant={liveMode ? "default" : "outline"}
                onClick={() => setLiveMode(!liveMode)}
                aria-pressed={liveMode}
                data-testid="exec-live-toggle"
              >
                {liveMode ? <Pause /> : <Play />}
                {liveMode ? "Live aktif" : "Live mati"}
                {liveMode && <Activity className="text-emerald-300 dark:text-emerald-700 animate-pulse" />}
              </Button>
              <Button
                onClick={exportPdf}
                disabled={exporting}
                data-testid="exec-export-pdf"
              >
                <FileText />
                {exporting ? "Mengekspor…" : "Ekspor PDF"}
              </Button>
            </>
          }
        />
      </div>

      {/* Filter bar */}
      <div className="flex flex-wrap items-center gap-2" data-testid="exec-filterbar">
        <PeriodPicker
          value={period}
          onChange={(meta) => setPeriod(meta.period)}
        />
        {showBrandFilter && (
        <MultiSelectFilter
          label="Brand"
          options={brandList}
          value={brandIds}
          onChange={ids => {
            setBrandIds(ids);
            // If brand filter restricts outlets, reset outlet selection that's no longer valid
            if (ids.length > 0) {
              setOutletIds(prev => prev.filter(oid => {
                const o = outletList.find(x => x.id === oid);
                return o && ids.includes(o.brand_id);
              }));
            }
          }}
          testId="exec-brand-filter"
        />
        )}
        {outletOptions.length > 1 && (
        <MultiSelectFilter
          label="Toko"
          options={outletOptions}
          value={outletIds}
          onChange={setOutletIds}
          testId="exec-outlet-filter"
          width={240}
        />
        )}
        {(brandIds.length > 0 || outletIds.length > 0) && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => { setBrandIds([]); setOutletIds([]); }}
            data-testid="exec-filters-clear"
          >
            <X /> Reset filter
          </Button>
        )}
        <div className="flex-1 min-w-0" />
        <Button variant="outline" asChild data-testid="exec-link-profit-walk">
          <Link to="/executive/analytics-hub?tab=profit-walk">
            <TrendingUp /> Profit Walk
          </Link>
        </Button>
        <Button variant="outline" asChild data-testid="exec-link-period-compare">
          <Link to="/executive/analytics-hub?tab=period-compare">
            <GitCompareArrows /> Period Compare
          </Link>
        </Button>
      </div>
      {lastRefresh && (
        <div className="text-xs text-muted-foreground -mt-1 px-1" data-testid="exec-last-refresh">
          Refresh terakhir: {fmtDate(lastRefresh.toISOString(), "DD MMM YYYY HH:mm")} {liveMode && "(auto 60s)"}
        </div>
      )}

      {/* Phase F3 — Dashboard preset selector */}
      <DashboardPresetSelector
        portal="executive"
        activePreset={activePreset}
        onSelect={setActivePreset}
      />

      {/* Tanya AI — satu baris ringkas, selalu tampil (tidak bergantung KPI); membuka panel Asisten AI terpadu */}
      {can("ai.agent.use") && (
        <div data-testid="exec-ai-row">
          <AskAIBar testId="exec-ask-ai" suggestions={[
            "Kenapa omzet minggu ini berubah dibanding minggu lalu?",
            "Toko mana yang paling perlu perhatian bulan ini?",
            "Bandingkan food cost & labor cost per toko bulan lalu",
          ]} />
        </div>
      )}

      {loadingK && <LoadingState rows={4} />}

      {!loadingK && kpis && (
        <>
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3" data-testid="exec-kpi-strip-primary">
            <CompactStatCard testIdPrefix="kpi" label="Revenue Hari Ini" value={today.value}
              sub={today.sub} icon={Receipt} color="aurora-1"
              onClick={() => navigate("/outlet/daily-sales")} />
            <CompactStatCard testIdPrefix="kpi" label="Revenue Minggu Ini" value={week.value}
              sub={week.sub} icon={TrendingUp} color="aurora-2" />
            <CompactStatCard testId="kpi-sales-mtd" label={currentMonth ? "Revenue Bulan Ini" : `Revenue ${fmtDate(`${period}-01`, "MMM YYYY")}`}
              value={fmtRp(kpis.sales_mtd)} sub={kpis.opname?.final === false ? kpis.opname.badge : currentMonth ? `Periode ${kpis.period}` : "Satu bulan penuh"} icon={TrendingUp} color="aurora-4" />
            <CompactStatCard testIdPrefix="kpi" label="Nilai Inventory" value={fmtRp(kpis.inventory_value)}
              sub={`${fmtNumber(kpis.inventory_item_count)} item`} icon={Layers} color="aurora-5"
              onClick={() => navigate("/inventory/valuation")} />
            {/* Satu grup KPI (8 kartu, 2 baris) = ringkasan halaman tanpa judul (DESIGN_SYSTEM §10.2). */}
            <div className="contents" data-testid="exec-kpi-strip-secondary">
            <CompactStatCard testIdPrefix="kpi" label="AP Exposure" value={fmtRp(kpis.ap_exposure)}
              sub="Hutang belum dibayar" icon={Wallet} color="aurora-6"
              onClick={() => navigate("/finance/ap?tab=ap-aging")} />
            <CompactStatCard testIdPrefix="kpi" label="Menunggu Validasi" value={fmtNumber(kpis.pending_validations)}
              sub="Daily sales menunggu validasi" icon={ClipboardCheck} color="aurora-3"
              onClick={() => navigate("/finance/validation")} />
            <CompactStatCard testIdPrefix="kpi" label="Opname Aktif" value={fmtNumber(kpis.opname_pending)}
              sub="Sedang berjalan" icon={Building2} color="aurora-1"
              onClick={() => navigate("/inventory/opname")} />
            <CompactStatCard testId="exec-pl-link" label="Buka P&L" value={`Periode ${kpis.period}`}
              sub="Laporan laba rugi" icon={ArrowRight} color="aurora-2"
              onClick={() => navigate(`/finance/profit-loss?period=${kpis.period}`)} />
          </div>
          </div>

          {/* Brand Mix donut + AP Aging widget + Cash Position widget (priority above-the-fold) */}
          {(sections.brandMix || sections.cash || sections.apAging) && (
          <CollapsibleSection id="exec_mid_row" title="Brand & Cash" icon={Layers}>
            <div className="grid grid-cols-1 lg:grid-cols-3 gap-3 lg:gap-4" data-testid="exec-mid-row">
            {sections.brandMix && (
            <div className="glass-card p-4">
              <div className="flex items-center justify-between mb-3">
                <h3 className="text-sm md:text-base font-semibold">Brand Mix</h3>
                <span className="text-[11px] uppercase tracking-wide text-muted-foreground">
                  Period {kpis.period}
                </span>
              </div>
              {loadingMix ? (
                <div className="h-48 skeleton rounded-xl" />
              ) : (
                <BrandMixDonut
                  rows={brandMix?.rows || []}
                  onSliceClick={(brandId) => navigate(withPeriod(`/executive/brand/${brandId}`, period))}
                />
              )}
            </div>
            )}
            {sections.cash && (
            <div className="lg:col-span-1">
              {can("finance.cash.read") ? (
                <CashPositionWidget params={filterParams} />
              ) : (
                <div className="glass-card p-4 text-xs text-muted-foreground">Butuh izin Cash Position (finance.cash.read).</div>
              )}
            </div>
            )}
            {sections.apAging && (
            <div className="lg:col-span-1">
              {loadingAp ? (
                <div className="h-48 skeleton rounded-xl" />
              ) : (
                <APAgingStackedBar
                  buckets={apAging?.buckets || {}}
                  grand_total={apAging?.grand_total || 0}
                  top_vendors={apAging?.top_vendors || []}
                  groupLevel={narrowed}
                />
              )}
            </div>
            )}
          </div>
          </CollapsibleSection>
          )}

          {/* Sales Trend + AI Insights */}
          {(sections.trend || sections.ai) && (
          <CollapsibleSection id="exec_trend_row" title="Trend & AI Insights" icon={TrendingUp}>
            <div className="grid grid-cols-1 lg:grid-cols-3 gap-3 lg:gap-4" data-testid="exec-trend-row">
            {sections.trend && (
            <div className="glass-card p-4 lg:col-span-2">
              <div className="flex items-center justify-between gap-2 mb-3 flex-wrap">
                <h3 className="text-sm md:text-base font-semibold">Tren Revenue</h3>
                <SegmentedFilter
                  value={days}
                  onChange={(v) => setDays(Number(v))}
                  ariaLabel="Rentang hari"
                  options={RANGES.map(r => ({ value: r.v, label: r.l, testId: `exec-range-${r.v}` }))}
                />
              </div>
              {loadingT ? (
                <div className="h-40 skeleton rounded-xl" />
              ) : (
                <SalesTrendChart series={trend?.series || []} comparison={trend?.comparison} days={trend?.days} height={180} />
              )}
              {trend && (
                <div className="flex items-center justify-between mt-3 pt-3 border-t border-border/50 text-sm">
                  <span className="text-muted-foreground">Total {days} hari{trend.end ? ` s.d. ${fmtDate(trend.end, "DD MMM")}` : ""}</span>
                  <span className="font-semibold tabular-nums">{fmtRp(trend.total)}</span>
                </div>
              )}
            </div>
            )}
            {sections.ai && <AIInsightsCard params={filterParams} />}
          </div>
          </CollapsibleSection>
          )}

          {/* Forecast Guard + Anomaly Overview + Sales Heatmap (Phase 4B) */}
          {(sections.guard || sections.anomaly) && (
          <CollapsibleSection id="exec_monitor_row" title="Monitoring" icon={Activity}>
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 lg:gap-4 lg:items-start" data-testid="exec-monitor-row">
              {sections.guard && <ForecastGuardWidget params={filterParams} />}
              {sections.anomaly && <AnomalyOverviewWidget params={filterParams} />}
            </div>
            {/* Phase 4B: Sales Heatmap Widget */}
            <div className="mt-3 lg:mt-4">
              <SalesHeatmapWidget
                period={period}
                brandIds={brandIds}
                outletIds={outletIds}
              />
            </div>
          </CollapsibleSection>
          )}

          <OpnameNote opname={kpis.opname} />

          {/* Top Outlets (Phase 4E: Enhanced table view) */}
          <div className="glass-card p-4">
            <div className="flex items-center justify-between mb-3">
              <h3 className="text-sm md:text-base font-semibold">Top Outlets — Revenue {kpis.period}</h3>
              <Link to="/outlet/daily-sales" className="text-xs text-muted-foreground hover:text-foreground inline-flex items-center gap-1">
                Lihat detail <ArrowRight className="h-3 w-3" />
              </Link>
            </div>
            {(() => {
              const ranked = (kpis.top_outlets || []).map((o, i) => {
                const pct = kpis.sales_mtd > 0 ? (o.total / kpis.sales_mtd) * 100 : 0;
                const avgTicket = o.trx > 0 ? o.total / o.trx : 0;
                return { ...o, rank: i + 1, pct, avgTicket };
              });
              return (
                <DataTable
                  columns={[
                    { key: "rank", label: "#", render: (o) => <span className="text-xs font-mono text-muted-foreground">#{o.rank}</span> },
                    { key: "outlet_name", label: "Outlet", primary: true, sortable: true, render: (o) => (
                      <div>
                        <div className="font-medium">{o.outlet_name}</div>
                        <div className="text-xs text-muted-foreground">{o.days} hari</div>
                      </div>
                    ) },
                    { key: "total", label: "Revenue", numeric: true, sortable: true, render: (o) => <span className="font-semibold">{fmtRp(o.total)}</span> },
                    { key: "trx", label: "Trx", numeric: true, sortable: true, hideOnMobile: true, render: (o) => <span className="text-muted-foreground">{fmtNumber(o.trx)}</span> },
                    { key: "avgTicket", label: "Avg Ticket", numeric: true, sortable: true, hideOnMobile: true, render: (o) => fmtRp(o.avgTicket) },
                    { key: "pct", label: "Share %", numeric: true, sortable: true, render: (o) => <span className="font-semibold">{fmtPct(o.pct)}</span> },
                  ]}
                  rows={ranked}
                  keyField="outlet_id"
                  defaultSort={{ key: "total", dir: "desc" }}
                  onRowClick={(o) => navigate(withPeriod(`/executive/outlet/${o.outlet_id}`, period))}
                  empty={<div className="text-sm text-muted-foreground italic" data-testid="exec-top-outlets-empty">Belum ada data sales bulan ini.</div>}
                  rowTestIdPrefix="exec-top-outlet"
                />
              );
            })()}
          </div>
        </>
      )}
    </div>
  );
}
