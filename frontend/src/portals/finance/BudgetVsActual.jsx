/** Budget vs Actual — v0.3.5 Enhanced (Multi-scope) */
import { useState, useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { Target, TrendingUp, TrendingDown, Settings2, RefreshCw, Scale } from "lucide-react";
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import DataTable from "@/components/shared/DataTable";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import EmptyState from "@/components/shared/EmptyState";
import api from "@/lib/api";
import { toast } from "sonner";
import { formatCurrency, periodJakarta } from "@/lib/format";
import useOutletScope from "@/hooks/useOutletScope";
import { useScope } from "@/contexts/ScopeContext";
import { StoreFilter } from "@/components/shared/ScopeControls";
import SegmentedFilter from "@/components/shared/SegmentedFilter";

export default function BudgetVsActual({ embedded = false, onSwitchTab }) {
  const navigate = useNavigate();
  const [period, setPeriod] = useState(periodJakarta());
  const [level, setLevel] = useState("both");
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  // Level budget (Group / Brand / Toko) diturunkan dari konteks TopNav + filter Toko lokal (DESIGN_SYSTEM §10.7).
  const { outletId, setOutletId, storeFilter } = useOutletScope();
  const { scope: ctx, isFullAccess, contextOutlets } = useScope();
  // Tampilkan "Per toko": budget masing-masing toko vs realisasinya (DESIGN_SYSTEM §10.7).
  const [view, setView] = useState("total");
  const canPerStore = !outletId && contextOutlets.length > 1;
  const perStore = canPerStore && view === "outlet";
  const scope = outletId || ctx.level === "outlet" ? "outlet" : ctx.level === "brand" ? "brand" : "group";
  const needsPick = scope === "group" && !isFullAccess; // "Semua toko saya" lintas brand: tidak ada budget Group

  const loadData = async () => {
    setLoading(true);
    try {
      const params = { period, scope, level };
      if (scope === "outlet") params.outlet_id = outletId || ctx.outletId;
      if (scope === "brand") params.brand_id = ctx.brandId;
      const res = await api.get("/budget/vs-actual", { params });
      if (res.data.success) setData(res.data.data);
    } catch { toast.error("Gagal memuat data budget"); }
    finally { setLoading(false); }
  };

  // eslint-disable-next-line react-hooks/exhaustive-deps -- pemicu = period/scope/outletId/level; konteks brand & needsPick dibaca saat itu
  useEffect(() => { if (!needsPick) loadData(); }, [period, scope, outletId, level]);

  const getVarianceColor = (pct, category) => {
    if (pct === null || pct === undefined) return "text-muted-foreground";
    // Pendapatan & laba: di bawah budget = buruk
    if (["REV", "GROSS", "EBITDA", "NET"].includes(category)) return pct < -5 ? "text-red-700 dark:text-red-400" : pct > 5 ? "text-green-700 dark:text-green-400" : "text-muted-foreground";
    // For expenses, positive variance is bad (over-budget)
    return pct > 10 ? "text-red-700 dark:text-red-400" : pct < -10 ? "text-green-700 dark:text-green-400" : "text-muted-foreground";
  };

  const hasBudgets = data && (data.category_rollup?.length > 0 || data.coa_level?.some(r => r.budget > 0));

  // Di dalam hub → pindah tab; standalone → buka hub pada tab Budget management.
  const goManage = () => (onSwitchTab ? onSwitchTab("manage") : navigate("/finance/budget-hub?tab=manage"));

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="budget-vs-actual">
      <PageHeader
        icon={Target}
        title="Budget vs Actual"
        subtitle="Perbandingan budget vs realisasi per periode"
        className="mb-0 md:mb-0"
        actions={(
          <Button variant="outline" onClick={goManage} data-testid="manage-budgets-btn">
            <Settings2 /> Kelola Budget
          </Button>
        )}
      />

      {/* Filter tingkat halaman = baris polos tanpa kartu (DESIGN_SYSTEM §10.3). */}
      <div className="flex flex-wrap gap-3 items-end" data-testid="bva-filters">
        <div className="space-y-1 min-w-[160px]" data-testid="scope-select">
          <Label htmlFor="bva-period">Periode</Label>
          <Input id="bva-period" type="month" value={period} onChange={e => setPeriod(e.target.value)}
            data-testid="period-input" />
        </div>

        <StoreFilter filter={storeFilter} testId="outlet-select" labelClassName="" className="space-y-1 [&>button]:mt-0" />

        <div className="space-y-1 min-w-[180px]">
          <Label htmlFor="bva-level">Level</Label>
          <Select value={level} onValueChange={setLevel}>
            <SelectTrigger id="bva-level" data-testid="level-select">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="both">COA + Kategori</SelectItem>
              <SelectItem value="coa">COA saja</SelectItem>
              <SelectItem value="category">Kategori saja</SelectItem>
            </SelectContent>
          </Select>
        </div>

        {canPerStore && (
          <div className="space-y-1">
            <Label id="bva-view-label">Tampilkan</Label>
            <SegmentedFilter value={perStore ? "outlet" : "total"} onChange={setView} ariaLabel="Tampilkan" testId="bva-view"
              options={[{ value: "total", label: "Total" }, { value: "outlet", label: "Per toko", testId: "bva-view-outlet" }]} />
          </div>
        )}

        <div className="flex items-end ml-auto">
          <Button variant="outline" onClick={loadData} disabled={loading || needsPick} data-testid="load-data-btn">
            <RefreshCw className={loading ? "animate-spin" : undefined} />
            {loading ? "Memuat…" : "Muat ulang"}
          </Button>
        </div>
      </div>

      {perStore && (
        <BvaPerStore period={period} brandId={ctx.level === "brand" ? ctx.brandId : null}
          storeIds={contextOutlets.map(o => o.id)} onPick={(id) => { setOutletId(id); setView("total"); }} />
      )}

      {!perStore && needsPick && (
        <EmptyState
          icon={Target}
          title="Pilih brand atau toko"
          description="Budget vs Actual dihitung per Group, brand, atau toko. Pilih brand atau toko di bagian atas layar."
          testId="bva-needs-scope"
        />
      )}

      {!perStore && data?.budget_from === "outlets" && (
        <p className="text-sm text-muted-foreground" data-testid="bva-budget-from">
          {scope === "group" ? "Belum ada budget tingkat Group" : "Belum ada budget tingkat brand"} untuk periode ini, jadi
          budget di bawah adalah jumlah budget {data.budget_count} toko yang sudah disetujui.
        </p>
      )}

      {!perStore && !needsPick && data && !hasBudgets && (
        <Card className="border-dashed">
          <CardContent className="p-0">
            <EmptyState
              icon={Target}
              title={`Belum ada budget untuk periode ${period}`}
              description="Buat budget per COA terlebih dahulu agar realisasi dapat dibandingkan."
              action={<Button variant="outline" size="sm" onClick={goManage} data-testid="bva-create-budget-btn">Buat Budget</Button>}
            />
          </CardContent>
        </Card>
      )}

      {!perStore && !needsPick && data && hasBudgets && (
        <>
          {/* Ringkasan halaman: satu strip KPI di atas, tanpa judul (§10.2). */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3" data-testid="bva-totals">
            {SUMMARY_CARDS.map(({ key, label, icon, color }) => (
              <SummaryCard key={key} label={label} icon={icon} color={color} s={data.summary[key]} testId={`bva-total-${key}`} />
            ))}
          </div>

          {/* Ringkasan per kategori + P&L = satu tabel (data sejenis yang dibandingkan), bukan 8 kartu KPI
              dalam dua grid berbeda dengan judul di luar kartu (DESIGN_SYSTEM §10.2–10.3, §10.6). */}
          {(level === "both" || level === "category") && (data.category_rollup || []).length > 0 && (
            <Card data-testid="category-summary">
              <CardHeader>
                <CardTitle>Ringkasan per kategori</CardTitle>
                <CardDescription>Budget vs actual per kategori, lalu turunan P&amp;L (Gross Profit, EBITDA, Net Income).</CardDescription>
              </CardHeader>
              <CardContent className="p-0">
                <DataTable
                  rows={[...(data.category_rollup || []).filter(c => !c.derived), ...(data.category_rollup || []).filter(c => c.derived)]}
                  keyField="category"
                  rowTestIdPrefix="bva-cat"
                  rowClassName={(r) => (r.derived ? "bg-muted/40 font-semibold" : undefined)}
                  columns={[
                    { key: "name", label: "Kategori", primary: true,
                      render: (r) => (
                        <span className="flex items-center gap-2" data-testid={`${r.derived ? "bva-derived" : "bva-cat"}-${String(r.category).toLowerCase()}`}>
                          {r.name || r.category}
                          {r.derived && <Badge variant="outline" className="text-xs">P&amp;L</Badge>}
                        </span>
                      ) },
                    { key: "budget", label: "Budget", numeric: true, render: (r) => formatCurrency(r.budget) },
                    { key: "actual", label: "Actual", numeric: true, render: (r) => formatCurrency(r.actual) },
                    { key: "variance", label: "Variance", numeric: true,
                      render: (r) => <span className={getVarianceColor(r.variance_pct, r.category)}>{formatCurrency(r.variance ?? (r.actual - r.budget))}</span> },
                    { key: "variance_pct", label: "Var %", numeric: true,
                      render: (r) => (
                        <span className={getVarianceColor(r.variance_pct, r.category)}>
                          {r.variance_pct != null ? `${r.variance_pct > 0 ? "+" : ""}${Number(r.variance_pct).toFixed(1)}%` : "—"}
                        </span>
                      ) },
                  ]}
                />
              </CardContent>
            </Card>
          )}

          {/* COA Detail */}
          {(level === "both" || level === "coa") && (data.coa_level || []).length > 0 && (
            <Card data-testid="coa-detail-card">
              <CardHeader>
                <CardTitle>Detail per COA</CardTitle>
                <CardDescription>Perbandingan detail per akun</CardDescription>
              </CardHeader>
              <CardContent className="p-0">
              <DataTable
                rows={data.coa_level || []}
                keyField="coa_id"
                rowTestIdPrefix="coa-row"
                empty={<div className="py-8 text-center text-sm text-muted-foreground">Tidak ada data COA</div>}
                columns={[
                  { key: "coa_code", label: "COA", sortable: true, primary: true,
                    render: (row) => (
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="font-medium tabular-nums">{row.coa_code}</span>
                        <span className="text-xs text-muted-foreground">{row.coa_name}</span>
                        <Badge variant="outline" className="text-xs">{row.category}</Badge>
                      </div>
                    ) },
                  { key: "budget", label: "Budget", numeric: true, sortable: true,
                    render: (row) => <span className="text-sm">{formatCurrency(row.budget)}</span> },
                  { key: "actual", label: "Actual", numeric: true, sortable: true,
                    render: (row) => <span className="text-sm font-semibold">{formatCurrency(row.actual)}</span> },
                  { key: "variance", label: "Variance", numeric: true, sortable: true,
                    render: (row) => <span className={`text-sm ${getVarianceColor(row.variance_pct, row.category)}`}>{formatCurrency(row.variance)}</span> },
                  { key: "variance_pct", label: "Var %", numeric: true, sortable: true,
                    render: (row) => (
                      <span className={`text-sm ${getVarianceColor(row.variance_pct, row.category)}`}>
                        {row.variance_pct !== null ? `${row.variance_pct > 0 ? "+" : ""}${(row.variance_pct || 0).toFixed(1)}%` : "-"}
                      </span>
                    ) },
                ]}
              />
              </CardContent>
            </Card>
          )}

        </>
      )}
    </div>
  );
}


// Pendapatan, biaya, dan laba tampil terpisah: menjumlahkannya jadi satu tidak punya arti (M-024).
const SUMMARY_CARDS = [
  { key: "revenue", label: "Pendapatan", icon: TrendingUp, color: "aurora-4" },
  { key: "expense", label: "Biaya", icon: TrendingDown, color: "aurora-6" },
  { key: "net", label: "Laba bersih", icon: Scale, color: "aurora-2" },
];

const signed = (v) => `${v > 0 ? "+" : ""}${formatCurrency(v)}`;

function SummaryCard({ label, icon, color, s, testId }) {
  return (
    <CompactStatCard label={label} icon={icon} color={color} testId={testId}
      value={formatCurrency(s.actual)}
      tone={s.variance === 0 ? "default" : s.flag === "good" ? "success" : "danger"}
      sub={`Budget ${formatCurrency(s.budget)} · Variance ${signed(s.variance)}`} />
  );
}

/** Budget vs Actual per toko dalam konteks; klik baris = lihat toko itu (filter Toko lokal). */
function BvaPerStore({ period, brandId, storeIds, onPick }) {
  const [rows, setRows] = useState(null);
  useEffect(() => {
    let off = false;
    setRows(null);
    api.get("/budget/vs-actual-multi-outlet", { params: { period, ...(brandId ? { brand_id: brandId } : {}) } })
      .then((r) => { if (!off) setRows((r.data?.data?.outlets || []).filter((o) => storeIds.includes(o.outlet_id))); })
      .catch(() => { if (!off) { setRows([]); toast.error("Gagal memuat budget per toko"); } });
    return () => { off = true; };
  // eslint-disable-next-line react-hooks/exhaustive-deps -- kunci isi array storeIds (identitas berubah tiap render induk)
  }, [period, brandId, storeIds.join(",")]);
  if (rows === null) return <div className="skeleton h-40 w-full rounded-lg" aria-hidden />;
  const sum = (key, field) => rows.reduce((t, r) => t + (r.summary[key][field] || 0), 0);
  const cell = (key, field) => ({
    key: `${key}_${field}`, numeric: true, sortable: true, sortAccessor: (r) => r.summary[key][field],
    label: `${SUMMARY_CARDS.find((c) => c.key === key).label} (${field === "budget" ? "Budget" : "Actual"})`,
    render: (r) => {
      if (field === "budget") return r.has_budget ? formatCurrency(r.summary[key].budget) : "—";
      const s = r.summary[key];
      const tone = !r.has_budget || s.variance === 0 ? undefined
        : s.flag === "good" ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400";
      return <span className={tone}>{formatCurrency(s.actual)}</span>;
    },
  });
  const cells = SUMMARY_CARDS.flatMap(({ key }) => [[key, "budget"], [key, "actual"]]);
  return (
    <Card data-testid="bva-per-store">
      <CardHeader className="p-4 pb-2">
        <CardTitle>Budget vs actual per toko</CardTitle>
        <CardDescription>Budget masing-masing toko pada periode {period}. Klik baris untuk melihat rincian toko itu.</CardDescription>
      </CardHeader>
      <CardContent className="p-0">
        <DataTable
          rows={rows}
          keyField="outlet_id"
          rowTestIdPrefix="bva-store-row"
          onRowClick={(r) => onPick(r.outlet_id)}
          columns={[
            { key: "outlet_name", label: "Toko", primary: true, sortable: true,
              render: (r) => (
                <div>
                  <div className="font-medium">{r.outlet_name}</div>
                  {!r.has_budget && <div className="text-xs text-muted-foreground">Belum ada budget</div>}
                </div>
              ) },
            ...cells.map(([key, field]) => cell(key, field)),
          ]}
          footer={(
            <tr className="bg-muted/40 font-semibold border-t-2 border-border">
              <td className="px-4 py-2.5">Total</td>
              {cells.map(([key, field]) => (
                <td key={`${key}-${field}`} className="px-4 py-2.5 text-right tabular-nums">{formatCurrency(sum(key, field))}</td>
              ))}
            </tr>
          )}
        />
      </CardContent>
    </Card>
  );
}
