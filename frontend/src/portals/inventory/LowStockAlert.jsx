/** Phase 9C — Low Stock Alert + Quick PR.
 *
 * Migrated 2026-06-17 to the shared DataTable primitive (UX baseline):
 *   sortable columns, sticky header, responsive cards, built-in loading/empty.
 *
 * Lists items where qty < par_level across the user's outlets.
 * - Bulk select → "Buat PR": satu toko → form PR terisi (`?prefill=`); beberapa toko → ringkasan lalu satu draft PR
 *   per toko (LowStockPRDialog, M-134).
 * - Filter by outlet, severity, search.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  AlertTriangle, Search, ShoppingCart,
  CheckSquare, Square, Package, RefreshCw, ShieldCheck, XOctagon, TrendingDown, ListChecks,
} from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { Button } from "@/components/ui/button";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import { fmtRp, fmtNumber, fmtQty } from "@/lib/format";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import useOutletScope from "@/hooks/useOutletScope";
import ListToolbar from "@/components/shared/ListToolbar";
import { FormActionBar } from "@/components/shared/UnsavedChanges";
import { encodePrefill } from "@/lib/prefill";
import LowStockPRDialog, { groupByOutlet } from "./LowStockPRDialog";
import { parSourceLabel } from "./movementLabels";

function severityClasses(sev) {
  if (sev === "critical") return "bg-rose-500/15 text-rose-800 dark:text-rose-300 border-rose-500/30";
  if (sev === "low") return "bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/30";
  return "bg-muted text-muted-foreground border-border/50";
}

function prefillFor(items) {
  return encodePrefill({
    source: "low_stock",
    lines: items.map(it => ({
      item_id: it.item_id,
      item_name: it.item_name,
      qty: it.suggested_reorder || 1,
      unit: it.unit,
      unit_cost: it.last_unit_cost || 0,
      outlet_id: it.outlet_id,
    })),
    outlet_id: items[0]?.outlet_id,
    vendor_id: items[0]?.last_vendor_id || null,
    note: `Otomatis dari Low Stock — ${items.length} item perlu replenish.`,
  });
}

const rowKeyFor = (it) => `${it.item_id}::${it.outlet_id}`;

/* --------------------------- Page --------------------------- */
export default function LowStockAlert() {
  const navigate = useNavigate();
  const { can } = useAuth();
  const canPR = can("procurement.pr.create");      // tanpa izin PR: daftar saja, tanpa kotak pilih
  const { outletId, setOutletId, scopedOutlets, allLabel } = useOutletScope();
  const [data, setData] = useState({ outlets: [], items: [], total_below: 0 });
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [severity, setSeverity] = useState("all");
  const [selected, setSelected] = useState(new Set());
  const [prGroups, setPrGroups] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const params = { include_zero: true, include_negative: true, days_for_par: 30 };
      if (outletId) params.outlet_ids = outletId;
      const res = await api.get("/inventory/low-stock", { params });
      setData(unwrap(res) || { outlets: [], items: [], total_below: 0 });
      setSelected(new Set());
    } catch (e) {
      toast.error("Gagal memuat data low stock");
    } finally { setLoading(false); }
  }, [outletId]);
  useEffect(() => { load(); }, [load]);

  const filtered = useMemo(() => {
    let list = (data.items || []).slice();
    if (severity !== "all") list = list.filter(x => x.severity === severity);
    if (search.trim()) {
      const s = search.toLowerCase();
      list = list.filter(x =>
        (x.item_name || "").toLowerCase().includes(s) ||
        (x.item_code || "").toLowerCase().includes(s) ||
        (x.outlet_name || "").toLowerCase().includes(s),
      );
    }
    // Default ordering: critical first, then largest deficit.
    list.sort((a, b) => {
      const cmp = (a.severity === "critical" ? 0 : 1) - (b.severity === "critical" ? 0 : 1);
      if (cmp !== 0) return cmp;
      return (b.deficit || 0) - (a.deficit || 0);
    });
    return list.map(it => ({ ...it, _rowkey: `${it.item_id}-${it.outlet_id}` }));
  }, [data.items, severity, search]);

  const toggleSelect = useCallback((it) => {
    const k = rowKeyFor(it);
    setSelected((prev) => {
      const n = new Set(prev);
      if (n.has(k)) n.delete(k); else n.add(k);
      return n;
    });
  }, []);

  // "Semua" = semua baris yang tampil sesuai filter; pilihan di luar filter tidak ikut berubah
  const allSelected = filtered.length > 0 && filtered.every(it => selected.has(rowKeyFor(it)));
  const toggleSelectAll = () => setSelected((prev) => {
    const n = new Set(prev);
    filtered.forEach(it => (allSelected ? n.delete(rowKeyFor(it)) : n.add(rowKeyFor(it))));
    return n;
  });

  // Dari semua data, bukan hasil filter: barang yang sudah dipilih tidak hilang diam-diam saat kata kunci diganti
  const selectedItems = useMemo(
    () => (data.items || []).filter(it => selected.has(rowKeyFor(it))),
    [data.items, selected]
  );
  const selectedOutlets = useMemo(() => new Set(selectedItems.map(it => it.outlet_id)).size, [selectedItems]);

  function createPRFromSelected() {
    if (selectedItems.length === 0) {
      toast.error("Pilih minimal 1 item.");
      return;
    }
    if (selectedOutlets > 1) { setPrGroups(groupByOutlet(selectedItems)); return; }
    navigate(`/procurement/pr/new?prefill=${prefillFor(selectedItems)}`);
  }

  // Hitungan server atas semua baris (M-172), bukan dihitung ulang dari daftar
  const counts = { total: data.total_below || 0, critical: data.critical || 0, low: data.low || 0 };

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="low-stock-page">
      <PageHeader
        icon={AlertTriangle}
        title="Low Stock Alert"
        subtitle={canPR ? "Item di bawah par level — pilih item lalu buat PR untuk replenish." : "Item di bawah par level."}
        className="mb-0 md:mb-0"
        actions={
          <Button variant="outline" onClick={load} disabled={loading} data-testid="low-refresh">
            <RefreshCw /> Muat ulang
          </Button>
        }
      />

      <div className={`grid gap-3 ${canPR ? "grid-cols-2 md:grid-cols-4" : "grid-cols-3"}`}>
        <CompactStatCard size="sm" label="Total di bawah par" value={fmtNumber(counts.total)} tone="danger" icon={TrendingDown} color="aurora-6" loading={loading} testId="low-tile-total" />
        <CompactStatCard size="sm" label="Critical" sub="Qty 0 / negatif" value={fmtNumber(counts.critical)} tone="danger" icon={XOctagon} color="aurora-6" loading={loading} testId="low-tile-critical" />
        <CompactStatCard size="sm" label="Low" sub="Di bawah par" value={fmtNumber(counts.low)} tone="warning" icon={AlertTriangle} color="aurora-5" loading={loading} testId="low-tile-low" />
        {canPR && <CompactStatCard size="sm" label="Item dipilih" value={selected.size} icon={ListChecks} color="aurora-1" testId="low-tile-selected" />}
      </div>

      <div className="glass-card overflow-hidden" data-testid="low-table-card">
        {/* Filter menempel pada tabel yang difilternya (DESIGN_SYSTEM §10.3). */}
        <ListToolbar testId="low-toolbar" className="items-end">
          {scopedOutlets.length > 1 && (
            <div className="min-w-[200px]">
              <Label className="text-xs md:text-sm font-medium">Toko</Label>
              <SimpleSelect
              ariaLabel="Toko"
              value={outletId}
              onValueChange={setOutletId}
              options={[{ value: "", label: allLabel }, ...scopedOutlets.map(o => ({ value: o.id, label: o.name }))]}
              placeholder={allLabel}
              className="glass-input rounded-lg w-full px-3 h-9 text-sm mt-1"
              testId="low-outlet"
            />
            </div>
          )}
          <div className="min-w-[200px]" role="group" aria-labelledby="low-sev-label">
            <span id="low-sev-label" className="text-xs md:text-sm font-medium">Severity</span>
            <div className="flex gap-1.5 mt-1">
              {[
                { v: "all", l: "Semua" },
                { v: "critical", l: "Critical" },
                { v: "low", l: "Low" },
              ].map(s => (
                <Button
                  key={s.v}
                  type="button"
                  size="sm"
                  variant={severity === s.v ? "default" : "outline"}
                  aria-pressed={severity === s.v}
                  onClick={() => setSeverity(s.v)}
                  data-testid={`low-sev-${s.v}`}
                >
                  {s.l}
                </Button>
              ))}
            </div>
          </div>
          <div className="flex-1 min-w-[200px]">
            <Label htmlFor="low-search-input" className="text-xs md:text-sm font-medium">Cari</Label>
            <div className="relative mt-1">
              <Search className="h-4 w-4 absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" aria-hidden />
              <Input id="low-search-input" value={search} onChange={e => setSearch(e.target.value)}
                placeholder="Cari item / outlet…" className="glass-input pl-9"
                data-testid="low-search" />
            </div>
          </div>
          {canPR && (
            <Button onClick={createPRFromSelected}
              disabled={selectedItems.length === 0}
              data-testid="low-create-pr">
              <ShoppingCart />
              Buat PR ({selectedItems.length})
            </Button>
          )}
          {canPR && filtered.length > 0 && (
            <Button size="sm" variant="outline" className="sm:hidden" aria-pressed={allSelected} onClick={toggleSelectAll} data-testid="low-select-all-mobile">
              {allSelected ? <CheckSquare /> : <Square />}
              {allSelected ? `Batal pilih semua (${filtered.length})` : `Pilih semua (${filtered.length} barang)`}
            </Button>
          )}
        </ListToolbar>
        <DataTable
          rows={filtered}
          keyField="_rowkey"
          loading={loading}
          pageSize={50}
          rowTestIdPrefix="low-row"
          empty={
            search || severity !== "all"
              ? <EmptyState icon={Search} title="Tidak ada item yang cocok" description="Ubah filter severity atau kata kunci pencarian." />
              : <EmptyState icon={ShieldCheck} title="Stok aman" description="Tidak ada item yang di bawah par level." />
          }
          columns={[
            ...(canPR ? [{ key: "_select", label: (
                <button onClick={toggleSelectAll} type="button" data-testid="low-select-all" className="inline-flex rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  role="checkbox" aria-checked={allSelected} aria-label="Pilih semua item">
                  {allSelected ? <CheckSquare className="h-4 w-4" /> : <Square className="h-4 w-4 text-muted-foreground" />}
                </button>
              ),
              mobileLabel: "Pilih barang ini",       // HP: "Pilih semua" ada di atas daftar, bukan di setiap kartu
              render: (it) => {
                const sel = selected.has(rowKeyFor(it));
                return (
                  <button onClick={() => toggleSelect(it)} type="button"
                    className="inline-flex p-2 -m-2 rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    role="checkbox" aria-checked={sel} aria-label={`Pilih ${it.item_name} — ${it.outlet_name}`}
                    data-testid={`low-select-${it.item_id}-${it.outlet_id}`}>
                    {sel ? <CheckSquare className="h-4 w-4 text-foreground" /> : <Square className="h-4 w-4 text-muted-foreground" />}
                  </button>
                );
              } }] : []),
            { key: "severity", label: "Severity", sortable: true,
              sortAccessor: (it) => (it.severity === "critical" ? 0 : 1),
              render: (it) => (
                <span className={`text-[11px] uppercase tracking-wide font-semibold px-1.5 py-0.5 rounded border ${severityClasses(it.severity)}`}>
                  {it.severity}
                </span>
              ) },
            { key: "item_name", label: "Item", primary: true, sortable: true,
              render: (it) => (
                <div>
                  <div className="font-medium text-sm flex items-center gap-1.5">
                    <Package className="h-3.5 w-3.5 text-muted-foreground" />
                    {it.item_name}
                  </div>
                  <div className="text-xs text-muted-foreground">{it.item_code} · {it.unit}</div>
                </div>
              ) },
            { key: "outlet_name", label: "Outlet", sortable: true },
            { key: "qty", label: "Qty", numeric: true, sortable: true,
              render: (it) => (
                <span className={it.qty < 0 ? "text-rose-700 dark:text-rose-300 font-semibold" : "font-semibold"}>
                  {fmtQty(it.qty)}
                </span>
              ) },
            { key: "par_level", label: "Par", numeric: true,
              render: (it) => (
                <span className="text-muted-foreground">
                  {fmtQty(it.par_level)}
                  <span className="block text-xs">{parSourceLabel(it.par_source)}</span>
                </span>
              ) },
            { key: "deficit", label: "Defisit", numeric: true, sortable: true,
              render: (it) => <span className="text-rose-700 dark:text-rose-300 font-semibold">{fmtQty(it.deficit)}</span> },
            { key: "suggested_reorder", label: "Suggested Reorder", numeric: true,
              render: (it) => (
                <span>
                  <span className="font-medium">{fmtQty(it.suggested_reorder || 0)}</span>
                  <span className="text-xs text-muted-foreground"> {it.unit}</span>
                </span>
              ) },
            { key: "last_vendor", label: "Last Vendor / Price",
              render: (it) => it.last_vendor_name ? (
                <div className="text-xs">
                  <div className="font-medium">{it.last_vendor_name}</div>
                  <div className="text-xs text-muted-foreground">
                    {fmtRp(it.last_unit_cost)}/{it.unit}
                    {it.last_purchase_date && <> · {it.last_purchase_date}</>}
                  </div>
                </div>
              ) : (
                <span className="text-xs text-muted-foreground">Belum ada riwayat</span>
              ) },
          ]}
        />
      </div>

      {selectedItems.length > 0 && (
        <FormActionBar testId="low-selection-bar"
          hint={<span className="text-sm">{selectedItems.length} item dari {selectedOutlets} toko dipilih</span>}>
          <Button variant="ghost" onClick={() => setSelected(new Set())} data-testid="low-clear-selection">Batal pilih</Button>
          <Button onClick={createPRFromSelected} data-testid="low-create-pr-bar">
            <ShoppingCart /> {selectedOutlets > 1 ? `Buat ${selectedOutlets} PR` : "Buat PR"}
          </Button>
        </FormActionBar>
      )}
      {prGroups && (
        <LowStockPRDialog groups={prGroups} onClose={(made) => { setPrGroups(null); if (made) setSelected(new Set()); }} />
      )}
    </div>
  );
}
