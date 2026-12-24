/** Stock Balance — list aggregated per item per outlet.
 *  Phase 9C: List ↔ Matrix view toggle.
 */
import { useEffect, useMemo, useState, useCallback } from "react";
import { Link } from "react-router-dom";
import { Search, List as ListIcon, Layers, Boxes, FileSpreadsheet } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { REPORT_CENTER_PERMS } from "@/lib/portals";
import { Button } from "@/components/ui/button";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import PageHeader from "@/components/shared/PageHeader";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import SimpleSelect from "@/components/shared/SimpleSelect";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import { fmtRp, fmtDate, fmtQty } from "@/lib/format";
import { toast } from "sonner";
import StockBalanceMatrix from "./StockBalanceMatrix";
import useOutletScope from "@/hooks/useOutletScope";
import { useDebounce } from "@/hooks/useDebounce";
import { InlineHelp } from "@/components/shared/InlineHelp";
import ListToolbar from "@/components/shared/ListToolbar";
import { movementLabel, movementRef } from "./movementLabels";

function readView() {
  try { return localStorage.getItem("inv-bal-view") === "matrix" ? "matrix" : "list"; } catch { return "list"; }
}

export default function StockBalance() {
  const { user } = useAuth();
  const [view, setView] = useState(readView);
  useEffect(() => { try { localStorage.setItem("inv-bal-view", view); } catch { /* storage diblokir */ } }, [view]);
  // Ekspor Excel ada di Report Center (/reports/stock-balance) — halaman ini on-screen.
  const canExport = permitted(user, REPORT_CENTER_PERMS);

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="stock-balance-page">
      <PageHeader
        icon={Boxes}
        title="Stock Balance"
        subtitle="Posisi stok real-time per item × outlet."
        className="mb-0 md:mb-0"
        actions={canExport ? (
          <Button asChild variant="outline" data-testid="bal-export-link">
            <Link to="/reports/stock-balance"><FileSpreadsheet /> Ekspor Excel</Link>
          </Button>
        ) : null}
      />

      <div className="flex items-center gap-3 flex-wrap">
        <Tabs value={view} onValueChange={setView}>
          <TabsList data-testid="bal-view-toggle" aria-label="Tampilan stock balance">
            <TabsTrigger value="list" data-testid="bal-view-list"><ListIcon /> List</TabsTrigger>
            <TabsTrigger value="matrix" data-testid="bal-view-matrix"><Layers /> Matrix</TabsTrigger>
          </TabsList>
        </Tabs>
        <span className="text-xs text-muted-foreground inline-flex items-center gap-1.5">
          {view === "matrix" ? "Pivot item × outlet dengan heatmap par level" : "Daftar per item × outlet"}
          <InlineHelp id="stock-balance-view" size="xs" placement="right" />
        </span>
      </div>

      {view === "matrix" ? <StockBalanceMatrix /> : <StockBalanceList />}
    </div>
  );
}

function StockBalanceList() {
  const { outletId, setOutletId, scopedOutlets, allOutlets, allLabel } = useOutletScope();
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState("");
  const search = useDebounce(q.trim(), 350);
  const [page, setPage] = useState(1);
  const [meta, setMeta] = useState({ total: 0, per_page: 100 });

  const outletMap = useMemo(
    () => Object.fromEntries(allOutlets.map(o => [o.id, o])),
    [allOutlets],
  );

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const params = { page, per_page: 100 };
      if (outletId) params.outlet_id = outletId;
      if (search) params.search = search;
      const res = await api.get("/inventory/balance", { params });
      setRows(unwrap(res) || []);
      setMeta(res.data?.meta || {});
    } catch (e) {
      toast.error("Gagal memuat stock balance");
    } finally { setLoading(false); }
  }, [page, outletId, search]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { setPage(1); }, [search]);

  const perPage = meta.per_page || 100;
  const totalPages = Math.max(1, Math.ceil((meta.total || 0) / perPage));

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="stock-balance-list">
      <div className="glass-card overflow-hidden" data-testid="bal-table-card">
        {/* Filter menempel pada tabel yang difilternya (DESIGN_SYSTEM §10.3). */}
        <ListToolbar testId="bal-filters" className="items-end">
          {scopedOutlets.length > 1 && (
            <div className="min-w-[200px]">
              <Label className="text-xs md:text-sm font-medium">Toko</Label>
              <SimpleSelect
              ariaLabel="Toko"
              value={outletId}
              onValueChange={v => { setOutletId(v); setPage(1); }}
              options={[{ value: "", label: allLabel }, ...scopedOutlets.map(o => ({ value: o.id, label: o.name }))]}
              placeholder={allLabel}
              className="glass-input rounded-lg w-full px-3 h-9 text-sm mt-1"
              testId="inv-bal-outlet"
            />
            </div>
          )}
          <div className="flex-1 min-w-[200px]">
            <Label htmlFor="inv-bal-search-input" className="text-xs md:text-sm font-medium">Cari item</Label>
            <div className="relative mt-1">
              <Search className="h-4 w-4 absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <Input id="inv-bal-search-input" value={q} onChange={e => setQ(e.target.value)} placeholder="Cari nama item…" className="glass-input pl-9" data-testid="inv-bal-search" />
            </div>
          </div>
        </ListToolbar>
        <DataTable
          columns={[
            { key: "item_name", label: "Item", primary: true, sortable: true, sortAccessor: r => r.item_name || r.item_id || "",
              render: r => <span className="font-medium">{r.item_name || r.item_id}</span> },
            { key: "outlet", label: "Outlet", render: r => outletMap[r.outlet_id]?.name || r.outlet_id },
            { key: "qty", label: "Qty", help: <InlineHelp id="stock-negative" size="xs" placement="top" />,
              numeric: true, sortable: true, sortAccessor: r => r.qty || 0,
              render: r => <span className={cnQty(r.qty)}>{fmtQty(r.qty)}</span> },
            { key: "unit", label: "Unit", render: r => <span className="text-muted-foreground">{r.unit || "—"}</span> },
            { key: "last_unit_cost", label: "Cost Terakhir", numeric: true, sortable: true, sortAccessor: r => r.last_unit_cost || 0,
              render: r => fmtRp(r.last_unit_cost || 0) },
            { key: "total_value", label: "Nilai Total", help: <InlineHelp id="moving-avg" size="xs" placement="top-end" />,
              numeric: true, sortable: true, sortAccessor: r => r.total_value || 0,
              render: r => fmtRp(r.total_value || 0) },
            { key: "last_movement_at", label: "Mutasi Terakhir", render: r => <span className="text-xs text-muted-foreground">{r.last_movement_at || "—"}</span> },
          ]}
          rows={rows.map(r => ({ ...r, _key: `${r.item_id}-${r.outlet_id}` }))}
          keyField="_key"
          loading={loading}
          rowTestIdPrefix="bal-row"
          defaultSort={{ key: "total_value", dir: "desc" }}
          renderExpanded={(r) => <StockMovesDrilldown r={r} />}
          empty={<EmptyState title={q ? "Tidak ada item yang cocok" : "Belum ada stok"} description={q ? "Coba kata kunci lain atau ganti outlet." : "Posting GR atau adjustment untuk menambah stok."} />}
        />
        {/* Sebelumnya tidak ada pager: hanya 100 baris pertama yang bisa dilihat. */}
        {totalPages > 1 && (
          <div className="px-4 py-3 border-t border-border/50 flex items-center justify-between gap-2 text-xs text-muted-foreground" data-testid="bal-pagination">
            <span>Total: {meta.total}</span>
            <div className="flex items-center gap-2">
              <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(p => p - 1)} data-testid="bal-prev">Sebelumnya</Button>
              <span className="tabular-nums">{page}/{totalPages}</span>
              <Button variant="outline" size="sm" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)} data-testid="bal-next">Berikutnya</Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function cnQty(qty) {
  return `tabular-nums font-semibold ${qty < 0 ? "text-red-700 dark:text-red-400" : ""}`;
}

function StockMovesDrilldown({ r }) {
  const [moves, setMoves] = useState(null);
  const [loadingD, setLoadingD] = useState(true);
  useEffect(() => {
    let active = true;
    api.get("/inventory/movements", { params: { item_id: r.item_id, outlet_id: r.outlet_id, per_page: 8 } })
      .then(res => { if (active) setMoves(unwrap(res) || []); })
      .catch(() => { if (active) setMoves([]); })
      .finally(() => { if (active) setLoadingD(false); });
    return () => { active = false; };
  }, [r.item_id, r.outlet_id]);
  if (loadingD) return <div className="text-xs text-muted-foreground py-2">Memuat pergerakan…</div>;
  if (!moves?.length) return <p className="text-sm text-muted-foreground">Belum ada pergerakan stok untuk item ini.</p>;
  return (
    <div className="space-y-2" data-testid={`bal-moves-${r.item_id}-${r.outlet_id}`}>
      <div className="text-[11px] uppercase tracking-wide text-muted-foreground font-semibold">Pergerakan terakhir ({moves.length})</div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-muted-foreground">
              <th className="py-1 pr-3 font-medium">Tanggal</th>
              <th className="py-1 pr-3 font-medium">Type</th>
              <th className="py-1 pr-3 font-medium text-right">Qty</th>
              <th className="py-1 pr-3 font-medium text-right">Unit Cost</th>
              <th className="py-1 pr-3 font-medium">Ref</th>
            </tr>
          </thead>
          <tbody>
            {moves.map((m, i) => (
              <tr key={m.id || i} className="border-t border-border/30">
                <td className="py-1.5 pr-3">{fmtDate(m.movement_date)}</td>
                <td className="py-1.5 pr-3">{movementLabel(m.movement_type || m.type)}</td>
                <td className="py-1.5 pr-3 text-right tabular-nums">{fmtQty(m.qty || 0)}</td>
                <td className="py-1.5 pr-3 text-right tabular-nums">{fmtRp(m.unit_cost || 0)}</td>
                <td className="py-1.5 pr-3 font-medium tabular-nums text-muted-foreground">{m.ref_doc_no || movementRef(m.ref_type)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
