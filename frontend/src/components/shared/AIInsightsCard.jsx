/** AI Insights card — trend bullets + anomaly detection. Non-blocking; renders empty if AI unavailable. */
import { useCallback, useEffect, useState } from "react";
import { Sparkles, AlertTriangle, TrendingUp, RefreshCw } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { fmtDate, fmtRp } from "@/lib/format";
import { cn } from "@/lib/utils";

/** `params` = filter lokal halaman ({ brand_ids?, outlet_ids? }); kosong → konteks TopNav (lib/api.js). */
export default function AIInsightsCard({ params }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  const brandIds = params?.brand_ids;
  const outletIds = params?.outlet_ids;
  const load = useCallback(async () => {
    setRefreshing(true);
    try {
      const res = await api.get("/executive/insights", { params: { brand_ids: brandIds, outlet_ids: outletIds } });
      setData(unwrap(res));
    } catch (e) {
      // silent
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [brandIds, outletIds]);
  useEffect(() => { load(); }, [load]);

  return (
    <div className="glass-card p-4 relative overflow-hidden" data-testid="ai-insights-card">
      {/* Kartu ini sering berada di kolom sempit (1/3) → judul tidak boleh terbelah, muat ulang = tombol ikon */}
      <div className="flex items-center justify-between gap-2 mb-3">
        <div className="flex min-w-0 items-center gap-2">
          <div className="h-8 w-8 shrink-0 rounded-xl grad-aurora flex items-center justify-center">
            <Sparkles className="h-4 w-4 text-white" />
          </div>
          <h3 className="text-sm md:text-base font-semibold whitespace-nowrap">AI Insights</h3>
          <span className="text-[11px] px-2 py-0.5 rounded-full bg-foreground/10 text-muted-foreground uppercase tracking-wider">
            Beta
          </span>
        </div>
        <Button onClick={load} disabled={refreshing} size="icon-sm" variant="outline" aria-label="Muat ulang AI insights" title="Muat ulang" data-testid="ai-insights-refresh">
          <RefreshCw className={cn(refreshing && "animate-spin")} />
        </Button>
      </div>

      {loading && <div className="h-24 skeleton rounded-xl" />}

      {!loading && data && (
        <div className="space-y-4">
          {/* Trend bullets */}
          <div>
            <div className="text-xs uppercase tracking-wide text-muted-foreground mb-2 flex items-center gap-1.5">
              <TrendingUp className="h-3 w-3" /> Sales Trend (7v7)
            </div>
            <ul className="space-y-1.5 text-sm">
              {(data.trend?.bullets || []).map((b, i) => (
                <li key={i} className="flex gap-2">
                  <span className="text-muted-foreground mt-0.5" aria-hidden="true">•</span>
                  <span>{b}</span>
                </li>
              ))}
              {data.trend && data.trend.delta_pct != null && (
                <li className="flex justify-between text-xs text-muted-foreground pt-2 border-t border-border/50">
                  <span>7 hari{data.trend.end ? ` s.d. ${fmtDate(data.trend.end, "DD MMM")}` : " terakhir"}: {fmtRp(data.trend.last_7_total || 0)}</span>
                  <span className={cn(data.trend.delta_pct >= 0 ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400")}>
                    {data.trend.delta_pct >= 0 ? "+" : ""}{data.trend.delta_pct.toFixed(1)}%
                  </span>
                </li>
              )}
            </ul>
          </div>

          {/* Anomalies */}
          <div>
            <div className="text-xs uppercase tracking-wide text-muted-foreground mb-2 flex items-center gap-1.5">
              <AlertTriangle className="h-3 w-3" /> Anomali
            </div>
            <p className="text-sm text-muted-foreground italic">{data.anomalies?.summary}</p>
            {(data.anomalies?.anomalies || []).slice(0, 3).map((a, i) => (
              <div key={i} className="glass-input rounded-xl px-3 py-2 mt-2 flex items-center justify-between text-sm">
                <div>
                  <span className="font-medium">{fmtDate(a.date, "DD MMM YYYY")}</span>
                  <span className="text-xs text-muted-foreground ml-2">
                    {a.direction === "high" ? "Tinggi" : "Rendah"} (z={a.z_score}σ)
                  </span>
                </div>
                <div className="text-right">
                  <div className="font-semibold tabular-nums">{fmtRp(a.total)}</div>
                  <div className={cn("text-xs", a.deviation_pct >= 0 ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400")}>
                    {a.deviation_pct >= 0 ? "+" : ""}{a.deviation_pct.toFixed(1)}% vs rata2
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
