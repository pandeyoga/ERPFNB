/**
 * Executive — Outlet Budget Monitor
 *
 * 4 tabs: Heatmap / Stacked Bar / Pace (bar ideal vs aktual) / Detail Table.
 * Period selector (weekly|monthly) + period nav.
 */
import { useEffect, useMemo, useState, useCallback } from "react";
import { useNavigate } from "react-router-dom";
import {
  BarChart3, Activity, Table as TableIcon, TrendingUp,
  ChevronLeft, ChevronRight, AlertCircle, CheckCircle2,
  Wallet, RefreshCw, Building2,
} from "lucide-react";
import {
  ResponsiveContainer, BarChart, Bar, XAxis, YAxis, CartesianGrid,
  Tooltip, Legend,
} from "recharts";
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { toast } from "sonner";
import api from "@/lib/api";
import { fmtRp, fmtNumber, fmtPct } from "@/lib/format";
import DataTable from "@/components/shared/DataTable";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import SimpleSelect from "@/components/shared/SimpleSelect";
import EmptyState from "@/components/shared/EmptyState";
import { GlassTooltip } from "@/components/shared/charts/chartKit";
import {
  BUCKETS, BUCKET_COLORS, SPEND_PARTS,
  isoWeekKey, monthKey, prevPeriod, nextPeriod,
  fetchMonitorOverview, fetchHeatmap, paceColor, paceBg,
} from "@/lib/outletBudgetApi";

export default function OutletBudgetMonitor() {
  const navigate = useNavigate();
  const [periodType, setPeriodType] = useState("monthly");
  const [periodKey, setPeriodKey] = useState(monthKey(new Date()));
  const [view, setView] = useState("heatmap");
  const [overview, setOverview] = useState(null);
  const [heatmap, setHeatmap] = useState(null);
  const [outletsById, setOutletsById] = useState({});
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (periodType === "weekly") setPeriodKey(isoWeekKey(new Date()));
    else if (periodType === "monthly") setPeriodKey(monthKey(new Date()));
  }, [periodType]);

  useEffect(() => {
    (async () => {
      try {
        const res = await api.get("/master/outlets");
        const m = {};
        for (const o of res.data.data || []) m[o.id] = o;
        setOutletsById(m);
      } catch (e) { /* ignore */ }
    })();
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const ov = await fetchMonitorOverview({ periodType, periodKey });
      setOverview(ov);
      // Heatmap = last 6 periods
      const keys = [periodKey];
      let k = periodKey;
      for (let i = 0; i < 5; i++) {
        k = prevPeriod(periodType, k);
        keys.unshift(k);
      }
      const hm = await fetchHeatmap({ periodType, periodKeys: keys });
      setHeatmap(hm);
    } catch (e) {
      toast.error("Gagal memuat data monitoring");
    } finally {
      setLoading(false);
    }
  }, [periodType, periodKey]);

  useEffect(() => { load(); }, [load]);

  // Build chart data for Stacked Bar
  const stackedBarData = useMemo(() => {
    if (!overview) return [];
    return overview.items.map((it) => ({
      name: outletsById[it.outlet_id]?.code || it.outlet_id.slice(0, 6),
      "KDO Budget": it.kdo_budget,
      "FDO Budget": it.fdo_budget,
      "BDO Budget": it.bdo_budget,
      "Budget lain": (it.pace?.summary?.total_budget || 0) - (it.kdo_budget || 0) - (it.fdo_budget || 0) - (it.bdo_budget || 0),
      ...Object.fromEntries(SPEND_PARTS.map((p) => [`${p.label} (aktual)`, it.actuals?.[p.key] || 0])),
    }));
  }, [overview, outletsById]);

  // Pace chart: ideal vs actual per outlet (simulate with current pace ratio)
  const paceData = useMemo(() => {
    if (!overview) return [];
    return overview.items.map((it) => {
      const summary = it.pace?.summary || {};
      const total = summary.total_actual || 0;
      const tgt = summary.total_budget || 0;
      const tElapsed = (summary.time_elapsed_pct || 0) / 100;
      const ideal = tgt * tElapsed;
      return {
        name: outletsById[it.outlet_id]?.code || it.outlet_id.slice(0, 6),
        ideal: Math.round(ideal),
        actual: Math.round(total),
      };
    });
  }, [overview, outletsById]);

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="outlet-budget-monitor">
      <PageHeader
        icon={BarChart3}
        title="Budget Monitor"
        subtitle="Pantau semua pembelian tiap outlet terhadap budget-nya: pesanan harian, PR, PO, dan belanja mendadak."
        className="mb-0 md:mb-0"
        actions={
          <Button variant="outline" onClick={() => navigate("/executive/outlet-budgets")} data-testid="monitor-go-allocation">
            <Wallet /> Budget Allocation
          </Button>
        }
      />

      {/* Period selector — tipe periode pakai Select agar tidak ada 2 baris tab bertumpuk */}
      <div className="flex flex-wrap items-center gap-2" data-testid="monitor-period-bar">
        <SimpleSelect
          value={periodType}
          onValueChange={setPeriodType}
          className="w-[130px]"
          ariaLabel="Tipe periode"
          testId="monitor-period-type"
          options={[
            { value: "weekly", label: "Mingguan" },
            { value: "monthly", label: "Bulanan" },
          ]}
        />
        <div className="flex items-center gap-1">
          <Button variant="ghost" size="icon" onClick={() => setPeriodKey(prevPeriod(periodType, periodKey))} aria-label="Periode sebelumnya">
            <ChevronLeft />
          </Button>
          <div className="min-w-[120px] text-center font-mono font-semibold text-sm" data-testid="monitor-period-key">{periodKey}</div>
          <Button variant="ghost" size="icon" onClick={() => setPeriodKey(nextPeriod(periodType, periodKey))} aria-label="Periode berikutnya">
            <ChevronRight />
          </Button>
        </div>
        <Button variant="outline" onClick={load} className="ml-auto" data-testid="monitor-refresh">
          <RefreshCw className={loading ? "animate-spin" : undefined} /> Muat ulang
        </Button>
      </div>

      {/* KPI strip — kolom Rupiah (Budget/Actual) lebih lebar agar nominal tidak terpotong. */}
      {overview && (
        <div className="grid grid-cols-2 md:grid-cols-[1fr_1.5fr_1.5fr_1fr_1fr] gap-3">
          <CompactStatCard size="sm" label="Total Outlets" value={overview.total_outlets} icon={Building2} color="aurora-1" />
          <CompactStatCard size="sm" label="Total Budget" value={fmtRp(overview.totals.total)} icon={Wallet} color="aurora-2" />
          <CompactStatCard size="sm" label="Total Actual" value={fmtRp(overview.totals.actual_total)} icon={Activity} color="aurora-3" />
          <CompactStatCard
            size="sm"
            label="Over Budget"
            value={overview.over_budget_count}
            icon={AlertCircle}
            color="aurora-6"
            tone={overview.over_budget_count > 0 ? "danger" : "success"}
          />
          <CompactStatCard
            size="sm"
            label="Peringatan"
            value={overview.warning_count}
            icon={CheckCircle2}
            color="aurora-5"
            tone={overview.warning_count > 0 ? "warning" : "success"}
          />
        </div>
      )}

      {/* Tabs */}
      <Tabs value={view} onValueChange={setView}>
        <TabsList>
          <TabsTrigger value="heatmap" data-testid="tab-heatmap">
            <Activity /> Heatmap
          </TabsTrigger>
          <TabsTrigger value="stacked" data-testid="tab-stacked">
            <BarChart3 /> Stacked bar
          </TabsTrigger>
          <TabsTrigger value="pace" data-testid="tab-pace">
            <TrendingUp /> Pace
          </TabsTrigger>
          <TabsTrigger value="table" data-testid="tab-table">
            <TableIcon /> Detail
          </TabsTrigger>
        </TabsList>

        <TabsContent value="heatmap">
          {heatmap ? (
            <HeatmapView heatmap={heatmap} outletsById={outletsById} />
          ) : (
            <SkeletonCard text="Memuat heatmap…" />
          )}
        </TabsContent>

        <TabsContent value="stacked">
          <Card>
            <CardHeader>
              <CardTitle>Budget vs Actual per Outlet</CardTitle>
              <CardDescription>Tiap outlet: budget (warna muda) dan semua pembeliannya per bagian.</CardDescription>
            </CardHeader>
            <CardContent>
              <div className="h-[340px]">
                <ResponsiveContainer>
                  <BarChart data={stackedBarData}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#e5e7eb33" />
                    <XAxis dataKey="name" stroke="#94a3b8" tick={{ fontSize: 12 }} />
                    <YAxis
                      stroke="#94a3b8"
                      tick={{ fontSize: 12 }}
                      tickFormatter={(v) => `${fmtNumber(v / 1_000_000)}jt`}
                    />
                    <Tooltip content={<GlassTooltip valueFormatter={fmtRp} />} />
                    <Legend wrapperStyle={{ fontSize: 12 }} />
                    <Bar dataKey="KDO Budget" stackId="budget" fill={BUCKET_COLORS.kdo} fillOpacity={0.4} />
                    <Bar dataKey="FDO Budget" stackId="budget" fill={BUCKET_COLORS.fdo} fillOpacity={0.4} />
                    <Bar dataKey="BDO Budget" stackId="budget" fill={BUCKET_COLORS.bdo} fillOpacity={0.4} />
                    <Bar dataKey="Budget lain" stackId="budget" fill={BUCKET_COLORS.combined} fillOpacity={0.4} />
                    {SPEND_PARTS.map((p) => <Bar key={p.key} dataKey={`${p.label} (aktual)`} stackId="actual" fill={BUCKET_COLORS[p.key]} />)}
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="pace">
          <Card>
            <CardHeader>
              <CardTitle>Pace — Aktual vs Ideal Run-rate per Outlet</CardTitle>
              <CardDescription>Ideal = total budget × % waktu berlalu. Batang aktual lebih tinggi dari ideal = over-pacing.</CardDescription>
            </CardHeader>
            <CardContent>
              <div className="h-[340px]">
                <ResponsiveContainer>
                  {/* Outlet = kategori, bukan deret waktu → batang berdampingan, bukan garis. */}
                  <BarChart data={paceData} barGap={2}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#e5e7eb33" />
                    <XAxis dataKey="name" stroke="#94a3b8" tick={{ fontSize: 12 }} />
                    <YAxis stroke="#94a3b8" tick={{ fontSize: 12 }} tickFormatter={(v) => `${fmtNumber(v / 1_000_000)}jt`} />
                    <Tooltip content={<GlassTooltip valueFormatter={fmtRp} />} />
                    <Legend wrapperStyle={{ fontSize: 12 }} />
                    <Bar dataKey="ideal" fill="#94a3b8" fillOpacity={0.5} name="Ideal (run-rate)" radius={[3, 3, 0, 0]} />
                    <Bar dataKey="actual" fill="#f59e0b" name="Aktual" radius={[3, 3, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="table">
          <Card>
            <CardHeader>
              <CardTitle>Detail per Outlet × Bucket</CardTitle>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <div data-testid="detail-table">
                <DataTable
                  rows={overview?.items || []}
                  keyField="outlet_id"
                  rowTestIdPrefix="detail-row"
                  empty={<div className="px-3 py-6 text-center text-muted-foreground">{loading ? "Memuat…" : "Belum ada budget di periode ini."}</div>}
                  columns={[
                    { key: "outlet", label: "Outlet", primary: true, render: (it) => {
                      const ol = outletsById[it.outlet_id];
                      return (
                        <div>
                          <div>{ol?.name || it.outlet_id.slice(0, 8)}</div>
                          <div className="text-xs text-muted-foreground">{ol?.code}</div>
                        </div>
                      );
                    } },
                    ...BUCKETS.map((bk) => ({
                      key: `bucket_${bk}`,
                      // Warna bucket hanya pada titik (DESIGN_SYSTEM §7) — teks berwarna seri < 4,5:1
                      label: <span className="inline-flex items-center gap-1.5"><span className="h-2 w-2 rounded-full shrink-0" style={{ backgroundColor: BUCKET_COLORS[bk] }} aria-hidden="true" />{bk.toUpperCase()} Budget / Actual / %</span>,
                      numeric: true, // nominal rata kanan (DESIGN_SYSTEM: angka uang selalu rata kanan)
                      render: (it) => {
                        const cell = it.pace?.[bk] || {};
                        return (
                          <div className="tabular-nums text-xs">
                            <div>{fmtRp(cell.budget)} / {fmtRp(cell.actual)}</div>
                            <div className={paceColor(cell.status)}>{fmtPct(cell.pct_used)}</div>
                          </div>
                        );
                      },
                    })),
                    { key: "others", label: "Permintaan lain + mendadak", numeric: true,
                      render: (it) => <span className="tabular-nums text-xs">{fmtRp((it.actuals?.other || 0) + (it.actuals?.urgent || 0))}</span> },
                    { key: "total_amount", label: "Total Budget / Actual", numeric: true,
                      render: (it) => <span className="tabular-nums text-xs">{fmtRp(it.pace?.summary?.total_budget)} / {fmtRp(it.pace?.summary?.total_actual)}</span> },
                    { key: "total_pace", label: "Total Pace", numeric: true, render: (it) => {
                      const summary = it.pace?.summary || {};
                      const totalPct = summary.total_budget > 0 ? (summary.total_actual / summary.total_budget * 100) : 0;
                      const tone = summary.any_red ? "red" : summary.any_amber ? "amber" : "green";
                      return <Badge variant="outline" className={paceBg(tone)}>{fmtPct(totalPct)}</Badge>;
                    } },
                  ]}
                />
              </div>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  );
}

function HeatmapView({ heatmap, outletsById }) {
  const periodKeys = heatmap.period_keys || [];
  const outletIds = Object.keys(heatmap.matrix || {});
  if (outletIds.length === 0) {
    return <SkeletonCard text="Belum ada budget di 6 periode terakhir." />;
  }
  const colorFor = (cell) => {
    if (!cell) return "bg-muted/30 text-muted-foreground";
    if (cell.status === "red") return "bg-red-500/30 text-red-800 dark:text-red-300";
    if (cell.status === "amber") return "bg-amber-500/30 text-amber-800 dark:text-amber-300";
    return "bg-emerald-500/30 text-emerald-800 dark:text-emerald-300";
  };
  return (
    <Card>
      <CardHeader>
        <CardTitle>Heatmap Pace (6 periode terakhir)</CardTitle>
        <CardDescription>
          Warna: <span className="text-emerald-700 dark:text-emerald-400">hijau &lt; 80%</span> /
          <span className="text-amber-800 dark:text-amber-400"> kuning 80–99%</span> /
          <span className="text-red-700 dark:text-red-400"> merah ≥ 100%</span>.
        </CardDescription>
      </CardHeader>
      <CardContent className="overflow-x-auto">
        <div data-testid="heatmap-table">
          <DataTable
            rows={outletIds.map((oid) => ({ _id: oid }))}
            keyField="_id"
            rowTestIdPrefix="heatmap-row"
            className="text-sm"
            columns={[
              { key: "outlet", label: "Outlet", primary: true, render: (row) => (
                <span className="font-medium">{outletsById[row._id]?.name || row._id.slice(0, 8)}</span>
              ) },
              ...periodKeys.map((k) => ({
                key: `p_${k}`, label: <span className="font-mono text-xs">{k}</span>, align: "center",
                render: (row) => {
                  const cell = heatmap.matrix[row._id][k];
                  return (
                    <div className={`rounded-md px-2 py-2 text-center font-mono ${colorFor(cell)}`}>
                      {cell ? fmtPct(cell.pct, 0) : "—"}
                    </div>
                  );
                },
              })),
            ]}
          />
        </div>
      </CardContent>
    </Card>
  );
}

function SkeletonCard({ text }) {
  return (
    <Card>
      <EmptyState icon={BarChart3} title={text} />
    </Card>
  );
}
