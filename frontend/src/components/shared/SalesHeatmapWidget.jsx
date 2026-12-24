/**
 * Phase 4B: Sales Heatmap Widget
 * Displays day-of-week × week matrix for F&B peak pattern analysis
 */
import { useState, useEffect, useCallback } from "react";
import { Activity } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import LoadingState from "@/components/shared/LoadingState";
import DataTable from "@/components/shared/DataTable";
import { fmtRp, fmtNumber, fmtDate } from "@/lib/format";
import { cn } from "@/lib/utils";
import SegmentedFilter from "@/components/shared/SegmentedFilter";
import { toast } from "sonner";

export default function SalesHeatmapWidget({ period, brandIds, outletIds }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [metric, setMetric] = useState("revenue"); // revenue | trx

  // Kunci isi array (bukan identitas) — sama dengan deps lama `brandIds?.join(",")`.
  const brandKey = brandIds?.join(",");
  const outletKey = outletIds?.join(",");
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const params = { metric };
      if (period) params.period = period;
      if (brandKey) params.brand_ids = brandKey;
      if (outletKey) params.outlet_ids = outletKey;

      const res = await api.get("/executive/sales-heatmap", { params });
      setData(unwrap(res));
    } catch (e) {
      toast.error("Gagal load sales heatmap");
      console.error(e);
    } finally {
      setLoading(false);
    }
  }, [metric, period, brandKey, outletKey]);

  useEffect(() => {
    load();
  }, [load]);

  // Color intensity based on value
  const getHeatColor = (value, min, max) => {
    if (!value || value === 0) return "bg-muted/20";
    const normalized = (value - min) / (max - min || 1);
    // Warna isi solid + teks gelap (bukan gradien + teks putih, < 3:1); intensitas lewat hue hijau → merah.
    if (normalized > 0.75) return "bg-rose-500/30 text-rose-900 dark:text-rose-100";
    if (normalized > 0.5) return "bg-orange-500/25 text-orange-900 dark:text-orange-100";
    if (normalized > 0.25) return "bg-amber-500/20 text-amber-900 dark:text-amber-100";
    return "bg-emerald-500/15 text-emerald-900 dark:text-emerald-100";
  };

  if (loading || !data) {
    return (
      <div className="glass-card p-4">
        <div className="flex items-center gap-2 mb-3">
          <Activity className="h-4 w-4 text-muted-foreground" />
          <h3 className="font-semibold">Sales Heatmap</h3>
        </div>
        <LoadingState rows={3} />
      </div>
    );
  }

  const { matrix, weeks, min, max } = data;

  if (!matrix?.length) {
    return (
      <div className="glass-card p-4" data-testid="sales-heatmap-widget">
        <p className="py-8 text-center text-sm text-muted-foreground">Belum ada data sales untuk periode ini.</p>
      </div>
    );
  }

  return (
    <div className="glass-card p-4" data-testid="sales-heatmap-widget">
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <Activity className="h-4 w-4 text-muted-foreground" />
          <h3 className="font-semibold">Sales Pattern — {data.period}</h3>
        </div>
        <SegmentedFilter
          value={metric}
          onChange={setMetric}
          ariaLabel="Metrik heatmap"
          options={[
            { value: "revenue", label: "Revenue", testId: "heatmap-metric-revenue" },
            { value: "trx", label: "Transaksi", testId: "heatmap-metric-trx" },
          ]}
        />
      </div>

      <div className="overflow-x-auto">
        <DataTable
          rows={matrix}
          keyField="day"
          rowTestIdPrefix="heatmap-day"
          className="text-xs"
          columns={[
            { key: "day", label: "Hari", primary: true,
              render: (row) => <span className="font-medium text-muted-foreground">{row.day}</span> },
            ...weeks.map((w, i) => ({
              key: `w${i}`, label: w, align: "center",
              render: (row) => {
                const cell = row.values[i];
                if (!cell) return <div className="h-10 rounded bg-muted/10" />;
                const value = cell.value;
                // M-059: hari tanpa laporan ≠ Rp 0
                if (value == null) {
                  return (
                    <div className="h-10 rounded bg-muted/10 flex items-center justify-center text-xs text-muted-foreground"
                      title={`${fmtDate(cell.date, "DD MMM")}: belum ada laporan`}>–</div>
                  );
                }
                const colorClass = getHeatColor(value, min, max);
                return (
                  <div
                    className={cn(
                      "h-10 rounded flex items-center justify-center cursor-pointer transition-transform hover:scale-105",
                      colorClass
                    )}
                    title={`${fmtDate(cell.date, "DD MMM")}: ${
                      metric === "revenue" ? fmtRp(cell.revenue) : `${fmtNumber(cell.trx)} trx`
                    }`}
                  >
                    <span className="font-semibold text-xs tabular-nums">
                      {metric === "revenue"
                        ? value >= 1_000_000
                          ? `${(value / 1_000_000).toFixed(1)}M`
                          : value >= 1_000
                          ? `${(value / 1_000).toFixed(0)}K`
                          : value.toFixed(0)
                        : value}
                    </span>
                  </div>
                );
              },
            })),
          ]}
        />
      </div>

      <div className="flex items-center justify-between mt-3 pt-3 border-t border-border/50 text-xs text-muted-foreground">
        <span className="inline-flex items-center gap-1.5"><span className="h-2 w-2 rounded-full bg-emerald-500" aria-hidden="true" /> Rendah</span>
        <span>Pola aktivitas puncak lintas minggu</span>
        <span className="inline-flex items-center gap-1.5"><span className="h-2 w-2 rounded-full bg-rose-500" aria-hidden="true" /> Tinggi</span>
      </div>
    </div>
  );
}
