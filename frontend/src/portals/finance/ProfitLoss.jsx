/** Profit & Loss report with prev-period compare.
 *
 * Bug fix 2026-05-26: Defensive against backend schema variations.
 * Backend returns: { period, revenue:{rows,total,prev_total}, expense:{...},
 *                   cogs?, net_income, net_income_prev,
 *                   compare:{label, partial, comparable, note, current:{...}, previous:{...}} }
 * Older frontend expected: { totals:{revenue,gross_profit,...}, sections:{...},
 *                            compare:{...} }
 * We now normalize whichever shape we receive into the same internal model
 * so the component renders without crashing.
 */
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Download } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import LoadingState from "@/components/shared/LoadingState";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import KpiCard from "@/components/shared/KpiCard";
import OpnameNote from "@/components/shared/OpnameNote";
import { fmtRp, todayJakartaISO, fmtPct } from "@/lib/format";
import { downloadCsv } from "@/lib/csv";
import { toast } from "sonner";
import useOutletScope from "@/hooks/useOutletScope";
import { ScopeNote, StoreFilter } from "@/components/shared/ScopeControls";
import SegmentedFilter from "@/components/shared/SegmentedFilter";
import { useScope, useScopeTag, withScopeTag } from "@/contexts/ScopeContext";
import PlBreakdown from "./PlBreakdown";
import PageHeader from "@/components/shared/PageHeader";

const LABEL = "text-xs font-medium text-muted-foreground";

/** Δ% vs periode sebelumnya (null bila tidak ada pembanding). */
function deltaPct(value, compare) {
  if (compare == null || compare === 0) return null;
  return (((value || 0) - compare) / Math.abs(compare)) * 100;
}

/** Bulatkan ke sen: pengurangan float menyisakan ekor seperti 1657034314.1100001 (ikut ke CSV). */
const toSen = (n) => Math.round((n || 0) * 100) / 100;

const NEEDS_COGS = new Set(["cogs", "gross_profit", "net_income"]);
const SECTION_LABELS = { revenue: "Revenue", cogs: "Cost of Goods Sold (COGS)", expense: "Operating Expenses" };

/**
 * Normalize either shape of P&L API response into a uniform internal model:
 *   {
 *     totals: { revenue, cogs, expense, gross_profit, net_income, gross_margin_pct, net_margin_pct },
 *     sections: { revenue: [...], cogs: [...], expense: [...] },
 *     compare:  { revenue, cogs, expense, gross_profit, net_income },   // sisi pembanding
 *     base:     { …sama… },   // periode ini dalam rentang hari yang sama dengan pembanding (dasar Δ%)
 *     compareInfo: { label, partial, comparable, note, cogsNote },   // cogsNote = HPP salah satu sisi belum ada
 *   }
 */
function normalizeData(raw) {
  if (!raw) return null;
  // Already in the legacy shape (with `totals` + `sections`)?
  if (raw.totals && raw.sections) {
    return {
      totals: {
        revenue: raw.totals.revenue || 0,
        cogs: raw.totals.cogs || 0,
        expense: raw.totals.expense || 0,
        gross_profit: raw.totals.gross_profit ?? ((raw.totals.revenue || 0) - (raw.totals.cogs || 0)),
        net_income: raw.totals.net_income ?? ((raw.totals.revenue || 0) - (raw.totals.cogs || 0) - (raw.totals.expense || 0)),
        gross_margin_pct: raw.totals.gross_margin_pct ?? 0,
        net_margin_pct: raw.totals.net_margin_pct ?? 0,
      },
      sections: {
        revenue: raw.sections.revenue || [],
        cogs: raw.sections.cogs || [],
        expense: raw.sections.expense || [],
      },
      compare: raw.compare || {},
      base: raw.totals,
      compareInfo: { comparable: true },
    };
  }

  // New / actual shape from /api/finance/profit-loss
  const revenueTotal = raw.revenue?.total || 0;
  const cogsTotal = raw.cogs?.total || 0;
  const expenseTotal = raw.expense?.total || 0;
  const grossProfit = toSen(revenueTotal - cogsTotal);
  const netIncome = raw.net_income ?? toSen(grossProfit - expenseTotal);
  const cmp = raw.compare || {};

  return {
    totals: {
      revenue: revenueTotal,
      cogs: cogsTotal,
      expense: expenseTotal,
      gross_profit: grossProfit,
      net_income: netIncome,
      gross_margin_pct: revenueTotal > 0 ? Math.round((grossProfit / revenueTotal) * 100) : 0,
      net_margin_pct: revenueTotal > 0 ? Math.round((netIncome / revenueTotal) * 100) : 0,
    },
    sections: {
      revenue: raw.revenue?.rows || [],
      cogs: raw.cogs?.rows || [],
      expense: raw.expense?.rows || [],
    },
    // M-023: bulan berjalan dibandingkan dengan rentang hari yang sama; persentase memakai kedua sisi rentang itu,
    // bukan total bulan yang bisa sudah memuat jurnal akhir bulan (mis. payroll).
    compare: cmp.previous || {},
    base: cmp.current || {},
    opname: raw.opname || null,      // M-030: toko yang belum opname → laba belum final
    compareInfo: { label: cmp.label, partial: !!cmp.partial, comparable: !!cmp.comparable, note: cmp.note, cogsNote: cmp.cogs_note || null },
  };
}

export default function ProfitLoss() {
  const [query] = useSearchParams();      // dari Overview: bulan yang sedang dilihat ikut terbawa
  const [period, setPeriod] = useState(() => (/^\d{4}-\d{2}$/.test(query.get("period") || "") ? query.get("period") : todayJakartaISO().slice(0, 7)));
  const { outletId, params: scopeParams, storeFilter, belowGroup } = useOutletScope();
  const fileTag = useScopeTag(outletId); // nama file ekspor membawa konteks
  // Kolom pembanding (DESIGN_SYSTEM §10.7): Per brand bila konteks memuat > 1 brand, Per toko bila > 1 toko.
  const { contextOutlets } = useScope();
  const [view, setView] = useState("total");
  const viewOptions = [
    { value: "total", label: "Total", testId: "pl-view-total" },
    ...(new Set(contextOutlets.map(o => o.brand_id)).size > 1 ? [{ value: "brand", label: "Per brand", testId: "pl-view-brand" }] : []),
    ...(contextOutlets.length > 1 ? [{ value: "outlet", label: "Per toko", testId: "pl-view-outlet" }] : []),
  ];
  const effectiveView = outletId || !viewOptions.some(o => o.value === view) ? "total" : view;
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);

  async function load() {
    setLoading(true);
    try {
      const params = { period, compare_prev: true, ...scopeParams };
      const res = await api.get("/finance/profit-loss", { params });
      setData(normalizeData(unwrap(res)));
    } catch (e) {
      toast.error("Gagal memuat Profit & Loss");
      setData(null);
    } finally { setLoading(false); }
  }
  // eslint-disable-next-line react-hooks/exhaustive-deps -- scopeParams objek baru tiap render; outletId = pemicu
  useEffect(() => { load(); }, [period, outletId]);

  function exportCsv() {
    if (!data) return;
    const rows = ["revenue", "cogs", "expense"].flatMap(sec =>
      (data.sections[sec] || []).map(r => [sec, r.code, r.name, toSen(r.amount)]));
    downloadCsv(withScopeTag(`PL-${period}.csv`, fileTag), ["Section", "Code", "Name", "Amount"], [
      ...rows, ["", "", "Gross Profit", data.totals.gross_profit], ["", "", "Net Income", data.totals.net_income],
      ...(data.opname?.final === false ? [["", "", `${data.opname.badge}. ${data.opname.note}`, ""]] : [])]);
  }

  const hasAnyData = data && (
    (data.sections.revenue?.length || 0) +
    (data.sections.cogs?.length || 0) +
    (data.sections.expense?.length || 0)
  ) > 0;

  return (
    <div data-testid="profit-loss-page" className="space-y-3 lg:space-y-4">
      {/* Di dalam hub Reports: subtitle & aksi layar mengisi header hub (DESIGN_SYSTEM §10.1) */}
      <PageHeader title="Profit & Loss" subtitle="Laba rugi periode terpilih, dengan pembanding bulan lalu dan kolom per brand / per toko." actions={<Button onClick={exportCsv} variant="outline" disabled={!data} data-testid="pl-export"><Download /> Ekspor CSV</Button>} />
      <div data-testid="pl-filter-card" className="flex flex-wrap gap-3 items-end">
        <div className="min-w-[140px]">
          <Label htmlFor="pl-period" className={LABEL}>Periode</Label>
          <Input id="pl-period" type="month" value={period} onChange={e => setPeriod(e.target.value)}
            className="glass-input mt-1 h-9" data-testid="pl-period" />
        </div>
        <StoreFilter filter={storeFilter} testId="pl-outlet" />
        {!outletId && viewOptions.length > 1 && (
          <div>
            <div className={LABEL} id="pl-view-label">Tampilkan</div>
            <div className="mt-1">
              <SegmentedFilter value={effectiveView} onChange={setView} options={viewOptions} ariaLabel="Tampilkan" testId="pl-view" />
            </div>
          </div>
        )}
      </div>

      <ScopeNote show={belowGroup} />

      {loading && <LoadingState rows={6} />}

      {!loading && data && (
        <>
          <div data-testid="pl-summary-cards" className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <PlKpi label="Revenue" field="revenue" data={data} testId="pl-kpi-revenue" />
            <PlKpi label="Gross Profit" field="gross_profit" data={data}
              hint={data.opname?.final === false ? data.opname.badge : `Margin ${fmtPct(data.totals.gross_margin_pct, 2)}`} testId="pl-kpi-gross-profit" />
            <PlKpi label="Operating Expense" field="expense" data={data} invertDelta testId="pl-kpi-expense" />
            <PlKpi label="Net Income" field="net_income" data={data}
              hint={data.opname?.final === false ? data.opname.badge : `Margin ${fmtPct(data.totals.net_margin_pct, 2)}`} testId="pl-kpi-net-income" />
          </div>
          <OpnameNote opname={data.opname} />
          {(data.compareInfo.partial || data.compareInfo.note) && (
            <p className="text-xs text-muted-foreground" data-testid="pl-compare-note">
              {data.compareInfo.note
                || `Bulan ini masih berjalan, jadi persentase naik/turun membandingkan rentang hari yang sama: ${data.compareInfo.label}.`}
            </p>
          )}
          {data.compareInfo.cogsNote && (
            <p className="text-xs text-muted-foreground" data-testid="pl-cogs-note">{data.compareInfo.cogsNote}</p>
          )}

          {effectiveView !== "total" ? (
            <PlBreakdown period={period} by={effectiveView} params={scopeParams} />
          ) : !hasAnyData ? (
            <EmptyState
              title="Belum ada data P&L untuk periode ini"
              description="Validasi sales atau jurnal pada periode ini belum diposting. Coba periode lain atau cek Daily Sales."
            />
          ) : (
            ["revenue", "cogs", "expense"].map(sec => {
              const items = data.sections[sec] || [];
              const total = items.reduce((s, r) => s + (r.amount || 0), 0);
              if (items.length === 0 && sec === "cogs") return null; // hide empty cogs entirely
              return (
                <div key={sec} data-testid={`pl-section-${sec}`} className="glass-card p-4">
                  <div className="flex items-center justify-between mb-3">
                    <h3 className="text-sm md:text-base font-semibold">{SECTION_LABELS[sec]}</h3>
                    <span className="font-semibold tabular-nums">{fmtRp(total)}</span>
                  </div>
                  {items.length === 0 ? (
                    <div className="text-sm text-muted-foreground italic">—</div>
                  ) : (
                    <DataTable
                      rows={items}
                      keyField="code"
                      rowTestIdPrefix={`pl-${sec}-row`}
                      empty={<div className="text-sm text-muted-foreground italic px-1 py-2">—</div>}
                      columns={[
                        { key: "code", label: "Kode", primary: true,
                          render: (r) => <span className="text-xs font-medium tabular-nums text-muted-foreground">{r.code}</span> },
                        { key: "name", label: "Akun",
                          render: (r) => (
                            <Link to={`/finance/journals?period=${period}${r.coa_id ? `&coa_id=${r.coa_id}` : ""}`}
                              className="hover:text-foreground hover:underline" data-testid={`pl-coa-${r.code}`}>
                              {r.name}
                            </Link>
                          ) },
                        { key: "amount", label: "Jumlah", numeric: true, sortable: true,
                          render: (r) => fmtRp(r.amount || 0) },
                      ]}
                    />
                  )}
                </div>
              );
            })
          )}

          {effectiveView === "total" && <div data-testid="pl-totals-card" className="glass-card p-4 grid grid-cols-1 md:grid-cols-2 gap-3 lg:gap-4 text-sm">
            <div className="flex justify-between font-semibold">
              <span>Gross Profit</span>
              <span className="tabular-nums">{fmtRp(data.totals.gross_profit)}</span>
            </div>
            <div className="flex justify-between text-base font-semibold">
              <span>Net Income</span>
              <span className="tabular-nums">{fmtRp(data.totals.net_income)}</span>
            </div>
          </div>}
        </>
      )}
    </div>
  );
}

/** KPI P&L dengan delta vs periode lalu → shared KpiCard (bukan tile lokal). Label delta menyebut rentangnya. */
function PlKpi({ label, field, data, hint, testId, invertDelta }) {
  const info = data.compareInfo;
  const usable = info.comparable && !(info.cogsNote && NEEDS_COGS.has(field));
  const d = usable ? deltaPct(data.base?.[field], data.compare?.[field]) : null;
  const range = info.label || "vs bulan lalu";
  const deltaLabel = d != null ? (hint ? `${range} · ${hint}` : range) : hint;
  return <KpiCard label={label} value={fmtRp(data.totals[field] || 0)} delta={d} deltaLabel={deltaLabel} invertDelta={invertDelta} testId={testId} />;
}
