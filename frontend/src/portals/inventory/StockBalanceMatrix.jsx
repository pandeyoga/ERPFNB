/** Phase 9C — Stock Balance Matrix view (item × outlet pivot).
 *
 * Migrated 2026-06-17 to the shared DataTable primitive (sticky header,
 * responsive, built-in loading/empty). Heatmap cell coloring preserved via a
 * memoized cell renderer; totals rendered in the DataTable footer.
 *
 * - Heatmap coloring: red=below par, amber=zero, emerald=above par, gray=no par
 * - Cell click → modal with last 30 movements for that (item, outlet)
 * - Outlet Scope: restricted users see only their outlets pre-selected
 */
import { memo, useCallback, useEffect, useMemo, useState } from "react";
import { Search, X, AlertTriangle, ArrowUpRight } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import DataTable from "@/components/shared/DataTable";
import useOutletScope from "@/hooks/useOutletScope";
import { fmtRp, fmtQty } from "@/lib/format";
import { toast } from "sonner";
import { Link } from "react-router-dom";
import ListToolbar from "@/components/shared/ListToolbar";
import { movementLabel, movementRef, parSourceLabel } from "./movementLabels";

function cellClasses(cell) {
  if (cell.negative) return "bg-rose-500/15 text-rose-800 dark:text-rose-300 border-rose-500/30";
  if (cell.below_par && cell.par_level > 0) return "bg-rose-500/12 text-rose-800 dark:text-rose-300 border-rose-500/30";
  if (cell.zero) return "bg-amber-500/12 text-amber-800 dark:text-amber-300 border-amber-500/30";
  if (cell.par_level > 0 && cell.qty >= cell.par_level * 1.5) return "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300 border-emerald-500/30";
  if (cell.par_level > 0) return "bg-emerald-500/8 text-emerald-800 dark:text-emerald-300 border-emerald-500/20";
  return "bg-foreground/5 text-muted-foreground border-border/40";
}

/* ----------------------- Cell movements dialog ----------------------- */
function CellMovementsDialog({ open, onClose, itemName, outletName, itemId, outletId }) {
  const [moves, setMoves] = useState([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open || !itemId || !outletId) return;
    setLoading(true);
    api.get("/inventory/movements/cell", {
      params: { item_id: itemId, outlet_id: outletId, limit: 30 },
    })
      .then(r => setMoves(unwrap(r) || []))
      .catch(() => toast.error("Gagal memuat riwayat pergerakan"))
      .finally(() => setLoading(false));
  }, [open, itemId, outletId]);

  return (
    <Dialog open={open} onOpenChange={onClose}>
      <DialogContent className="glass-card max-w-3xl" data-testid="matrix-cell-dialog">
        <DialogHeader>
          <DialogTitle className="text-base">
            Riwayat: {itemName} · <span className="text-muted-foreground">{outletName}</span>
          </DialogTitle>
          <DialogDescription>
            30 movement terakhir untuk kombinasi item × outlet ini.
          </DialogDescription>
        </DialogHeader>
        <div className="max-h-[60vh] overflow-y-auto -mx-2 px-2">
          {loading && <LoadingState rows={4} />}
          {!loading && moves.length === 0 && (
            <EmptyState title="Belum ada riwayat" description="Belum ada movement untuk cell ini." />
          )}
          {!loading && moves.length > 0 && (
            <DataTable
              rows={moves}
              keyField="id"
              rowTestIdPrefix="matrix-move"
              columns={[
                { key: "movement_date", label: "Tanggal", primary: true,
                  render: (m) => <span className="text-xs">{m.movement_date || "—"}</span> },
                { key: "movement_type", label: "Tipe",
                  render: (m) => (
                    <span className="text-[11px] font-semibold uppercase tracking-wide rounded px-1.5 py-0.5 bg-foreground/10">
                      {movementLabel(m.movement_type)}
                    </span>
                  ) },
                { key: "qty", label: "Qty", numeric: true,
                  render: (m) => (
                    <span className={m.qty < 0 ? "text-rose-700 dark:text-rose-300 font-semibold" : "text-emerald-700 dark:text-emerald-300 font-semibold"}>
                      {fmtQty(m.qty)}
                    </span>
                  ) },
                { key: "unit_cost", label: "Unit Cost", numeric: true, render: (m) => fmtRp(m.unit_cost) },
                { key: "total_cost", label: "Value", numeric: true, render: (m) => fmtRp(m.total_cost) },
                { key: "source", label: "Source",
                  render: (m) => (
                    <span className="text-xs text-muted-foreground truncate max-w-[180px] inline-block align-top">
                      {m.source_doc_no || movementRef(m.source_type)}
                    </span>
                  ) },
              ]}
            />
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}

/* ----------------------- Memoized heatmap cell ----------------------- */
const MatrixCell = memo(function MatrixCell({ rowId, cell, onClick }) {
  const handleClick = useCallback(() => onClick(rowId, cell), [rowId, cell, onClick]);
  return (
    <button
      type="button"
      onClick={handleClick}
      className={`w-full inline-flex flex-col items-center gap-0.5 px-2 py-1.5 rounded border text-xs tabular-nums font-semibold hover:scale-[1.02] transition-transform ${cellClasses(cell)}`}
      title={`Par: ${fmtQty(cell.par_level || 0)} (${parSourceLabel(cell.par_source)}) · klik untuk lihat riwayat`}
      data-testid={`matrix-cell-${rowId}-${cell.outlet_id}`}
    >
      <span>{fmtQty(cell.qty)}</span>
      {cell.par_level > 0 && (
        <span className="text-xs font-normal">par {fmtQty(cell.par_level)}</span>
      )}
    </button>
  );
});

/* ----------------------- Page ----------------------- */
export default function StockBalanceMatrix() {
  const { allOutlets, scopedOutlets, isRestricted } = useOutletScope();
  const [matrix, setMatrix] = useState({ outlets: [], rows: [], totals: { by_outlet: {}, grand_total_value: 0 } });
  const [loading, setLoading] = useState(true);
  const [selectedOutlets, setSelectedOutlets] = useState([]);
  const [outletList, setOutletList] = useState([]);
  const [search, setSearch] = useState("");
  const [includeZero, setIncludeZero] = useState(true);
  const [cellOpen, setCellOpen] = useState(false);
  const [cellCtx, setCellCtx] = useState(null);

  useEffect(() => { setOutletList(allOutlets); }, [allOutlets]);

  useEffect(() => {
    if (isRestricted && scopedOutlets.length > 0) {
      setSelectedOutlets(cur => (cur.length === 0 ? scopedOutlets.map(o => o.id) : cur));
    }
  }, [isRestricted, scopedOutlets]);

  const load = useCallback(async (q) => {
    setLoading(true);
    try {
      const params = { include_zero: includeZero, days_for_par: 30, par_buffer_days: 7 };
      if (selectedOutlets.length) params.outlet_ids = selectedOutlets.join(",");
      if (q && q.trim()) params.search = q.trim();
      const res = await api.get("/inventory/balance-matrix", { params });
      setMatrix(unwrap(res) || { outlets: [], rows: [] });
    } catch (e) {
      toast.error("Gagal memuat matrix stok");
    } finally { setLoading(false); }
  }, [selectedOutlets, includeZero]);

  // Initial load when filters change
  // eslint-disable-next-line react-hooks/exhaustive-deps -- search lewat efek debounce di bawah
  useEffect(() => { load(search); }, [selectedOutlets, includeZero]);

  // Debounced search (350ms)
  useEffect(() => {
    const t = setTimeout(() => { load(search); }, 350);
    return () => clearTimeout(t);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- debounce hanya saat search berubah
  }, [search]);

  function toggleOutlet(id) {
    setSelectedOutlets((cur) =>
      cur.includes(id) ? cur.filter(x => x !== id) : [...cur, id]
    );
  }

  // Stable callback so MatrixCell stays memoized across re-renders
  const openCell = useCallback((itemId, cell) => {
    const row = matrix.rows.find(r => r.item_id === itemId);
    setCellCtx({
      itemId,
      itemName: row?.item_name || itemId,
      outletId: cell.outlet_id,
      outletName: matrix.outlets.find(o => o.id === cell.outlet_id)?.name || "Outlet",
    });
    setCellOpen(true);
  }, [matrix.rows, matrix.outlets]);

  const belowParCount = useMemo(() => {
    let n = 0;
    matrix.rows.forEach(r => r.cells.forEach(c => {
      if (c.status === "critical" || c.status === "low") n++;   // hitungan yang sama dengan Low Stock Alert
    }));
    return n;
  }, [matrix.rows]);

  const columns = useMemo(() => [
    { key: "item", label: "Item", primary: true,
      render: (row) => (
        <div data-testid={`matrix-row-${row.item_id}`}>
          <div className="font-medium text-sm">{row.item_name}</div>
          <div className="text-xs text-muted-foreground">{row.item_code} · {row.unit}</div>
        </div>
      ) },
    ...matrix.outlets.map((o) => ({
      key: `outlet_${o.id}`, label: o.name, align: "center",
      render: (row) => {
        const cell = row.cells.find(c => c.outlet_id === o.id);
        return cell
          ? <MatrixCell rowId={row.item_id} cell={cell} onClick={openCell} />
          : <span className="text-muted-foreground">—</span>;
      },
    })),
    { key: "total_value", label: "Nilai Total", numeric: true,
      render: (row) => <span className="font-semibold text-xs">{fmtRp(row.totals.value)}</span> },
  ], [matrix.outlets, openCell]);

  return (
    <div className="space-y-3 lg:space-y-4">
      <div className="glass-card overflow-hidden" data-testid="matrix-card">
        {/* Filter menempel pada tabel yang difilternya (DESIGN_SYSTEM §10.3). */}
        <ListToolbar testId="matrix-toolbar">
          <div className="min-w-[260px]" role="group" aria-labelledby="matrix-outlet-label">
            <span id="matrix-outlet-label" className="text-xs md:text-sm font-medium">
              Outlet <span className="font-normal text-muted-foreground">· {selectedOutlets.length > 0 ? `${selectedOutlets.length} dipilih` : "semua"}</span>
            </span>
            <div className="flex flex-wrap gap-1.5 mt-1">
              {outletList.map(o => {
                const active = selectedOutlets.includes(o.id);
                return (
                  <Button
                    key={o.id}
                    type="button"
                    size="sm"
                    variant={active ? "default" : "outline"}
                    aria-pressed={active}
                    onClick={() => toggleOutlet(o.id)}
                    data-testid={`matrix-outlet-${o.id}`}
                  >
                    {o.name}
                  </Button>
                );
              })}
              {selectedOutlets.length > 0 && (
                <Button type="button" variant="ghost" size="sm" onClick={() => setSelectedOutlets([])} data-testid="matrix-outlet-reset">
                  <X /> Reset
                </Button>
              )}
            </div>
          </div>
          <div className="flex-1 min-w-[220px]">
            <Label htmlFor="matrix-search-input" className="text-xs md:text-sm font-medium">Cari item</Label>
            <div className="relative mt-1">
              <Search className="h-4 w-4 absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <Input id="matrix-search-input" value={search} onChange={e => setSearch(e.target.value)}
                placeholder="Cari nama / kode…" className="glass-input pl-9"
                data-testid="matrix-search" />
            </div>
          </div>
          <div className="flex items-center gap-2 h-9">
            <Checkbox id="matrix-include-zero-cb" checked={includeZero}
              onCheckedChange={(v) => setIncludeZero(v === true)}
              data-testid="matrix-include-zero" />
            <Label htmlFor="matrix-include-zero-cb" className="text-xs md:text-sm font-medium cursor-pointer">Tampilkan item qty = 0</Label>
          </div>
          {belowParCount > 0 && (
            <Button asChild variant="outline" size="sm" className="text-rose-700 dark:text-rose-300 border-rose-500/30 bg-rose-500/10 hover:bg-rose-500/15">
              <Link to="/inventory/low-stock" data-testid="matrix-low-link">
                <AlertTriangle />
                {belowParCount} sel di bawah par
                <ArrowUpRight />
              </Link>
            </Button>
          )}
        </ListToolbar>
        <DataTable
          rows={matrix.rows}
          keyField="item_id"
          loading={loading}
          rowTestIdPrefix="matrix-row-data"
          empty={<EmptyState title="Tidak ada data" description="Coba ubah filter outlet atau pencarian." />}
          columns={columns}
          footer={matrix.rows.length > 0 ? (
            <tr className="bg-foreground/5 font-semibold">
              <td className="px-3 py-2 text-xs uppercase tracking-wide">Total</td>
              {matrix.outlets.map(o => {
                const t = matrix.totals.by_outlet[o.id] || {};
                return (
                  <td key={o.id} className="px-2 py-2 text-center text-xs tabular-nums">
                    <div className="text-xs">{fmtQty(t.qty || 0)}</div>
                    <div className="text-xs text-muted-foreground">{fmtRp(t.value || 0)}</div>
                  </td>
                );
              })}
              <td className="px-3 py-2 text-right tabular-nums text-sm">
                {fmtRp(matrix.totals.grand_total_value || 0)}
              </td>
            </tr>
          ) : null}
        />
      </div>

      <div className="flex flex-wrap items-center gap-3 px-1 text-xs text-muted-foreground">
        <span className="font-semibold">Legend:</span>
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block w-3 h-3 rounded bg-rose-500/30 border border-rose-500/40" /> Di bawah par / negatif
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block w-3 h-3 rounded bg-amber-500/30 border border-amber-500/40" /> Qty = 0
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block w-3 h-3 rounded bg-emerald-500/30 border border-emerald-500/40" /> Aman
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block w-3 h-3 rounded bg-foreground/15 border border-border/40" /> Tidak ada par
        </span>
      </div>

      <CellMovementsDialog
        open={cellOpen}
        onClose={(open) => { if (!open) setCellOpen(false); }}
        itemId={cellCtx?.itemId}
        itemName={cellCtx?.itemName}
        outletId={cellCtx?.outletId}
        outletName={cellCtx?.outletName}
      />
    </div>
  );
}
