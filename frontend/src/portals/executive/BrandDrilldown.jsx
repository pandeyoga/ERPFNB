/**
 * BrandDrilldown — brand-level breakdown.
 * Tabs: Overview / Outlets / Cost Structure / Trends.
 */
import { useEffect, useState, useCallback } from "react";
import { useNavigate, useParams, Link } from "react-router-dom";
import {
  ArrowLeft, TrendingUp, Wallet, Receipt, Layers, Building2,
} from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { usePeriodParam, withPeriod } from "./usePeriodParam";
import OpnameNote, { marginText } from "@/components/shared/OpnameNote";
import CompactStatCard from "@/components/shared/CompactStatCard";
import PageHeader from "@/components/shared/PageHeader";
import LoadingState from "@/components/shared/LoadingState";
import EmptyState from "@/components/shared/EmptyState";
import { useSalesTrend } from "@/hooks/useExecutiveDashboard";
import PeriodPicker from "@/components/shared/PeriodPicker";
import SalesTrendChart from "@/components/shared/SalesTrendChart";
import { Button } from "@/components/ui/button";
import {
  Tabs, TabsContent, TabsList, TabsTrigger,
} from "@/components/ui/tabs";
import { fmtRp, fmtNumber, fmtPct, periodJakarta } from "@/lib/format";
import { cn } from "@/lib/utils";

export default function BrandDrilldown() {
  const { brandId } = useParams();
  const navigate = useNavigate();
  const [period, setPeriod] = usePeriodParam();
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await api.get(`/executive/brand/${brandId}/drilldown`, {
        params: { period },
      });
      setData(unwrap(res));
    } catch (e) {
      setError(e?.response?.data?.errors?.[0]?.message || e?.message || "Gagal memuat data brand.");
    } finally {
      setLoading(false);
    }
  }, [brandId, period]);

  useEffect(() => {
    load();
  }, [load]);

  // Kembali ke halaman asal (Brand Mix / Sales Analytics); fallback ke Performance Analytics.
  const goBack = () => {
    if (window.history.length > 1) navigate(-1);
    else navigate("/executive/analytics-hub?tab=brand");
  };

  if (loading) return <div><LoadingState rows={6} /></div>;
  if (error) {
    return (
      <div className="space-y-3">
        <BackButton onClick={goBack} />
        <div className="glass-card"><EmptyState title="Gagal memuat" description={error} /></div>
      </div>
    );
  }
  if (!data) return null;

  const brand = data.brand;
  const k = data.kpis;
  const cs = data.cost_structure;

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="brand-drilldown-page">
      <PageHeader
        icon={Building2}
        className="mb-0 md:mb-0"
        title={
          <span className="inline-flex items-center gap-2">
            {brand.name}
            {brand.code && <span className="text-xs font-mono font-medium text-muted-foreground bg-foreground/10 px-2 py-0.5 rounded-full">{brand.code}</span>}
          </span>
        }
        subtitle={`Brand drilldown — periode ${data.period}`}
        actions={
          <>
            <Button variant="ghost" onClick={goBack} data-testid="brand-back">
              <ArrowLeft /> Kembali
            </Button>
            <PeriodPicker value={period} onChange={(meta) => setPeriod(meta.period)} />
          </>
        }
      />

      {/* KPI strip */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3" data-testid="brand-drilldown-kpi">
        {/* Revenue, GP % & Net = Laba Rugi (tanpa service charge & pajak); yang dibayar tamu di keterangan (M-042). */}
        <CompactStatCard testIdPrefix="kpi" label="Revenue" value={fmtRp(k.revenue_mtd)} icon={Receipt} color="aurora-1"
          sub={`Total diterima ${fmtRp(k.gross_sales)} · ${fmtNumber(k.trx)} trx`} />
        <CompactStatCard testIdPrefix="kpi" label="GP %" value={marginText(k.gp_pct)}
          sub={`COGS: ${fmtRp(k.cogs)}`} icon={TrendingUp} color="aurora-2" />
        <CompactStatCard testIdPrefix="kpi" label={period === periodJakarta() ? "Net (MTD)" : "Net"} value={fmtRp(k.net)}
          sub={k.opname?.final === false ? k.opname.badge : "Revenue − COGS − OpEx"} icon={Wallet} color="aurora-4" />
        <CompactStatCard testIdPrefix="kpi" label="Outlets" value={`${k.active_outlets}/${k.outlet_count}`}
          sub="aktif / total" icon={Layers} color="aurora-5" />
      </div>

      <OpnameNote opname={k.opname} />

      <Tabs defaultValue="outlets" className="w-full">
        <TabsList>
          <TabsTrigger value="outlets" data-testid="tab-outlets">Outlets</TabsTrigger>
          <TabsTrigger value="cost" data-testid="tab-cost">Cost structure</TabsTrigger>
          <TabsTrigger value="trends" data-testid="tab-trends">Trends</TabsTrigger>
        </TabsList>

        {/* OUTLETS TAB */}
        <TabsContent value="outlets" className="glass-card p-4">
          {data.outlets.length === 0 ? (
            <EmptyState title="Belum ada data outlet" description="Belum ada penjualan tervalidasi untuk brand ini di period ini." />
          ) : (
            <div className="space-y-2">
              {data.outlets.map((o, i) => (
                <button
                  type="button"
                  key={o.outlet_id}
                  onClick={() => navigate(withPeriod(`/executive/outlet/${o.outlet_id}`, period))}
                  className="w-full text-left rounded-[calc(var(--radius)-2px)] border border-border/60 p-3 hover:bg-foreground/5 transition-colors"
                  data-testid={`brand-outlet-${o.outlet_id}`}
                >
                  <div className="flex items-center justify-between mb-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="text-xs font-mono text-muted-foreground w-6">#{i + 1}</span>
                      <span className="font-medium truncate">{o.outlet_name}</span>
                      <span className="text-xs text-muted-foreground shrink-0">· {o.days} hari · {fmtNumber(o.trx)} trx</span>
                    </div>
                    <span className="font-semibold tabular-nums shrink-0 ml-2">{fmtRp(o.total)}</span>
                  </div>
                  <div className="h-1.5 rounded-full bg-foreground/10 overflow-hidden">
                    <div className="h-full grad-aurora" style={{ width: `${Math.min(100, o.share_pct).toFixed(1)}%` }} />
                  </div>
                  <div className="text-xs text-muted-foreground mt-1">
                    {(o.share_pct ?? 0).toFixed(1)}% penjualan brand · klik untuk detail outlet
                  </div>
                </button>
              ))}
            </div>
          )}
        </TabsContent>

        {/* COST STRUCTURE TAB */}
        <TabsContent value="cost" className="glass-card p-4">
          <CostStructureTable cs={cs} final={k.opname?.final !== false} />
        </TabsContent>

        {/* TRENDS TAB */}
        <TabsContent value="trends" className="glass-card p-4">
          <BrandTrendsView brandId={brandId} trends={data.trends} period={period} />
        </TabsContent>
      </Tabs>
    </div>
  );
}

function BackButton({ onClick }) {
  return (
    <Button variant="ghost" onClick={onClick} data-testid="brand-back-error">
      <ArrowLeft /> Kembali
    </Button>
  );
}

function CostStructureTable({ cs, final }) {
  const rows = [
    { label: "Revenue", value: cs.revenue, color: "text-foreground" },
    { label: "COGS", value: cs.cogs, color: "text-amber-800 dark:text-amber-400" },
    { label: "Gross Profit", value: cs.revenue - cs.cogs, color: "text-emerald-700 dark:text-emerald-400", bold: true },
    { label: "OpEx", value: cs.opex, color: "text-red-700 dark:text-red-400" },
    { label: "Service Charge (di luar revenue)", value: cs.service, color: "text-muted-foreground", muted: true },
    { label: "Tax (di luar revenue)", value: cs.tax, color: "text-muted-foreground", muted: true },
    { label: "Net", value: cs.net, color: cs.net >= 0 ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400", bold: true },
  ];
  const max = Math.max(...rows.map(r => Math.abs(r.value || 0)), 1);
  return (
    <div className="space-y-3" data-testid="cost-structure">
      {rows.map((r, i) => {
        const pct = (Math.abs(r.value || 0) / max) * 100;
        return (
          <div key={i}>
            <div className="flex items-center justify-between text-sm mb-1">
              <span className={cn(r.color, r.bold ? "font-semibold" : "font-medium", r.muted && "italic")}>
                {r.label}
              </span>
              <span className={cn("tabular-nums", r.color, r.bold ? "font-semibold" : "")}>
                {fmtRp(r.value)}
              </span>
            </div>
            <div className="h-1.5 rounded-full bg-foreground/10 overflow-hidden">
              <div
                className={cn(
                  "h-full transition-all",
                  (r.value || 0) >= 0 ? "bg-emerald-500/60" : "bg-red-500/60",
                )}
                style={{ width: `${pct.toFixed(1)}%` }}
              />
            </div>
          </div>
        );
      })}
      <div className="pt-3 mt-3 border-t border-border/50 text-xs text-muted-foreground">
        Net Margin: <span className="text-foreground font-semibold">{final ? fmtPct(cs.revenue ? (cs.net / cs.revenue) * 100 : 0) : "Belum final"}</span>
      </div>
    </div>
  );
}

function BrandTrendsView({ brandId, trends, period }) {
  const series = trends?.series || [];
  // Deret & pembanding dari endpoint tren yang sama dengan Sales Analytics (30 hari s.d. hari lengkap terakhir; M-059/M-060)
  const { data: trend, isLoading } = useSalesTrend({ brand_ids: brandId }, 30);

  if (!trends?.dates?.length) {
    return <EmptyState title="Belum ada data trend" description="Belum ada penjualan untuk brand ini." />;
  }

  return (
    <div className="space-y-4" data-testid="brand-trends">
      <div>
        <div className="text-xs uppercase tracking-wide text-muted-foreground mb-2">Total Brand (30 hari terakhir)</div>
        {isLoading ? <div className="h-40 skeleton rounded-xl" /> : (
          <SalesTrendChart series={trend?.series || []} comparison={trend?.comparison} days={trend?.days} height={180} />
        )}
      </div>
      <div className="space-y-2 pt-3 border-t border-border/50">
        <div className="text-xs uppercase tracking-wide text-muted-foreground">Per Outlet</div>
        {series.map(srs => (
          <Link
            key={srs.outlet_id}
            to={withPeriod(`/executive/outlet/${srs.outlet_id}`, period)}
            className="flex items-center justify-between rounded-[calc(var(--radius)-2px)] border border-border/60 p-3 hover:bg-foreground/5 transition-colors"
            data-testid={`brand-trend-outlet-${srs.outlet_id}`}
          >
            <span className="font-medium">{srs.outlet_name}</span>
            <span className="font-semibold tabular-nums">{fmtRp(srs.total)}</span>
          </Link>
        ))}
      </div>
    </div>
  );
}
