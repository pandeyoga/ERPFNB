/**
 * Sales trend chart using Recharts (Phase 4A enhancement).
 *
 * Props:
 *  - series = [{ date, total, trx, reported_outlets?, expected_outlets?, complete? }] (GET /executive/sales-trend)
 *  - comparison = { start, end, delta_pct } + days: pembanding yang dihitung server (periode sebelumnya sama panjang)
 *  - height = number
 *
 * M-059: `total: null` = belum ada laporan → titik kosong (garis terputus), bukan Rp 0. Garis berhenti di hari lengkap
 * terakhir; hari sesudahnya yang baru sebagian melapor tampil sebagai titik kosong dan tidak ikut rata-rata.
 * M-060: tanpa `comparison` (deret lama dari drilldown), yang dibandingkan dua paruh deret yang sama panjang dan
 * kalimatnya menyebut demikian. Deret lama mengisi hari tanpa penjualan dengan 0 → dianggap belum ada laporan.
 */
import { useMemo } from "react";
import {
  ResponsiveContainer,
  ComposedChart,
  Area,
  Line,
  XAxis,
  YAxis,
  Tooltip,
  CartesianGrid,
} from "recharts";
import { TrendingUp, TrendingDown } from "lucide-react";
import { fmtRp, fmtDate, fmtNumber } from "@/lib/format";
import { cn } from "@/lib/utils";

const sumOf = (rows) => rows.reduce((s, r) => s + r.total, 0);

/** Perubahan (%) dua jendela sama panjang dari hari yang dilaporkan; null bila jumlah harinya tidak sebanding. */
function halvesGrowth(rows) {
  const half = Math.floor(rows.length / 2);
  const now = rows.slice(rows.length - half).filter((r) => r.total != null);
  const before = rows.slice(rows.length - 2 * half, rows.length - half).filter((r) => r.total != null);
  const base = sumOf(before);
  if (!now.length || base <= 0 || Math.min(now.length, before.length) < 0.8 * Math.max(now.length, before.length)) return null;
  const pct = (sumOf(now) / now.length / (base / before.length) - 1) * 100;
  return { pct, text: `${half} hari terakhir vs ${half} hari sebelumnya` };
}

export function trendModel(series = [], comparison, days) {
  const known = series.some((s) => s.reported_outlets !== undefined);
  const explicit = known || series.some((s) => s.total === null);   // server sudah membedakan kosong dari Rp 0
  const value = (s) => (s.total == null || (!explicit && !s.total) ? null : s.total);
  let end = -1;                                                  // hari terakhir yang dihitung
  series.forEach((s, i) => { if (known ? s.complete : value(s) != null) end = i; });
  if (end < 0) series.forEach((s, i) => { if (value(s) != null) end = i; });

  const rows = series.map((s, i) => {
    const total = i <= end ? value(s) : null;
    const near = series.slice(Math.max(0, i - 2), i + 1).map(value).filter((v) => v != null);
    return {
      date: s.date,
      total,
      pending: i > end ? value(s) : null,
      trx: s.trx || 0,
      movingAvg: total == null ? null : Math.round(near.reduce((a, b) => a + b, 0) / near.length),
      avgTicket: s.trx > 0 && value(s) != null ? Math.round(s.total / s.trx) : 0,
      reported: s.reported_outlets,
      expected: s.expected_outlets,
      partial: known && s.complete === false && value(s) != null,
    };
  });
  // hari dilaporkan yang diapit hari kosong tidak punya garis → digambar sebagai titik
  rows.forEach((r, i) => { r.alone = r.total != null && rows[i - 1]?.total == null && rows[i + 1]?.total == null; });
  const counted = rows.filter((r) => r.total != null);
  let growth = null;
  if (comparison) {
    growth = comparison.delta_pct == null ? null : {
      pct: comparison.delta_pct,
      text: `vs ${days || "beberapa"} hari sebelumnya (${fmtDate(comparison.start, "DD MMM")} – ${fmtDate(comparison.end, "DD MMM")})`,
    };
  } else if (end >= 0) growth = halvesGrowth(rows.slice(0, end + 1));
  return {
    rows, growth, counted,
    mean: counted.length ? Math.round(sumOf(counted) / counted.length) : 0,
    last: counted[counted.length - 1] || null,
    pending: known ? rows.slice(end + 1) : [],
    noComparison: Boolean(comparison) && comparison.delta_pct == null,
  };
}

const reportedText = (r) => (r.reported ? `baru ${r.reported} dari ${r.expected} toko melapor` : "belum ada laporan");

export default function SalesTrendChart({ series = [], height = 180, comparison, days }) {
  const { rows, growth, counted, mean, last, pending, noComparison } = useMemo(
    () => trendModel(series, comparison, days), [series, comparison, days]);

  if (!series.length) {
    return (
      <div className="text-sm text-muted-foreground italic">Tidak ada data trend.</div>
    );
  }
  if (!counted.length) {
    return <div className="text-sm text-muted-foreground italic">Belum ada laporan penjualan pada rentang ini.</div>;
  }

  const up = growth && growth.pct >= 0;
  return (
    <div className="w-full" data-testid="sales-trend-chart">
      {/* Growth indicator badge */}
      {growth && (
        <div className="mb-2 flex items-center gap-2">
          <div
            className={cn(
              "inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium",
              up
                ? "bg-emerald-500/10 text-emerald-800 dark:text-emerald-400"
                : "bg-rose-500/10 text-rose-800 dark:text-rose-400"
            )}
            data-testid="sales-trend-growth"
          >
            {up ? <TrendingUp className="h-3 w-3" /> : <TrendingDown className="h-3 w-3" />}
            {`${up ? "+" : ""}${growth.pct.toFixed(1).replace(".", ",")}% ${growth.text}`}
          </div>
        </div>
      )}
      {noComparison && (
        <p className="mb-2 text-xs text-muted-foreground">
          Periode sebelumnya belum cukup laporan untuk dibandingkan.
        </p>
      )}

      {/* Recharts chart */}
      <div style={{ height }}>
        <ResponsiveContainer width="100%" height="100%">
          <ComposedChart data={rows} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
            <defs>
              <linearGradient id="areaTrendGrad" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="hsl(var(--aurora-1))" stopOpacity={0.45} />
                <stop offset="100%" stopColor="hsl(var(--aurora-1))" stopOpacity={0} />
              </linearGradient>
            </defs>
            <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" opacity={0.3} />
            <XAxis
              dataKey="date"
              tick={{ fontSize: 12 }}
              tickFormatter={(v) => fmtDate(v, "DD/MM")}
              interval="preserveStartEnd"
            />
            <YAxis
              tick={{ fontSize: 12 }}
              width={52}
              tickFormatter={(v) => {
                if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
                if (v >= 1_000) return `${(v / 1_000).toFixed(0)}K`;
                return v;
              }}
            />
            <Tooltip
              filterNull={false}
              content={({ active, payload }) => {
                if (!active || !payload?.length) return null;
                const data = payload[0].payload;
                const shown = data.total ?? data.pending;
                return (
                  <div className="bg-background border rounded-lg shadow-lg p-2.5 text-xs space-y-1">
                    <div className="font-semibold text-foreground">
                      {fmtDate(data.date, "DD MMM YYYY")}
                    </div>
                    {shown == null ? (
                      <div className="text-muted-foreground">Belum ada laporan</div>
                    ) : (
                      <>
                        <div className="flex items-center justify-between gap-4">
                          <span className="text-muted-foreground">Revenue:</span>
                          <span className="font-bold tabular-nums">{fmtRp(shown)}</span>
                        </div>
                        <div className="flex items-center justify-between gap-4">
                          <span className="text-muted-foreground">Trx:</span>
                          <span className="font-semibold tabular-nums">{fmtNumber(data.trx)}</span>
                        </div>
                        <div className="flex items-center justify-between gap-4">
                          <span className="text-muted-foreground">Avg Ticket:</span>
                          <span className="font-semibold tabular-nums">{fmtRp(data.avgTicket)}</span>
                        </div>
                        {data.movingAvg != null && (
                          <div className="flex items-center justify-between gap-4 pt-1 border-t border-border/50">
                            <span className="text-muted-foreground">Moving Avg:</span>
                            <span className="font-medium tabular-nums">{fmtRp(data.movingAvg)}</span>
                          </div>
                        )}
                        {data.partial && (
                          <div className="text-amber-800 dark:text-amber-400">Belum lengkap: {reportedText(data)}</div>
                        )}
                      </>
                    )}
                  </div>
                );
              }}
            />
            <Area
              type="monotone"
              dataKey="total"
              stroke="hsl(var(--aurora-1))"
              strokeWidth={2}
              fill="url(#areaTrendGrad)"
              connectNulls={false}
              dot={({ key, cx, cy, payload }) => (payload?.alone && cy != null
                ? <circle key={key} cx={cx} cy={cy} r={2.5} fill="hsl(var(--aurora-1))" /> : null)}
              animationDuration={600}
            />
            <Line
              type="monotone"
              dataKey="movingAvg"
              stroke="hsl(var(--aurora-4))"
              strokeWidth={1.5}
              strokeDasharray="4 4"
              dot={false}
              connectNulls={false}
              animationDuration={600}
            />
            {/* Hari sesudah hari lengkap terakhir yang baru sebagian melapor: titik kosong, tidak disambung ke garis */}
            <Line
              dataKey="pending"
              stroke="none"
              dot={{ r: 3, stroke: "hsl(var(--aurora-1))", strokeWidth: 1.5, fill: "hsl(var(--background))" }}
              isAnimationActive={false}
            />
          </ComposedChart>
        </ResponsiveContainer>
      </div>

      {/* Summary footer */}
      <div className="flex justify-between gap-2 text-xs text-muted-foreground mt-2 pt-2 border-t border-border/50">
        <span>{fmtDate(series[0].date, "DD MMM")}</span>
        <span>
          Avg: <span className="text-foreground font-medium">{fmtRp(mean)}</span>
        </span>
        <span>
          {fmtDate(last.date, "DD MMM")} ·{" "}
          <span className="text-foreground font-medium">
            {fmtRp(last.total)}
          </span>
        </span>
      </div>
      {pending.length > 0 && (
        <p className="mt-1 text-xs text-muted-foreground" data-testid="sales-trend-pending">
          Belum dihitung: {pending.length > 3 ? `${pending.length} hari sejak ${fmtDate(pending[0].date, "DD MMM")} (laporan toko belum lengkap)`
            : pending.map((r) => `${fmtDate(r.date, "DD MMM")} ${reportedText(r)}`).join("; ")}.
        </p>
      )}
    </div>
  );
}
